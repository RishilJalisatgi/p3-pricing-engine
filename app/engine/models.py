"""Cart input models (Pydantic, validated). Money fields are strict integers."""
from datetime import datetime, timezone
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Name = Annotated[str, StringConstraints(min_length=1, max_length=64, strip_whitespace=True)]
MinorUnits = Annotated[int, Field(strict=True, ge=0)]
Count = Annotated[int, Field(strict=True, ge=1, le=1000)]


def to_utc(dt: datetime) -> datetime:
    """Naive datetimes are treated as UTC (documented assumption)."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Line(Strict):
    sku: Name
    category: Optional[Name] = None
    unit_price: MinorUnits
    qty: Count = 1  # defaults to 1
    line_id: Optional[Name] = None  # defaults to sku; unit ids are "<line_id>#<n>"

    @model_validator(mode="after")
    def _default_line_id(self):
        lid = self.line_id or self.sku
        if "#" in lid:
            raise ValueError("line_id/sku must not contain '#'")
        object.__setattr__(self, "line_id", lid)
        return self


class Customer(Strict):
    customer_id: Optional[Name] = None
    # Caller-supplied: visits this calendar month INCLUDING the visit being priced.
    visits_this_month: Optional[Annotated[int, Field(strict=True, ge=0)]] = None
    # Caller-supplied: rule_id -> time of the customer's last redemption of that offer.
    redemptions: dict[str, datetime] = Field(default_factory=dict)

    @field_validator("redemptions")
    @classmethod
    def _utc(cls, v):
        return {k: to_utc(t) for k, t in v.items()}


class Cart(Strict):
    lines: Annotated[list[Line], Field(min_length=1, max_length=200)]
    priced_at: datetime  # explicit (never "now") so pricing is reproducible
    customer: Optional[Customer] = None

    @field_validator("priced_at")
    @classmethod
    def _utc(cls, v):
        return to_utc(v)

    @model_validator(mode="after")
    def _unique_line_ids(self):
        ids = [ln.line_id for ln in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("line_id values must be unique (set line_id for repeated SKUs)")
        return self

    @property
    def subtotal(self) -> int:
        return sum(ln.unit_price * ln.qty for ln in self.lines)

    def unit_id(self, line_index: int, k: int) -> str:
        """k is 0-based; ids are 1-based, e.g. shirt#1."""
        return f"{self.lines[line_index].line_id}#{k + 1}"
