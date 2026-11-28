"""Persisted quotes and replay (Level 2 / C3) + cross-replica claims (Level 2 / C4).

create(): read the active compiled rule set ONCE from the in-memory cache (version and rules come
from the same immutable object, so a quote can never mix versions), merge any live/confirmed
once-per-30-days DB claim history for the customer into the cart, price it with no database
access, then store the quote with ONE INSERT.
replay(): load the stored cart (which already contains any DB claim history seen at quote time),
take the stored version's rules (cache, or one DB load), re-price and compare canonical JSON.
redeem(): atomically reserve claims for applied once-per-30-days rules; if any is lost, roll back
all claims for this attempt and store/return a re-priced quote with the lost rules marked redeemed.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import os
from typing import Optional
import uuid

from psycopg.types.json import Jsonb

from app.claims import ClaimService
from app.db import Database
from app.engine.models import Cart
from app.engine.optimizer import DEFAULT_MAX_EVALUATIONS
from app.engine.quote import price_cart
from app.engine.rules import OncePer30Days
from app.rulesets import CompiledRuleSet, RuleSetCache, checksum_of


class NoActiveRuleSet(RuntimeError):
    """No rule set has been published yet, so there is nothing to price with."""


@dataclass(frozen=True)
class StoredQuote:
    id: uuid.UUID
    rule_set_version: int
    cart: Cart
    max_evaluations: int
    result: dict
    created_at: object


@dataclass(frozen=True)
class RedeemOutcome:
    quote: StoredQuote
    redeemed: bool
    claimed_rules: list[str]
    lost_rules: list[str]
    expires_at: Optional[datetime]


def _jsonify(result: dict) -> dict:
    """The exact JSON form that is stored (and that replay is compared against)."""
    return json.loads(json.dumps(result))


class QuoteService:
    def __init__(self, db: Database, cache: RuleSetCache, claims: Optional[ClaimService] = None):
        self.db = db
        self.cache = cache
        self.claims = claims if claims is not None else ClaimService(db)
        # QUOTE_SYNC_COMMIT=off makes only the quote INSERT skip the WAL fsync wait (a crash can lose
        # the last few hundred ms of quotes; claims/rule sets stay fully durable). Default: on.
        self._quote_async_commit = os.environ.get("QUOTE_SYNC_COMMIT", "on").strip().lower() in ("off", "0", "false")

    def _price_and_store(self, compiled: CompiledRuleSet, cart: Cart, max_evaluations: int) -> StoredQuote:
        # price_cart output is already JSON-native (lists/str/int/bool/None), so
        # it goes straight into the Jsonb parameter - no dumps/loads round-trip.
        result = price_cart(cart, compiled.rules, compiled.version, max_evaluations,
                            prepared=compiled.prepared)
        qid = uuid.uuid4()
        with self.db.connection() as conn:
            if self._quote_async_commit:
                conn.execute("SET LOCAL synchronous_commit = off")
            row = conn.execute(
                "INSERT INTO quotes (id, rule_set_version, cart, max_evaluations, result, final_total) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING created_at",
                (qid, compiled.version, Jsonb(cart.model_dump(mode="json")), max_evaluations,
                 Jsonb(result), result["final_total"]),
            ).fetchone()
        return StoredQuote(qid, compiled.version, cart, max_evaluations, result, row["created_at"])

    def create(self, cart: Cart, max_evaluations: int = DEFAULT_MAX_EVALUATIONS) -> StoredQuote:
        compiled = self.cache.current()               # no DB access; read once
        if compiled is None:
            raise NoActiveRuleSet("no rule set has been published yet")
        if (
            cart.customer is not None
            and cart.customer.customer_id is not None
            and compiled.has_once_rules
        ):
            db_history = self.claims.history(cart.customer.customer_id)
            if db_history:
                merged = dict(cart.customer.redemptions)
                for rid, ts in db_history.items():
                    if rid not in merged or ts > merged[rid]:
                        merged[rid] = ts
                cart = cart.model_copy(
                    update={"customer": cart.customer.model_copy(update={"redemptions": merged})}
                )
        return self._price_and_store(compiled, cart, max_evaluations)

    def get(self, quote_id: uuid.UUID) -> Optional[StoredQuote]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id, rule_set_version, cart, max_evaluations, result, created_at FROM quotes WHERE id = %s",
                (quote_id,)).fetchone()
        if row is None:
            return None
        return StoredQuote(row["id"], row["rule_set_version"], Cart.model_validate(row["cart"]),
                           row["max_evaluations"], row["result"], row["created_at"])

    def replay(self, quote_id: uuid.UUID) -> Optional[dict]:
        q = self.get(quote_id)
        if q is None:
            return None
        compiled = self.cache.get(q.rule_set_version)     # FK guarantees the version exists
        replayed = _jsonify(price_cart(q.cart, compiled.rules, compiled.version, q.max_evaluations,
                                       prepared=compiled.prepared))
        stored_sum, replayed_sum = checksum_of(q.result), checksum_of(replayed)
        return {"quote_id": q.id, "rule_set_version": q.rule_set_version, "match": stored_sum == replayed_sum,
                "stored_checksum": stored_sum, "replayed_checksum": replayed_sum, "replayed": replayed}

    def _applied_once_rules(self, q: StoredQuote, compiled: CompiledRuleSet) -> list[OncePer30Days]:
        return [
            compiled.by_id[a["rule"]]
            for a in q.result["applied"]
            if isinstance(compiled.by_id.get(a["rule"]), OncePer30Days)
        ]

    def redeem(self, quote_id: uuid.UUID, ttl_seconds: Optional[float] = None) -> Optional[RedeemOutcome]:
        q = self.get(quote_id)
        if q is None:
            return None
        compiled = self.cache.get(q.rule_set_version)
        once_rules = self._applied_once_rules(q, compiled)
        if not once_rules:
            return RedeemOutcome(quote=q, redeemed=True, claimed_rules=[], lost_rules=[], expires_at=None)

        ttl = self.claims.default_ttl_seconds if ttl_seconds is None else float(ttl_seconds)
        pairs = [(r.id, r.window_days) for r in once_rules]
        won, lost, blockers = self.claims.reserve_many(q.cart.customer.customer_id, pairs, ttl, q.id)
        if not lost:
            expires_at = min((c.expires_at for c in won if c.expires_at is not None), default=None)
            return RedeemOutcome(
                quote=q,
                redeemed=True,
                claimed_rules=[c.rule_id for c in won],
                lost_rules=[],
                expires_at=expires_at,
            )

        updated_redemptions = dict(q.cart.customer.redemptions)
        for rid in lost:
            rule = compiled.by_id[rid]
            ts = blockers.get(rid)
            if ts is None or (q.cart.priced_at - ts) >= timedelta(days=rule.window_days):
                ts = q.cart.priced_at
            prev = updated_redemptions.get(rid)
            if prev is None or ts > prev:
                updated_redemptions[rid] = ts
        repriced_cart = q.cart.model_copy(
            update={"customer": q.cart.customer.model_copy(update={"redemptions": updated_redemptions})}
        )
        new_quote = self._price_and_store(compiled, repriced_cart, q.max_evaluations)
        return RedeemOutcome(
            quote=new_quote,
            redeemed=False,
            claimed_rules=[],
            lost_rules=lost,
            expires_at=None,
        )

    def confirm(self, quote_id: uuid.UUID) -> Optional[dict]:
        q = self.get(quote_id)
        if q is None:
            return None
        compiled = self.cache.get(q.rule_set_version)
        expected = [r.id for r in self._applied_once_rules(q, compiled)]
        claims = self.claims.confirm(quote_id, expected_rules=expected)
        return {"quote_id": quote_id, "status": "confirmed", "rules": [c.rule_id for c in claims]}

    def release(self, quote_id: uuid.UUID) -> Optional[dict]:
        q = self.get(quote_id)
        if q is None:
            return None
        claims = self.claims.release(quote_id)
        return {"quote_id": quote_id, "status": "released", "rules": [c.rule_id for c in claims]}
