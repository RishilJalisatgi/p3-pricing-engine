"""HTTP request/response schemas. Business logic stays in app/engine."""
from datetime import datetime
from typing import Annotated, Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.engine.models import Cart
from app.engine.rules import Rule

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
