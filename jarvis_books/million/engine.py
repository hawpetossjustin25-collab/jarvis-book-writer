"""2 a Million: a business-plan researcher that never stops.

Each round does one thing: finds ways people really reached $1 million (the USA, Mexico, Hong Kong and anywhere
else), checks a way against sourced cases, writes a business plan into a free slot, or works a plan with
practice money. Each of the 3 money tiers has its own 8 plan slots (1-8, 9-16, 17-24) and its money goes only to
them, so each tier's results stand on their own (the leaderboard ranks them). The money follows real-world rules
so the results carry over to real money later:

- Tier 1: $5,000 at the start and each calendar month for 4 months ($20,000), then never again. Tier 2: $2,000
  every 2 weeks forever, and tier 3: $10,000 every 6 months forever, both from the end of tier 1.
- A buy or a sale only happens at a US-dollar price that is written on a page Jarvis read this round, a sale
  price only from a page of sold items, and every fee, shipping cost or tax is taken out (an amount or a percent
  that is on its page too).
- Nothing is instant: bought goods take at least 2 days to arrive, sale money at least 2 days to pay out.
- A plan that loses half its money in its first 30 days with money, or trades nothing in 45, is retired with what
  it taught, its cash goes back to its tier's pool and a new plan takes the slot. Reaching $1 million records the win and starts over.

Only ways with at least 3 sourced cases (on different websites) of people reaching $1 million go in the catalog,
and a way that needs something the owner doesn't have (no GED, no driver's license) is set aside.
No real money, account or order exists in this code."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from typing import Callable, Optional
from urllib.parse import urlsplit

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.llm.errors import LLMError
from jarvis_books.million.money import (GOAL_CENTS, GRANT_CENTS, GRANT_MONTHS, MILESTONES, TIER2_CENTS, TIER2_DAYS,
                                        TIER3_CENTS, add_months, cents, dollar_amounts, grants_due, month_of,
                                        on_page, per_unit_on_page, percent_on_page, tier2_at, tier2_due, tier3_at,
                                        tier3_due, usd)
from jarvis_books.million.store import SLOTS, TIERS, MillionStore, tier_of, tier_slots
from jarvis_books.research import _norm, _same, _same_url

log = logging.getLogger(__name__)

ALL_SLOTS = SLOTS * len(TIERS)
TIER_RULES = {1: f"{usd(GRANT_CENTS)} a month for {GRANT_MONTHS} months",
              2: f"{usd(TIER2_CENTS)} every {TIER2_DAYS // 7} weeks forever",
              3: f"{usd(TIER3_CENTS)} twice a year forever"}
TIER_PAYMENT = {1: GRANT_CENTS, 2: TIER2_CENTS, 3: TIER3_CENTS}
TIER_KIND = {1: "grant", 2: "grant2", 3: "grant3"}
PROVEN_CASES = 3  # sourced million-dollar cases, on different websites, before a way joins the catalog
MAX_CHECKS = 6  # a way checked this many times without enough cases stops being checked
PAGES = 3
SOURCE_CHARS = 2500
FINDINGS = 3  # the researcher's saved notes added to a round's pages
MIN_READY_DAYS = 2  # bought goods arrive at the earliest after this
MIN_PAYOUT_DAYS = 2  # sale money arrives at the earliest after this
MAX_QUANTITY = 1000
RETIRE_AFTER_DAYS = 30
RETIRE_BELOW = 0.5  # of the money a plan was given
IDLE_RETIRE_DAYS = 45
DAY = 86400.0
LESSONS = 20
TURNS = ("discover", "verify", "compare", "plan", "work")
# Comparing goods bought abroad and sold in the USA: shipped in, or one or two pieces carried back on a trip.
GOODS_START = (("crude oil", "ship"), ("gold", "ship"), ("gold", "carry"))
FIND_GOODS_EVERY = 4  # every 4th comparison round looks for more goods to compare
COMPARE_PAGES = 2  # pages read per search when pricing a good (2-3 searches a round)
MAX_GOOD_CHECKS = 4  # pricing attempts that fail before a good is dropped
REPRICE_DAYS = 7
CARRY_MAX = 2  # pieces a traveler brings back
MAX_MARKUP = 20  # a US price over 20x the buying price means the two prices aren't for the same thing
COUNTRIES = ("the USA", "Mexico", "Hong Kong", "Canada", "the United Kingdom", "Japan", "the Philippines",
             "anywhere in the world")
ANGLES = ("buying and reselling goods", "antiques and collectibles", "importing and wholesale",
          "buying an existing small business", "an online store", "a service business started with little money",
          "people who made a million more than once")
DEFAULT_PROFILE = {"limits": ["no GED or high school diploma", "no driver's license"],
                   "countries": ["USA", "Mexico", "Hong Kong", "anywhere"]}
# Justin's own ideas: they get the first plan slots, and are checked like any researched way.
OWNER_IDEAS = (("Buying oil in other countries and selling it in the USA",
                "Buy oil where it is cheaper abroad, import it and sell it in America for a profit."),
               ("Buying gold in other countries and selling it in the USA",
                "Buy gold where it is cheaper abroad, bring it in legally and sell it in America for a profit."))
US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "DC": "Washington, D.C.",
}
MAX_STATES = 8
# Words a way's "countries" may hold that aren't one country to research.
NOT_A_COUNTRY = ("anywhere", "worldwide", "global", "online", "international", "internet", "everywhere",
                 "all countries", "any country", "the world", "remote")
USA_NAMES = ("usa", "us", "u s", "u s a", "united states", "united states of america", "america")
# What a limit rules out: words in a way's needs that the owner can't meet.
LIMIT_WORDS = {
    ("driver", "driving"): ("driver", "driving", "cdl", "drive a", "drive your", "own car", "own a car",
                            "vehicle license"),
    ("ged", "diploma"): ("ged", "diploma", "degree", "college", "university", "graduate"),
}

STR = {"type": "STRING"}
INT = {"type": "INTEGER"}
BOOL = {"type": "BOOLEAN"}
STRS = {"type": "ARRAY", "items": STR}
STATES = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"state": STR, "why": STR, "source": INT},
                                     "required": ["state", "why", "source"]}}
WAYS_SCHEMA = {"type": "OBJECT", "properties": {"ways": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "name": STR, "summary": STR, "category": STR, "countries": STRS, "start_cost_usd": STR, "needs": STRS,
    "source": INT}, "required": ["name", "summary", "source"]}}}, "required": ["ways"]}
CASES_SCHEMA = {"type": "OBJECT", "properties": {
    "cases": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "who": STR, "what": STR, "amount_usd": STR, "reached_million": BOOL, "source": INT},
        "required": ["who", "what", "reached_million", "source"]}},
    "needs": STRS, "start_cost_usd": STR, "states": STATES}, "required": ["cases"]}
PLAN_SCHEMA = {"type": "OBJECT", "properties": {
    "title": STR, "summary": STR, "steps": STRS, "risks": STRS, "buy_search": STR, "sell_search": STR,
    "monthly_target_usd": STR, "states": STRS}, "required": ["title", "summary", "steps", "buy_search", "sell_search"]}
SOLD = re.compile(r"(?<!not )(?<!never )(?<!un)\bsold\b(?! out)", re.I)  # a sold price, not "not sold"
COST = {"type": "OBJECT", "properties": {"label": STR, "usd": STR, "per_unit": {"type": "BOOLEAN"}, "percent": STR,
                                         "source": INT},
        "required": ["label", "source"]}
GOODS_SCHEMA = {"type": "OBJECT", "properties": {"goods": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "name": STR, "mode": {"type": "STRING", "enum": ["ship", "carry"]}, "country": STR, "source": INT},
    "required": ["name", "mode", "source"]}}}, "required": ["goods"]}
PRICE_SCHEMA = {"type": "OBJECT", "properties": {
    "country": STR, "unit": STR, "quantity": INT, "buy_usd": STR, "buy_source": INT, "sell_usd": STR,
    "sell_source": INT, "import_costs": {"type": "ARRAY", "items": COST},
    "selling_costs": {"type": "ARRAY", "items": COST}, "needs": STRS, "states": STATES},
    "required": ["buy_usd", "sell_usd"]}
DECISION_SCHEMA = {"type": "OBJECT", "properties": {
    "action": {"type": "STRING", "enum": ["buy", "sell", "hold"]}, "why": STR,
    "item": STR, "quantity": INT, "unit_price_usd": STR, "price_source": INT, "ready_days": INT,
    "holding": INT, "sale_price_usd": STR, "sale_source": INT, "payout_days": INT,
    "costs": {"type": "ARRAY", "items": COST}}, "required": ["action", "why"]}

SYSTEM = ("You research how real people made $1,000,000 so a practice business can copy what works. Use only the "
          "numbered sources given; never invent people, prices or numbers. Money is in US dollars.")
DISCOVER = ("From these pages, list distinct ways of making $1 million that the pages describe with real people "
            "or businesses doing it. For each: a short name, how it works, a category, the countries it works in, "
            "the money needed to start (US dollars, as written on the page, or empty), what someone needs to do it "
            "(licenses, permits, schooling, a vehicle, a visa...), and the number of the source it's from.")
VERIFY = ("Way to check: {name}: {summary}\nFrom these pages, list the real people or businesses who did this way, "
          "what they did, the money they made (as written), whether the page says they reached $1 million or more, "
          "and the source number. Also list what someone needs to do it and the start-up money, from the pages, and "
          "the best US states to do it in (states): each state a page names, why it's good there (more buyers, "
          "lower taxes or costs, easier permits, a port...) and the source number.")
PLAN = ("Write a practical business plan for slot {slot} of {of} (tier {tier}: {rule}) using this way: {name}: "
        "{summary}\n"
        "Proven by {cases} sourced case(s):\n{evidence}\nMoney it starts with: {money}. "
        "It must work for someone with these limits: {limits}. Countries: {countries}.\n{lessons}"
        "Give a title, a summary, at least 3 concrete steps, the risks, the web search that finds things to buy at "
        "a good price (buy_search), the web search that finds what those things really sold for (sell_search), "
        "a realistic monthly profit target in US dollars, and the best US states to run it in (states), picked "
        "from these, found on real pages: {states}.{imports}")
WORK = ("You run practice business plan {slot}: {title}: {summary}\nSteps: {steps}\nCash: {cash}. Goods held:\n"
        "{holdings}\nRules: buy only at a US-dollar price written on one of the numbered pages; sell only goods "
        "marked READY, at a price from a page of SOLD items; list every fee, shipping cost and tax with its source "
        "(an amount or a percent written on that page; per_unit true when an amount is for each unit); goods take at least {ready} days to arrive and sale money "
        "{payout} days to pay out; never spend more than the cash. If no page gives a good deal, hold.\n{lessons}"
        "Decide one action: buy (item, quantity, unit_price_usd, price_source, ready_days, costs), sell (holding, "
        "sale_price_usd, sale_source, payout_days, costs) or hold, and say why.")


FIND_GOODS = ("From these pages, list goods people buy in other countries and sell in the USA for a profit. For each: "
              "the good (e.g. 'gold coins', 'Mexican vanilla'), the way: 'ship' (imported in a shipment) or 'carry' "
              "(one or two pieces a traveler brings back in luggage), the country to buy it in, and the source number.")
PRICE = ("Good: {name}, {how}. Country to buy in: {country}.\nFrom these pages find, as written on them: the price to "
         "buy it in that country in US dollars (buy_usd, buy_source), the price it sells for in the USA for the same "
         "unit (sell_usd, sell_source), the unit (e.g. 'per ounce', 'per barrel', 'each'), the quantity {qty}, "
         "import_costs for that quantity ({costs}) and selling_costs in the USA (fees), each an amount or a percent "
         "written on its page with its source (per_unit true when the amount is for each unit), and what someone needs to do it (permits, registrations, a "
         "passport...), and the best US states to sell it in (states): each state a page names, why (higher prices, "
         "more buyers, the port or airport it comes in through, lower sales tax) and the source number. Leave a "
         "price empty if no page gives it; never guess.")
SHIP_HOW = ("shipped into the USA", "the smallest real order or shipment",
            "shipping, customs duty, customs broker, insurance")
CARRY_HOW = ("carried back by a traveler on a trip", f"of pieces the traveler brings back (1 to {CARRY_MAX})",
             "the round-trip flight, lodging, and US customs duty above the duty-free allowance if a page states it")


def span(seconds: float) -> str:
    """A length of time in plain words: '3 months 12 days', '5 days 4 hours', '40 minutes'."""
    s = max(0, int(seconds))
    days, hours, minutes = s // 86400, s % 86400 // 3600, s % 3600 // 60
    parts = ([(days // 365, "year"), (days % 365 // 30, "month"), (days % 365 % 30, "day")] if days >= 30 else
             [(days, "day"), (hours, "hour")] if days else [(hours, "hour"), (minutes, "minute")])
    words = [f"{n} {unit}{'s' if n != 1 else ''}" for n, unit in parts if n]
    return " ".join(words[:2]) or "under a minute"


class Refused(Exception):
    """A trade that breaks the real-money rules."""


def _domain(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _clean(text, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def us_state(text) -> Optional[str]:
    """A US state's full name from its name or two-letter code; None for anything else."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().strip(".")
    if t.upper() in US_STATES:
        return US_STATES[t.upper()]
    low = t.lower().removeprefix("the state of ").removesuffix(" state")
    return next((name for name in US_STATES.values() if name.lower() == low), None)


