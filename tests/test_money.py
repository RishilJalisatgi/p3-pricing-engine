from decimal import Decimal

import pytest

from app.engine.money import bps_of, percent_to_bps, require_minor, split_proportional


def test_bps_half_up():
    assert bps_of(2000, 4000) == 800
    assert bps_of(1999, 1000) == 200      # 199.9 -> 200
    assert bps_of(125, 1000) == 13        # 12.5 -> 13 (half up)
    assert bps_of(124, 1000) == 12


def test_percent_to_bps():
    assert percent_to_bps(Decimal("12.5")) == 1250
    assert percent_to_bps(Decimal("40")) == 4000
    with pytest.raises(ValueError):
        percent_to_bps(Decimal("12.345"))


@pytest.mark.parametrize("bad", [1.5, 5.0, True, "5", None, -1])
def test_require_minor_rejects(bad):
    with pytest.raises((TypeError, ValueError)):
        require_minor(bad)


def test_split_1000_over_three_equal_lines():
    assert split_proportional(1000, [1000, 1000, 1000]) == [333, 333, 334]


def test_split_sums_exactly_for_many_cases():
    for total in range(0, 120):
        for weights in ([1, 1, 1], [5, 3, 2], [7, 1, 1, 1], [100, 1], [1, 0, 2]):
            if total > sum(weights):
                continue
            parts = split_proportional(total, weights)
            assert sum(parts) == total
            assert all(0 <= p <= w for p, w in zip(parts, weights))


def test_split_largest_remainder_and_tie_to_last():
    assert split_proportional(10, [10, 10, 10]) == [3, 3, 4]
    assert split_proportional(5, [3, 2]) == [3, 2]
    assert split_proportional(1, [1, 1]) == [0, 1]


def test_split_errors():
    with pytest.raises(ValueError):
        split_proportional(11, [5, 5])
    with pytest.raises(ValueError):
        split_proportional(1, [])
