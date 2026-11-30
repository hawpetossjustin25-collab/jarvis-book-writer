"""Betting math with exact numbers: American odds, implied and no-vig probabilities, payouts in whole cents, and the
conservative Wilson bound the daily learner ranks with. No floating-point money anywhere."""
from __future__ import annotations

import math
from fractions import Fraction


class BettingError(ValueError):
    """A wager, price or request that can't be accepted, in words the author can act on."""


def check_american(odds: int) -> int:
    odds = int(odds)
    if -100 < odds < 100:
        raise BettingError(f"{odds} isn't American odds (they are +100 or more, or -100 or less)")
    return odds


def implied(odds: int) -> Fraction:
    """The break-even win rate the price implies, before taking out the book's margin."""
    odds = check_american(odds)
    return Fraction(-odds, -odds + 100) if odds < 0 else Fraction(100, odds + 100)


def profit_cents(stake_cents: int, odds: int) -> int:
    """Profit on a winning ticket, rounded down to the cent (books never round a payout up)."""
    odds = check_american(odds)
    win = Fraction(stake_cents * 100, -odds) if odds < 0 else Fraction(stake_cents * odds, 100)
    return math.floor(win)


def no_vig(prices: list[int]) -> tuple[list[Fraction], Fraction]:
    """Both (or all) sides' implied chances scaled to add to 100%, and the book's margin (overround - 1)."""
    raw = [implied(p) for p in prices]
    total = sum(raw, Fraction(0))
    return [r / total for r in raw], total - 1


def cents(dollars) -> int:
    """'$100', '100.5', 100 -> cents; refuses fractions of a cent and anything not positive."""
    text = str(dollars).replace("$", "").replace(",", "").strip()
    try:
        value = Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise BettingError(f"{dollars!r} isn't an amount of money") from exc
    amount = value * 100
    if amount.denominator != 1:
        raise BettingError("stakes are whole cents")
    if amount <= 0:
        raise BettingError("the stake has to be more than $0")
    return int(amount)


def money(c: int) -> str:
    sign = "-" if c < 0 else ""
    return f"{sign}${abs(c) // 100:,}.{abs(c) % 100:02d}"


def pct(p) -> str:
    return f"{float(p) * 100:.1f}%"


def wilson_lower(wins: int, count: int, z: float = 1.645) -> float:
    """One-sided 90% lower bound on a win rate: what the learner trusts, not the raw rate."""
    if count <= 0:
        return 0.0
    p = wins / count
    z2 = z * z
    centre = p + z2 / (2 * count)
    margin = z * math.sqrt((p * (1 - p) + z2 / (4 * count)) / count)
    return max(0.0, (centre - margin) / (1 + z2 / count))


def bucket(probability: float) -> int:
    """5-percentage-point price buckets (0..19) for calibration."""
    return max(0, min(19, int(float(probability) * 20)))
