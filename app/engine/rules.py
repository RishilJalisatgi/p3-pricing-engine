"""JSON rule schema (Pydantic). One class per promotion type, discriminated by "type".

Types: percentage_discount, fixed_discount, buy_x_get_y, bundle_price,
       order_threshold, nth_visit, once_per_30_days.
Common fields: id, priority (higher wins ties), exclusivity_group, stackable.
"""
from decimal import Decimal
from typing import Annotated, Literal, Optional, Union

from pydantic import Field, StringConstraints, field_validator, model_validator
from pydantic import BaseModel, TypeAdapter

from .models import Count, MinorUnits, Name, Strict, Line
from .money import bps_of, percent_to_bps

PosMinor = Annotated[int, Field(strict=True, gt=0)]


class Match(Strict):
    """Selects cart lines by exactly one of sku / category."""
    sku: Optional[Name] = None
    category: Optional[Name] = None

    @model_validator(mode="after")
    def _one_of(self):
        if (self.sku is None) == (self.category is None):
            raise ValueError("specify exactly one of 'sku' or 'category'")
        return self

    def matches(self, line: Line) -> bool:
        return line.sku == self.sku if self.sku is not None else line.category == self.category


class ItemQty(Match):
    qty: Count


class RuleBase(Strict):
    id: Name
    priority: Annotated[int, Field(strict=True, ge=-1000, le=1000)] = 0
    exclusivity_group: Optional[Name] = None
    stackable: bool = False


class _Reward(RuleBase):
    """percent XOR amount (amount = minor units, per unit or per order)."""
    percent: Optional[Decimal] = None
    amount: Optional[PosMinor] = None

    @model_validator(mode="after")
    def _reward(self):
        if (self.percent is None) == (self.amount is None):
            raise ValueError("specify exactly one of 'percent' or 'amount'")
        if self.percent is not None:
            if not (Decimal(0) < self.percent <= Decimal(100)):
                raise ValueError("percent must be > 0 and <= 100")
            percent_to_bps(self.percent)  # raises if > 2 decimals
        return self

    def discount(self, base: int) -> int:
        """Discount on `base` minor units, never more than base."""
        if self.percent is not None:
            return min(base, bps_of(base, percent_to_bps(self.percent)))
        return min(base, self.amount)


class PercentageDiscount(_Reward):
    type: Literal["percentage_discount"]
    target: Match

    @model_validator(mode="after")
    def _pct(self):
        if self.percent is None:
            raise ValueError("percentage_discount requires 'percent'")
        return self


class FixedDiscount(_Reward):
    type: Literal["fixed_discount"]
    target: Match

    @model_validator(mode="after")
    def _fixed(self):
        if self.amount is None:
            raise ValueError("fixed_discount requires 'amount'")
        return self


class _NoStack(RuleBase):
    @model_validator(mode="after")
    def _no_stack(self):
        if self.stackable:
            raise ValueError(f"{self.type} cannot be stackable (it consumes units as a group)")  # type: ignore[attr-defined]
        return self


class BuyXGetY(_NoStack):
    type: Literal["buy_x_get_y"]
    buy: ItemQty
    get: ItemQty  # the cheapest eligible `get.qty` units are free


class BundlePrice(_NoStack):
    type: Literal["bundle_price"]
    items: Annotated[list[ItemQty], Field(min_length=1, max_length=10)]
    price: MinorUnits


class OrderThreshold(_Reward):
    type: Literal["order_threshold"]
    min_spend: MinorUnits  # checked on the subtotal AFTER unit-level discounts


class NthVisit(_Reward):
    type: Literal["nth_visit"]
    n: Annotated[int, Field(strict=True, ge=1, le=31)]
    target: Optional[Match] = None  # None => order-level reward


class OncePer30Days(_Reward):
    type: Literal["once_per_30_days"]
    window_days: Annotated[int, Field(strict=True, ge=1, le=365)] = 30
    target: Optional[Match] = None  # None => order-level reward


Rule = Annotated[
    Union[PercentageDiscount, FixedDiscount, BuyXGetY, BundlePrice, OrderThreshold, NthVisit, OncePer30Days],
    Field(discriminator="type"),
]
_rules_adapter = TypeAdapter(list[Rule])


def parse_rules(raw: list[dict]) -> list:
    """Validate a JSON list of rules; ids must be unique. Raises pydantic.ValidationError / ValueError."""
    rules = _rules_adapter.validate_python(raw)
    ids = [r.id for r in rules]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f"duplicate rule ids: {dup}")
    return rules


def is_order_level(rule) -> bool:
    """Order-level rules never consume units."""
    return isinstance(rule, OrderThreshold) or (
        isinstance(rule, (NthVisit, OncePer30Days)) and rule.target is None
    )


def is_stackable_unit(rule) -> bool:
    """Unit-level reward that does not consume units; applied on remaining unit price."""
    return (not is_order_level(rule)) and rule.stackable and isinstance(
        rule, (PercentageDiscount, FixedDiscount, NthVisit, OncePer30Days)
    )


def is_unit_consuming(rule) -> bool:
    """Non-stackable unit-level rule: every unit it touches is consumed exclusively."""
    return (not is_order_level(rule)) and not rule.stackable
