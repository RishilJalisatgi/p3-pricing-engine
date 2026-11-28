"""Money helpers. All amounts are integers in minor units (paise/cents). No floats."""
from decimal import Decimal
from functools import lru_cache


def require_minor(value, name: str = "amount") -> int:
    """Return value if it is a non-negative int (bool and float are rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer number of minor units")
    if value < 0:
        raise ValueError(f"{name} must be >= 0")
    return value


def bps_of(amount: int, bps: int) -> int:
    """amount * bps / 10000, rounded half-up, using integer arithmetic only."""
    return (amount * bps + 5000) // 10000


@lru_cache(maxsize=1024)
def percent_to_bps(percent: Decimal) -> int:
    """Decimal percent (e.g. 12.5) -> basis points (1250). At most 2 decimals.

    Pure function of the percent value, so results are cached: rule.discount()
    calls this on every unit priced, and rule sets reuse few distinct percents.
    """
    bps = percent * 100
    if bps != bps.to_integral_value():
        raise ValueError("percent supports at most 2 decimal places")
    return int(bps)


def split_proportional(total: int, weights: list[int]) -> list[int]:
    """Split `total` across `weights` so the parts sum to exactly `total`.

    Largest-remainder method: each part gets floor(total*w/W); the leftover units go
    one each to the parts with the largest fractional remainder. Ties go to the LAST
    index first, so 1000 over three equal weights -> [333, 333, 334].
    Requires 0 <= total <= sum(weights) so no part can exceed its weight.
    """
    if not weights or any(w < 0 for w in weights):
        raise ValueError("weights must be a non-empty list of non-negative ints")
    if total < 0:
        raise ValueError("total must be >= 0")
    if total == 0:
        return [0] * len(weights)
    w_sum = sum(weights)
    if w_sum <= 0 or total > w_sum:
        raise ValueError("total must be <= sum(weights)")
    parts = [total * w // w_sum for w in weights]
    leftover = total - sum(parts)
    order = sorted(range(len(weights)), key=lambda i: (-(total * weights[i] % w_sum), -i))
    for i in order[:leftover]:
        parts[i] += 1
    return parts
