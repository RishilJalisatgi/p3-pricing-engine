"""Historical order source for rule simulation (Level 3 / C3). Read-only.

An "order" here is a stored quote: the cart exactly as it was priced (including any
once-per-30-days redemption history merged at quote time), the total that was quoted and the
rules that were applied. That quoted total/rule list is the simulation's *baseline*.

Window semantics: `since <= created_at < until` (half-open; `until=None` = no upper bound),
ordered by `(created_at, id)` so the same window always yields the same sequence. At most
`limit` orders are returned; `truncated` says whether more existed. Naive datetimes are UTC.
Nothing here writes, locks or touches claims.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from app.db import Database
from app.engine.models import Cart, to_utc
from app.engine.simulate import SimOrder


@dataclass(frozen=True)
class OrderBatch:
    orders: tuple[SimOrder, ...]
    truncated: bool          # more orders matched the window than `limit`
    skipped_invalid: int     # stored carts that no longer validate against the current Cart model


class OrderSource:
    def __init__(self, db: Database):
        self.db = db

    def fetch(self, since: datetime, until: Optional[datetime] = None, limit: int = 5000) -> OrderBatch:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be an integer >= 1")
        since = to_utc(since)
        until = None if until is None else to_utc(until)
        if until is not None and until <= since:
            return OrderBatch((), False, 0)
        sql = ("SELECT id, cart, final_total, result->'applied' AS applied FROM quotes "
               "WHERE created_at >= %s" + (" AND created_at < %s" if until is not None else "") +
               " ORDER BY created_at, id LIMIT %s")
        params = (since, limit + 1) if until is None else (since, until, limit + 1)
        with self.db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        truncated = len(rows) > limit
        orders, skipped = [], 0
        for row in rows[:limit]:
            try:
                cart = Cart.model_validate(row["cart"])
            except ValueError:                      # pydantic ValidationError is a ValueError
                skipped += 1
                continue
            baseline_rules = tuple(sorted({a["rule"] for a in (row["applied"] or [])}))
            orders.append(SimOrder(str(row["id"]), cart, row["final_total"], baseline_rules))
        return OrderBatch(tuple(orders), truncated, skipped)
