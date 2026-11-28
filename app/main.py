"""FastAPI layer: thin wrapper around app.engine.quote.price_cart."""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.engine.quote import price_cart
from app.schemas import ErrorResponse, QuoteRequest, QuoteResponse

log = logging.getLogger("p3")

app = FastAPI(
    title="Aptos P3 - Promotion and Pricing Engine",
    version="1.0.0-level1",
    description=(
        "Level 1 promotion engine: lowest valid cart total via an exact (non-greedy) search, "
        "deterministic tie-breaks, an explanation trace and exact order-discount allocation. "
        "Money is integer minor units. Open **POST /quote -> Try it out** for a ready example."
    ),
)


@app.get("/health", tags=["ops"])
def health() -> dict:
    return {"status": "ok", "service": "p3-pricing-engine", "version": app.version}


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
