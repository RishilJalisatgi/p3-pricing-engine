"""Cross-replica once-per-30-days claims (Level 2 / C4).

Consistency model:
* One row per (customer_id, rule_id) in `offer_claims`.
* reserve() is ONE atomic `INSERT ... ON CONFLICT (customer_id, rule_id) DO UPDATE ... WHERE ... RETURNING *`.
  PostgreSQL row locking serialises concurrent claimers for the same (customer, rule) across replicas
  without a global lock; different customers or different rules never block each other.
* TTL expiry needs no background sweeper: expired `reserved` rows are immediately claimable by the
  WHERE clause and excluded by history().
* All time checks use PostgreSQL `clock_timestamp()` so replica clock skew cannot matter.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from typing import Optional, Sequence
import uuid

from app.db import Database


def _to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def default_claim_ttl_seconds() -> float:
    return float(os.environ.get("CLAIM_TTL_SECONDS", "300"))


class ClaimConflict(RuntimeError):
    """Reservation cannot be confirmed or released in its current state."""


@dataclass(frozen=True)
class OfferClaim:
    customer_id: str
    rule_id: str
    status: str
    claimed_at: datetime
    expires_at: Optional[datetime]
    quote_id: uuid.UUID


def _claim(row) -> OfferClaim:
    return OfferClaim(
        customer_id=row["customer_id"],
        rule_id=row["rule_id"],
        status=row["status"],
        claimed_at=_to_utc(row["claimed_at"]),
        expires_at=_to_utc(row["expires_at"]),
        quote_id=row["quote_id"],
    )


_RESERVE_SQL = """
INSERT INTO offer_claims (customer_id, rule_id, status, claimed_at, expires_at, quote_id)
VALUES (%s, %s, 'reserved', clock_timestamp(), clock_timestamp() + make_interval(secs => %s), %s)
ON CONFLICT (customer_id, rule_id) DO UPDATE
SET status     = 'reserved',
    claimed_at = clock_timestamp(),
    expires_at = clock_timestamp() + make_interval(secs => %s),
    quote_id   = EXCLUDED.quote_id
WHERE offer_claims.status = 'released'
   OR (offer_claims.status = 'reserved' AND offer_claims.expires_at <= clock_timestamp())
   OR (offer_claims.status = 'confirmed' AND offer_claims.claimed_at <= clock_timestamp() - make_interval(days => %s))