def _states_out(states: list[dict]) -> list[dict]:
    return [{"state": s["state"], "why": s["why"], "source": s["url"]} for s in states]


def _strs(items, limit: int = 12) -> list[str]:
    return [s for s in (_clean(x, 200) for x in (items or [])[:limit]) if s]


class Million:
    def __init__(self, store: MillionStore, web, think: Callable[[str, str, dict, str], dict], researcher=None,
                 notify: Callable[[str], object] = lambda text: None, clock: Callable[[], float] = time.time):
        self.store, self.web, self.think, self.researcher = store, web, think, researcher
        self.notify, self.clock = notify, clock
        self._lock = threading.RLock()  # one round at a time (the clock's and one asked for by hand)
        self.problem = ""
        self.cloud_status: Callable[[], dict] = lambda: {"on": False}  # the GitHub copy (sync.py), set by Studio

    # ---- the owner's limits and wishes ---------------------------------------------------
    def profile(self) -> dict:
        return self.store.get("profile", DEFAULT_PROFILE)

    def set_profile(self, add_limit: str = "", remove_limit: str = "", countries: Optional[list[str]] = None) -> dict:
        p = self.profile()
        limits = list(p["limits"])
        if add_limit.strip() and not any(_same(add_limit, x) for x in limits):
            limits.append(_clean(add_limit, 120))
        if remove_limit.strip():
            keep = [x for x in limits if not (_same(remove_limit, x) or remove_limit.lower() in x.lower())]
            if len(keep) == len(limits):
                raise NotFound(f"no limit like '{remove_limit}'; the limits are: {'; '.join(limits)}")
            limits = keep
        p = {"limits": limits, "countries": _strs(countries) if countries else p["countries"]}
        self.store.put("profile", p)
        for way in self.store.ways():  # a changed limit can set ways aside or bring them back
            self._judge_needs(way)
        return p

    def learn(self, what: str) -> dict:
        """Something the owner wants studied: the next research rounds start from it."""
        what = _clean(what, 200)
        if not what:
            raise ValidationError("what should 2 a Million learn about?")
        focus = self.store.get("focus", [])
        if what not in focus:
            focus.append(what)
        self.store.put("focus", focus[-10:])
        if self.researcher is not None:
            try:
                self.researcher.add_topic(f"make $1 million: {what}"[:120], why="asked through 2 a Million",
                                          source="2 a Million")
            except Exception:
                log.exception("couldn't hand the subject to the researcher")
        return {"queued": what, "waiting": focus[-10:]}

    def add_idea(self, name: str, summary: str = "") -> dict:
        """The owner's own business idea: it gets a plan before researched ways do, and is checked like any way
        (real cases, real requirements, real prices), so a plan built on it says honestly what it would take."""
        name, summary = _clean(name, 120), _clean(summary, 800)
        if not name:
            raise ValidationError("what's the business idea?")
        way = next((w for w in self.store.ways() if _norm(w["name"]) == _norm(name)), None)
        if way is None:
            way = self.store.add_way(name, summary or name, "your idea", [], 0, [], owner=True)
        else:
            way = self.store.update_way(way["id"], owner=1, **({"summary": summary} if summary else {}))
        self.learn(name)
        return {"idea": way["name"], "status": way["status"],
                "note": "it gets a plan in each tier before researched ways, and its cases and requirements "
                        "are checked like any other way"}

    def blocked_by(self, needs: list[str]) -> str:
        """The owner's limit a way's needs break, or ''."""
        text = " ".join(needs).lower()
        for limit in self.profile()["limits"]:
            low = limit.lower()
            for keys, words in LIMIT_WORDS.items():
                if any(k in low for k in keys) and any(w in text for w in words):
                    return limit
            if not any(k in low for keys in LIMIT_WORDS for k in keys) and any(_same(limit, n) for n in needs):
                return limit
        return ""

    def _judge_needs(self, way: dict) -> dict:
        limit = self.blocked_by(way["needs"])
        if limit and way["status"] != "blocked":
            return self.store.update_way(way["id"], status="blocked", blocked_why=f"needs what you don't have: {limit}")
        if not limit and way["status"] == "blocked":
            return self.store.update_way(way["id"], blocked_why="",
                                         status="proven" if way["cases"] >= PROVEN_CASES else "candidate")
        return way

    # ---- the run and its money -------------------------------------------------------------
    def run(self) -> int:
        return int(self.store.get("run", 1))

    def started_at(self) -> Optional[float]:
        return self.store.get("run_started")

    def _ensure_started(self, now: float) -> None:
        if self.started_at() is None:
            self.store.put("run", self.run())
            self.store.put("run_started", now)
            if not self.store.get("ideas_added"):
                for name, summary in OWNER_IDEAS:
                    self.add_idea(name, summary)
                for name, mode in GOODS_START:
                    self.store.add_good(name, mode, "your idea")
                self.store.put("ideas_added", True)
            if self.researcher is not None:
                try:
                    self.researcher.add_topic("ways people made their first $1 million", kind="project",
                                              why="2 a Million studies how people reach $1 million",
                                              source="2 a Million")
                except Exception:
                    log.exception("couldn't hand 2 a Million's subject to the researcher")

    def _grant(self, now: float) -> list[str]:
        run, news = self.run(), []
        with self.store.db.transaction() as conn:
            given = self.store.grants(run)
            for k in range(given, min(grants_due(self.started_at(), now), GRANT_MONTHS)):
                self.store.record(conn, run, "grant", None, GRANT_CENTS,
                                  f"tier 1 seed money for month {k + 1} of {GRANT_MONTHS}", tier=1)
                news.append(f"Seed money for month {k + 1} of {GRANT_MONTHS}: {usd(GRANT_CENTS)}." +
                            (f" That's the last of tier 1; tier 2 ({usd(TIER2_CENTS)} every {TIER2_DAYS // 7} weeks, "
                             f"forever) and tier 3 ({usd(TIER3_CENTS)} twice a year, forever) start "
                             f"{datetime.fromtimestamp(tier2_at(self.started_at(), 0)):%b %d, %Y}."
                             if k + 1 == GRANT_MONTHS else ""))
            paid = self.store.grants(run, "grant2")
            due = tier2_due(self.started_at(), now)
            for k in range(paid, due):
                self.store.record(conn, run, "grant2", None, TIER2_CENTS,
                                  f"tier 2 money #{k + 1} ({usd(TIER2_CENTS)} every {TIER2_DAYS // 7} weeks)", tier=2)
            if due > paid:  # after a long sleep, the payments missed are made at once and told in one message
                news.append(f"Tier 2 money: {usd(TIER2_CENTS * (due - paid))}"
                            + (f" ({due - paid} payments)" if due - paid > 1 else "")
                            + f". Next {usd(TIER2_CENTS)} on {datetime.fromtimestamp(tier2_at(self.started_at(), due)):%b %d}.")
            paid = self.store.grants(run, "grant3")
            due = tier3_due(self.started_at(), now)
            for k in range(paid, due):
                self.store.record(conn, run, "grant3", None, TIER3_CENTS,
                                  f"tier 3 money #{k + 1} ({usd(TIER3_CENTS)} twice a year)", tier=3)
            if due > paid:
                news.append(f"Tier 3 money: {usd(TIER3_CENTS * (due - paid))}"
                            + (f" ({due - paid} payments)" if due - paid > 1 else "")
                            + f". Next {usd(TIER3_CENTS)} on "
                              f"{datetime.fromtimestamp(tier3_at(self.started_at(), due)):%b %d, %Y}.")
        return news

    def _plan_value(self, plan: dict) -> int:
        run = plan["run"]
        value = self.store.cash(run, plan["id"])
        for h in self.store.holdings(plan["id"]):
            if h["sold_at"] is None:
                value += h["quantity"] * h["unit_cents"] + h["costs_cents"]
            elif not h["paid"]:
                value += h["sale_cents"] - h["sale_costs_cents"]
        return value

    def total(self, run: Optional[int] = None) -> int:
        """All the run's practice money: cash, goods at what they cost, and sales not paid out yet."""
        run = self.run() if run is None else run
        cash = int(self.store.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=?", (run,))[0])
        held = self.store.db.query_one(
            "SELECT COALESCE(SUM(CASE WHEN h.sold_at IS NULL THEN h.quantity*h.unit_cents+h.costs_cents "
            "WHEN h.paid=0 THEN h.sale_cents-h.sale_costs_cents ELSE 0 END),0) FROM holdings h JOIN plans p "
            "ON p.id=h.plan_id WHERE p.run=?", (run,))[0]
        return cash + int(held)

    def tier_value(self, tier: int, run: Optional[int] = None) -> int:
        """A tier's practice money: its cash (pool and plans) plus its plans' goods and unpaid sales."""
        run = self.run() if run is None else run
        held = sum(self._plan_value(p) - self.store.cash(run, p["id"])
                   for p in self.store.plans(run, status=None, tier=tier))
        return self.store.tier_cash(run, tier) + held

    def tier_start(self, tier: int) -> Optional[float]:
        started = self.started_at()
        if started is None:
            return None
        return {1: started, 2: tier2_at(started, 0), 3: tier3_at(started, 0)}[tier]

    def _share_pool(self) -> None:
        """Each tier's money is shared only among its own 8 slots: a plan gets topped up to an equal share and the
        shares of empty slots wait in the tier's pool for the plans that will fill them."""
        run = self.run()
        for tier in TIERS:
            plans = self.store.plans(run, tier=tier)
            pool = self.store.cash(run, None, tier)
            if not plans or pool <= 0:
                continue
            given = {p["id"]: max(0, self.store.given(run, p["id"])) for p in plans}
            share = (pool + sum(given.values())) // SLOTS
            with self.store.db.transaction() as conn:
                for p in plans:
                    top = min(share - given[p["id"]], pool)
                    if top > 0:
                        self.store.record(conn, run, "allocate", None, -top, f"to plan {p['slot']}", tier=tier)
                        self.store.record(conn, run, "allocate", p["id"], top, f"tier {tier} share of the money")
                        pool -= top

    def _payouts(self, now: float) -> list[str]:
        news = []
        for h in self.store.unpaid_due(self.run(), now):
            net = h["sale_cents"] - h["sale_costs_cents"]
            paid_for = h["quantity"] * h["unit_cents"] + h["costs_cents"]
            with self.store.db.transaction() as conn:
                conn.execute("UPDATE holdings SET paid=1 WHERE id=? AND paid=0", (h["id"],))
                self.store.record(conn, self.run(), "payout", h["plan_id"], net, f"sale of {h['item']} paid out",
                                  h["sell_url"])
            plan = self.store.plan(h["plan_id"])
            news.append(f"Plan {plan['slot']} ({plan['title']}): {h['quantity']} x {h['item']} paid out "
                        f"{usd(net)} after fees; {'profit' if net >= paid_for else 'loss'} {usd(abs(net - paid_for))}.")
        return news

    def _retire_weak(self, now: float) -> list[str]:
        news, run = [], self.run()
        for p in self.store.plans(run):
            funded = self.store.funded_at(p["id"])
            if funded is None or now - funded < RETIRE_AFTER_DAYS * DAY:
                continue  # judged only once its tier has given it money to work with, and given it time
            if any(h["sold_at"] is None or not h["paid"] for h in self.store.holdings(p["id"])):
                continue  # goods still out or money still coming: let them finish first
            value, given = self._plan_value(p), self.store.given(run, p["id"])
            why = ""
            if given > 0 and value < given * RETIRE_BELOW:
                why = f"it lost more than half its money ({usd(value)} left of {usd(given)})"
            elif now - max(p["last_trade"] or 0, funded) > IDLE_RETIRE_DAYS * DAY:
                why = f"it found no deal it could prove in {IDLE_RETIRE_DAYS} days"
            if not why:
                continue
            cash = self.store.cash(run, p["id"])
            with self.store.db.transaction() as conn:
                if cash:
                    self.store.record(conn, run, "return", p["id"], -cash, "plan retired")
                    self.store.record(conn, run, "return", None, cash, f"back from plan {p['slot']}",
                                      tier=tier_of(p["slot"]))
            self.store.retire_plan(p["id"], why)
            lessons = self.store.get("lessons", [])
            way = self.store.way(p["way_id"])["name"] if p["way_id"] else "no way"
            lessons.append(f"'{p['title']}' ({way}) was retired because {why}; it was given {usd(given)} and ended "
                           f"with {usd(value)}.")
            self.store.put("lessons", lessons[-LESSONS:])
            news.append(f"Plan {p['slot']} '{p['title']}' retired: {why}. A new plan will take slot {p['slot']}.")
        return news

    def _milestones(self) -> list[str]:
        run, total = self.run(), self.total()
        hit = self.store.get(f"milestones.{run}", [])
        news = [f"Run {run} reached {usd(m)} of practice money." for m in MILESTONES if total >= m and m not in hit]
        if news:
            self.store.put(f"milestones.{run}", sorted(set(hit) | {m for m in MILESTONES if total >= m}))
        for tier in TIERS:
            value, key = self.tier_value(tier, run), f"milestones.{run}.tier{tier}"
            hit = self.store.get(key, [])
            reached = [m for m in MILESTONES if value >= m and m not in hit]
            if reached:
                news.append(f"Tier {tier} ({TIER_RULES[tier]}) reached {usd(max(reached))} on its own.")
                self.store.put(key, sorted(set(hit) | set(reached)))
        return news

    def _check_win(self, now: float) -> list[str]:
        """Cash of $1 million (not goods still waiting to sell) finishes the run; then it starts over."""
        run = self.run()
        cash = int(self.store.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=?", (run,))[0])
        if cash < GOAL_CENTS:
            return []
        plans = self.store.plans(run)
        best = sorted(plans, key=lambda p: -self._plan_value(p))[:3]
        months = month_of(self.started_at(), now)
        wins = self.store.get("wins", [])
        wins.append({"run": run, "months": months, "cash_cents": cash, "at": now,
                     "best": [{"title": p["title"], "value_cents": self._plan_value(p)} for p in best]})
        self.store.put("wins", wins)
        for p in plans:
            self.store.retire_plan(p["id"], f"run {run} reached $1 million")
        self.store.put("run", run + 1)
        self.store.put("run_started", now)
        return [f"Run {run} reached {usd(cash)} in {months} month(s)! Best plans: " +
                "; ".join(p["title"] for p in best) + f". Starting over with run {run + 1} and the same rules."]

    # ---- one round ---------------------------------------------------------------------------
    def tick(self) -> dict:
        with self._lock:
            now = self.clock()
            self._ensure_started(now)
            news = self._grant(now) + self._payouts(now) + self._retire_weak(now)
            self._share_pool()
            kind = self._next_kind(now)
            try:
                result = getattr(self, f"_{kind}")()
            except LLMError:
                raise
            except Exception as exc:
                log.exception("2 a Million %s round failed", kind)
                result = self.store.log_round(kind, False, f"Round failed: {exc}")
            news += result.pop("news", [])
            self._share_pool()
            news += self._milestones() + self._check_win(now)
            news += self._daily(now)
            for text in news:
                self._tell(text)
            return {**result, "news": news}

    def _tell(self, text: str) -> None:
        try:
            self.notify("2 a Million: " + text)
        except Exception:
            log.exception("couldn't send a 2 a Million update")

    def _next_kind(self, now: float) -> str:
        turn = int(self.store.get("turn", 0))
        for step in range(len(TURNS)):
            kind = TURNS[(turn + step) % len(TURNS)]
            if (kind in ("discover", "compare") or (kind == "verify" and self._due_way(now)) or
                    (kind == "plan" and self._slot_and_way()[0]) or
                    (kind == "work" and self._workable())):
                self.store.put("turn", (turn + step + 1) % len(TURNS))
                return kind
        return "discover"

    # ---- reading the web -----------------------------------------------------------------------
    def _pages(self, query: str, pages: int = PAGES, notes: bool = True) -> list[dict]:
        found = self.web.research(query, pages=pages, max_chars=SOURCE_CHARS)
        pages = [{"title": _clean(s.get("title"), 200), "url": s["url"], "text": s.get("text", "")[:SOURCE_CHARS]}
                 for s in found.get("sources", []) if s.get("url")]
        if self.researcher is not None and notes:
            seen = {_same_url(p["url"]) for p in pages}
            try:
                notes = self.researcher.search_findings(query, limit=FINDINGS)
            except Exception:
                log.exception("couldn't read the researcher's notes")
                notes = []
            for f in notes:  # pages the researcher already read and summed up
                if f.get("url") and _same_url(f["url"]) not in seen:
                    seen.add(_same_url(f["url"]))
                    pages.append({"title": _clean(f.get("title"), 200), "url": f["url"],
                                  "text": f"(researcher's note) {f.get('summary', '')}"[:SOURCE_CHARS]})
        if not pages:
            self.problem = found.get("note", "") or "no page could be read"
        return pages

    @staticmethod
    def _numbered(pages: list[dict]) -> str:
        return "\n\n".join(f"[{i}] {p['title']} - {p['url']}\n{p['text']}" for i, p in enumerate(pages, 1))

    @staticmethod
    def _page(pages: list[dict], number) -> dict:
        try:
            n = int(number)
        except (TypeError, ValueError):
            raise Refused("no source number was given")
        if not 1 <= n <= len(pages):
            raise Refused(f"source {n} isn't one of the {len(pages)} pages read")
        return pages[n - 1]

    def _ask(self, instruction: str, pages: list[dict], schema: dict, purpose: str) -> dict:
        return self.think(SYSTEM, f"{instruction}\n\nSources:\n{self._numbered(pages)}", schema, purpose) or {}

    def _lessons(self) -> str:
        lessons = self.store.get("lessons", [])[-5:]
        refused = [r["summary"] for r in self.store.rounds(limit=5, ok=False)]
        out = ""
        if lessons:
            out += "Lessons from retired plans:\n- " + "\n- ".join(lessons) + "\n"
        if refused:
            out += "Recent refused moves (don't repeat them):\n- " + "\n- ".join(refused) + "\n"
        return out

    # ---- discover ------------------------------------------------------------------------------
    def _discover(self) -> dict:
        focus = self.store.get("focus", [])
        if focus:
            subject = focus.pop(0)
            self.store.put("focus", focus)
            undo = lambda: self.store.put("focus", [subject] + self.store.get("focus", []))  # noqa: E731
            query = f"how people made $1 million {subject} real examples"
        elif self.store.get("country_queue", []):
            queue = self.store.get("country_queue", [])
            before = [list(q) for q in queue]
            undo = lambda: self.store.put("country_queue", before)  # noqa: E731
            country, i = queue[0]
            subject = f"{ANGLES[i]} in {country}"
            queue = ([[country, i + 1]] if i + 1 < len(ANGLES) else []) + queue[1:]
            self.store.put("country_queue", queue)
            query = f"how people made $1 million {subject} real examples"
        else:
            n, places = int(self.store.get("angle", 0)), self.countries()
            self.store.put("angle", n + 1)
            undo = lambda: self.store.put("angle", n)  # noqa: E731
            subject = f"{ANGLES[(n // len(places)) % len(ANGLES)]} in {places[n % len(places)]}"
            query = f"how people made $1 million {subject} real examples"
        pages = self._pages(query)
        if not pages:
            return self.store.log_round("discover", False, f"Searched '{query}': {self.problem}")
        try:
            data = self._ask(DISCOVER, pages, WAYS_SCHEMA, "million discover")
        except LLMError:
            undo()  # a round the brain couldn't answer (Ergo throttled) keeps its request for the next round
            raise
        added, more, places = [], 0, []
        known = self.store.ways()
        for w in (data.get("ways") or [])[:8]:
            name = _clean(w.get("name"), 120)
            try:
                page = self._page(pages, w.get("source"))
            except Refused:
                continue
            if not name:
                continue
            same = next((k for k in known if _same(k["name"], name)), None)
            if same is not None:
                more += self.store.add_evidence(same["id"], "source", page["url"], page["title"],
                                                detail=_clean(w.get("summary"), 500))
                continue
            needs = _strs(w.get("needs"))
            limit = self.blocked_by(needs)
            way = self.store.add_way(name, _clean(w.get("summary"), 600), _clean(w.get("category"), 60),
                                     _strs(w.get("countries"), 8), cents(w.get("start_cost_usd")) or 0, needs,
                                     status="blocked" if limit else "candidate",
                                     blocked_why=f"needs what you don't have: {limit}" if limit else "")
            self.store.add_evidence(way["id"], "source", page["url"], page["title"], detail=way["summary"])
            known.append(way)
            added.append(way)
            places += [c for c in way["countries"] if self._new_country(c, page, way["name"])]
        summary = (f"Studied {subject}: {len(pages)} page(s), {len(added)} new way(s)"
                   + (f" ({', '.join(w['name'] for w in added)})" if added else "")
                   + (f", {more} more source(s) for ways already known" if more else "") + ".")
        news = [f"New country for making a million: {c}. 2 a Million will now look for more ways there and "
                f"catalog them." for c in places]
        return {**self.store.log_round("discover", True, summary), "ways": [w["name"] for w in added], "news": news}

    # ---- countries -----------------------------------------------------------------------------
    def countries(self) -> list[str]:
        """Every country researched: the starting list, then the ones found on pages, in the order found."""
        return list(COUNTRIES) + [c["country"] for c in self.store.get("countries_found", [])]

    @staticmethod
    def _country_key(text: str) -> str:
        t = re.sub(r"[^a-z ]+", " ", str(text or "").lower())
        return re.sub(r"\s+", " ", t).strip().removeprefix("the ")

    def _new_country(self, text: str, page: dict, way_name: str) -> bool:
        """A country a newly found way works in joins the research list when it is new, really one country
        (not 'online', not a US state) and the page the way came from names it. Its own discovery rounds come
        next: one for each angle."""
        name = _clean(text, 40).strip().strip(".")
        key = self._country_key(name)
        if not key or len(key.split()) > 4 or key in USA_NAMES or us_state(name) or \
                any(w in key for w in NOT_A_COUNTRY):
            return False
        if key in {self._country_key(c) for c in self.countries()}:
            return False
        if not re.search(rf"\b{re.escape(key)}\b", self._country_key(page["text"])):
            return False
        found = self.store.get("countries_found", [])
        found.append({"country": name, "way": way_name, "url": page["url"], "at": self.clock()})
        self.store.put("countries_found", found)
        queue = self.store.get("country_queue", [])
        queue.append([name, 0])
        self.store.put("country_queue", queue)
        return True

    # ---- verify --------------------------------------------------------------------------------
    def _due_way(self, now: float) -> Optional[dict]:
        due = [w for w in self.store.ways(("candidate",)) if w["checks"] < MAX_CHECKS and
               (w["checked_at"] is None or now - w["checked_at"] >= DAY)]
        return min(due, key=lambda w: (not w["owner"], w["checks"], -w["cases"], w["id"])) if due else None

    def _verify(self) -> dict:
        way = self._due_way(self.clock())
        if way is None:
            return self.store.log_round("verify", True, "No way is waiting to be checked.")
        query = f"{way['name']} made a million dollars real people who did it"
        pages = self._pages(query)
        if not pages:
            self.store.update_way(way["id"], checked_at=self.clock())
            return self.store.log_round("verify", False, f"Couldn't check '{way['name']}': {self.problem}")
        data = self._ask(VERIFY.format(name=way["name"], summary=way["summary"]), pages, CASES_SCHEMA,
                         "million verify")
        new = 0
        for c in (data.get("cases") or [])[:10]:
            try:
                page = self._page(pages, c.get("source"))
            except Refused:
                continue
            who = _clean(c.get("who"), 120)
            if not who:
                continue
            amount = cents(c.get("amount_usd")) or 0
            # A million is only counted when the page itself says so: the word, or a dollar amount that big.
            says = "million" in page["text"].lower() or any(a >= GOAL_CENTS for a in dollar_amounts(page["text"]))
            new += self.store.add_evidence(way["id"], "case", page["url"], page["title"], who=who,
                                           detail=_clean(c.get("what"), 500), amount_cents=amount,
                                           reached_million=bool(c.get("reached_million")) and says)
        needs = way["needs"] + [n for n in _strs(data.get("needs")) if not any(_same(n, x) for x in way["needs"])]
        cases = len({_domain(e["url"]) for e in self.store.evidence(way["id"], "case") if e["reached_million"]})
        start = way["start_cost_cents"] or cents(data.get("start_cost_usd")) or 0
        way = self.store.update_way(way["id"], needs=needs[:12], cases=cases, checks=way["checks"] + 1,
                                    checked_at=self.clock(), start_cost_cents=start,
                                    states=self._states(data.get("states"), pages, way["states"]),
                                    status="proven" if cases >= PROVEN_CASES else "candidate")
        way = self._judge_needs(way)
        news = []
        if way["status"] == "proven":
            news.append(f"New in the catalog: '{way['name']}', proven by {cases} sourced cases of people reaching "
                        f"$1 million.")
        elif way["status"] == "blocked":
            news.append(f"Set aside '{way['name']}': it {way['blocked_why']}.")
        summary = (f"Checked '{way['name']}': {new} new case(s), {cases} reached $1 million on different websites"
                   f" ({PROVEN_CASES} needed). Now {way['status']}.")
        return {**self.store.log_round("verify", True, summary), "news": news}

    # ---- comparing goods bought abroad and sold in the USA --------------------------------------
    def _due_good(self, now: float) -> Optional[dict]:
        due = [g for g in self.store.goods() if (g["status"] == "waiting" and g["checks"] < MAX_GOOD_CHECKS) or
               (g["status"] == "priced" and now - (g["checked_at"] or 0) >= REPRICE_DAYS * DAY)]
        return min(due, key=lambda g: (g["status"] == "priced", g["checks"], g["id"])) if due else None

    def _compare(self) -> dict:
        n = int(self.store.get("compares", 0)) + 1
        self.store.put("compares", n)
        good = self._due_good(self.clock())
        if good is None or n % FIND_GOODS_EVERY == 0:
            return self._find_goods(n)
        return self._price_good(good)

    def _find_goods(self, n: int) -> dict:
        abroad = [c for c in self.countries() if self._country_key(c) not in USA_NAMES]
        country = abroad[(n // FIND_GOODS_EVERY) % len(abroad)]
        query = (f"most profitable products to buy in {country} and sell in the USA" if n % 2 else
                 f"what to buy in {country} to bring back and resell in the USA for profit")
        pages = self._pages(query)
        if not pages:
            return self.store.log_round("compare", False, f"Couldn't look for goods to compare: {self.problem}")
        data = self._ask(FIND_GOODS, pages, GOODS_SCHEMA, "million goods")
        added = []
        for g in (data.get("goods") or [])[:12]:
            name, mode = _clean(g.get("name"), 120).lower(), g.get("mode")
            if not name or mode not in ("ship", "carry"):
                continue
            try:
                page = self._page(pages, g.get("source"))
            except Refused:
                continue
            if self.store.add_good(name, mode, page["url"]):
                self.store.update_good(self._good_id(name, mode), country=_clean(g.get("country"), 80))
                added.append(f"{name} ({'carried back' if mode == 'carry' else 'shipped'})")
        return self.store.log_round("compare", True, f"Looked for goods to buy in {country}: " +
                                    (", ".join(added) if added else "nothing new") + ".")

    def _good_id(self, name: str, mode: str) -> int:
        return int(self.store.db.query_one("SELECT id FROM goods WHERE name=? AND mode=?", (name, mode))[0])

    def _price_good(self, good: dict) -> dict:
        how, qty_text, costs_text = CARRY_HOW if good["mode"] == "carry" else SHIP_HOW
        country = good["country"] or "another country"
        queries = [f"{good['name']} price to buy in {country} US dollars",
                   f"{good['name']} price in the USA sold"]
        if good["mode"] == "carry":
            queries.append(f"round trip flight from the USA to {country} price")
        queries.append(f"best US states to sell {good['name']}")
        pages = []
        for i, q in enumerate(queries):
            pages += self._pages(q, pages=COMPARE_PAGES, notes=i == 0)
        if not pages:
            return self.store.log_round("compare", False, f"Couldn't price {good['name']}: {self.problem}")
        data = self._ask(PRICE.format(name=good["name"], how=how, country=country, qty=qty_text, costs=costs_text),
                         pages, PRICE_SCHEMA, "million price")
        label = f"{good['name']} ({'carried back' if good['mode'] == 'carry' else 'shipped'})"
        try:
            priced = self._check_price(good, data, pages)
        except Refused as exc:
            checks = good["checks"] + 1
            failed = checks >= MAX_GOOD_CHECKS and good["status"] != "priced"
            self.store.update_good(good["id"], checks=checks, checked_at=self.clock(), note=str(exc),
                                   **({"status": "failed"} if failed else {}))
            return self.store.log_round("compare", False, f"Couldn't price {label}: {exc}.")
        before = self._best_good()
        limit = self.blocked_by(priced["needs"])
        good = self.store.update_good(good["id"], checks=good["checks"] + 1, checked_at=self.clock(),
                                      status="blocked" if limit else "priced",
                                      note=f"needs what you don't have: {limit}" if limit else "", **priced)
        summary = (f"Priced {label}: buy {usd(good['buy_cents'])} {good['unit']} in {good['country'] or country}, "
                   f"sells for {usd(good['sell_cents'])} in the USA; {good['quantity']} after "
                   f"{usd(good['costs_cents'])} in costs makes {usd(good['profit_cents'])} "
                   f"({good['margin'] * 100:.1f}%).")
        news = []
        best = self._best_good()
        if limit:
            news.append(f"Set aside {label}: it needs what you don't have: {limit}.")
        elif best and best["id"] == good["id"] and (before is None or before["id"] != good["id"]):
            news.append(f"Most profitable import so far: {summary}")
        return {**self.store.log_round("compare", True, summary), "news": news}

    def _check_price(self, good: dict, data: dict, pages: list[dict]) -> dict:
        buy, sell = cents(data.get("buy_usd")), cents(data.get("sell_usd"))
        if not buy or not sell:
            raise Refused("no page gave both prices")
        buy_page, sell_page = self._page(pages, data.get("buy_source")), self._page(pages, data.get("sell_source"))
        if not on_page(buy_page["text"], buy):
            raise Refused(f"the buying price {usd(buy)} isn't written on source {data.get('buy_source')}")
        if not on_page(sell_page["text"], sell):
            raise Refused(f"the US price {usd(sell)} isn't written on source {data.get('sell_source')}")
        if sell > buy * MAX_MARKUP:
            raise Refused("the two prices aren't for the same amount of the good")
        qty = data.get("quantity")
        top = CARRY_MAX if good["mode"] == "carry" else MAX_QUANTITY * 1000
        if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= top:
            raise Refused(f"the quantity must be 1 to {top}")
        bring = self._costs(data.get("import_costs"), pages, qty * buy, qty)
        if not bring:
            raise Refused("bringing it into the USA has costs (shipping, duty or the trip) and none were sourced")
        if good["mode"] == "carry" and not any(re.search(r"flight|airfare|air fare|plane", c["label"], re.I)
                                               for c in bring):
            raise Refused("a trip needs a real flight price")
        selling = self._costs(data.get("selling_costs"), pages, qty * sell, qty)
        costs = [{**c, "side": "bring"} for c in bring] + [{**c, "side": "sell"} for c in selling]
        spent = qty * buy + sum(c["cents"] for c in bring)
        profit = qty * sell - spent - sum(c["cents"] for c in selling)
        return {"country": _clean(data.get("country"), 80) or good["country"], "unit": _clean(data.get("unit"), 40),
                "quantity": qty, "buy_cents": buy, "buy_url": buy_page["url"], "sell_cents": sell,
                "sell_url": sell_page["url"], "costs": costs, "costs_cents": sum(c["cents"] for c in costs),
                "profit_cents": profit, "margin": round(profit / spent, 4) if spent else 0.0,
                "needs": _strs(data.get("needs"))[:12], "states": self._states(data.get("states"), pages, [])}

    @staticmethod
    def _states(items, pages: list[dict], known: list[dict]) -> list[dict]:
        """The best US states the model named, kept only when the state is real and its numbered page names it.
        New ones join the ones already known, up to MAX_STATES."""
        out = list(known)
        for item in (items if isinstance(items, list) else [])[:MAX_STATES * 2]:
            if not isinstance(item, dict):
                continue
            name = us_state(item.get("state"))
            if not name or any(s["state"] == name for s in out):
                continue
            try:
                page = Million._page(pages, item.get("source"))
            except Refused:
                continue
            words = name.split(",")[0].lower()
            if not re.search(rf"\b{re.escape(words)}\b", page["text"].lower()):
                continue
            out.append({"state": name, "why": _clean(item.get("why"), 200), "url": page["url"]})
        return out[:MAX_STATES]

    def _best_good(self) -> Optional[dict]:
        priced = [g for g in self.store.goods("priced") if g["profit_cents"] > 0]
        return priced[0] if priced else None

    def _imports_text(self) -> str:
        top = [g for g in self.store.goods("priced") if g["profit_cents"] > 0][:5]
        if not top:
            return ""
        return ("\nMost profitable goods bought abroad and sold in the USA so far (real prices): " +
                "; ".join(f"{g['name']} ({'carried back' if g['mode'] == 'carry' else 'shipped'}) "
                          f"{g['margin'] * 100:.0f}% profit" for g in top) + ".")

    def imports(self, query: str = "") -> dict:
        """The goods compared, most profitable first, each with its prices, costs and sources."""
        q = query.strip().lower()
        seed = GRANT_CENTS * GRANT_MONTHS

        def row(g):
            start = g["quantity"] * g["buy_cents"] + sum(c["cents"] for c in g["costs"] if c.get("side") == "bring")
            return {"good": g["name"], "way": "you carry 1-2 back on a trip" if g["mode"] == "carry" else "shipped in",
                    "country": g["country"], "unit": g["unit"], "quantity": g["quantity"],
                    "buy": usd(g["buy_cents"]), "bought_at": g["buy_url"], "sells_for": usd(g["sell_cents"]),
                    "sold_at": g["sell_url"], "profit": usd(g["profit_cents"]),
                    "profit_percent": round(g["margin"] * 100, 1), "money_needed": usd(start),
                    "fits_the_seed_money": start <= seed, "needs": g["needs"],
                    "best_states": _states_out(g["states"]),
                    "costs": [{"what": c["label"], "amount": usd(c["cents"]), "source": c["url"]} for c in g["costs"]]}
        goods = [g for g in self.store.goods() if not q or q in g["name"]]
        return {"ranked": [row(g) for g in goods if g["status"] == "priced"][:30],
                "waiting": [g["name"] + (" (carried back)" if g["mode"] == "carry" else "")
                            for g in goods if g["status"] == "waiting"][:30],
                "dropped": [{"good": g["name"], "why": g["note"]} for g in goods
                            if g["status"] in ("failed", "blocked")][:30],
                "rule": "prices, costs and duties only from pages Jarvis read; profit after every cost"}

    # ---- plans ---------------------------------------------------------------------------------
    def _free_slot(self) -> Optional[int]:
        """The first empty slot: tier 1's fill first, then tier 2's and tier 3's (planned before their money comes)."""
        used = {p["slot"] for p in self.store.plans(self.run())}
        return next((s for s in range(1, ALL_SLOTS + 1) if s not in used), None)

    def _usable_way(self, tier: Optional[int] = None) -> Optional[dict]:
        """The best way a tier isn't running yet. Each tier picks on its own, so the same way can run in all 3."""
        run = self.run()
        if tier is None:
            slot = self._free_slot()
            tier = tier_of(slot) if slot else 1
        active = {p["way_id"] for p in self.store.plans(run, tier=tier)}
        tried = [p["way_id"] for p in self.store.plans(run, status="retired", tier=tier)]
        ways = [w for w in self.store.ways(("proven", "candidate"))
                if w["id"] not in active and tried.count(w["id"]) < 2]
        return min(ways, key=lambda w: (not w["owner"], w["status"] != "proven", -w["cases"], w["start_cost_cents"],
                                        w["id"])) \
            if ways else None

    def _slot_and_way(self) -> tuple[Optional[int], Optional[dict]]:
        """The first empty slot in a tier that has a way to plan; a tier with nothing left to try doesn't hold up
        the others."""
        used = {p["slot"] for p in self.store.plans(self.run())}
        for tier in TIERS:
            slot = next((s for s in tier_slots(tier) if s not in used), None)
            way = self._usable_way(tier) if slot else None
            if way:
                return slot, way
        return None, None

    def _plan(self) -> dict:
        slot, way = self._slot_and_way()
        if slot is None or way is None:
            return self.store.log_round("plan", True, "No slot is free, or no way is ready for a plan.")
        cases = [e for e in self.store.evidence(way["id"], "case") if e["reached_million"]]
        evidence = "\n".join(f"- {e['who']}: {e['detail']} ({e['url']})" for e in cases[:8]) or "- none yet"
        run, profile = self.run(), self.profile()
        tier = tier_of(slot)
        share = (self.store.cash(run, None, tier) + sum(max(0, self.store.given(run, p["id"]))
                                                        for p in self.store.plans(run, tier=tier))) // SLOTS
        ask = PLAN.format(slot=slot, of=ALL_SLOTS, tier=tier, rule=TIER_RULES[tier], name=way["name"],
                          summary=way["summary"], cases=len(cases), evidence=evidence,
                          money=self._money_text(tier, share), limits="; ".join(profile["limits"]) or "none",
                          countries=", ".join(profile["countries"]), lessons=self._lessons(),
                          imports=self._imports_text(),
                          states="; ".join(f"{s['state']} ({s['why']})" for s in way["states"]) or
                          "none found yet, leave states empty")
        data = self.think(SYSTEM, ask, PLAN_SCHEMA, "million plan") or {}
        steps = _strs(data.get("steps"))
        title, buy, sell = _clean(data.get("title"), 120), _clean(data.get("buy_search"), 200), \
            _clean(data.get("sell_search"), 200)
        if not title or len(steps) < 3 or not buy or not sell:
            return self.store.log_round("plan", False, f"The plan for '{way['name']}' came back incomplete.")
        plan = self.store.add_plan(run, slot, way["id"], title, _clean(data.get("summary"), 800), steps,
                                   _strs(data.get("risks")), buy, sell, cents(data.get("monthly_target_usd")) or 0,
                                   way["status"] == "proven", self._plan_states(way, data.get("states")))
        backed = f"proven by {way['cases']} sourced cases" if plan["proven"] else "its way is still being checked"
        return {**self.store.log_round("plan", True, f"Plan {slot} (tier {tier}): '{title}' from '{way['name']}' "
                                                     f"({backed}).", plan["id"]),
                "news": [f"New plan {slot} in tier {tier}: '{title}' ({backed})." +
                         (f" Best states: {', '.join(s['state'] for s in plan['states'])}." if plan["states"] else "")],
                "plan": plan["id"]}

    def _money_text(self, tier: int, share: int) -> str:
        if share > 0:
            return f"{usd(share)} of practice money"
        start = self.tier_start(tier)
        when = datetime.fromtimestamp(start).strftime("%b %d, %Y") if start else "soon"
        return (f"no money yet: tier {tier} pays {TIER_RULES[tier]} starting {when}, shared by its {SLOTS} plans "
                f"({usd(TIER_PAYMENT[tier] // SLOTS)} each per payment) of practice money")

    @staticmethod
    def _plan_states(way: dict, picks) -> list[dict]:
        """A plan runs in the sourced states of its way that the plan picked, or the way's first 3."""
        chosen = {us_state(p) for p in (picks if isinstance(picks, list) else [])}
        return [s for s in way["states"] if s["state"] in chosen] or way["states"][:3]

    # ---- working a plan with practice money ----------------------------------------------------
    def _workable(self) -> list[dict]:
        """Plans with something to work with: cash from their tier, or goods bought."""
        run = self.run()
        return [p for p in self.store.plans(run)
                if self.store.cash(run, p["id"]) > 0 or self.store.holdings(p["id"], open_only=True)]

    def _work(self) -> dict:
        plans = self._workable()
        if not plans:
            return self.store.log_round("work", True, "No plan has money or goods to work with yet.")
        plan = min(plans, key=lambda p: (p["last_worked"] or 0, p["slot"]))
        self.store.touch_plan(plan["id"])
        now, run = self.clock(), self.run()
        cash = self.store.cash(run, plan["id"])
        held = self.store.holdings(plan["id"], open_only=True)
        ready = [h for h in held if h["ready_at"] <= now]
        query = f"{plan['sell_search']} {ready[0]['item']} sold" if ready else plan["buy_search"]
        pages = self._pages(query)
        if not pages:
            return self.store.log_round("work", False, f"Plan {plan['slot']}: searched '{query}': {self.problem}",
                                        plan["id"])
        lines = "\n".join(f"- holding {h['id']}: {h['quantity']} x {h['item']} paid {usd(h['unit_cents'])} each "
                          f"+ {usd(h['costs_cents'])} costs, " +
                          ("READY" if h["ready_at"] <= now else
                           f"arrives {datetime.fromtimestamp(h['ready_at']).strftime('%b %d')}") for h in held)
        ask = WORK.format(slot=plan["slot"], title=plan["title"], summary=plan["summary"],
                          steps="; ".join(plan["steps"]), cash=usd(cash), holdings=lines or "- none",
                          ready=MIN_READY_DAYS, payout=MIN_PAYOUT_DAYS, lessons=self._lessons())
        data = self._ask(ask, pages, DECISION_SCHEMA, "million work")
        action, why = data.get("action"), _clean(data.get("why"), 300)
        try:
            if action == "buy":
                summary = self._buy(plan, data, pages, cash)
            elif action == "sell":
                summary = self._sell(plan, data, pages)
            else:
                return self.store.log_round("work", True, f"Plan {plan['slot']} held: {why or 'no good deal'}",
                                            plan["id"])
        except Refused as exc:
            return self.store.log_round("work", False, f"Plan {plan['slot']} refused {action}: {exc}", plan["id"])
        self.store.touch_plan(plan["id"], traded=True)
        return self.store.log_round("work", True, f"Plan {plan['slot']} {summary}" + (f" Why: {why}" if why else ""),
                                    plan["id"])

    def _costs(self, items, pages: list[dict], base_cents: int, qty: int = 1) -> list[dict]:
        """Sourced costs in cents: an amount (times the quantity when it's per_unit) or a percent of base_cents."""
        out = []
        for c in (items or [])[:10]:
            label = _clean(c.get("label"), 80)
            if not label:
                raise Refused("a cost has no name")
            page = self._page(pages, c.get("source"))
            amount = cents(c.get("usd")) if c.get("usd") not in (None, "") else None
            if amount is not None:
                if not on_page(page["text"], amount):
                    raise Refused(f"the {label} of {usd(amount)} isn't written on source {c.get('source')}")
                if c.get("per_unit") is True:
                    if not per_unit_on_page(page["text"], amount):
                        raise Refused(f"the {label} of {usd(amount)} isn't written as a price for each unit on "
                                      f"source {c.get('source')}")
                    out.append({"label": label, "cents": amount * qty, "each_cents": amount, "url": page["url"]})
                else:
                    out.append({"label": label, "cents": amount, "url": page["url"]})
                continue
            try:
                pct = float(str(c.get("percent", "")).strip().rstrip("%"))
            except ValueError:
                raise Refused(f"the {label} has no amount or percent")
            if not 0 < pct < 100 or not percent_on_page(page["text"], pct):
                raise Refused(f"the {label} of {pct:g}% isn't written on source {c.get('source')}")
            out.append({"label": label, "cents": round(base_cents * pct / 100), "percent": pct, "url": page["url"]})
        return out

    def _buy(self, plan: dict, d: dict, pages: list[dict], cash: int) -> str:
        item = _clean(d.get("item"), 160)
        qty = d.get("quantity")
        if not item:
            raise Refused("nothing was named to buy")
        if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QUANTITY:
            raise Refused(f"the quantity must be 1 to {MAX_QUANTITY}")
        unit = cents(d.get("unit_price_usd"))
        if not unit:
            raise Refused("no US-dollar price was given")
        page = self._page(pages, d.get("price_source"))
        if not on_page(page["text"], unit):
            raise Refused(f"the price {usd(unit)} isn't written on source {d.get('price_source')}")
        days = d.get("ready_days")
        if not isinstance(days, int) or days < MIN_READY_DAYS:
            raise Refused(f"goods take at least {MIN_READY_DAYS} days to arrive")
        costs = self._costs(d.get("costs"), pages, qty * unit, qty)
        if not costs:
            raise Refused("a buy must list its shipping and sales tax")
        extra = sum(c["cents"] for c in costs)
        total = qty * unit + extra
        if total > cash:
            raise Refused(f"it costs {usd(total)} and the plan has {usd(cash)}")
        now = self.clock()

        with self.store.db.transaction() as conn:
            conn.execute("INSERT INTO holdings (plan_id, item, quantity, unit_cents, costs_cents, costs, buy_url, "
                         "bought_at, ready_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (plan["id"], item, qty, unit, extra, json.dumps(costs), page["url"], now, now + days * DAY))
            self.store.record(conn, plan["run"], "buy", plan["id"], -total, f"bought {qty} x {item}", page["url"])
        return (f"bought {qty} x {item} at {usd(unit)} each plus {usd(extra)} in costs ({usd(total)}); it arrives in "
                f"{days} days.")

    def _sell(self, plan: dict, d: dict, pages: list[dict]) -> str:
        try:
            h = self.store.holding(int(d.get("holding")))
        except (TypeError, ValueError, NotFound):
            raise Refused("that isn't one of the plan's goods")
        if h["plan_id"] != plan["id"] or h["sold_at"] is not None:
            raise Refused("that isn't one of the plan's unsold goods")
        if h["ready_at"] > self.clock():
            raise Refused(f"the {h['item']} hasn't arrived yet")
        unit = cents(d.get("sale_price_usd"))
        if not unit:
            raise Refused("no US-dollar sale price was given")
        page = self._page(pages, d.get("sale_source"))
        if not SOLD.search(page["text"]):
            raise Refused("a sale price must come from a page of sold items, not asking prices")
        if not on_page(page["text"], unit):
            raise Refused(f"the sale price {usd(unit)} isn't written on source {d.get('sale_source')}")
        days = d.get("payout_days")
        if not isinstance(days, int) or days < MIN_PAYOUT_DAYS:
            raise Refused(f"sale money takes at least {MIN_PAYOUT_DAYS} days to pay out")
        gross = h["quantity"] * unit
        costs = self._costs(d.get("costs"), pages, gross, h["quantity"])
        if not costs:
            raise Refused("a sale must list its fees and shipping")
        fees = sum(c["cents"] for c in costs)
        if fees >= gross:
            raise Refused(f"selling would cost {usd(fees)} and bring in only {usd(gross)}")

        self.store.db.execute(
            "UPDATE holdings SET sold_at=?, sale_cents=?, sale_costs_cents=?, sale_costs=?, sell_url=?, payout_at=? "
            "WHERE id=? AND sold_at IS NULL",
            (self.clock(), gross, fees, json.dumps(costs), page["url"], self.clock() + days * DAY, h["id"]))
        profit = gross - fees - (h["quantity"] * h["unit_cents"] + h["costs_cents"])
        return (f"sold {h['quantity']} x {h['item']} for {usd(gross)} less {usd(fees)} in fees; "
                f"{'profit' if profit >= 0 else 'loss'} {usd(abs(profit))}, paid out in {days} days.")

    # ---- reports -------------------------------------------------------------------------------
    def _daily(self, now: float) -> list[str]:
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        if self.store.get("summary_day") == day:
            return []
        self.store.put("summary_day", day)
        s = self.status()
        lines = [f"Daily report, run {s['run']} month {s['month']}: {s['total']} of practice money "
                 f"({s['progress_percent']}% of $1 million). Catalog: {s['catalog']} proven way(s), "
                 f"{s['checking']} being checked."]
        for t in s["tiers"]:
            lines.append(f"Tier {t['tier']} ({t['rule']}): worth {t['value']}, given {t['given']}, "
                         f"{t['plans']} of {SLOTS} plans.")
            lines += [f"  Plan {p['slot']}: {p['title']} - worth {p['value']} (given {p['given']})"
                      for p in s["plans"] if p["tier"] == t["tier"]]
        return ["\n".join(lines)]

    def status(self) -> dict:
        run, now = self.run(), self.clock()
        started = self.started_at()
        grants, tier2, tier3 = (self.store.grants(run), self.store.grants(run, "grant2"),
                                self.store.grants(run, "grant3"))
        plans = []
        for p in self.store.plans(run):
            value, given = self._plan_value(p), self.store.given(run, p["id"])
            held = self.store.holdings(p["id"], open_only=True)
            plans.append({"slot": p["slot"], "tier": tier_of(p["slot"]), "id": p["id"], "title": p["title"],
                          "proven": bool(p["proven"]),
                          "value": usd(value), "given": usd(given), "gain": usd(value - given),
                          "goods_held": len(held), "cash": usd(self.store.cash(run, p["id"]))})
        total = self.total(run)
        return {"run": run, "month": month_of(started, now) if started else 1,
                "seed_given": usd(grants * GRANT_CENTS), "seed_months_left": GRANT_MONTHS - grants,
                "next_seed": (datetime.fromtimestamp(add_months(started, grants)).strftime("%b %d, %Y")
                              if started and grants < GRANT_MONTHS else None),
                "tier2_given": usd(tier2 * TIER2_CENTS), "tier2_payments": tier2,
                "next_tier2": (datetime.fromtimestamp(tier2_at(started, tier2)).strftime("%b %d, %Y")
                               if started else None),
                "tier3_given": usd(tier3 * TIER3_CENTS), "tier3_payments": tier3,
                "next_tier3": (datetime.fromtimestamp(tier3_at(started, tier3)).strftime("%b %d, %Y")
                               if started else None),
                "pool": usd(self.store.cash(run, None)), "total": usd(total), "total_cents": total,
                "goal": usd(GOAL_CENTS), "progress_percent": round(100 * max(total, 0) / GOAL_CENTS, 2),
                "plans": plans, "free_slots": ALL_SLOTS - len(plans),
                "tiers": [self._tier_summary(t, run, now) for t in TIERS],
                "catalog": len(self.store.ways(("proven",))), "checking": len(self.store.ways(("candidate",))),
                "set_aside": len(self.store.ways(("blocked",))), "wins": self.store.get("wins", []),
                "limits": self.profile()["limits"], "learning_next": self.store.get("focus", []),
                "cloud": self.cloud_status(),
                "imports_priced": len(self.store.goods("priced")), "countries_researched": len(self.countries()),
                "new_countries": [c["country"] for c in self.store.get("countries_found", [])][-10:],
                "best_import": (lambda g: f"{g['name']}: {g['margin'] * 100:.1f}% profit" if g else None)(
                    self._best_good()),
                "recent": [r["summary"] for r in self.store.rounds(limit=6)], "problem": self.problem,
                "money": "practice money, following real-world prices, fees and waiting times"}

    def _tier_summary(self, tier: int, run: int, now: float) -> dict:
        payments = self.store.grants(run, TIER_KIND[tier])
        given, value = self.store.granted(run, TIER_KIND[tier]), self.tier_value(tier, run)
        start = self.tier_start(tier)
        return {"tier": tier, "rule": TIER_RULES[tier], "payments": payments, "given": usd(given),
                "value": usd(value), "value_cents": value, "gain": usd(value - given), "gain_cents": value - given,
                "return_percent": round(100 * (value - given) / given, 2) if given else None,
                "progress_percent": round(100 * max(value, 0) / GOAL_CENTS, 2),
                "pool": usd(self.store.cash(run, None, tier)), "plans": len(self.store.plans(run, tier=tier)),
                "slots": f"{tier_slots(tier)[0]}-{tier_slots(tier)[-1]}",
                "money_since": datetime.fromtimestamp(start).strftime("%b %d, %Y") if start else None,
                "time_with_money": span(now - start) if start and now >= start else "not started",
                "starts_in": span(start - now) if start and now < start else None}

    def _find_plan(self, which) -> dict:
        plans = self.store.plans(self.run())
        text = re.sub(r"\s+", " ", str(which or "").strip().lower())
        m = re.fullmatch(r"(?:tier|t) ?([1-3])[ ,/-]*(?:plan|#)? ?([1-8])", text)
        if m:  # "tier 2 plan 3" is the third plan of tier 2: slot 11
            text = str(tier_slots(int(m.group(1)))[int(m.group(2)) - 1])
        for p in plans:
            if text in (str(p["slot"]), f"plan {p['slot']}", f"#{p['slot']}"):
                return p
        hits = [p for p in plans if text and text in p["title"].lower()]
        if len(hits) == 1:
            return hits[0]
        raise NotFound(f"no plan like '{which}'; the plans are: " +
                       "; ".join(f"{p['slot']}. {p['title']}" for p in plans) if plans else "there are no plans yet")

    def plan_report(self, which=None) -> dict:
        """One plan in full, or all of them (which empty)."""
        plans = [self._find_plan(which)] if str(which or "").strip() else self.store.plans(self.run())
        out = []
        for p in plans:
            way = self.store.way(p["way_id"]) if p["way_id"] else None
            goods = [{"id": h["id"], "item": h["item"], "quantity": h["quantity"], "paid_each": usd(h["unit_cents"]),
                      "costs": usd(h["costs_cents"]), "bought_from": h["buy_url"],
                      "state": ("paid out" if h["paid"] else "sold, paying out" if h["sold_at"] else
                                "ready to sell" if h["ready_at"] <= self.clock() else "on its way"),
                      **({"sold_for": usd(h["sale_cents"]), "sale_fees": usd(h["sale_costs_cents"]),
                          "sold_at": h["sell_url"]} if h["sold_at"] else {})}
                     for h in self.store.holdings(p["id"])]
            out.append({"slot": p["slot"], "tier": tier_of(p["slot"]), "tier_rule": TIER_RULES[tier_of(p["slot"])],
                        "title": p["title"], "summary": p["summary"], "steps": p["steps"],
                        "running_for": span(self.clock() - p["started_at"]),
                        "risks": p["risks"], "monthly_target": usd(p["monthly_target_cents"]),
                        "way": way["name"] if way else None, "proven_by_cases": way["cases"] if way else 0,
                        "your_idea": bool(way and way["owner"]), "best_states": _states_out(p["states"]),
                        "value": usd(self._plan_value(p)), "given": usd(self.store.given(p["run"], p["id"])),
                        "cash": usd(self.store.cash(p["run"], p["id"])), "goods": goods[-10:],
                        "recent": [r["summary"] for r in self.store.rounds(limit=5, plan_id=p["id"])]})
        return {"plans": out, "free_slots": ALL_SLOTS - len(self.store.plans(self.run()))}

    def leaderboard(self) -> dict:
        """Every plan of this run (working and retired) and the 3 tiers, ranked by money made, with every detail
        and how long each has run."""
        run, now = self.run(), self.clock()
        rows = []
        for p in self.store.plans(run, status=None):
            put_in, handed_back = self.store.moved(run, p["id"])
            value, given = self._plan_value(p) + handed_back, put_in
            sold = [h for h in self.store.holdings(p["id"]) if h["sold_at"] is not None]
            results = [h["sale_cents"] - h["sale_costs_cents"] - (h["quantity"] * h["unit_cents"] + h["costs_cents"])
                       for h in sold]
            way = self.store.way(p["way_id"]) if p["way_id"] else None
            end = p["retired_at"] or now
            funded = self.store.funded_at(p["id"])
            rows.append({
                "slot": p["slot"], "tier": tier_of(p["slot"]), "title": p["title"],
                "status": "working" if p["status"] == "active" else "retired",
                "retired_why": p["retired_why"] or None, "way": way["name"] if way else None,
                "proven_by_cases": way["cases"] if way else 0, "your_idea": bool(way and way["owner"]),
                "given": usd(given), "value": usd(value), "gain": usd(value - given), "gain_cents": value - given,
                "return_percent": round(100 * (value - given) / given, 2) if given else None,
                "cash": usd(self.store.cash(run, p["id"])),
                "buys": len(self.store.holdings(p["id"])), "sales": len(sold),
                "goods_held": sum(1 for h in self.store.holdings(p["id"]) if h["sold_at"] is None),
                "winning_sales": sum(1 for r in results if r >= 0), "losing_sales": sum(1 for r in results if r < 0),
                "best_sale": usd(max(results)) if results else None,
                "worst_sale": usd(min(results)) if results else None,
                "monthly_target": usd(p["monthly_target_cents"]),
                "best_states": [x["state"] for x in p["states"]],
                "started": datetime.fromtimestamp(p["started_at"]).strftime("%b %d, %Y"),
                "running_for": span(end - p["started_at"]),
                "with_money_for": span(end - funded) if funded else "no money yet",
                "last_trade": datetime.fromtimestamp(p["last_trade"]).strftime("%b %d, %Y") if p["last_trade"] else None,
                "since_last_trade": span(now - p["last_trade"]) if p["last_trade"] else None,
            })
        rows.sort(key=lambda r: (r["status"] != "working", -r["gain_cents"],
                                 -(r["return_percent"] if r["return_percent"] is not None else -1e9), r["slot"]))
        for i, r in enumerate(rows, 1):
            r["rank"] = i
        tiers = sorted((self._tier_summary(t, run, now) for t in TIERS),
                       key=lambda t: (-t["gain_cents"], t["tier"]))
        for i, t in enumerate(tiers, 1):
            t["rank"] = i
        started = self.started_at()
        return {"run": run, "run_started": datetime.fromtimestamp(started).strftime("%b %d, %Y") if started else None,
                "run_length": span(now - started) if started else "not started", "tiers": tiers, "plans": rows,
                "ranked_by": "money made (value now minus money given), then percent return; retired plans last"}

    def catalog(self, query: str = "") -> dict:
        """The proven ways, each with the sourced cases of people who reached $1 million."""
        ways = self.store.ways(("proven",))
        if query.strip():
            q = query.lower()
            ways = [w for w in ways if q in f"{w['name']} {w['summary']} {w['category']} {w['countries']}".lower()
                    or _same(query, w["name"])]
        return {"ways": [{"name": w["name"], "summary": w["summary"], "category": w["category"],
                          "countries": w["countries"], "start_cost": usd(w["start_cost_cents"]) if w["start_cost_cents"]
                          else "not found", "needs": w["needs"], "proven_by_cases": w["cases"],
                          "best_states": _states_out(w["states"]),
                          "cases": [{"who": e["who"], "what": e["detail"], "amount": usd(e["amount_cents"])
                                     if e["amount_cents"] else "", "source": e["url"]}
                                    for e in self.store.evidence(w["id"], "case") if e["reached_million"]][:8]}
                         for w in ways],
                "by_country": self._by_country(self.store.ways(("proven",))),
                "rule": f"a way joins only after {PROVEN_CASES} sourced cases on different websites of people "
                        f"reaching $1 million; proven means it worked for others, not that it's guaranteed"}

    def _by_country(self, ways: list[dict]) -> dict:
        """How many of these ways work in each researched country (a way can count in several)."""
        out = {}
        for c in self.countries():
            key = self._country_key(c)
            if any(w in key for w in NOT_A_COUNTRY):
                continue
            usa = key in USA_NAMES
            n = sum(1 for w in ways if any((self._country_key(x) in USA_NAMES) if usa else self._country_key(x) == key
                                           for x in w["countries"]))
            out[c.removeprefix("the ")] = n
        return out

    def ways_report(self) -> dict:
        def brief(w):
            return {"name": w["name"], "summary": w["summary"], "cases": w["cases"], "checks": w["checks"],
                    "your_idea": bool(w["owner"]), "best_states": [s["state"] for s in w["states"]],
                    "needs": w["needs"], **({"set_aside": w["blocked_why"]} if w["blocked_why"] else {})}
        return {"checking": [brief(w) for w in self.store.ways(("candidate",))][:30],
                "set_aside": [brief(w) for w in self.store.ways(("blocked",))][:30]}

    def ledger(self, which=None, limit: int = 30) -> dict:
        pid = self._find_plan(which)["id"] if str(which or "").strip() else None
        return {"entries": [{"kind": e["kind"], "amount": usd(e["cents"]), "note": e["note"], "source": e["url"],
                             "when": datetime.fromtimestamp(e["at"]).strftime("%Y-%m-%d %H:%M")}
                            for e in self.store.entries(self.run(), pid, limit=max(1, min(int(limit or 30), 200)))]}

    @staticmethod
    def how() -> dict:
        return {"rounds": ["Find ways: search the web for how real people made $1 million (buying and reselling, "
                           "antiques, importing, buying a business, online stores, services) in the USA, Mexico, "
                           "Hong Kong and other countries, plus anything you asked it to learn. A new country found "
                           "on a page joins the list, and its next rounds look for more ways there.",
                           f"Check a way: look for real people who did it; after {PROVEN_CASES} sourced cases on "
                           "different websites it joins the catalog. Ways needing what you don't have are set aside.",
                           "Compare goods: price things bought in other countries and sold in the USA (oil, gold "
                           "and whatever else it finds), shipped in or 1-2 pieces you carry back on a trip, after "
                           "shipping, duty, flights and fees, and rank them by profit.",
                           f"Plan: write a business plan for each of the {SLOTS} slots of each tier ({ALL_SLOTS} "
                           "in all) from the best-proven ways; each tier picks on its own.",
                           "Work a plan: search real prices, then buy, sell or hold with practice money."],
                "money_rules": [f"Tier 1: {usd(GRANT_CENTS)} seed money at the start and each month for "
                                f"{GRANT_MONTHS} months ({usd(GRANT_CENTS * GRANT_MONTHS)}).",
                                f"Tier 2: after that, {usd(TIER2_CENTS)} every {TIER2_DAYS // 7} weeks, forever.",
                                f"Tier 3: after tier 1 too, {usd(TIER3_CENTS)} twice a year (every 6 months), "
                                "forever.",
                                f"Each tier's money goes only to its own {SLOTS} plans (tier 1: plans 1-8, tier 2: "
                                "9-16, tier 3: 17-24), so the leaderboard shows what each tier does on its own.",
                                "Prices only from real pages it read, in US dollars; sale prices only from sold items.",
                                "Every fee, shipping cost and tax is taken out, each from a real page.",
                                f"Goods take {MIN_READY_DAYS}+ days to arrive, sale money {MIN_PAYOUT_DAYS}+ days.",
                                f"A plan that loses half its money after {RETIRE_AFTER_DAYS} days with money, or "
                                f"trades nothing in {IDLE_RETIRE_DAYS}, is retired and its lesson kept.",
                                "At $1 million in cash the run is recorded and it starts over."],
                "never": "It never spends real money or opens accounts; it's practice for your real business."}


class MillionClock:
    """Runs 2 a Million on its own thread, a round every few minutes for as long as it's on and the app is open.
    It waits while a voice chat or the Brain Lab needs the computer, and while the researcher is mid-round."""

    def __init__(self, engine: Million, enabled: Callable[[], bool], pace_s: Callable[[], float],
                 start_delay: float = 300.0):
        self.engine, self.enabled, self.pace_s, self.start_delay = engine, enabled, pace_s, start_delay
        self.hold: Callable[[], bool] = lambda: False
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.working = False
        self.failures = 0
        self.rounds = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="two-a-million", daemon=True)
        self._thread.start()

    def poke(self) -> None:
        self._wake.set()

    def _wait(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def step(self) -> float:
        """One turn of the loop; the seconds to wait before the next."""
        from jarvis_books.research import WAIT_STEPS
        if not self.enabled():
            return 60.0
        if self.hold():
            return 60.0
        try:
            self.working = True
            self.engine.tick()
            self.failures = 0
            self.rounds += 1
            return max(60.0, float(self.pace_s()))
        except LLMError as exc:
            delay = WAIT_STEPS[min(self.failures, len(WAIT_STEPS) - 1)]
            self.failures += 1
            self.engine.problem = str(exc)[:300]
            log.info("2 a Million waiting %ss: %s", delay, exc)
            return float(delay)
        except Exception:
            log.exception("2 a Million round failed")
            return max(60.0, float(self.pace_s()))
        finally:
            self.working = False

    def _run(self) -> None:
        self._wait(self.start_delay)
        while not self._stop.is_set():
            delay = self.step()
            if self._stop.is_set():
                break
            self._wait(delay)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())
