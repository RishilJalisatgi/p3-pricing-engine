"""FastAPI layer: thin wrapper around app.engine.quote.price_cart."""
import logging
from contextlib import asynccontextmanager

from typing import Optional
from uuid import UUID

import psycopg
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from psycopg_pool import PoolTimeout

from app.claims import ClaimConflict, ClaimService
from app.db import Database
from app.engine.quote import price_cart
from app.quotes import NoActiveRuleSet, QuoteService, StoredQuote
from app.rulesets import CompiledRuleSet, RuleSetCache, RuleSetStore, dump_rules
from app.simulation import SimulationBusy, SimulationNotFound, SimulationService
from app.schemas import (ClaimStatusResponse, CreateQuoteRequest, ErrorResponse, PublishRuleSetRequest, QuoteRequest,
                         QuoteResponse, RedeemRequest, RedeemResponse, ReplayResponse, RuleSetOut, RuleSetPublished,
                         SimulationRequest, SimulationResponse, StoredQuoteResponse)

log = logging.getLogger("p3")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Level 2: if DATABASE_URL is set, connect (waiting up to DB_CONNECT_TIMEOUT) and migrate.
    Without it the service stays stateless (Level 1 behaviour)."""
    db = Database.from_env()
    rulesets = None
    if db is not None:
        db.open()      # raises DatabaseUnavailable -> process exits, orchestrator restarts it
        db.migrate()
        rulesets = RuleSetCache(RuleSetStore(db))
        rulesets.refresh()      # adopt the active version before serving traffic
        rulesets.start()        # then follow the DB pointer in the background (ACTIVE_POLL_MS)
        log.info("database ready")
    app.state.db = db
    app.state.rulesets = rulesets
    claims = ClaimService(db) if db is not None else None
    app.state.claims = claims
    app.state.quotes = QuoteService(db, rulesets, claims) if db is not None else None
    app.state.simulations = SimulationService(db, rulesets) if db is not None else None
    yield
    if rulesets is not None:
        rulesets.stop()
    if db is not None:
        db.close()


app = FastAPI(
    lifespan=lifespan,
    title="Aptos P3 - Promotion and Pricing Engine",
    version="1.0.0",
    description=(
        "Level 1 promotion engine: lowest valid cart total via an exact (non-greedy) search, "
        "deterministic tie-breaks, an explanation trace and exact order-discount allocation. "
        "Money is integer minor units. Open **POST /quote -> Try it out** for a ready example."
    ),
)


@app.get("/health", tags=["ops"])
def health() -> dict:
    """Liveness: always 200 while the process runs; reports database state."""
    db = getattr(app.state, "db", None)
    state = "not_configured" if db is None else ("up" if db.ping() else "down")
    return {"status": "ok", "service": "p3-pricing-engine", "version": app.version, "database": state}


@app.get("/ready", tags=["ops"])
def ready():
    """Readiness: 503 when a configured database is unreachable."""
    db = getattr(app.state, "db", None)
    if db is not None and not db.ping():
        return JSONResponse(status_code=503, content={"status": "unavailable", "database": "down"})
    return {"status": "ready", "database": "not_configured" if db is None else "up"}


@app.post(
    "/quote",
    response_model=QuoteResponse,
    response_model_exclude_none=True,
    responses={422: {"model": ErrorResponse}},
    tags=["pricing"],
    summary="Price a cart with the best valid promotion combination",
)
def quote(req: QuoteRequest) -> dict:
    return price_cart(req.cart, req.rules, req.rule_set_version, req.max_evaluations)


def _rulesets() -> RuleSetCache:
    cache = getattr(app.state, "rulesets", None)
    if cache is None:
        raise HTTPException(status_code=503, detail="rule-set versioning needs a database (DATABASE_URL is not set)")
    return cache


def _rule_set_out(c: CompiledRuleSet) -> dict:
    return {"version": c.version, "checksum": c.checksum, "note": c.note, "created_at": c.created_at,
            "rule_count": len(c.rules), "rules": list(c.raw)}


@app.post("/rule-sets", status_code=201, response_model=RuleSetPublished, tags=["rule-sets"],
          responses={422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
          summary="Publish a new rule-set version (atomic, becomes active)")
def publish_rule_set(req: PublishRuleSetRequest) -> dict:
    c = _rulesets().publish(req.rules, req.note)
    return {"version": c.version, "checksum": c.checksum, "rule_count": len(c.rules), "created_at": c.created_at}


@app.get("/rule-sets/active", response_model=RuleSetOut, tags=["rule-sets"],
         responses={404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
         summary="The rule set this replica currently prices with (no DB access)")
def get_active_rule_set() -> dict:
    c = _rulesets().current()
    if c is None:
        raise HTTPException(status_code=404, detail="no rule set has been published yet")
    return _rule_set_out(c)


@app.get("/rule-sets/{version}", response_model=RuleSetOut, tags=["rule-sets"],
         responses={404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
         summary="Read one published version (immutable)")
def get_rule_set(version: int) -> dict:
    c = _rulesets().get(version)
    if c is None:
        raise HTTPException(status_code=404, detail=f"rule set version {version} does not exist")
    return _rule_set_out(c)


def _quotes() -> QuoteService:
    svc = getattr(app.state, "quotes", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="persisted quotes need a database (DATABASE_URL is not set)")
    return svc


def _quote_out(q: StoredQuote) -> dict:
    return {**q.result, "quote_id": q.id, "rule_set_version": q.rule_set_version, "created_at": q.created_at}


# Serialising a stored quote is on the hot path (the body is ~36 KB with ~470 trace
# rejections). FastAPI's response_model pipeline validates the handler's dict into a
# model, re-encodes it to plain Python objects (jsonable_encoder), then json.dumps that;
# validating once here and serialising the model directly (pydantic-core, one pass)
# produces byte-identical JSON - including field order, which matters because a stored
# quote's result comes back from JSONB with scrambled key order. Handlers returning a
# Response bypass FastAPI's second pass entirely (the response_model stays declared for
# OpenAPI/contract). Byte equality with the old pipeline is pinned by tests.
def _quote_response(q: StoredQuote, status_code: int = 200) -> Response:
    body = StoredQuoteResponse.model_validate(_quote_out(q)).model_dump_json(exclude_none=True)
    return Response(content=body, media_type="application/json", status_code=status_code)


@app.post("/quotes", status_code=201, response_model=StoredQuoteResponse, response_model_exclude_none=True,
          tags=["quotes"], responses={409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
          summary="Price a cart under the active rule set and store the quote")
def create_quote(req: CreateQuoteRequest) -> Response:
    try:
        return _quote_response(_quotes().create(req.cart, req.max_evaluations), status_code=201)
    except NoActiveRuleSet as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/quotes/{quote_id}", response_model=StoredQuoteResponse, response_model_exclude_none=True,
         tags=["quotes"], responses={404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
         summary="Read a stored quote exactly as it was priced")
def get_quote(quote_id: UUID) -> Response:
    q = _quotes().get(quote_id)
    if q is None:
        raise HTTPException(status_code=404, detail=f"quote {quote_id} does not exist")
    return _quote_response(q)


@app.get("/quotes/{quote_id}/replay", response_model=ReplayResponse, response_model_exclude_none=True,
         tags=["quotes"], responses={404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
         summary="Re-price the stored cart under the stored rule-set version; `match` must be true")
def replay_quote(quote_id: UUID) -> dict:
    r = _quotes().replay(quote_id)
    if r is None:
        raise HTTPException(status_code=404, detail=f"quote {quote_id} does not exist")
    return r


@app.post("/quotes/{quote_id}/redeem", response_model=RedeemResponse, response_model_exclude_none=True,
          tags=["quotes"], responses={404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
          summary="Reserve once-per-30-days claims for a quote; re-prices without lost offers on contention")
def redeem_quote(quote_id: UUID, req: Optional[RedeemRequest] = Body(default=None)) -> dict:
    ttl = None if req is None else req.ttl_seconds
    outcome = _quotes().redeem(quote_id, ttl_seconds=ttl)
    if outcome is None:
        raise HTTPException(status_code=404, detail=f"quote {quote_id} does not exist")
    return {
        **_quote_out(outcome.quote),
        "redeemed": outcome.redeemed,
        "claimed_rules": outcome.claimed_rules,
        "lost_rules": outcome.lost_rules,
        "expires_at": outcome.expires_at,
    }


@app.post("/quotes/{quote_id}/confirm", response_model=ClaimStatusResponse,
          tags=["quotes"], responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
          summary="Confirm reserved once-per-30-days claims for an order")
def confirm_quote(quote_id: UUID) -> dict:
    try:
        res = _quotes().confirm(quote_id)
    except ClaimConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if res is None:
        raise HTTPException(status_code=404, detail=f"quote {quote_id} does not exist")
    return res


@app.post("/quotes/{quote_id}/release", response_model=ClaimStatusResponse,
          tags=["quotes"], responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
          summary="Release reserved once-per-30-days claims for an abandoned or cancelled quote")
def release_quote(quote_id: UUID) -> dict:
    try:
        res = _quotes().release(quote_id)
    except ClaimConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if res is None:
        raise HTTPException(status_code=404, detail=f"quote {quote_id} does not exist")
    return res


def _simulations() -> SimulationService:
    svc = getattr(app.state, "simulations", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="rule simulation needs a database (DATABASE_URL is not set)")
    return svc


# Plain `def` on purpose: a run takes seconds, so it must run in the threadpool, never on the event loop.
@app.post("/simulations", response_model=SimulationResponse, response_model_exclude_none=True, tags=["simulation"],
          responses={404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}, 429: {"model": ErrorResponse},
                     503: {"model": ErrorResponse}},
          summary="What would past orders have cost under a draft rule set? (read-only)")
def simulate_rules(req: SimulationRequest) -> dict:
    since, until = req.window()
    try:
        return _simulations().run(
            since=since, until=until,
            draft_rules=None if req.draft_rules is None else dump_rules(req.draft_rules),
            base_version=req.base_version, limit=req.limit, max_evaluations=req.max_evaluations,
            top_n=req.top_n, include_orders=req.include_orders)
    except SimulationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except SimulationBusy as exc:
        raise HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": "5"})
    except ValueError as exc:                      # service-level validation (schema already checked the shape)
        raise HTTPException(status_code=422, detail=str(exc))


@app.exception_handler(psycopg.OperationalError)
async def db_down_handler(request: Request, exc: psycopg.OperationalError):
    return JSONResponse(status_code=503, content={"error": "unavailable", "message": "database unavailable", "details": []})


@app.exception_handler(PoolTimeout)
async def db_pool_timeout_handler(request: Request, exc: PoolTimeout):
    return JSONResponse(status_code=503, content={"error": "unavailable", "message": "database unavailable", "details": []})


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    """Same error envelope as the validation errors."""
    code = {404: "not_found", 409: "conflict", 422: "validation_failed", 429: "busy",
            503: "unavailable"}.get(exc.status_code, "error")
    return JSONResponse(status_code=exc.status_code, headers=exc.headers,
                        content={"error": code, "message": str(exc.detail), "details": []})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    details = [
        {"field": ".".join(str(p) for p in e["loc"] if p != "body") or "body",
         "message": e["msg"].removeprefix("Value error, ")}
        for e in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={"error": "validation_failed", "message": "The request is invalid; see details.", "details": details},
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception):
    log.exception("unexpected error while pricing")
    return JSONResponse(status_code=500, content={"error": "internal_error", "message": "Unexpected server error.", "details": []})