RETURNING customer_id, rule_id, status, claimed_at, expires_at, quote_id
"""


class ClaimService:
    def __init__(self, db: Database, default_ttl_seconds: Optional[float] = None):
        self.db = db
        self.default_ttl_seconds = (
            default_claim_ttl_seconds() if default_ttl_seconds is None else float(default_ttl_seconds)
        )

    def history(self, customer_id: str) -> dict[str, datetime]:
        """{rule_id: claimed_at} for confirmed or non-expired reserved claims (DB clock)."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT rule_id, claimed_at FROM offer_claims "
                "WHERE customer_id = %s "
                "  AND (status = 'confirmed' OR (status = 'reserved' AND expires_at > clock_timestamp()))",
                (customer_id,),
            ).fetchall()
        return {r["rule_id"]: _to_utc(r["claimed_at"]) for r in rows}

    def reserve(
        self,
        customer_id: str,
        rule_id: str,
        window_days: int,
        ttl_seconds: float,
        quote_id: uuid.UUID,
    ) -> Optional[OfferClaim]:
        """Atomically reserve `(customer_id, rule_id)` for `quote_id`. Returns None if already claimed."""
        with self.db.connection() as conn:
            row = conn.execute(
                _RESERVE_SQL,
                (customer_id, rule_id, float(ttl_seconds), quote_id, float(ttl_seconds), int(window_days)),
            ).fetchone()
        return _claim(row) if row else None

    def reserve_many(
        self,
        customer_id: str,
        rules: Sequence[tuple[str, int]],
        ttl_seconds: float,
        quote_id: uuid.UUID,
    ) -> tuple[list[OfferClaim], list[str], dict[str, datetime]]:
        """All-or-nothing reservation for multiple `(rule_id, window_days)` pairs.

        Sorted by `rule_id` to prevent lock-order deadlocks. If ANY rule loses, the transaction is
        rolled back so zero claims are held, and `(won=[], lost_ids, blockers)` is returned.
        """
        ordered = sorted(rules, key=lambda pair: pair[0])
        won: list[OfferClaim] = []
        lost: list[str] = []
        blockers: dict[str, datetime] = {}
        with self.db.connection() as conn:
            # Idempotent retry check: if this exact quote already holds live/confirmed claims for all rules,
            # return them without overwriting or losing to itself.
            existing = conn.execute(
                "SELECT customer_id, rule_id, status, claimed_at, expires_at, quote_id, "
                "       (status = 'reserved' AND expires_at <= clock_timestamp()) AS expired "
                "FROM offer_claims WHERE quote_id = %s FOR UPDATE",
                (quote_id,),
            ).fetchall()
            target_ids = [rid for rid, _ in ordered]
            live_existing = [r for r in existing if (r["status"] == "confirmed") or (r["status"] == "reserved" and not r["expired"])]
            if len(live_existing) == len(target_ids) and sorted(r["rule_id"] for r in live_existing) == target_ids:
                return [_claim(r) for r in sorted(live_existing, key=lambda r: r["rule_id"])], [], {}

            for rule_id, window_days in ordered:
                row = conn.execute(
                    _RESERVE_SQL,
                    (customer_id, rule_id, float(ttl_seconds), quote_id, float(ttl_seconds), int(window_days)),
                ).fetchone()
                if row is None:
                    lost.append(rule_id)
                else:
                    won.append(_claim(row))
            if lost:
                # Read the winning claim timestamps for lost rules before rolling back.
                rows = conn.execute(
                    "SELECT rule_id, claimed_at FROM offer_claims "
                    "WHERE customer_id = %s AND rule_id = ANY(%s)",
                    (customer_id, lost),
                ).fetchall()
                blockers = {r["rule_id"]: _to_utc(r["claimed_at"]) for r in rows}
                conn.rollback()
                return [], lost, blockers
        return won, [], {}

    def confirm(self, quote_id: uuid.UUID, expected_rules: Sequence[str] = ()) -> list[OfferClaim]:
        """Confirm all active reservations held by `quote_id`. Idempotent if already confirmed."""
        expected = sorted(expected_rules)
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT customer_id, rule_id, status, claimed_at, expires_at, quote_id, "
                "       (status = 'reserved' AND expires_at <= clock_timestamp()) AS expired "
                "FROM offer_claims WHERE quote_id = %s ORDER BY rule_id FOR UPDATE",
                (quote_id,),
            ).fetchall()
            if not rows:
                if not expected:
                    return []
                raise ClaimConflict(f"quote {quote_id} has no active reservation to confirm")
            if expected and [r["rule_id"] for r in rows] != expected:
                raise ClaimConflict(f"quote {quote_id} is missing one or more expected reservations")
            if all(r["status"] == "confirmed" for r in rows):
                return [_claim(r) for r in rows]
            if any(r["status"] == "released" for r in rows):
                raise ClaimConflict(f"quote {quote_id} reservation was released")
            if any(r["expired"] for r in rows):
                raise ClaimConflict(f"quote {quote_id} reservation has expired")
            updated = conn.execute(
                "UPDATE offer_claims SET status = 'confirmed', expires_at = NULL "
                "WHERE quote_id = %s AND status = 'reserved' AND expires_at > clock_timestamp() "
                "RETURNING customer_id, rule_id, status, claimed_at, expires_at, quote_id",
                (quote_id,),
            ).fetchall()
            if len(updated) != len(rows):
                conn.rollback()
                raise ClaimConflict(f"quote {quote_id} reservation expired before confirm")
        return sorted((_claim(r) for r in updated), key=lambda c: c.rule_id)

    def release(self, quote_id: uuid.UUID) -> list[OfferClaim]:
        """Release all reserved claims held by `quote_id`. Fails with ClaimConflict if already confirmed."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT rule_id, status FROM offer_claims WHERE quote_id = %s ORDER BY rule_id FOR UPDATE",
                (quote_id,),
            ).fetchall()
            if any(r["status"] == "confirmed" for r in rows):
                raise ClaimConflict(f"quote {quote_id} is already confirmed and cannot be released")
            updated = conn.execute(
                "UPDATE offer_claims SET status = 'released', expires_at = NULL "
                "WHERE quote_id = %s AND status = 'reserved' "
                "RETURNING customer_id, rule_id, status, claimed_at, expires_at, quote_id",
                (quote_id,),
            ).fetchall()
        return sorted((_claim(r) for r in updated), key=lambda c: c.rule_id)
