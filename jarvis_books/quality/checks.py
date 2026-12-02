"""The test modules. Each takes the object under test and returns a Check: the state, what was expected, what was
found and the measurements. World checks read a copy of the Matter Compiler's world, so testing never changes
the player's game; the time checks run copies forward on an accelerated clock instead of making anyone wait."""
from __future__ import annotations

import copy
import json
import math
import time
from dataclasses import dataclass, field
from typing import Callable

from jarvis_books.matter import data as D
from jarvis_books.matter.world import World, date_of

TOL = 1e-6  # relative tolerance for money sums in floating point


@dataclass
class Check:
    state: str
    expected: str
    actual: str
    measurements: dict = field(default_factory=dict)
    logs: str = ""
    repair: str = ""  # what the repair engine may do: "rollback", "upgrade" or "" (needs a person)


def _ok(ok: bool, expected: str, actual: str, repair: str = "rollback", **m) -> Check:
    return Check("PASSED" if ok else "FAILED", expected, actual, m, repair="" if ok else repair)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= TOL * max(1.0, abs(a), abs(b))


def _run(state: dict, days: int) -> tuple[dict, list]:
    s = copy.deepcopy(state)
    w, records = World(s), []
    for _ in range(days):
        records += w.step()
    return s, records


# ---- civilization ----------------------------------------------------------------------------------------
def population_accounting(state: dict) -> Check:
    s, _ = _run(state, 1)
    bad = []
    for name, r in s["regions"].items():
        before = state["regions"][name]["pop"]
        if r["pop"] != before + r["births"] - r["deaths"] + r["moved_in"] - r["moved_out"]:
            bad.append(name)
    out_ = sum(r["moved_out"] for r in s["regions"].values())
    in_ = sum(r["moved_in"] for r in s["regions"].values())
    return _ok(not bad and out_ == in_, "each region: next population = population + births - deaths + arrivals - "
               "departures; everyone who leaves arrives somewhere", f"mismatched regions {bad}; left {out_}, "
               f"arrived {in_}", regions=len(s["regions"]), migrants=out_)


def population_consistency(state: dict) -> Check:
    bad = [n for n, r in state["regions"].items()
           if r["pop"] <= 0 or not 0 <= r["compilers"] <= r["pop"] or r["employed"] > r["labour_force"]
           or r["households"] <= 0 and r["pop"] > 0 or not 0.0 <= r["u"] <= 1.0]
    return _ok(not bad, "population above 0, compilers between 0 and population, employed within the labour force, "
               "households above 0", f"inconsistent regions: {bad or 'none'}")


def people_named(state: dict) -> Check:
    ppl = state["people"]
    named = list(ppl["named"].values())
    names = [p["name"] for p in named]
    bad = [p["name"] for p in named
           if not 1 <= p["number"] <= ppl["issued"] or p["best"] < D.INNOVATION_RATING or p["status"] != "alive"
           or p["region"] not in state["regions"] or p["born"] > p["named_day"]]
    skill = sum(p["skill"] for p in named)
    proj = ppl["collective"]["project"]
    ok = (not bad and len(set(names)) == len(names) and _close(skill, ppl["collective"]["skill"])
          and ppl["names_given"] >= len(named) and (proj is None or 0 <= proj["done"] <= proj["need"] + skill))
    return _ok(ok, f"every named person has a real number, made something rated {D.INNOVATION_RATING:.0f}+, has a "
               "name no one else has and works in the Collective", f"{len(named)} named; problems: {bad or 'none'}; "
               f"names unique: {len(set(names)) == len(names)}; Collective skill {ppl['collective']['skill']:.3f} "
               f"vs members {skill:.3f}", named=len(named))


# ---- economy ---------------------------------------------------------------------------------------------
def gdp_identity(state: dict) -> Check:
    s, _ = _run(state, 1)
    bad = [n for n, r in s["regions"].items()
           if not _close(r["C"] + r["I"] + r["G"] + r["X"] - r["M"], r["nominal_gdp"]) or r["C"] <= 0]
    return _ok(not bad, "GDP = C + I + G + exports - imports in every region, with household spending above 0",
               f"regions breaking it: {bad or 'none'}")


def trade_balance(state: dict) -> Check:
    s, _ = _run(state, 1)
    x = sum(r["X"] for r in s["regions"].values())
    m = sum(r["M"] for r in s["regions"].values())
    return _ok(_close(x, m), "world exports equal world imports", f"exports {x:,.2f}, imports {m:,.2f} a day",
               exports=x, imports=m)


