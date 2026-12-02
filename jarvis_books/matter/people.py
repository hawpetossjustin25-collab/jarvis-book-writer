"""People in the Matter Compiler. The world's billions are counted per region, and every person also has a
permanent number (#0042117), issued in order: the people alive on distribution day first, then each baby as it is
born. Numbers are never reused. A person becomes a record of their own only when they make something innovative
(an invention rated at least D.INNOVATION_RATING): they earn a permanent name and join the Collective, where
every named person works together on one project at a time. Named people are part of their region's count, so
their aging and death are tracked on top of it without changing the population totals."""
from __future__ import annotations

import bisect
import math
import random

from jarvis_books.matter import data as D

NAME_BLOCK = len(D.GIVEN_NAMES) * len(D.FAMILY_NAMES)
NAME_STRIDE = 617  # coprime with NAME_BLOCK, so consecutive names don't look alike


def tag(number: int) -> str:
    return f"#{number:0{D.PERSON_DIGITS}d}"


def parse_number(text: str) -> int:
    """'#0042117', '0042117' or 'person 42117' -> 42117; 0 when it isn't a person number."""
    t = text.strip().lower().removeprefix("person").strip().lstrip("#")
    return int(t) if t.isdigit() else 0


def name_for(k: int) -> str:
    """The k-th name ever given (k from 0). Every k gets a different name, so names are never shared."""
    gen, j = divmod(k, NAME_BLOCK)
    j = j * NAME_STRIDE % NAME_BLOCK
    given = D.GIVEN_NAMES[j % len(D.GIVEN_NAMES)]
    family = D.FAMILY_NAMES[(j // len(D.GIVEN_NAMES) + j) % len(D.FAMILY_NAMES)]
    if not gen:
        return f"{given} {family}"
    gen -= 1
    initial = chr(ord("A") + gen % 26)
    return f"{given} {initial}. {family}" + (f" {gen // 26 + 1}" if gen >= 26 else "")


def new_people(population: int) -> dict:
    # marks[i]: numbers issued by the end of game year i + 1, so a number tells the year its owner was born
    return {"issued": int(population), "opening": int(population), "marks": [], "named": {}, "names_given": 0,
            "collective": {"skill": 0.0, "project": None, "finished": 0, "last": None}}


def migrate(state: dict) -> None:
    """Saves from before named people: everyone alive now plus everyone who died since distribution day already
    had a number."""
    if "people" not in state:
        alive = sum(r["pop"] for r in state["regions"].values())
        state["people"] = new_people(alive + state["totals"]["deaths"])  # babies so far count as opening
        state["people"]["marks"] = [state["people"]["issued"]] * (state["day"] // 365)
    state["next"].setdefault("C", 1)
    for k in ("named", "named_deaths", "collective_projects"):
        state["totals"].setdefault(k, 0)


def issued_by(people: dict, day: int) -> int:
    """How many numbers had been issued by `day` (to the nearest game year)."""
    year = day // 365
    if year < 1 or not people["marks"]:
        return people["opening"]
    return people["marks"][min(year, len(people["marks"])) - 1]


def adults(people: dict, day: int) -> tuple[int, int]:
    """The first and last number that belong to someone between D.ADULT_YEARS and D.OLDEST_YEARS old."""
    first = issued_by(people, day - int(D.OLDEST_YEARS * 365.25)) + 1 if day >= D.OLDEST_YEARS * 365.25 else 1
    last = issued_by(people, day - int(D.ADULT_YEARS * 365.25)) if day >= D.ADULT_YEARS * 365.25 else \
        people["opening"]
    if last - first + 1 <= len(people["named"]):  # e.g. a save from before births were numbered: no one too young
        return 1, max(last, people["opening"])
    return first, last


def born_day(people: dict, number: int, day: int, rng: random.Random) -> int:
    """When the owner of `number` was born: before distribution day for the opening numbers, otherwise in the
    game year their number was issued."""
    if number <= people["opening"]:
        return min(0, day - int(rng.uniform(*D.NAMED_AGE_YEARS) * 365.25))
    year = bisect.bisect_left(people["marks"], number)
    return year * 365 + rng.randrange(365)


def display(p: dict) -> str:
    return f"{p['name']} ({tag(p['number'])})"


def age_years(p: dict, day: int) -> int:
    return int((day - p["born"]) / 365.25)


def mortality(age: float, health: float) -> float:
    """A named person's chance of dying in one calendar day."""
    yearly = min(1.0, 0.01 * 10 ** ((age - D.OLD_AGE_YEARS) / D.MORTALITY_DECADE) * health)
    return yearly / 365.25


def collective_performance(members: int, mean_skill: float, boost: float, rng: random.Random) -> float:
    """What the Collective's project rates. One person's invention averages 45 of 100; three named people working
    together start near 74 and every tenfold more members add 8 more."""
    base = 70.0 + 8.0 * math.log10(max(1, members)) + 6.0 * (mean_skill - 1.0)
    return round(min(100.0, max(1.0, rng.gauss(base, 4.0) * boost)), 1)
