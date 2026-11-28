"""Rule simulation service (Level 3 / C4): "what would these past orders have cost under this draft?"

Ties the pure engine (`app.engine.simulate`) to the historical order source (`app.orders`).

* Draft rules come either inline (raw JSON list, validated with `parse_rules`) or from an existing
  published version. Exactly one must be given. Inline drafts are never saved or published.
* The baseline is what was actually quoted (stored total and applied rule ids of each quote).
* Strictly read-only: the only database access is the SELECT in `OrderSource.fetch` and, for
  `base_version`, a read of that rule-set row. No publish, no claims, no quote writes, the active
  pointer is never touched.
* Guardrails: `limit` is capped (`MAX_SIM_ORDERS`), and only ONE simulation runs at a time per
  service instance (one per worker process): a second concurrent call raises `SimulationBusy`
  immediately instead of queueing, so simulations cannot pile up next to live quoting.

Errors: `ValueError` (incl. pydantic `ValidationError`) = bad input (API: 422);
`SimulationNotFound` = unknown base version (API: 404); `SimulationBusy` (API: 429/503).
"""
import threading
from datetime import datetime
from typing import Optional

from app.db import Database
from app.engine.models import to_utc
from app.engine.optimizer import DEFAULT_MAX_EVALUATIONS
from app.engine.rules import parse_rules
from app.engine.simulate import simulate
from app.orders import OrderSource
from app.rulesets import RuleSetCache, checksum_of, dump_rules

MAX_SIM_ORDERS = 20_000          # hard cap on orders priced in one run
DEFAULT_SIM_ORDERS = 5_000       # used when the caller gives no limit
MAX_TOP_N = 1_000                # most "largest changes" a caller can ask for
MAX_EVALUATIONS_CAP = 200_000    # same ceiling as the quote API


class SimulationBusy(RuntimeError):
    """Another simulation is already running in this process."""


class SimulationNotFound(LookupError):
    """`base_version` does not exist."""


def _int_at_least(name: str, value, minimum: int, maximum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return value


class SimulationService:
    def __init__(self, db: Database, rulesets: RuleSetCache, source: Optional[OrderSource] = None,
                 max_orders: int = MAX_SIM_ORDERS):
        self.db = db
        self.rulesets = rulesets
        self.source = source or OrderSource(db)
        self.max_orders = max_orders
        self._gate = threading.Lock()

    def run(self, *, since: datetime, until: Optional[datetime] = None,
            draft_rules: Optional[list] = None, base_version: Optional[int] = None,
            limit: int = DEFAULT_SIM_ORDERS, max_evaluations: int = DEFAULT_MAX_EVALUATIONS,
            top_n: int = 10, include_orders: bool = False) -> dict:
        # ---- cheap validation first: bad input never costs a gate slot -----------------------
        if (draft_rules is None) == (base_version is None):
            raise ValueError("give exactly one of draft_rules or base_version")
        if not isinstance(since, datetime) or (until is not None and not isinstance(until, datetime)):
            raise ValueError("since/until must be datetimes")
        limit = _int_at_least("limit", limit, 1, self.max_orders)
        max_evaluations = _int_at_least("max_evaluations", max_evaluations, 1, MAX_EVALUATIONS_CAP)
        top_n = _int_at_least("top_n", top_n, 0, MAX_TOP_N)
        since = to_utc(since)
        until = None if until is None else to_utc(until)

        if draft_rules is not None:
            if not isinstance(draft_rules, list):
                raise ValueError("draft_rules must be a JSON list of rules")
            rules = tuple(parse_rules(draft_rules))      # ValidationError / ValueError propagate
            prepared = None                              # built once inside simulate()
            draft_info = {"source": "inline"}
        else:
            version = _int_at_least("base_version", base_version, 1)
            compiled = self.rulesets.get(version)        # read-only; never moves the active pointer
            if compiled is None:
                raise SimulationNotFound(f"rule set version {version} does not exist")
            rules, prepared = compiled.rules, compiled.prepared
            draft_info = {"source": "version", "version": version}
        draft_info.update(rule_count=len(rules), checksum=checksum_of(dump_rules(rules)))

        # ---- one run at a time per process; never wait ---------------------------------------
        if not self._gate.acquire(blocking=False):
            raise SimulationBusy("a simulation is already running on this worker; retry shortly")
        try:
            batch = self.source.fetch(since, until, limit)
            result = simulate(batch.orders, rules, max_evaluations, prepared)
        finally:
            self._gate.release()

        out = {
            "draft": draft_info,
            "window": {"since": since.isoformat(), "until": None if until is None else until.isoformat(),
                       "limit": limit},
            "truncated": batch.truncated,
            "skipped_invalid": batch.skipped_invalid,
            "summary": result.summary.as_dict(),
            "largest_changes": [o.as_dict() for o in result.largest_changes(top_n)],
        }
        if include_orders:
            out["orders"] = [o.as_dict() for o in result.outcomes]
        return out