def prices(state: dict) -> Check:
    bad = [n for n, r in state["regions"].items() if not (math.isfinite(r["price"]) and 0.05 < r["price"] < 50)]
    return _ok(not bad, "every price index finite and between 0.05 and 50", f"out of range: {bad or 'none'}")


def growth_bounds(state: dict) -> Check:
    s, _ = _run(state, 1)
    worst = max(s["regions"][n]["real_gdp"] / state["regions"][n]["real_gdp"] - 1.0 for n in s["regions"])
    over = [k for k, v in s["tech"].items() if v > D.TECH_CAP]
    return _ok(worst <= D.MAX_DAILY_GROWTH and not over, f"no economy grows more than {D.MAX_DAILY_GROWTH:.0%} in a "
               f"day and no technology passes {D.TECH_CAP}x", f"fastest daily growth {worst:.4%}; over the cap: "
               f"{over or 'none'}", fastest_growth=worst)


def government(state: dict) -> Check:
    s, _ = _run(state, 1)
    bad = [n for n, r in s["regions"].items()
           if not _close(r["gov_debt"] - state["regions"][n]["gov_debt"], r["G"] - r["gov_revenue"])]
    return _ok(not bad, "each government's debt changes by exactly its spending minus its tax revenue",
               f"regions breaking it: {bad or 'none'}")


def business_accounting(state: dict) -> Check:
    bad = [b["id"] for b in state["businesses"]
           if not _close(b["cash"], b["capital"] + b["revenue_total"] - b["cost_total"]) or b["revenue"] < 0]
    return _ok(not bad, "every business's cash = its starting capital + all sales - all costs",
               f"businesses breaking it: {bad[:10] or 'none'}", businesses=len(state["businesses"]))


# ---- time ------------------------------------------------------------------------------------------------
def calendar(state: dict) -> Check:
    d0 = date_of(state, 0)
    ok = all((date_of(state, n) - d0).days == n for n in (1, 30, 365, 366, 1461, 3652, 36525))
    leap = any(date_of(state, n).month == 2 and date_of(state, n).day == 29 for n in range(0, 1461))
    return _ok(ok and leap, "one simulated day per step, leap days included, across 100 years",
               f"day arithmetic {'right' if ok else 'wrong'}; a 29 February within 4 years: {leap}")


def save_restore(state: dict) -> Check:
    again = json.loads(json.dumps(state))
    return _ok(again == state, "the saved world reads back exactly", "identical" if again == state else "changed")


def catch_up_matches(state: dict) -> Check:
    """Offline catch-up (one long run) must give the same world as playing day by day with saves in between."""
    a, _ = _run(state, 60)
    b = copy.deepcopy(state)
    for _ in range(6):
        b, _ = _run(json.loads(json.dumps(b)), 10)
    return _ok(a == b, "60 days at once equals 6 saved runs of 10 days", "same world" if a == b else "worlds differ")


def no_duplicate_events(state: dict) -> Check:
    _, records = _run(state, 90)
    ids = [r["id"] for k, r in records if k == "event"]
    ok = len(ids) == len(set(ids)) and all(int(a[1:]) < int(b[1:]) for a, b in zip(ids, ids[1:]))
    return _ok(ok, "no event is recorded twice in 90 days: every event gets a new, increasing id",
               f"{len(ids)} events, {len(set(ids))} distinct ids", events=len(ids))


LONG_RUN = (("1 day", 1), ("1 month", 30), ("1 year", 365), ("10 years", 3652), ("100 years", 36525))


def long_run(state: dict, horizons=LONG_RUN) -> Check:
    """The world at 1 day, 1 month, 1 year, 10 years and 100 years, checked at each mark."""
    s = copy.deepcopy(state)
    w, done, marks, problems = World(s), 0, {}, []
    started = time.perf_counter()
    for label, days in horizons:
        for _ in range(days - done):
            w.step()
        done = days
        for test in (population_consistency, people_named, prices, business_accounting):
            c = test(s)
            if c.state != "PASSED":
                problems.append(f"{label}: {c.actual}")
        pop = sum(r["pop"] for r in s["regions"].values())
        marks[label] = {"date": date_of(s).isoformat(), "population": pop,
                        "gdp_per_year": round(sum(r["nominal_gdp"] for r in s["regions"].values()) * 365, 2)}
    return _ok(not problems, "consistent population, prices and business books at every mark",
               "; ".join(problems) or "consistent at every mark", marks=marks,
               seconds=round(time.perf_counter() - started, 2))


