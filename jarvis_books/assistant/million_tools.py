"""Jarvis's tools for 2 a Million (mixed into the ToolBox, so typed chat, voice, the phone and the NEXUS bot on
Telegram all use them; the work is in jarvis_books.million). Only practice money exists here."""
from __future__ import annotations

from typing import Optional

from jarvis_books.errors import NotFound

S = {"type": "STRING"}
I = {"type": "INTEGER"}
PLAN = {"type": "STRING", "description": "the plan's number (1-24: tier 1 is 1-8, tier 2 is 9-16, tier 3 is 17-24), "
                                         "'tier 2 plan 3', or part of its title; empty for all of them"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


MILLION_DECLARATIONS = [
    _decl("million_status", "2 a Million at a glance: the run and month, seed money given (5,000 dollars a month for "
          "4 months, tier 1; then 2,000 dollars every 2 weeks forever, tier 2, and 10,000 dollars twice a year forever, tier 3), total practice money and progress to 1 million dollars, each tier's own money and results (each tier has its own 8 plans and its money only goes to them), each plan's value, "
          "the catalog size, the latest rounds, and the GitHub copy that keeps it going with the laptop off."),
    _decl("million_plans", "2 a Million's business plans in full: steps, risks, the way it copies and how many "
          "sourced cases prove it, the best US states to run it in (with why and the page), its money, the goods "
          "it bought or sold (with the pages the prices came from), its tier, how long it has run and its latest rounds. plan empty tells about all of them.", {"plan": PLAN}),
    _decl("million_leaderboard", "2 a Million's leaderboard: the 3 tiers and every plan (working and retired) ranked "
          "by money made, with all details: tier, money given, worth now, gain or loss, percent return, cash, buys, "
          "sales won and lost, best and worst sale, monthly target, best states, and the time length of each (how "
          "long it has run, how long it has had money, time since its last trade, how long each tier has paid)."),
    _decl("million_catalog", "2 a Million's catalog of proven ways to make 1 million dollars: only ways with at least "
          "3 sourced cases of real people reaching 1 million, each with those people, their sources and the best "
          "US states to do it in, and how many proven ways each country has. query "
          "narrows it (e.g. 'antiques', 'Mexico').", {"query": S}),
    _decl("million_ways", "Ways to 1 million that 2 a Million is still checking, and the ones set aside because they "
          "need something Justin doesn't have (like a GED or a driver's license)."),
    _decl("million_ledger", "2 a Million's money record: seed money, money shared to plans, buys, sales and payouts, "
          "with the page each price came from. plan narrows it to one plan.", {"plan": PLAN, "limit": I}),
    _decl("million_imports", "Goods 2 a Million compared for buying in other countries and selling in the USA "
          "(oil, gold and the rest), most profitable first: shipped in, or one or two pieces Justin carries back on "
          "a trip, with real prices, every cost, the best US states to sell it in and the sources.", {"query": S}),
    _decl("million_how", "How 2 a Million works: its research rounds and its real-money rules."),
    _decl("million_learn", "Tell 2 a Million to learn about something (a kind of business, a product, a country, a "
          "person who made millions): the next research rounds start from it and the researcher studies it too.",
          {"what": S}, ["what"]),
    _decl("million_idea", "Add Justin's own business idea to 2 a Million (e.g. 'buy oil in other countries and sell "
          "it in America'): it gets a plan in each tier before researched ways and is researched and checked "
          "like them.", {"idea": S, "details": S}, ["idea"]),
    _decl("million_round", "Run a 2 a Million round now instead of waiting for the next one."),
    _decl("million_limits", "Change what 2 a Million must plan around: add_limit (something Justin doesn't have or "
          "can't do, e.g. 'no car'), remove_limit, or the countries to look in.",
          {"add_limit": S, "remove_limit": S, "countries": {"type": "ARRAY", "items": S}}),
]
MILLION_TOOLS = tuple(d["name"] for d in MILLION_DECLARATIONS)
MILLION_WORDS = ("million", "2 a million", "two a million", "business plan", "make money", "catalog", "catalogue",
                 "8 plans", "eight plans", "24 plans", "tier", "leaderboard", "leader board", "import", "profitable", "oil", "gold", "practice money", "seed money", "resell", "antique", "flip")


class MillionTools:
    """Mixed into ToolBox; `self.million` (a Million) and `self.million_clock` are set by the Studio."""

    million = None
    million_clock = None

    def _million(self):
        if self.million is None:
            raise NotFound("2 a Million is not available here")
        return self.million

    def _t_million_status(self) -> dict:
        out = self._million().status()
        clock = self.million_clock
        out["running"] = bool(clock and clock.running)
        return out

    def _t_million_plans(self, plan: str = "") -> dict:
        return self._million().plan_report(plan)

    def _t_million_leaderboard(self) -> dict:
        return self._million().leaderboard()

    def _t_million_catalog(self, query: str = "") -> dict:
        return self._million().catalog(query)

    def _t_million_ways(self) -> dict:
        return self._million().ways_report()

    def _t_million_ledger(self, plan: str = "", limit: int = 30) -> dict:
        return self._million().ledger(plan, limit)

    def _t_million_how(self) -> dict:
        return self._million().how()

    def _t_million_imports(self, query: str = "") -> dict:
        return self._million().imports(query)

    def _t_million_learn(self, what: str) -> dict:
        out = self._million().learn(what)
        if self.million_clock is not None:
            self.million_clock.poke()
        return out

    def _t_million_idea(self, idea: str, details: str = "") -> dict:
        out = self._million().add_idea(idea, details)
        if self.million_clock is not None:
            self.million_clock.poke()
        return out

    def _t_million_round(self) -> dict:
        if self.million_clock is None or not self.million_clock.running:
            return {"started": False, "why": "2 a Million isn't running (turn it on in its tab)"}
        self.million_clock.poke()
        return {"started": True, "note": "a round starts now; it takes a few minutes, ask for million_status after"}

    def _t_million_limits(self, add_limit: str = "", remove_limit: str = "",
                          countries: Optional[list] = None) -> dict:
        return self._million().set_profile(add_limit, remove_limit, countries)
