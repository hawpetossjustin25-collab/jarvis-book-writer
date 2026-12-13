"""Exact money for 2 a Million: whole cents, the seed-capital rule, and checks that a price or fee really is on the
page it was read from (US dollars only; a price in pesos or Hong Kong dollars is refused, not converted)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

GOAL_CENTS = 100_000_000  # $1,000,000.00
GRANT_CENTS = 500_000  # $5,000.00 a month ...
GRANT_MONTHS = 4  # ... for the first 4 months (tier 1)
TIER2_CENTS = 200_000  # then tier 2: $2,000.00 ...
TIER2_DAYS = 14  # ... every two weeks, forever
TIER3_CENTS = 1_000_000  # and tier 3: $10,000.00 ...
TIER3_MONTHS = 6  # ... twice a year, forever
MILESTONES = (2_500_000, 5_000_000, 10_000_000, 25_000_000, 50_000_000, 75_000_000)

_AMOUNT = re.compile(r"^\$?\s*([0-9][0-9,]*)(?:\.([0-9]{1,2})0*)?$")
_NUM = r"((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2}0*)?)(?![0-9]|[.,][0-9])"  # $3.000 is $3.00; $82.345 and 3.000,50 are no amount
# a bare $ right after letters is another currency's sign (HK$, MX$, C$, A$): never US dollars
_ON_PAGE = re.compile(r"(?:\bUS\s?\$|\bUSD\s?\$?|(?<![A-Za-z])\$)\s?" + _NUM +
                      r"|" + _NUM + r"\s?(?:USD|US dollars|dollars)\b", re.I)
_PERCENT = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s?(?:%|percent)", re.I)


def cents(value) -> Optional[int]:
    """'$1,234.5' -> 123450. None for anything that isn't a plain non-negative dollar amount."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value * 100 if value >= 0 else None
    if isinstance(value, float):
        return round(value * 100) if value >= 0 else None
    m = _AMOUNT.match(str(value).strip())
    if not m or (m.group(1).count(",") and not re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+", m.group(1))):
        return None
    return int(m.group(1).replace(",", "")) * 100 + int((m.group(2) or "0").ljust(2, "0"))


def usd(amount_cents: int) -> str:
    sign = "-" if amount_cents < 0 else ""
    whole, part = divmod(abs(int(amount_cents)), 100)
    return f"{sign}${whole:,}.{part:02d}"


def dollar_amounts(text: str) -> set[int]:
    """Every US-dollar amount written on a page, in cents."""
    found = set()
    for m in _ON_PAGE.finditer(text or ""):
        c = cents(m.group(1) or m.group(2))
        if c is not None:
            found.add(c)
    return found


def on_page(text: str, amount_cents: int) -> bool:
    return amount_cents in dollar_amounts(text)


_NOT_UNIT = (r"(?!(?:order|entry|shipment|transaction|sale|invoice|declaration|trip|visit|booking|purchase|"
             r"hour|day|night|week|month|quarter|year|annum)s?\b)")  # flat fees and time rates aren't per unit
_EACH = re.compile(r"\s*(?:USD|US dollars|dollars)?\s*(?:/\s*" + _NOT_UNIT + r"\w|each\b|per\s+" + _NOT_UNIT +
                   r"\w|an?\s+(?:unit|piece|item|barrel|ounce|oz|gram|kg|pound|lb|ton)\b)", re.I)
# a label just before the amount on the same line: 'Freight per barrel: $3', 'Freight per barrel $3'
_EACH_BEFORE = re.compile(r"(?:\beach|\bper[ \t\xa0]+" + _NOT_UNIT + r"\w+)[ \t\xa0]*[:=\-][ \t\xa0]*$", re.I)
_PER_BEFORE = re.compile(r"\bper[ \t\xa0]+" + _NOT_UNIT + r"\w+[ \t\xa0]*$", re.I)


def _label_before(text: str, start: int) -> bool:
    line = text[text.rfind("\n", 0, start) + 1:start]
    # without ':' the label must open the line's prices, or '$3 per barrel $20 fee' would make the fee per barrel
    return bool(_EACH_BEFORE.search(line) or (_PER_BEFORE.search(line) and not _ON_PAGE.search(line)))


def per_unit_on_page(text: str, amount_cents: int) -> bool:
    """The amount is written on the page as a price for each unit ('$3.00 per barrel', '$3/oz', '$3 each')."""
    text = text or ""
    return any(cents(m.group(1) or m.group(2)) == amount_cents
               and (_EACH.match(text, m.end()) or _label_before(text, m.start()))
               for m in _ON_PAGE.finditer(text))


def percents(text: str) -> set[float]:
    return {round(float(m.group(1)), 4) for m in _PERCENT.finditer(text or "")}


def percent_on_page(text: str, percent: float) -> bool:
    return round(float(percent), 4) in percents(text)


def add_months(ts: float, months: int) -> float:
    """The same day and time `months` calendar months later (the 31st becomes the month's last day), in UTC."""
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in range(d.day, 27, -1):
        try:
            return d.replace(year=year, month=month, day=day).timestamp()
        except ValueError:
            continue
    return d.replace(year=year, month=month, day=min(d.day, 28)).timestamp()


def grants_due(started_at: float, now: float) -> int:
    """How many $5,000 seeds the rules allow by now: one at the start, then one each calendar month, 4 in all."""
    return sum(1 for k in range(GRANT_MONTHS) if add_months(started_at, k) <= now)


def tier2_start(started_at: float) -> float:
    """Tier 2 starts when tier 1 ends: the start of month GRANT_MONTHS + 1."""
    return add_months(started_at, GRANT_MONTHS)


def tier2_at(started_at: float, k: int) -> float:
    """When tier 2 payment number k (from 0) is due."""
    return tier2_start(started_at) + k * TIER2_DAYS * 86400


def tier2_due(started_at: float, now: float) -> int:
    """How many $2,000 tier 2 payments the rules allow by now: one every two weeks from the end of tier 1."""
    start = tier2_start(started_at)
    return 0 if now < start else int((now - start) // (TIER2_DAYS * 86400)) + 1


def tier3_at(started_at: float, k: int) -> float:
    """When tier 3 payment number k (from 0) is due: from the end of tier 1, every 6 calendar months."""
    return add_months(started_at, GRANT_MONTHS + k * TIER3_MONTHS)


def tier3_due(started_at: float, now: float) -> int:
    """How many $10,000 tier 3 payments the rules allow by now."""
    n = 0
    while tier3_at(started_at, n) <= now:
        n += 1
    return n


def month_of(started_at: float, now: float) -> int:
    """The run's month, counting from 1."""
    n = 1
    while add_months(started_at, n) <= now:
        n += 1
    return n