# ---- the Matter Compiler ---------------------------------------------------------------------------------
def knowledge_memory(state: dict, entries: list[dict]) -> Check:
    known = state["company"]["knowledge"]
    bad = [e["id"] for e in entries if e["result"] == "incorporated"
           and known.get(e["sector"], {}).get(e["process"], 0) < e["level"]]
    gens = {}
    for e in entries:
        if e["result"] == "incorporated":
            gens.setdefault((e["sector"], e["process"]), []).append(e["level"])
    repeats = [k for k, v in gens.items() if len(v) != len(set(v))]
    return _ok(not bad and not repeats, "every incorporated improvement is remembered and none is discovered twice",
               f"forgotten: {bad[:10] or 'none'}; rediscovered: {repeats[:5] or 'none'}", entries=len(entries))


def failures_kept(state: dict, entries: list[dict]) -> Check:
    failed = sum(e["result"] == "failed" for e in entries)
    total = state["totals"]["failed_experiments"]
    return _ok(failed == total, "every failed experiment is kept in the Manufacturing Knowledge Memory",
               f"{failed} kept of {total} failed", kept=failed, failed=total)


def evidence_levels(projects: list[dict]) -> Check:
    bad = []
    for p in projects:
        levels = [h[1] for h in p["history"]]
        if levels != list(D.EVIDENCE[:len(levels)]):
            bad.append(p["id"])
        elif len(levels) > 2 and any(len(h[2]) < 15 for h in p["history"][2:]):
            bad.append(p["id"])
    return _ok(not bad, "Real-World Acceleration evidence only moves one level at a time, and past 'simulated' only "
               "with a person's notes", f"projects breaking it: {bad or 'none'}", repair="",
               projects=len(projects))


def bounded_gains(state: dict, entries: list[dict]) -> Check:
    bad = [e["id"] for e in entries if e["result"] == "incorporated" and not 0 < e["gain"] <= 0.03 / e["level"] + 1e-9]
    c = state["company"]
    ok = not bad and c["unit_cost"] >= 5.0 and c["line_cost"] >= 20e6
    return _ok(ok, "each improvement gains at most 3% divided by its generation, and costs never fall below their "
               "floors", f"too-large gains: {bad[:10] or 'none'}; compiler cost ${c['unit_cost']:.2f}")


def research_stage_order(program: dict) -> Check:
    stages = [h[1] for h in program["history"]]
    ok = stages == list(D.STAGES[:len(stages)]) and program["stage"] == len(stages) - 1
    ok = ok and (program["status"] != "approved" or stages[-1] == D.STAGES[-1])
    return _ok(ok, "research passes the evidence stages in order and is only approved after clinical evaluation",
               " -> ".join(stages), repair="")


def invention_fields(inv: dict) -> Check:
    ok = (inv["category"] in D.LEADERBOARD and 1 <= inv["performance"] <= 100 and 0 <= inv["adoption"] <= 1
          and inv["score"] >= inv["performance"] and inv["name"].strip() != "")
    return _ok(ok, "a named invention in a leaderboard category, rated 1-100, used by 0-100% of the world",
               f"{inv['name']}: {inv['category']}, {inv['performance']}, {inv['adoption']:.3f}", repair="")


def invention_evidence(inv: dict) -> Check:
    return _ok(inv["evidence"] in D.GAME_EVIDENCE, "a game invention is at most 'simulated', never proven",
               inv["evidence"], repair="")


def model_integrity(problems: list[str]) -> Check:
    return _ok(not problems, "every entity has a real parent, valid connections, sizes in meters and a history that "
               "matches its version", "; ".join(problems[:10]) or "no problems", repair="", problems=len(problems))


WORLD_TESTS: dict[str, Callable[[dict], Check]] = {
    "population.accounting": population_accounting, "population.consistency": population_consistency,
    "people.named": people_named,
    "economy.gdp_identity": gdp_identity, "economy.trade_balance": trade_balance, "economy.prices": prices,
    "economy.growth_bounds": growth_bounds, "economy.government": government,
    "business.accounting": business_accounting, "time.calendar": calendar, "time.save_restore": save_restore,
    "time.catch_up_matches": catch_up_matches, "time.no_duplicate_events": no_duplicate_events,
    "time.long_run": long_run,
}


def structure_geometry(kind: str, reports: list[dict]) -> Check:
    bad = [r for r in reports if r["problems"]]
    return _ok(
        not bad,
        f"every saved {kind}'s geometry is valid (parts fit, connect and rest on each other; not a safety check)",
        "; ".join(f"{r['id']} {r['name']}: {r['problems'][0]}" for r in bad[:5]) or f"{len(reports)} checked",
        repair="rebuild",
        structures=len(reports), invalid=len(bad),
    )
