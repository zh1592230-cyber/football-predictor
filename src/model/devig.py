"""Remove the overround from two-way and three-way decimal prices."""

from __future__ import annotations

import math


def de_vig_over_under(over_odds: float, under_odds: float) -> float | None:
    """Return the de-vigged probability of the over side.

    Both prices must be finite and greater than 1. A one-sided price is not
    enough to remove the margin, so the caller should leave the total unused.
    """
    prices: list[float] = []
    for value in (over_odds, under_odds):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number) or number <= 1.0:
            return None
        prices.append(number)
    inverse = [1.0 / price for price in prices]
    total = inverse[0] + inverse[1]
    if total <= 0.0 or not math.isfinite(total):
        return None
    return inverse[0] / total
