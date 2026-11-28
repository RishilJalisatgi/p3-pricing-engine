"""HTTP request/response schemas. Business logic stays in app/engine."""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.engine.models import Cart, to_utc
from app.engine.rules import Rule
from app.simulation import DEFAULT_SIM_ORDERS, MAX_EVALUATIONS_CAP, MAX_SIM_ORDERS, MAX_TOP_N

EXAMPLE_REQUEST = {
    "rule_set_version": 12,
    "cart": {
        "priced_at": "2026-11-28T10:00:00Z",
        "lines": [
            {"sku": "shirt", "unit_price": 2000, "qty": 2},
            {"sku": "cap", "unit_price": 1000, "qty": 1},
        ],
    },
    "rules": [
        {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
        {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40},
    ],
}


class QuoteRequest(BaseModel):
    """Prices `cart` under `rules`. Quoting is read-only: nothing is stored or redeemed.

    Money is in integer minor units. For nth_visit / once_per_30_days the caller must supply
    cart.customer.visits_this_month (including this visit) and cart.customer.redemptions
    ({rule_id: last redemption time}); priced_at is required so results are reproducible.
    """
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [EXAMPLE_REQUEST]})

    cart: Cart
    rules: Annotated[list[Rule], Field(max_length=1000)] = Field(default_factory=list)
    rule_set_version: Optional[Union[int, str]] = Field(default=None, description="Echoed back in the trace; no versioning logic (Level 2).")
    max_evaluations: Annotated[int, Field(strict=True, ge=1, le=200_000)] = Field(
        default=50_000, description="Search cap. If hit, the response has optimal=false.")

    @field_validator("rules")
    @classmethod
    def _unique_ids(cls, rules):
        ids = [r.id for r in rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate rule ids: {dup}")
        return rules


class AppliedOut(BaseModel):
    rule: str
    kind: str = Field(description="unit | stackable | order")
    units: list[str]
    saving: int


class RejectedOut(BaseModel):
    rule: str
    reason: str
    detail: Optional[str] = None


class LineOut(BaseModel):
    line_id: str
    list_amount: int
    item_discount: int
    order_discount: int
    discount: int
    payable: int = Field(description="Amount paid for this line; refund for a full-line return.")


class OrderAllocationOut(BaseModel):
    rule: str
    by_line: dict[str, int]


class QuoteResponse(BaseModel):
    version: Optional[Union[int, str]] = None
    optimal: bool
    subtotal: int
    final_discount: int
    final_total: int
    applied: list[AppliedOut]
    rejected: list[RejectedOut]
    lines: list[LineOut]
    order_allocations: list[OrderAllocationOut]


class ErrorDetail(BaseModel):
    field: str
    message: str


class ErrorResponse(BaseModel):
    error: str
    message: str
    details: list[ErrorDetail] = []


class PublishRuleSetRequest(BaseModel):
    """Publishes `rules` as the next immutable version and makes it active, atomically."""
    model_config = ConfigDict(extra="forbid")

    rules: Annotated[list[Rule], Field(max_length=1000)]
    note: Optional[Annotated[str, Field(max_length=500)]] = None

    @field_validator("rules")
    @classmethod
    def _unique_ids(cls, rules):
        ids = [r.id for r in rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate rule ids: {dup}")
        return rules


class RuleSetPublished(BaseModel):
    version: int
    checksum: str
    rule_count: int
    created_at: datetime


class RuleSetOut(RuleSetPublished):
    note: Optional[str] = None
    rules: list[dict]


class CreateQuoteRequest(BaseModel):
    """Prices `cart` under the ACTIVE rule set, stores the quote and returns its id.
    Unlike POST /quote, rules are not sent: the replica uses the published rule set and records its version."""
    model_config = ConfigDict(extra="forbid")

    cart: Cart
    max_evaluations: Annotated[int, Field(strict=True, ge=1, le=200_000)] = 50_000


class StoredQuoteResponse(QuoteResponse):
    quote_id: UUID
    rule_set_version: int
    created_at: datetime


class ReplayResponse(BaseModel):
    quote_id: UUID
    rule_set_version: int
    match: bool = Field(description="True when re-pricing the stored cart under the stored version gives the stored result exactly.")
    stored_checksum: str
    replayed_checksum: str
    replayed: QuoteResponse


class RedeemRequest(BaseModel):
    """Optional reservation TTL override for abandoned orders."""
    model_config = ConfigDict(extra="forbid")

    ttl_seconds: Optional[
        Union[
            Annotated[int, Field(strict=True, gt=0, le=86_400)],
            Annotated[float, Field(strict=True, gt=0, le=86_400)],
        ]
    ] = Field(
        default=None,
        description="Reservation TTL in seconds (defaults to CLAIM_TTL_SECONDS, 300s).",
    )


class RedeemResponse(StoredQuoteResponse):
    redeemed: bool = Field(
        description="True if all applied once-per-30-days offers were reserved (or none applied); False if re-priced without lost offers."
    )
    claimed_rules: list[str] = Field(default_factory=list)
    lost_rules: list[str] = Field(default_factory=list)
    expires_at: Optional[datetime] = None


class ClaimStatusResponse(BaseModel):
    quote_id: UUID
    status: Literal["confirmed", "released"]
    rules: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------------------- Level 3: simulation
EXAMPLE_SIMULATION = {
    "draft_rules": [{"id": "SHIRT50", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}],
    "last_days": 7,
    "top_n": 5,
}


class SimulationRequest(BaseModel):
    """"What would these past orders have cost under this draft?" Strictly read-only.

    Give EXACTLY ONE of `draft_rules` (inline JSON, never saved or published) or `base_version` (an
    existing published version). Give a window as EITHER `since` (+ optional `until`) OR `last_days`.
    The window is half-open (`since <= created_at < until`); naive datetimes are UTC. Orders are the
    stored quotes of that window (oldest first, at most `limit`); the baseline is what was quoted.
    """
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [EXAMPLE_SIMULATION]})

    draft_rules: Optional[Annotated[list[Rule], Field(max_length=1000)]] = None
    base_version: Optional[Annotated[int, Field(strict=True, ge=1)]] = None
    since: Optional[datetime] = None
    until: Optional[datetime] = Field(default=None, description="Exclusive upper bound; omit for 'up to now'.")
    last_days: Optional[Annotated[int, Field(strict=True, ge=1, le=3650)]] = Field(
        default=None, description="Shorthand for since = now - N days (no upper bound).")
    limit: Annotated[int, Field(strict=True, ge=1, le=MAX_SIM_ORDERS)] = Field(
        default=DEFAULT_SIM_ORDERS, description="Most orders priced in one run; `truncated` says if more matched.")
    max_evaluations: Annotated[int, Field(strict=True, ge=1, le=MAX_EVALUATIONS_CAP)] = 50_000
    top_n: Annotated[int, Field(strict=True, ge=0, le=MAX_TOP_N)] = Field(
        default=10, description="How many of the most affected orders to return.")
    include_orders: Annotated[bool, Field(strict=True)] = Field(
        default=False, description="Also return every simulated order (can be large).")

    @field_validator("draft_rules")
    @classmethod
    def _unique_ids(cls, rules):
        if rules is None:
            return rules
        ids = [r.id for r in rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate rule ids: {dup}")
        return rules

    @model_validator(mode="after")
    def _shape(self):
        if (self.draft_rules is None) == (self.base_version is None):
            raise ValueError("give exactly one of draft_rules or base_version")
        if self.last_days is not None:
            if self.since is not None or self.until is not None:
                raise ValueError("use either last_days or since/until, not both")
        elif self.since is None:
            raise ValueError("give a window: since (optionally with until), or last_days")
        elif self.until is not None and to_utc(self.until) <= to_utc(self.since):
            raise ValueError("until must be after since")
        return self

    def window(self, now: Optional[datetime] = None) -> tuple[datetime, Optional[datetime]]:
        """The resolved (since, until); `last_days` is counted back from `now` (UTC)."""
        if self.last_days is not None:
            return (now or datetime.now(timezone.utc)) - timedelta(days=self.last_days), None
        return self.since, self.until


class SimulationDraft(BaseModel):
    source: Literal["inline", "version"]
    version: Optional[int] = None
    rule_count: int
    checksum: str


class SimulationWindow(BaseModel):
    since: datetime
    until: Optional[datetime] = None
    limit: int


class RuleUsageOut(BaseModel):
    rule: str
    draft_orders: int = Field(description="Orders in which the draft applies this rule.")
    baseline_orders: Optional[int] = Field(default=None, description="Orders in which the quoted baseline applied it.")
    change: Optional[int] = Field(default=None, description="draft_orders - baseline_orders (negative = rule used less).")


class SimulationSummaryOut(BaseModel):
    orders: int
    orders_compared: int
    orders_changed: int
    orders_cheaper: int = Field(description="Orders where customers pay less under the draft.")
    orders_costlier: int
    baseline_total: int
    draft_total: int
    total_delta: int = Field(description="draft_total - baseline_total in minor units (negative = cheaper).")
    orders_not_optimal: int = Field(description="Orders where the evaluation cap stopped the search (best-effort total).")
    rule_usage: list[RuleUsageOut]


class SimulatedOrder(BaseModel):
    order_id: str
    subtotal: int
    draft_total: int
    draft_rules: list[str]
    optimal: bool
    baseline_total: Optional[int] = None
    delta: Optional[int] = None
    baseline_rules: Optional[list[str]] = None
    rules_gained: list[str] = Field(default_factory=list)
    rules_lost: list[str] = Field(default_factory=list)


class SimulationResponse(BaseModel):
    draft: SimulationDraft
    window: SimulationWindow
    truncated: bool = Field(description="More orders matched the window than `limit`; totals cover only the first `limit`.")
    skipped_invalid: int = Field(description="Stored carts that no longer validate and were skipped.")
    summary: SimulationSummaryOut
    largest_changes: list[SimulatedOrder]
    orders: Optional[list[SimulatedOrder]] = None
