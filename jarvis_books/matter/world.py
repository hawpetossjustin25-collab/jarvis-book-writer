"""The Matter Compiler's world simulation: one deterministic step per simulated day. Every person on Earth gets
a free Matter Compiler from the player's company; from then on people, businesses, research labs and governments
act on their own. The whole world lives in one JSON-able dict, so a save, a catch-up after hours away and a test
copy all produce exactly the same world. The economy is a first, documented model (data.py holds every
constant): output per industry grows with investment (slowing toward a per-person frontier) and with how many
people hold compilers, prices follow money growth less real growth with a central bank pulling them back toward
1.0, GDP is always C + I + G + exports - imports, and every export is someone's import."""
from __future__ import annotations

import datetime as dt
import math
import random
from typing import Any

from jarvis_books.matter import data as D
from jarvis_books.matter import people as P

Record = tuple[str, dict]
WORK_YEAR = 365.0 * D.WORK_DAYS_PER_DAY  # work days in a calendar year: business sales are counted per work day


def _daily(yearly: float) -> float:
    return (1.0 + yearly) ** (1.0 / 365.0)


def new_state(seed: int, start_date: dt.date, start_real: float) -> dict[str, Any]:
    regions = {}
    for name, (pop, gdp, births, deaths, lf, u, gshare, ishare, openness) in D.REGIONS.items():
        pop, gdp = pop * D.POPULATION_X, gdp * D.POPULATION_X
        per_day = gdp / 365.0
        regions[name] = {
            "pop": pop, "pop0": pop, "pop_seen": pop, "income0": gdp / pop, "birth0": births, "compilers": 0,
            "births_carry": 0.0, "deaths_carry": 0.0, "birth_rate": births,
            "death_rate": deaths, "lf_share": lf, "u0": u, "u": u, "absorbed": 0.0, "gshare": gshare,
            "ishare": ishare, "open": openness, "price": 1.0,
            "cap": {s: per_day * share for s, (share, _) in D.SECTORS.items()},
            "real": {s: per_day * share for s, (share, _) in D.SECTORS.items()},
            "real_gdp": per_day, "nominal_gdp": per_day, "C": 0.0, "I": 0.0, "G": 0.0, "X": 0.0, "M": 0.0,
            "gov_revenue": 0.0, "gov_debt": 0.0, "employed": 0, "labour_force": 0, "wage": 0.0, "households": 0,
            "buildings": 0, "roads_km": 0.0, "bridges": 0, "build_carry": 0.0, "bridge_carry": 0.0,
            "births": 0, "deaths": 0, "moved_in": 0, "moved_out": 0, "shipped": 0,
        }
        regions[name]["households"] = round(pop / (2.2 + births / 15.0))
    lines = [{"region": r, "lines": n, "ready_day": 0} for r, n in D.START_LINES.items()]
    return {
        "version": 1, "seed": int(seed), "day": 0, "work_days": 0, "start_date": start_date.isoformat(),
        "people": P.new_people(sum(r["pop"] for r in regions.values())),
        "start_real": start_real,
        "regions": regions, "tech": {s: 1.0 for s in D.SECTOR_ORDER}, "health": 1.0, "tallest_m": 828.0,
        "company": {"name": "Matter Compiler International", "cash": D.COMPANY_CASH, "unit_cost": D.COMPILER_UNIT_COST,
                    "line_cost": D.LINE_COST, "factories": lines, "rd_budget": D.RD_BUDGET, "self_evolution": True,
                    "shipped_total": 0, "revenue_total": 0.0, "cost_total": 0.0, "paused": False, "queue": [],
                    "knowledge": {}, "attempts": {}},
        "businesses": [], "inventions": [], "research": [], "projects": [],
        "next": {"B": 1, "I": 1, "R": 1, "K": 1, "E": 1, "C": 1},
        "totals": {"births": 0, "deaths": 0, "migrants": 0, "businesses_founded": 0, "businesses_closed": 0,
                   "inventions": 0, "research_started": 0, "approved": 0, "research_failed": 0,
                   "improvements": 0, "failed_experiments": 0,
                   "compilers_retired": 0, "named": 0, "named_deaths": 0, "collective_projects": 0},
    }


def date_of(state: dict, day: int | None = None) -> dt.date:
    return dt.date.fromisoformat(state["start_date"]) + dt.timedelta(days=state["day"] if day is None else day)


def productivity(state: dict, region: dict, sector: str) -> float:
    affinity = D.SECTORS[sector][1]
    tech = min(D.TECH_CAP, state["tech"][sector])
    adoption = region["compilers"] / region["pop"] if region["pop"] else 0.0
    return 1.0 + adoption * affinity * (D.COMPILER_BOOST + (tech - 1.0))


