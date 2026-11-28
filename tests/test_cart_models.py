import pytest
from pydantic import ValidationError

from tests.helpers import L, mk_cart


def test_unit_ids_and_subtotal():
    c = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])
    assert c.subtotal == 5000
    assert c.unit_id(0, 0) == "shirt#1" and c.unit_id(0, 1) == "shirt#2"


def test_naive_and_offset_times_normalised_to_utc():
    c = mk_cart([L("a", 1)], priced_at="2026-11-28T10:00:00")
    assert c.priced_at.utcoffset().total_seconds() == 0
    c2 = mk_cart([L("a", 1)], priced_at="2026-11-28T15:30:00+05:30")
    assert c2.priced_at.hour == 10 and c2.priced_at.minute == 0


@pytest.mark.parametrize("lines", [
    [L("a", 1.5)], [L("a", -1)], [L("a", 1, 0)], [L("a#b", 1)], [], [L("a", 1), L("a", 2)],
    [{"sku": "a", "unit_price": 1, "qty": 1, "bogus": 1}],
])
def test_invalid_carts(lines):
    with pytest.raises(ValidationError):
        mk_cart(lines)


def test_repeated_sku_allowed_with_line_ids():
    c = mk_cart([L("a", 1, line_id="a1"), L("a", 2, line_id="a2")])
    assert c.unit_id(1, 0) == "a2#1"