def lines_ready(company: dict, day: int) -> int:
    return sum(f["lines"] for f in company["factories"] if f["ready_day"] <= day)


def world_adoption(state: dict) -> float:
    pop = sum(r["pop"] for r in state["regions"].values())
    return sum(r["compilers"] for r in state["regions"].values()) / pop if pop else 0.0


class World:
    """Steps a state dict forward one day at a time; returns what happened for the archive and the briefing."""

    def __init__(self, state: dict):
        self.s = state
        state.setdefault("work_days", state["day"])  # saves from before two work days had one a day
        P.migrate(state)

    def _id(self, kind: str) -> str:
        n = self.s["next"][kind]
        self.s["next"][kind] = n + 1
        return f"{kind}{n}"

    def _event(self, out: list, kind: str, text: str, importance: int, region: str = "", ref: str = "") -> None:
        out.append(("event", {"id": self._id("E"), "day": self.s["day"], "kind": kind, "region": region,
                              "text": text, "importance": importance, "ref": ref}))

    def step(self) -> list[Record]:
        """One calendar day. The economy, births, deaths and aging move once; then people work
        D.WORK_DAYS_PER_DAY shifts: factories ship, businesses trade, inventors invent, labs and the compiler's
        improvement projects count down their work days."""
        s = self.s
        day = s["day"] + 1
        rng = random.Random(f"{s['seed']}:{day}")
        s["day"] = day
        out: list[Record] = []
        self._economy()
        born = s["totals"]["births"]
        self._population()
        s["people"]["issued"] += s["totals"]["births"] - born  # each baby gets the next number
        if day % 365 == 0:
            s["people"]["marks"].append(s["people"]["issued"])
        self._named_aging(out)
        self._construction(rng, out)
        for shift in range(D.WORK_DAYS_PER_DAY):
            work = rng if shift == 0 else random.Random(f"{s['seed']}:{day}:{shift}")
            s["work_days"] += 1
            self._distribute(out, shift == 0)
            self._businesses(work, out)
            self._inventions(work, out)
            self._collective(work, out)
            self._research(work, out)
            self._improve(work, out)
        self._company(rng, out)  # after shipping, so a company that just spent to its credit line still ships
        return out

    # ---- named people and the Collective ----------------------------------------------------------------
    def _named_aging(self, out: list) -> None:
        """Named people age with the calendar and die like anyone else; the name and record stay for good."""
        s, people = self.s, self.s["people"]
        rng = random.Random(f"{s['seed']}:{s['day']}:people")
        for key in list(people["named"]):
            p = people["named"][key]
            if rng.random() < P.mortality((s["day"] - p["born"]) / 365.25, s["health"]):
                del people["named"][key]
                people["collective"]["skill"] -= p["skill"]
                if proj := people["collective"]["project"]:  # their work on the project still counts
                    proj.setdefault("departed", []).append(
                        {"work": p["skill"] * max(0, s["work_days"] - max(p["joined_wd"], proj["started_wd"])),
                         "person": p})
                p.update(status="died", died=s["day"])
                s["totals"]["named_deaths"] += 1
                out.append(("person", p))
                self._event(out, "person", f"{P.display(p)} died aged {P.age_years(p, s['day'])}. Their "
                            f"{len(p['inventions'])} invention(s) and their work in the Collective are kept.", 2,
                            p["region"], str(p["number"]))
        if not people["named"]:
            people["collective"]["skill"] = 0.0  # no rounding left over once the Collective is empty

    def _person(self, rng: random.Random, region: str) -> tuple[int, dict | None]:
        """Who made a one-person invention: sometimes someone already named, otherwise a numbered person."""
        people = self.s["people"]
        if people["named"] and rng.random() < D.REPEAT_INNOVATOR:
            p = people["named"][rng.choice(list(people["named"]))]
            return p["number"], p
        first, last = P.adults(people, self.s["day"])
        while True:
            n = rng.randint(first, last)
            if str(n) not in people["named"]:
                return n, None

    def _name(self, rng: random.Random, out: list, number: int, region: str, inv: dict) -> dict:
        """A numbered person made something innovative: they earn a permanent name and join the Collective."""
        s, people = self.s, self.s["people"]
        p = {"number": number, "name": P.name_for(people["names_given"]), "region": region,
             "born": P.born_day(people, number, s["day"], rng), "named_day": s["day"],
             "named_for": inv["id"], "inventions": [], "best": 0.0, "skill": round(rng.uniform(0.6, 1.6), 3),
             "joined_wd": s["work_days"], "projects": 0, "status": "alive", "died": None}
        people["names_given"] += 1
        people["named"][str(number)] = p
        people["collective"]["skill"] += p["skill"]
        if proj := people["collective"]["project"]:  # joining doesn't shorten the project, only shares the work
            left = max(0, proj["started_wd"] + proj["work_days"] - s["work_days"] + 1)  # this shift counts too
            proj["need"] = round(proj["need"] + p["skill"] * left, 3)
        s["totals"]["named"] += 1
        out.append(("person", p))
        self._event(out, "person", f"Person {P.tag(number)} in {region} made {inv['name']}, rated "
                    f"{inv['performance']:.0f} of 100, and earned the name {p['name']}. They join the Collective.",
                    3, region, str(number))
        return p

    def _collective(self, rng: random.Random, out: list) -> None:
        """Every named person works on the Collective's one project. A project takes its planned work days
        whatever the Collective's size (newcomers take on a share of what's left, a death slows it down); more and
        more skilled members make a better result."""
        s, c = self.s, self.s["people"]["collective"]
        named = self.s["people"]["named"]
        p = c["project"]
        if p is None:
            if len(named) < D.COLLECTIVE_MIN:
                return
            category = rng.choices(D.LEADERBOARD, (3, 4, 2, 3, 3, 2, 3, 3, 3, 1))[0]
            days = rng.randint(*D.COLLECTIVE_WORK_DAYS)
            c["project"] = {"id": self._id("C"), "name": f"Collective {rng.choice(D.NAME_PARTS[0])} "
                            f"{rng.choice(D.THING[category])}", "category": category,
                            "sector": D.CATEGORY_SECTOR[category], "started": s["day"],
                            "started_wd": s["work_days"], "work_days": days, "need": round(days * c["skill"], 3),
                            "done": 0.0, "members_at_start": len(named)}
            self._event(out, "collective", f"The Collective's {len(named)} named members started "
                        f"{c['project']['name']} ({category}).", 2, "", c["project"]["id"])
            return
        p["done"] = round(p["done"] + c["skill"], 6)
        if p["done"] < p["need"] or not named:
            return
        members = list(named.values())
        mean = sum(m["skill"] for m in members) / len(members)
        boost = min(D.TECH_CAP, s["tech"][p["sector"]]) ** 0.3
        lead = max(members, key=lambda m: (m["skill"], -m["number"]))
        departed = p.pop("departed", [])
        credit = sorted([(m["skill"] * (s["work_days"] - max(m["joined_wd"], p["started_wd"])), m) for m in members]
                        + [(d["work"], d["person"]) for d in departed], key=lambda t: (-t[0], t[1]["number"]))
        total = sum(w for w, _ in credit) or 1.0
        inv = self.invent(rng, out, p["category"], p["name"], f"the Collective ({len(members)} named members)",
                          lead["region"], performance=P.collective_performance(len(members), mean, boost, rng),
                          collective=p["id"])
        for m in members + [d["person"] for d in departed]:
            m["projects"] += 1
            out.append(("person", m))
        p.update(finished=s["day"], finished_wd=s["work_days"], members=len(members), performance=inv["performance"], invention=inv["id"],
                 top=[{"number": m["number"], "name": m["name"], "share": round(w / total, 4)}
                      for w, m in credit[:10]])
        out.append(("collective", p))
        c.update(project=None, finished=c["finished"] + 1,
                 last={k: p[k] for k in ("id", "name", "category", "finished", "members", "performance")})
        s["totals"]["collective_projects"] += 1
        self._event(out, "collective", f"The Collective finished {p['name']} with {len(members)} named members: "
                    f"rated {inv['performance']:.0f} of 100.", 4, lead["region"], inv["id"])

    # ---- free compilers for everyone --------------------------------------------------------------
    def _distribute(self, out: list, first: bool = True) -> None:
        s, c = self.s, self.s["company"]
        if first:  # "shipped" is the calendar day's deliveries, summed over its work days
            for r in s["regions"].values():
                r["shipped"] = 0
        if c["cash"] < -D.COMPANY_CREDIT:
            if not c["paused"]:
                c["paused"] = True
                self._event(out, "company", "Your company ran past its credit line, so shipping free compilers "
                            "has paused until it earns money again.", 5)
            return
        if c["paused"]:
            c["paused"] = False
            self._event(out, "company", "Your company is back within its credit line; free compilers ship again.", 4)
        capacity = lines_ready(c, s["day"]) * D.LINE_CAPACITY
        waiting = {n: r["pop"] - r["compilers"] for n, r in s["regions"].items()}
        total = sum(waiting.values())
        if capacity <= 0 or total <= 0:
            return
        shipped = 0
        for name in D.REGION_ORDER:
            r = s["regions"][name]
            n = min(waiting[name], int(capacity * waiting[name] / total)) if capacity < total else waiting[name]
            r["compilers"] += n
            r["shipped"] += n
            shipped += n
        if shipped:
            cost = shipped * c["unit_cost"]
            c["cash"] -= cost
            c["cost_total"] += cost
            before = c["shipped_total"]
            c["shipped_total"] += shipped
            for mark in (1_000_000_000, 4_000_000_000, 8_000_000_000):
                if before < mark <= c["shipped_total"]:
                    self._event(out, "milestone", f"{mark // 1_000_000_000} billion free Matter Compilers have "
                                "now been delivered.", 5)

    # ---- output, prices, jobs, spending, trade ----------------------------------------------------------
    def _economy(self) -> None:
        s = self.s
        money = _daily(D.MONEY_GROWTH)
        anchor = D.PRICE_ANCHOR_YEARS * 365.0
        for r in s["regions"].values():
            workforce = r["pop"] / r["pop_seen"] if r["pop_seen"] else 1.0
            r["pop_seen"] = r["pop"]
            per_person = sum(r["cap"].values()) * 365.0 / r["pop"] if r["pop"] else D.FRONTIER_INCOME
            room = 1.0 - per_person / D.FRONTIER_INCOME
            growth = workforce * _daily((r["ishare"] * D.CAPITAL_RETURN - 0.01) * room)
            prev = r["real_gdp"]
            displaced = 0.0
            real = 0.0
            for sector in D.SECTOR_ORDER:
                r["cap"][sector] *= growth
                m = productivity(s, r, sector)
                r["real"][sector] = r["cap"][sector] * m
                real += r["real"][sector]
                displaced += D.SECTORS[sector][0] * (1.0 - 1.0 / m)
            r["real_gdp"] = real
            r["price"] *= (money / (real / prev) if prev > 0 else money) * math.exp(-math.log(r["price"]) / anchor)
            r["nominal_gdp"] = real * r["price"]
            adoption = r["compilers"] / r["pop"] if r["pop"] else 0.0
            r["absorbed"] += (displaced - r["absorbed"]) * (0.5 + 0.5 * adoption) / 365.0
            r["u"] = min(0.6, max(0.02, r["u0"] + displaced - r["absorbed"]))
            r["labour_force"] = round(r["pop"] * r["lf_share"])
            r["employed"] = round(r["labour_force"] * (1.0 - r["u"]))
            r["wage"] = D.LABOUR_SHARE * r["nominal_gdp"] / r["employed"] if r["employed"] else 0.0
            r["G"] = r["gshare"] * r["nominal_gdp"]
            r["I"] = r["ishare"] * r["nominal_gdp"]
            r["gov_revenue"] = D.TAX_SHARE * r["nominal_gdp"]
            r["gov_debt"] += r["G"] - r["gov_revenue"]
            r["X"], r["M"] = r["open"] * r["nominal_gdp"], 0.0
        world = sum(r["nominal_gdp"] for r in s["regions"].values())
        for name, r in s["regions"].items():
            others = world - r["nominal_gdp"]
            for other, q in s["regions"].items():
                if other != name and others > 0:
                    q["M"] += r["X"] * q["nominal_gdp"] / others
        for r in s["regions"].values():
            r["C"] = r["nominal_gdp"] - r["I"] - r["G"] - (r["X"] - r["M"])

    # ---- people ---------------------------------------------------------------------------------------
    def _population(self) -> None:
        s = self.s
        regions = s["regions"]
        for r in regions.values():
            r["birth_rate"] = self._birth_rate(r)
            b = r["pop"] * r["birth_rate"] / 1000.0 / 365.0 + r["births_carry"]
            d = r["pop"] * r["death_rate"] * s["health"] / 1000.0 / 365.0 + r["deaths_carry"]
            r["births"], r["deaths"] = int(b), int(d)
            r["births_carry"], r["deaths_carry"] = b - r["births"], d - r["deaths"]
            r["moved_in"] = r["moved_out"] = 0
            r["carry_in"] = r["carry_out"] = 0  # compilers that move with their owners
        real_wage = {n: (r["wage"] / r["price"] if r["price"] else 0.0) for n, r in regions.items()}
        for name in D.REGION_ORDER:
            r = regions[name]
            for other in D.REGION_ORDER:
                if other == name or real_wage[name] <= 0:
                    continue
                pull = min(1.0, max(0.0, real_wage[other] / real_wage[name] - 1.0))
                n = int(r["pop"] * 0.0001 / 365.0 * pull)
                if n:
                    held = n * r["compilers"] // r["pop"]
                    r["moved_out"] += n
                    r["carry_out"] += held
                    regions[other]["moved_in"] += n
                    regions[other]["carry_in"] += held
        totals = s["totals"]
        for r in regions.values():
            died_holding = r["deaths"] * r["compilers"] // r["pop"]  # a dead owner's compiler leaves the count
            r["pop"] += r["births"] - r["deaths"] + r["moved_in"] - r["moved_out"]
            held = r["compilers"] - died_holding - r["carry_out"] + r["carry_in"]
            if held > r["pop"]:  # rounding can't leave more compilers than people; the spare one is retired
                died_holding += held - r["pop"]
                held = r["pop"]
            r["compilers"] = held
            r["households"] = round(r["pop"] / (2.2 + r["birth_rate"] / 15.0))
            totals["births"] += r["births"]
            totals["deaths"] += r["deaths"]
            totals["migrants"] += r["moved_out"]
            totals["compilers_retired"] += died_holding

    def room(self, r: dict) -> float:
        """How many people a region can hold: its start times CARRYING_X, more as construction improves."""
        return r["pop0"] * D.CARRYING_X * self.s["tech"]["construction"] ** D.CARRYING_TECH_EXP

    def _birth_rate(self, r: dict) -> float:
        """Births per 1,000 a year drift toward replacement as people get richer (the demographic transition) and
        below it once a region is fuller than it has room for, so population levels off instead of growing forever."""
        replacement = r["death_rate"] * self.s["health"]
        richer = max(1.0, (r["real_gdp"] * 365.0 / max(r["pop"], 1)) / r["income0"])
        excess = max(0.0, r["birth0"] - replacement) / richer
        space = max(-1.0, min(1.0, 1.0 - r["pop"] / self.room(r)))
        target = replacement * (1.0 + D.CROWDING_PULL * min(0.0, space)) + excess * max(0.0, space)
        return r["birth_rate"] + (target - r["birth_rate"]) / (D.FERTILITY_YEARS * 365.0)

    # ---- buildings, roads, bridges ------------------------------------------------------------------------
    def _construction(self, rng: random.Random, out: list) -> None:
        s = self.s
        for name, r in s["regions"].items():
            budget = r["I"] * 0.35
            build = productivity(s, r, "construction")
            infra = productivity(s, r, "infrastructure")
            b = budget * 0.55 / (2e6 * r["price"] / build) + r["build_carry"]
            r["buildings"] += int(b)
            r["build_carry"] = b - int(b)
            r["roads_km"] += budget * 0.30 / (3e6 * r["price"] / infra)
            br = budget * 0.15 / (40e6 * r["price"] / infra) + r["bridge_carry"]
            r["bridges"] += int(br)
            r["bridge_carry"] = br - int(br)
        if s["day"] % 30 == 0:
            best = max(s["regions"], key=lambda n: s["regions"][n]["compilers"] / max(1, s["regions"][n]["pop"]))
            reach = s["regions"][best]["compilers"] / max(1, s["regions"][best]["pop"])
            possible = 828.0 * min(D.TECH_CAP, s["tech"]["construction"]) ** 1.2 * (1.0 + 1.5 * reach)
            if possible > s["tallest_m"] * 1.02 and rng.random() < 0.5:
                s["tallest_m"] = round(min(possible, s["tallest_m"] + 120.0), 1)
                self._event(out, "construction", f"A new tallest building on Earth rises in {best}: "
                            f"{s['tallest_m']:,.0f} m.", 4, best)

    # ---- businesses -----------------------------------------------------------------------------------
    def _new_business(self, rng: random.Random, region: str) -> dict:
        weights = [D.SECTORS[x][0] * (0.2 + D.SECTORS[x][1]) for x in D.SECTOR_ORDER]
        sector = rng.choices(D.SECTOR_ORDER, weights)[0]
        capital = round(math.exp(rng.gauss(math.log(2e6), 1.0)), 2)
        rev = round(capital * rng.uniform(0.002, 0.012), 2)
        a, b = D.NAME_PARTS
        return {"id": self._id("B"), "name": f"{rng.choice(a)} {rng.choice(b)}", "region": region, "sector": sector,
                "founded": self.s["day"], "capital": capital, "cash": capital, "revenue": rev, "revenue_total": 0.0,
                "cost_total": 0.0, "quality": round(rng.uniform(0.6, 1.4), 3), "employees": 1,
                "milestone": rev, "status": "active", "closed": None}

    def _businesses(self, rng: random.Random, out: list) -> None:
        s = self.s
        active = s["businesses"]
        for name in D.REGION_ORDER:
            r = s["regions"][name]
            room = 1.0 - len(active) / D.MAX_NOTABLE_BUSINESSES
            expect = (r["compilers"] / 1e9) * 0.6 * max(0.0, room)
            n = int(expect) + (rng.random() < expect - int(expect))
            for _ in range(n):
                b = self._new_business(rng, name)
                active.append(b)
                s["totals"]["businesses_founded"] += 1
                if b["capital"] >= 2e7:
                    self._event(out, "business", f"{b['name']} opens in {name} ({b['sector']}) with "
                                f"${b['capital']:,.0f} behind it.", 2, name, b["id"])
        crowd: dict[tuple, int] = {}
        for b in active:
            crowd[(b["region"], b["sector"])] = crowd.get((b["region"], b["sector"]), 0) + 1
        keep = []
        for b in active:
            r = s["regions"][b["region"]]
            demand = r["real"][b["sector"]] * r["price"]
            prev = b.get("demand") or demand
            b["demand"] = demand
            drift = 1.0 + 0.002 * (b["quality"] - 1.0) + rng.gauss(0.0, 0.01)
            b["revenue"] = max(0.0, b["revenue"] * (demand / prev) * drift)
            cost = b["revenue"] * min(1.25, 0.92 + 0.02 * (crowd[(b["region"], b["sector"])] - 1)
                                      + 0.05 * (1.0 - b["quality"]))
            b["cash"] += b["revenue"] - cost
            b["revenue_total"] += b["revenue"]
            b["cost_total"] += cost
            b["employees"] = max(1, round(b["revenue"] * WORK_YEAR / 2e5))
            if b["revenue"] >= 2.0 * b["milestone"]:
                b["milestone"] = b["revenue"]
                self._event(out, "business", f"{b['name']} in {b['region']} doubled its sales to "
                            f"${b['revenue'] * WORK_YEAR:,.0f} a year.", 2 + (b["revenue"] * WORK_YEAR > 1e9),
                            b["region"], b["id"])
            if b["cash"] < 0:
                b["status"], b["closed"] = "closed", s["day"]
                s["totals"]["businesses_closed"] += 1
                out.append(("business", dict(b)))
                continue
            keep.append(b)
        s["businesses"] = keep

    # ---- inventions and the leaderboard --------------------------------------------------------------------
    def _inventions(self, rng: random.Random, out: list) -> None:
        s = self.s
        expect = 0.2 + 2.5 * world_adoption(s)
        for _ in range(int(expect) + (rng.random() < expect - int(expect))):
            self.invent(rng, out)
        keep = []
        for inv in s["inventions"]:
            a = inv["adoption"]
            inv["adoption"] = min(1.0, a + inv["performance"] / 100.0 * 0.02 * a * (1.0 - a))
            inv["score"] = round(inv["performance"] * (1.0 + 9.0 * inv["adoption"]), 2)
            if inv["adoption"] >= 0.5 and not inv["spread"]:
                inv["spread"] = True
                sector = inv["sector"]
                s["tech"][sector] = min(D.TECH_CAP, s["tech"][sector] + 0.004 * inv["performance"] / 100.0)
                self._event(out, "invention", f"Half the world now uses {inv['name']} ({inv['category']}), made by "
                            f"{inv['inventor']}.", 3, inv["region"], inv["id"])
            if s["day"] - inv["day"] > 1095 or inv["adoption"] >= 0.995:
                out.append(("invention", dict(inv)))
                continue
            keep.append(inv)
        if len(keep) > D.MAX_ACTIVE_INVENTIONS:
            keep.sort(key=lambda i: (i["score"], -i["day"]))
            for inv in keep[:len(keep) - D.MAX_ACTIVE_INVENTIONS]:
                out.append(("invention", dict(inv)))
            keep = keep[len(keep) - D.MAX_ACTIVE_INVENTIONS:]
        s["inventions"] = keep

    def invent(self, rng: random.Random, out: list, category: str = "", name: str = "", inventor: str = "",
               region: str = "", description: str = "", submitted_by: str = "", performance: float | None = None,
               collective: str = "") -> dict:
        s = self.s
        category = category or rng.choices(D.LEADERBOARD, (3, 4, 2, 3, 3, 2, 3, 3, 3, 1))[0]
        sector = D.CATEGORY_SECTOR[category]
        if not region:
            region = rng.choices(D.REGION_ORDER, [r["compilers"] + 1 for r in s["regions"].values()])[0]
        number, person = 0, None
        if not inventor:
            pick = rng.random()
            if pick < 0.45 and s["businesses"]:
                inventor = rng.choice(s["businesses"])["name"]
            elif pick < 1.0 - D.PERSON_SHARE:
                inventor = f"{rng.choice(D.NAME_PARTS[0])} {rng.choice(D.LAB_WORDS)}, {region}"
            else:
                number, person = self._person(rng, region)
                if person:
                    region = person["region"]
        if not name:
            name = f"{rng.choice(D.NAME_PARTS[0])} {rng.choice(D.THING[category])}"
        boost = min(D.TECH_CAP, s["tech"][sector]) ** 0.3
        if performance is None:
            performance = round(min(100.0, max(1.0, rng.gauss(45.0, 15.0) * boost)), 1)
        inv = {"id": self._id("I"), "day": s["day"], "name": name, "category": category, "sector": sector,
               "region": region, "inventor": inventor, "performance": performance, "adoption": 0.001,
               "score": round(performance * 1.009, 2), "spread": False, "evidence": "simulated",
               "description": description, "submitted_by": submitted_by, "person": number,
               "collective": collective}
        if number:
            if person is None and performance >= D.INNOVATION_RATING:
                person = self._name(rng, out, number, region, inv)
            if person:
                person["inventions"] = (person["inventions"] + [inv["id"]])[-20:]
                person["best"] = max(person["best"], performance)
                out.append(("person", person))
            inv["inventor"] = P.display(person) if person else f"person {P.tag(number)}, {region}"
            inventor = inv["inventor"]
        s["inventions"].append(inv)
        s["totals"]["inventions"] += 1
        if performance >= 85:
            self._event(out, "invention", f"{inventor} created {name} ({category}), rated {performance:.0f} of 100.",
                        3, region, inv["id"])
        return inv

    # ---- research, including medicine ----------------------------------------------------------------------
    def _research(self, rng: random.Random, out: list) -> None:
        s = self.s
        expect = (0.3 + 1.2 * world_adoption(s)) * max(0.0, 1.0 - len(s["research"]) / D.MAX_ACTIVE_RESEARCH)
        for _ in range(int(expect) + (rng.random() < expect - int(expect))):
            field = rng.choices(tuple(D.RESEARCH_FIELDS), (4, 1.5, 1.5, 1.5, 1.5))[0]
            region = rng.choices(D.REGION_ORDER, [r["compilers"] + r["pop"] // 10 for r in s["regions"].values()])[0]
            s["research"].append({"id": self._id("R"), "field": field, "aim": rng.choice(D.RESEARCH_FIELDS[field]),
                                  "org": f"{rng.choice(D.NAME_PARTS[0])} {rng.choice(D.LAB_WORDS)}",
                                  "region": region, "started": s["day"], "stage": 0,
                                  "days_left": rng.randint(60, 540), "history": [[s["day"], D.STAGES[0]]],
                                  "status": "active", "ended": None})
            s["totals"]["research_started"] += 1
        keep = []
        for p in s["research"]:
            p["days_left"] -= 1
            if p["days_left"] > 0:
                keep.append(p)
                continue
            r = s["regions"][p["region"]]
            chance = min(0.95, D.STAGE_PASS[p["stage"]] * (1.0 + 0.1 * r["compilers"] / max(1, r["pop"])))
            if rng.random() < chance:
                p["stage"] += 1
                p["history"].append([s["day"], D.STAGES[p["stage"]]])
                if p["stage"] == len(D.STAGES) - 1:
                    p["status"], p["ended"] = "approved", s["day"]
                    s["totals"]["approved"] += 1
                    self._approved(p)
                    self._event(out, "research", f"{p['org']} in {p['region']}: its {p['field']} work on "
                                f"{p['aim']} reached approved use in the game world.", 4, p["region"], p["id"])
                    out.append(("research", dict(p)))
                    continue
                p["days_left"] = rng.randint(90, 720)
                keep.append(p)
                continue
            p["status"], p["ended"] = "failed", s["day"]
            s["totals"]["research_failed"] += 1
            if p["stage"] >= 4:
                self._event(out, "research", f"{p['org']}'s {p['field']} work on {p['aim']} failed at "
                            f"{D.STAGES[p['stage']]}. The results are kept.", 2, p["region"], p["id"])
            out.append(("research", dict(p)))
        s["research"] = keep

    def _approved(self, p: dict) -> None:
        s, t = self.s, self.s["tech"]
        if p["field"] == "medicine":
            s["health"] = max(0.75, s["health"] * 0.995)
        bump = {"pharmaceutical manufacturing": ("pharma and biotech", 0.01), "biotechnology":
                ("agriculture and food", 0.005), "materials": ("construction", 0.01), "energy": ("machines", 0.005),
                "medicine": ("pharma and biotech", 0.004)}[p["field"]]
        t[bump[0]] = min(D.TECH_CAP, t[bump[0]] + bump[1])

    # ---- the player's company and its self-improving production --------------------------------------------
    def _company(self, rng: random.Random, out: list) -> None:
        s, c = self.s, self.s["company"]
        made = 0.0
        for r in s["regions"].values():
            adoption = r["compilers"] / r["pop"] if r["pop"] else 0.0
            made += sum(r["cap"][x] * adoption * D.SECTORS[x][1] for x in D.GOODS) * r["price"]
        revenue = D.FEEDSTOCK_SHARE * made
        lines = lines_ready(c, s["day"])
        cost = c["rd_budget"] + lines * 50_000.0
        c["cash"] += revenue - cost
        c["revenue_total"] += revenue
        c["cost_total"] += cost
        for f in c["factories"]:
            if f["ready_day"] == s["day"] and f["ready_day"] > 0:
                self._event(out, "company", f"Your new factory in {f['region']} is running: {f['lines']} more "
                            "production lines.", 3, f["region"])

    def next_process(self, sector: str) -> str:
        known = self.s["company"]["knowledge"].get(sector, {})
        return min(D.PROCESSES, key=lambda p: (known.get(p, 0), D.PROCESSES.index(p)))

    def _improve(self, rng: random.Random, out: list) -> None:
        s, c = self.s, self.s["company"]
        slots = 1 + int(c["rd_budget"] // 20e6)
        while c["queue"] and len(s["projects"]) < slots:
            want = c["queue"].pop(0)
            self._start_project(rng, want["sector"], want.get("process") or self.next_process(want["sector"]), True)
        if c["self_evolution"] and len(s["projects"]) < slots:
            value = {x: sum(r["real"][x] for r in s["regions"].values()) * D.SECTORS[x][1] for x in D.GOODS}
            top = sorted(D.GOODS, key=lambda x: -value[x])[:5]
            sector = rng.choice(top)
            self._start_project(rng, sector, self.next_process(sector), False)
        keep = []
        speed = min(D.TECH_CAP, s["tech"]["robotics"])
        for p in s["projects"]:
            p["days_left"] -= 1
            if p["days_left"] > 0:
                keep.append(p)
                continue
            step = D.IMPROVEMENT_STEPS[p["step"]]
            if step == "validation":
                tries = c["attempts"].get(p["key"], 0)
                chance = min(0.9, 0.55 + 0.1 * math.tanh(c["rd_budget"] / 1e8) + 0.1 * tries)
                if rng.random() >= chance:
                    c["attempts"][p["key"]] = tries + 1
                    s["totals"]["failed_experiments"] += 1
                    out.append(("knowledge", {"id": p["id"], "day": s["day"], "sector": p["sector"],
                                              "process": p["process"], "level": p["level"], "gain": 0.0,
                                              "result": "failed", "note": "failed validation; kept so the next "
                                              "attempt starts from what was learned", "asked": p["asked"]}))
                    continue
            if p["step"] + 1 < len(D.IMPROVEMENT_STEPS):
                p["step"] += 1
                p["days_left"] = max(1, round(rng.randint(3, 20) / speed))
                keep.append(p)
                continue
            self._incorporate(rng, p, out)
        s["projects"] = keep

    def _start_project(self, rng: random.Random, sector: str, process: str, asked: bool) -> None:
        s = self.s
        level = s["company"]["knowledge"].get(sector, {}).get(process, 0) + 1
        key = f"{sector}:{process}:{level}"
        for p in s["projects"]:
            if p["key"] == key:  # already underway: a player's request joins it instead of starting a copy
                p["asked"] = p["asked"] or asked
                return
        s["projects"].append({"id": self._id("K"), "sector": sector, "process": process, "level": level,
                              "key": key, "step": 0, "days_left": rng.randint(3, 20), "started": s["day"],
                              "asked": asked})

    def _incorporate(self, rng: random.Random, p: dict, out: list) -> None:
        s, c = self.s, self.s["company"]
        gain = round(rng.uniform(0.005, 0.03) / p["level"], 5)
        c["knowledge"].setdefault(p["sector"], {})[p["process"]] = p["level"]
        s["tech"][p["sector"]] = min(D.TECH_CAP, s["tech"][p["sector"]] * (1.0 + gain * 0.5))
        if p["sector"] in ("machines", "robotics", "electronics"):
            c["unit_cost"] = max(5.0, c["unit_cost"] * (1.0 - gain * 0.5))
        if p["sector"] in ("machines", "robotics", "construction"):
            c["line_cost"] = max(20e6, c["line_cost"] * (1.0 - gain))
        s["totals"]["improvements"] += 1
        out.append(("knowledge", {"id": p["id"], "day": s["day"], "sector": p["sector"], "process": p["process"],
                                  "level": p["level"], "gain": gain, "result": "incorporated",
                                  "note": "validated in simulation and made part of standard production",
                                  "asked": p["asked"]}))
        if p["asked"] or gain >= 0.02:
            self._event(out, "compiler", f"The compiler improved {p['process']} for {p['sector']} (generation "
                        f"{p['level']}): {gain * 100:.1f}% better, now standard everywhere.", 3, "", p["id"])
