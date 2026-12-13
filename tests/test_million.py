"""2 a Million: ways to $1 million found and proven from real pages, 8 business plans, and practice money that
follows real-money rules (seed money only for 4 months, prices and fees only from pages read, nothing instant)."""
import pytest

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.llm.errors import LLMError
from jarvis_books.million import Million, MillionClock, MillionStore
from jarvis_books.million.engine import ANGLES, DAY, MIN_READY_DAYS, PROVEN_CASES, SLOTS, Refused, us_state
from jarvis_books.million.money import (GOAL_CENTS, GRANT_CENTS, TIER2_CENTS, TIER3_CENTS, tier2_due, tier3_due, add_months, cents, dollar_amounts, grants_due, per_unit_on_page,
                                        month_of, on_page, percent_on_page, usd)

START = 1_800_000_000.0  # 2027-01-15


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def days(self, n):
        self.now += n * DAY


class Think:
    def __init__(self):
        self.answers, self.asked = {}, []

    def queue(self, purpose, *answers):
        self.answers.setdefault(purpose, []).extend(answers)

    def __call__(self, system, ask, schema, purpose):
        self.asked.append((purpose, ask))
        q = self.answers.get(purpose) or []
        if not q:
            raise AssertionError(f"nothing queued for {purpose}")
        got = q.pop(0)
        if isinstance(got, Exception):
            raise got
        return got


class Web:
    def __init__(self):
        self.rounds, self.asked = [], []

    def research(self, question, pages=4, max_chars=0):
        self.asked.append(question)
        return {"question": question, "sources": self.rounds.pop(0) if self.rounds else []}


class Researcher:
    def __init__(self, notes=()):
        self.notes, self.topics = list(notes), []

    def search_findings(self, query, limit=5):
        return self.notes[:limit]

    def add_topic(self, name, focus="", kind="topic", why="", source="you"):
        self.topics.append((name, kind, source))
        return {"name": name}


def page(n, text, site="example.com"):
    return {"title": f"Page {n}", "url": f"https://{site}/p{n}", "text": text}


@pytest.fixture
def m(tmp_path):
    clock, think, web, sent = Clock(), Think(), Web(), []
    store = MillionStore(tmp_path, clock=clock)
    store.put("ideas_added", True)  # Justin's own ideas have their own test
    eng = Million(store, web, think, Researcher(), notify=sent.append, clock=clock)
    eng.t, eng.w, eng.c, eng.sent = think, web, clock, sent
    yield eng
    store.close()


def proven_way(m, name="Antique flipping", needs=()):
    way = m.store.add_way(name, "buy antiques cheap at estate sales, resell online", "reselling", ["USA"], 50000,
                          list(needs))
    for i in range(PROVEN_CASES):
        m.store.add_evidence(way["id"], "case", f"https://site{i}.com/story", who=f"Seller {i}",
                             detail="flipped antiques to $1M", reached_million=True)
    return m.store.update_way(way["id"], cases=PROVEN_CASES, status="proven")


def add_plan(m, way, slot=1):
    m._ensure_started(m.c())
    return m.store.add_plan(m.run(), slot, way["id"], "Estate-sale antiques", "buy and resell", ["a", "b", "c"], [],
                            "estate sale antiques for sale", "antiques sold prices", 200000, True)


# ---- money ---------------------------------------------------------------------------------
def test_money_is_exact_cents_and_only_us_dollars_written_on_the_page():
    assert cents("$1,234.5") == 123450 and cents("24.99") == 2499 and cents(5) == 500 and cents("1,000,000") == 10**8
    assert cents("-5") is None and cents("12,34") is None and cents("abc") is None and cents(True) is None
    assert usd(123456789) == "$1,234,567.89" and usd(-250) == "-$2.50"
    text = "Buy It Now US $24.99 + $8.50 shipping. Was 30 dollars. 500 pesos. Fee: 13.25% of the total"
    assert dollar_amounts(text) == {2499, 850, 3000}
    assert on_page(text, 2499) and not on_page(text, 50000)  # pesos never count as dollars
    assert percent_on_page(text, 13.25) and not percent_on_page(text, 12.9)
    other = "Gold coin HK$2,310 or MX$900, C$40 and A$12. In the US: $25, or USD 1,999.00"
    assert dollar_amounts(other) == {2500, 199900}  # other dollars never count; '$25,' is $25
    assert dollar_amounts("Brent $82.345 a barrel") == set()  # a price with a fraction of a cent isn't $82.00
    assert dollar_amounts("Freight $3.000 a barrel") == {300} and cents("3.000") == 300  # trailing zeros are exact


def test_seed_money_is_5000_a_month_for_4_calendar_months_then_never():
    assert grants_due(START, START) == 1
    assert grants_due(START, add_months(START, 1) - 1) == 1 and grants_due(START, add_months(START, 1)) == 2
    assert grants_due(START, add_months(START, 3)) == 4 and grants_due(START, add_months(START, 40)) == 4
    jan31 = 1801382400.0  # 2027-01-31 UTC
    from datetime import datetime, timezone
    assert datetime.fromtimestamp(add_months(jan31, 1), tz=timezone.utc).day == 28  # Feb has no 31st
    assert month_of(START, START) == 1 and month_of(START, add_months(START, 5)) == 6


def test_tier_2_is_2000_every_two_weeks_forever_from_the_end_of_tier_1():
    start2 = add_months(START, 4)
    assert tier2_due(START, start2 - 1) == 0 and tier2_due(START, start2) == 1
    assert tier2_due(START, start2 + 14 * DAY - 1) == 1 and tier2_due(START, start2 + 14 * DAY) == 2
    assert tier2_due(START, start2 + 52 * 7 * DAY) == 27  # a year of it, and it never stops


def test_tier_3_is_10000_twice_a_year_forever_from_the_end_of_tier_1():
    assert tier3_due(START, add_months(START, 4) - 1) == 0 and tier3_due(START, add_months(START, 4)) == 1
    assert tier3_due(START, add_months(START, 10) - 1) == 1 and tier3_due(START, add_months(START, 10)) == 2
    assert tier3_due(START, add_months(START, 4 + 6 * 9)) == 10  # 5 years in: still paying


def test_ticks_give_tier_1_once_each_month_for_four_then_tier_2_every_two_weeks(m):
    for month in range(4):
        m.c.now = add_months(START, month) + 60
        m.tick()  # discovery reads nothing (no pages), but the money rules still run
        m.tick()
    assert m.store.grants(1) == 4 and m.total() == 4 * GRANT_CENTS == 2_000_000
    seeds = [t for t in m.sent if "Seed money" in t]
    assert len(seeds) == 4 and "last of tier 1" in seeds[-1] and "$2,000.00 every 2 weeks" in seeds[-1]
    assert m.store.grants(1, "grant2") == 0 and m.status()["tier2_given"] == "$0.00"
    m.c.now = add_months(START, 4) + 60
    m.tick()
    m.tick()
    assert m.store.grants(1) == 4 and m.store.grants(1, "grant2") == 1
    assert m.status()["seed_months_left"] == 0 and m.status()["next_seed"] is None
    m.c.days(43)  # asleep for 3 payments: they're all made, told in one message
    m.tick()
    assert m.store.grants(1, "grant2") == 4 and m.store.grants(1, "grant3") == 1
    assert m.total() == 4 * GRANT_CENTS + 4 * TIER2_CENTS + TIER3_CENTS
    assert [t for t in m.sent if "Tier 2 money" in t][-1].startswith("2 a Million: Tier 2 money: $6,000.00 (3 payments)")
    assert m.status()["tier2_payments"] == 4 and m.status()["tier2_given"] == "$8,000.00"
    assert any("Tier 3 money: $10,000.00. Next" in t for t in m.sent) and m.status()["tier3_given"] == "$10,000.00"
    m.c.now = add_months(START, 10) + 60
    m.tick()
    assert m.store.grants(1, "grant3") == 2 and m.status()["tier3_payments"] == 2


# ---- finding and proving ways ----------------------------------------------------------------
def test_discovery_keeps_only_ways_from_pages_read_and_sets_aside_what_justin_cannot_do(m):
    m.researcher.notes = [{"title": "Note", "url": "https://notes.com/a", "summary": "vending routes made $1M"}]
    m.w.rounds = [[page(1, "She flips antiques; made a million"), page(2, "Trucking company")]]
    m.t.queue("million discover", {"ways": [
        {"name": "Antique flipping", "summary": "buy low resell", "source": 1, "needs": ["a good eye"],
         "start_cost_usd": "$2,000"},
        {"name": "Trucking business", "summary": "haul freight", "source": 2, "needs": ["commercial driver's license"]},
        {"name": "Vending routes", "summary": "machines", "source": 3},
        {"name": "Made up way", "summary": "x", "source": 9}]})
    r = m._discover()
    assert r["ok"] and r["ways"] == ["Antique flipping", "Trucking business", "Vending routes"]
    ways = {w["name"]: w for w in m.store.ways()}
    assert "Made up way" not in ways and ways["Antique flipping"]["start_cost_cents"] == 200000
    assert ways["Trucking business"]["status"] == "blocked" and "driver" in ways["Trucking business"]["blocked_why"]
    assert m.store.evidence(ways["Vending routes"]["id"])[0]["url"] == "https://notes.com/a"  # the researcher's note
    assert "the USA" in m.w.asked[0]
    # the same way found again only adds a source
    m.w.rounds = [[page(5, "antiques story")]]
    m.t.queue("million discover", {"ways": [{"name": "antique flipping", "summary": "again", "source": 1}]})
    assert m._discover()["ways"] == [] and len(m.store.evidence(ways["Antique flipping"]["id"])) == 2


def test_a_new_country_found_on_a_page_gets_its_own_rounds_and_its_ways_are_cataloged(m):
    m.w.rounds = [[page(1, "In Vietnam, Lan made a million exporting coffee. Sold online worldwide.", "a.com")]]
    m.t.queue("million discover", {"ways": [{"name": "Coffee exports", "summary": "export beans",
                                             "countries": ["Vietnam", "Online", "Texas", "the USA", "Peru"],
                                             "source": 1}]})  # Peru isn't on the page
    r = m._discover()
    assert m.countries()[-1] == "Vietnam" and "Peru" not in m.countries()
    assert r["news"] == ["New country for making a million: Vietnam. 2 a Million will now look for more ways there "
                         "and catalog them."]
    assert m.status()["new_countries"] == ["Vietnam"]
    for angle in ANGLES:  # every angle in Vietnam comes next, before the usual rotation
        m._discover()
        assert m.w.asked[-1] == f"how people made $1 million {angle} in Vietnam real examples"
    m._discover()
    assert "Vietnam" not in m.w.asked[-1]
    m.w.rounds = [[page(9, "vietnam coffee again", "b.com")]]
    m.t.queue("million discover", {"ways": [{"name": "Rice", "summary": "x", "countries": ["vietnam"], "source": 1}]})
    m._discover()
    assert m.countries().count("Vietnam") == 1 and m.store.get("country_queue") == []
    way = m.store.ways()[0]
    m.store.update_way(way["id"], status="proven", cases=PROVEN_CASES)
    cat = m.catalog("vietnam")
    assert [w["name"] for w in cat["ways"]] == ["Coffee exports"] and cat["by_country"]["Vietnam"] == 1
    assert cat["by_country"]["USA"] == 1 and cat["by_country"]["Mexico"] == 0


def test_a_way_joins_the_catalog_after_3_million_dollar_cases_on_different_websites(m):
    way = m.store.add_way("Antique flipping", "resell antiques", "reselling", ["USA"], 0, [])
    m.w.rounds = [[page(1, "Ann made $1,200,000 flipping", "a.com"), page(2, "Bob made a million", "b.com"),
                   page(3, "Cy earned $40,000 so far", "c.com"), page(4, "Di: a million too", "a.com")]]
    m.t.queue("million verify", {"cases": [
        {"who": "Ann", "what": "flipped", "amount_usd": "$1,200,000", "reached_million": True, "source": 1},
        {"who": "Bob", "what": "flipped", "reached_million": True, "source": 2},
        {"who": "Cy", "what": "flipped", "reached_million": True, "source": 3},  # the page doesn't say a million
        {"who": "Di", "what": "flipped", "reached_million": True, "source": 4}],  # same website as Ann
        "needs": ["storage space"]})
    m._verify()
    way = m.store.way(way["id"])
    assert way["cases"] == 2 and way["status"] == "candidate" and way["needs"] == ["storage space"]
    m.c.days(1)
    m.w.rounds = [[page(5, "Eve made a million", "e.com")]]
    m.t.queue("million verify", {"cases": [{"who": "Eve", "what": "x", "reached_million": True, "source": 1}]})
    r = m._verify()
    assert m.store.way(way["id"])["status"] == "proven" and any("New in the catalog" in t for t in r["news"])
    cat = m.catalog("antique")
    assert cat["ways"][0]["proven_by_cases"] == 3 and {c["who"] for c in cat["ways"][0]["cases"]} == {"Ann", "Bob", "Di", "Eve"}
    assert m.catalog("mexico")["ways"] == []


def test_best_states_are_kept_only_when_a_real_page_names_them_and_plans_run_in_them(m):
    m._ensure_started(m.c())
    way = m.store.add_way("Antique flipping", "buy antiques cheap, resell online", "reselling", ["USA"], 0, [])
    m.w.rounds = [[page(1, "Texas and Florida have the most estate sales; Ann made a million", "a.com"),
                   page(2, "Ohio flea markets are cheap", "b.com")]]
    m.t.queue("million verify", {"cases": [], "states": [
        {"state": "TX", "why": "most estate sales", "source": 1},
        {"state": "the state of Florida", "why": "retirees selling", "source": 1},
        {"state": "California", "why": "rich buyers", "source": 1},  # page 1 doesn't name it
        {"state": "Narnia", "why": "made up", "source": 1},
        {"state": "Ohio", "why": "cheap flea markets", "source": 9}]})  # no source 9
    m._verify()
    way = m.store.way(way["id"])
    assert [s["state"] for s in way["states"]] == ["Texas", "Florida"]
    assert way["states"][0] == {"state": "Texas", "why": "most estate sales", "url": "https://a.com/p1"}
    m.c.days(1)
    m.w.rounds = [[page(3, "Ohio and Texas flea markets", "c.com")]]
    m.t.queue("million verify", {"cases": [], "states": [{"state": "OH", "why": "cheap", "source": 1},
                                                         {"state": "Texas", "why": "again", "source": 1}]})
    m._verify()
    way = m.store.update_way(way["id"], status="proven")
    assert [s["state"] for s in way["states"]] == ["Texas", "Florida", "Ohio"]  # merged, no repeats
    m.t.queue("million plan", {"title": "Estate-sale antiques", "summary": "buy and resell",
                               "steps": ["find", "buy", "sell"], "buy_search": "estate sale", "sell_search": "sold",
                               "states": ["Florida", "Nevada"]})  # Nevada wasn't found on a page
    r = m._plan()
    assert "Texas (most estate sales); Florida (retirees selling)" in m.t.asked[-1][1]
    assert "Best states: Florida." in r["news"][0]
    report = m.plan_report(1)["plans"][0]
    assert report["best_states"] == [{"state": "Florida", "why": "retirees selling", "source": "https://a.com/p1"}]
    assert [s["state"] for s in m.catalog()["ways"][0]["best_states"]] == ["Texas", "Florida", "Ohio"]
    # a plan that picks no sourced state runs in its way's first 3
    assert [s["state"] for s in m._plan_states(way, [])] == ["Texas", "Florida", "Ohio"]
    assert us_state("dc") == "Washington, D.C." and us_state("Puerto Rico") is None


def test_a_way_needing_a_ged_is_set_aside_and_limits_can_change(m):
    way = m.store.add_way("Real estate agent", "sell homes", "services", ["USA"], 0, [])
    m.w.rounds = [[page(1, "agent made a million")]]
    m.t.queue("million verify", {"cases": [], "needs": ["high school diploma or GED", "state license"]})
    m._verify()
    assert m.store.way(way["id"])["status"] == "blocked"
    assert m.ways_report()["set_aside"][0]["set_aside"].startswith("needs what you don't have")
    m.set_profile(remove_limit="GED")
    assert m.store.way(way["id"])["status"] == "candidate"
    assert m.set_profile(add_limit="no car")["limits"][-1] == "no car"
    with pytest.raises(NotFound):
        m.set_profile(remove_limit="pilot license")


def test_justins_own_ideas_get_the_first_plans_and_are_checked_like_any_way(tmp_path):
    from jarvis_books.million.engine import OWNER_IDEAS
    clock, think, web = Clock(), Think(), Web()
    store = MillionStore(tmp_path, clock=clock)
    eng = Million(store, web, think, Researcher(), clock=clock)
    eng._ensure_started(clock())
    ideas = [w for w in store.ways() if w["owner"]]
    assert [w["name"] for w in ideas] == [n for n, _ in OWNER_IDEAS]
    assert {(g["name"], g["mode"]) for g in store.goods()} == {("crude oil", "ship"), ("gold", "ship"),
                                                                ("gold", "carry")}
    assert "oil" in ideas[0]["name"] and "gold" in ideas[1]["name"]
    eng._ensure_started(clock())
    store.put("run_started", None)
    eng._ensure_started(clock())
    assert len([w for w in store.ways() if w["owner"]]) == 2  # added once, not every start
    proven_way(eng)
    assert eng._usable_way()["name"] == ideas[0]["name"]  # ahead of a proven researched way
    assert eng._due_way(clock())["name"] == ideas[0]["name"]  # and checked first
    again = eng.add_idea("buying oil in other countries and selling it in the usa", "with a broker")
    assert again["idea"] == ideas[0]["name"] and store.way(ideas[0]["id"])["summary"] == "with a broker"
    assert eng.add_idea("Vending machines")["status"] == "candidate" and store.get("focus")[-1] == "Vending machines"
    with pytest.raises(ValidationError):
        eng.add_idea(" ")
    # an idea needing what Justin doesn't have is set aside like any way
    way = store.ways()[0]
    web.rounds = [[page(1, "importer made a million")]]
    think.queue("million verify", {"cases": [], "needs": ["a CDL to haul the fuel"]})
    eng._verify()
    assert store.way(way["id"])["status"] == "blocked"
    assert eng.ways_report()["set_aside"][0]["your_idea"] is True
    store.close()


OIL_ABROAD = "Brent crude export price: $71.20 per barrel FOB. Freight to Houston $4.10 per barrel. Duty 0.5%"
OIL_US = "WTI crude sold at $74.90 per barrel in Houston, Texas. Broker fee 1%"
GOLD_ABROAD = "Gold price in Hong Kong today: $2,310.00 per ounce. Gold coin premium 3%"
GOLD_US = "1 oz gold coins sold on our site for $2,520.00 each. Card fee 2.5%"
FLIGHT = "Round trip flights from Los Angeles to Hong Kong from $780.00. Hotels from $95.00 a night"


def test_goods_bought_abroad_are_priced_from_real_pages_and_ranked_by_profit(m):
    m.store.add_good("crude oil", "ship", "your idea")
    m.store.add_good("gold", "carry", "your idea")
    oil, gold = (m.store.goods()[0], m.store.goods()[1])
    m.store.update_good(gold["id"], country="Hong Kong")
    # oil: shipped in, 1,000 barrels
    m.w.rounds = [[page(1, OIL_ABROAD, "a.com")], [page(2, OIL_US, "b.com")]]
    m.t.queue("million price", {"country": "Norway", "unit": "per barrel", "quantity": 1000, "buy_usd": "71.20",
                                "buy_source": 1, "sell_usd": "74.90", "sell_source": 2,
                                "import_costs": [{"label": "freight", "usd": "4.10", "source": 1},
                                                 {"label": "duty", "percent": "0.5", "source": 1}],
                                "selling_costs": [{"label": "broker fee", "percent": "1", "source": 2}],
                                "needs": ["EPA fuel importer registration", "customs bond"],
                                "states": [{"state": "TX", "why": "Houston refineries buy it", "source": 2},
                                           {"state": "Ohio", "why": "not on the page", "source": 2}]})
    r = m._compare()
    assert r["ok"], r
    oil = m.store.good(oil["id"])
    # freight is $4.10 as written: the model gave it for the shipment, so it counts once, as written
    assert oil["status"] == "priced" and oil["profit_cents"] == 1000 * 7490 - 1000 * 7120 - 410 - 35600 - 74900
    assert "Most profitable import so far" in r["news"][0]
    # gold: carried back, 2 coins, needs a real flight price
    m.w.rounds = [[page(3, GOLD_ABROAD, "c.com")], [page(4, GOLD_US, "d.com")], [page(5, FLIGHT, "e.com")]]
    gold_answer = {"country": "Hong Kong", "unit": "per ounce coin", "quantity": 2, "buy_usd": "2,310.00",
                   "buy_source": 1, "sell_usd": "2,520.00", "sell_source": 2,
                   "import_costs": [{"label": "coin premium", "percent": "3", "source": 1}],
                   "selling_costs": [{"label": "card fee", "percent": "2.5", "source": 2}], "needs": ["passport"]}
    m.t.queue("million price", gold_answer)
    assert not m._compare()["ok"] and "flight" in m.store.good(gold["id"])["note"]
    assert any("flight from the USA to Hong Kong" in q for q in m.w.asked[-4:])
    m.w.rounds = [[page(3, GOLD_ABROAD, "c.com")], [page(4, GOLD_US, "d.com")], [page(5, FLIGHT, "e.com")]]
    m.t.queue("million price", {**gold_answer, "import_costs": gold_answer["import_costs"] + [
        {"label": "round-trip flight", "usd": "780.00", "source": 3},
        {"label": "hotel 2 nights", "usd": "95.00", "source": 3}]})
    r = m._compare()
    gold = m.store.good(gold["id"])
    spent = 2 * 231000 + 13860 + 78000 + 9500
    assert gold["profit_cents"] == 2 * 252000 - spent - 12600 and gold["profit_cents"] < 0  # the trip eats it
    imp = m.imports()
    assert [g["good"] for g in imp["ranked"]] == ["crude oil", "gold"]  # most profitable first
    assert imp["ranked"][0]["best_states"] == [{"state": "Texas", "why": "Houston refineries buy it",
                                                "source": "https://b.com/p2"}]
    assert imp["ranked"][0]["fits_the_seed_money"] is False  # 1,000 barrels needs far more than $20,000
    assert imp["ranked"][1]["way"] == "you carry 1-2 back on a trip" and imp["ranked"][1]["fits_the_seed_money"]
    assert m.status()["best_import"].startswith("crude oil") and m.status()["imports_priced"] == 2
    assert "crude oil (shipped)" in m._imports_text()


def test_a_price_not_on_its_page_or_for_a_different_amount_is_refused(m):
    m.store.add_good("silver", "ship")
    g = m.store.goods()[0]
    base = {"unit": "per ounce", "quantity": 100, "buy_usd": "27.00", "buy_source": 1, "sell_usd": "31.00",
            "sell_source": 2, "import_costs": [{"label": "shipping", "usd": "40.00", "source": 1}]}
    pages = [page(1, "Silver $27.00 an ounce, shipping $40.00"), page(2, "Silver sold at $31.00 an ounce")]
    cases = [({**base, "buy_usd": "25.00"}, "isn't written"), ({**base, "sell_usd": "31,000"}, "isn't written"),
             ({**base, "quantity": 0}, "quantity"), ({**base, "import_costs": []}, "none were sourced"),
             ({**base, "sell_usd": ""}, "both prices")]
    for answer, why in cases:
        with pytest.raises(Exception, match=why):
            m._check_price(g, answer, pages)
    with pytest.raises(Exception, match="same amount"):
        m._check_price(g, {**base, "sell_usd": "600.00"}, [pages[0], page(2, "Silver bar sold $600.00")])
    for _ in range(4):
        m.w.rounds = [[pages[0]], [pages[1]]]
        m.t.queue("million price", {**base, "buy_usd": "25.00"})
        m.store.put("compares", 0)
        m._compare()
    assert m.store.good(g["id"])["status"] == "failed" and m.imports()["dropped"][0]["good"] == "silver"


def test_finding_goods_adds_only_sourced_ones_and_a_good_needing_a_license_is_set_aside(m):
    m.store.put("compares", 3)  # the 4th comparison looks for more goods
    m.w.rounds = [[page(1, "Importers buy vanilla in Mexico"), page(2, "Bring back jade")]]
    m.t.queue("million goods", {"goods": [{"name": "Mexican Vanilla", "mode": "ship", "country": "Mexico", "source": 1},
                                          {"name": "jade", "mode": "carry", "country": "Hong Kong", "source": 2},
                                          {"name": "made up", "mode": "ship", "source": 7}]})
    r = m._compare()
    assert "mexican vanilla (shipped)" in r["summary"] and "USA" not in m.w.asked[-1].split(" in ")[1][:8]
    names = {(g["name"], g["mode"]): g for g in m.store.goods()}
    assert set(names) == {("mexican vanilla", "ship"), ("jade", "carry")}
    assert names[("jade", "carry")]["country"] == "Hong Kong"
    m.w.rounds = [[page(1, "Vanilla $120.00 a kilo")], [page(2, "Vanilla sold $260.00 a kilo, truck freight $90.00")]]
    m.t.queue("million price", {"unit": "per kilo", "quantity": 10, "buy_usd": "120.00", "buy_source": 1,
                                "sell_usd": "260.00", "sell_source": 2,
                                "import_costs": [{"label": "truck freight", "usd": "90.00", "source": 2}],
                                "needs": ["a driver's license to truck it"]})
    m._compare()
    assert m.store.good(names[("mexican vanilla", "ship")]["id"])["status"] == "blocked"
    assert "driver" in m.imports()["dropped"][0]["why"]


def test_learn_queues_the_subject_for_the_next_rounds_and_the_researcher(m):
    with pytest.raises(ValidationError):
        m.learn("  ")
    assert m.learn("vending machines in Mexico")["queued"] == "vending machines in Mexico"
    assert m.researcher.topics[-1][0] == "make $1 million: vending machines in Mexico"
    m.w.rounds = [[page(1, "x")]]
    m.t.queue("million discover", {"ways": []})
    m._discover()
    assert "vending machines in Mexico" in m.w.asked[-1] and m.store.get("focus") == []


# ---- plans and practice money -------------------------------------------------------------------
def test_plans_fill_slots_from_proven_ways_first_and_share_the_money_by_8(m):
    m._ensure_started(m.c())
    proven = proven_way(m)
    m.store.add_way("Untested idea", "maybe", "x", [], 0, [])
    m.store.add_way("Driving", "x", "x", [], 0, ["driver's license"], status="blocked")
    m.t.queue("million plan", {"title": "Bad", "summary": "", "steps": ["one"], "buy_search": "x", "sell_search": "y"},
              {"title": "Estate-sale antiques", "summary": "buy and resell", "steps": ["find", "buy", "sell"],
               "risks": ["fakes"], "buy_search": "estate sale antiques", "sell_search": "antiques sold",
               "monthly_target_usd": "2000"})
    assert not m._plan()["ok"]  # fewer than 3 steps
    r = m._plan()
    plan = m.store.plan(r["plan"])
    assert plan["way_id"] == proven["id"] and plan["slot"] == 1 and plan["proven"]
    assert "no GED" in m.t.asked[-1][1]  # the plan is written around Justin's limits
    m._grant(m.c())
    m._share_pool()
    assert m.store.cash(1, plan["id"]) == GRANT_CENTS // SLOTS and m.store.cash(1, None) == GRANT_CENTS * 7 // 8
    assert m._usable_way()["name"] == "Untested idea"  # the blocked way is never planned


BUY_PAGE = "Vintage Pyrex bowl, Buy It Now $24.99. Shipping $8.50. Sales tax 7%."
FEES_PAGE = "Final value fee: 13.25% of the total amount of the sale"
SOLD_PAGE = "Sold Oct 3 - Vintage Pyrex bowl $79.00. Sold Oct 1 $75.00"


def funded_plan(m, cents_amount=100_000):
    plan = add_plan(m, proven_way(m))
    with m.store.db.transaction() as conn:
        m.store.record(conn, 1, "allocate", plan["id"], cents_amount, "test money")
    return plan


def work(m, decision, pages):
    m.w.rounds = [pages]
    m.t.queue("million work", decision)
    return m._work()


def test_a_buy_must_use_a_price_on_the_page_list_its_costs_wait_for_delivery_and_fit_the_cash(m):
    plan = funded_plan(m)
    buy = {"action": "buy", "why": "cheap", "item": "Pyrex bowl", "quantity": 2, "unit_price_usd": "24.99",
           "price_source": 1, "ready_days": 5,
           "costs": [{"label": "shipping", "usd": "8.50", "source": 1}, {"label": "sales tax", "percent": "7", "source": 1}]}
    assert "isn't written" in work(m, {**buy, "unit_price_usd": "19.99"}, [page(1, BUY_PAGE)])["summary"]
    assert "at least 2 days" in work(m, {**buy, "ready_days": 0}, [page(1, BUY_PAGE)])["summary"]
    assert "isn't one of the" in work(m, {**buy, "price_source": 4}, [page(1, BUY_PAGE)])["summary"]
    assert "plan has" in work(m, {**buy, "quantity": 1000}, [page(1, BUY_PAGE)])["summary"]
    assert "shipping of $9.00" in work(m, {**buy, "costs": [{"label": "shipping", "usd": "9", "source": 1}]},
                                       [page(1, BUY_PAGE)])["summary"]
    r = work(m, buy, [page(1, BUY_PAGE)])
    assert r["ok"] and "bought 2 x Pyrex bowl" in r["summary"]
    h = m.store.holdings(plan["id"])[0]
    assert h["costs_cents"] == 850 + 350 and h["ready_at"] == m.c() + 5 * DAY  # 7% of $49.98 is $3.50
    assert m.store.cash(1, plan["id"]) == 100_000 - (4998 + 1200)
    assert "shipping and sales tax" in work(m, {**buy, "costs": []}, [page(1, BUY_PAGE)])["summary"]
    assert m.total() == 100_000  # bought goods still count, at what they cost
    assert len(m.store.rounds(ok=False)) == 6 and "Recent refused moves" in m._lessons()


def test_a_sale_waits_for_delivery_uses_sold_prices_takes_out_fees_and_pays_out_later(m):
    plan = funded_plan(m)
    work(m, {"action": "buy", "why": "", "item": "Pyrex bowl", "quantity": 2, "unit_price_usd": "24.99",
             "price_source": 1, "ready_days": MIN_READY_DAYS,
             "costs": [{"label": "shipping", "usd": "8.50", "source": 1}]}, [page(1, BUY_PAGE)])
    h = m.store.holdings(plan["id"])[0]
    sell = {"action": "sell", "why": "", "holding": h["id"], "sale_price_usd": "79.00", "sale_source": 1,
            "payout_days": 3, "costs": [{"label": "eBay fee", "percent": "13.25", "source": 2}]}
    pages = [page(1, SOLD_PAGE), page(2, FEES_PAGE)]
    assert "hasn't arrived" in work(m, sell, pages)["summary"]
    m.c.days(MIN_READY_DAYS)
    assert "sold items" in work(m, sell, [page(1, "Asking $79.00"), page(2, FEES_PAGE)])["summary"]
    assert "sold items" in work(m, sell, [page(1, "Not sold: $79.00, unsold"), page(2, FEES_PAGE)])["summary"]
    assert "fees and shipping" in work(m, {**sell, "costs": []}, pages)["summary"]
    assert "at least 2 days to pay out" in work(m, {**sell, "payout_days": 1}, pages)["summary"]
    r = work(m, sell, pages)
    assert r["ok"] and "profit" in r["summary"]
    before = m.store.cash(1, plan["id"])
    assert m._payouts(m.c()) == []  # not paid yet
    m.c.days(3)
    news = m._payouts(m.c())
    fee = round(15800 * 13.25 / 100)
    assert m.store.cash(1, plan["id"]) == before + 15800 - fee
    assert "paid out" in news[0] and "profit" in news[0]
    assert m.store.holding(h["id"])["paid"] == 1 and m._payouts(m.c()) == []
    assert m.ledger("1")["entries"][0]["kind"] == "payout"


def test_a_plan_that_loses_half_is_retired_with_its_lesson_and_the_money_goes_back(m):
    plan = funded_plan(m, 100_000)
    with m.store.db.transaction() as conn:
        m.store.record(conn, 1, "buy", plan["id"], -60_000, "a bad buy that was written off")
    m.c.days(29)
    assert m._retire_weak(m.c()) == []  # too soon to judge
    m.c.days(2)
    news = m._retire_weak(m.c())
    assert "lost more than half" in news[0] and m.store.plan(plan["id"])["status"] == "retired"
    assert m.store.cash(1, plan["id"]) == 0 and m.store.cash(1, None) == 40_000
    assert "Estate-sale antiques" in m.store.get("lessons")[0] and m._free_slot() == 1


def test_an_idle_plan_is_retired_and_a_way_is_tried_at_most_twice(m):
    way = proven_way(m)
    for _ in range(2):
        plan = add_plan(m, way)
        with m.store.db.transaction() as conn:
            m.store.record(conn, 1, "allocate", plan["id"], 10_000, "test money")
        m.c.days(46)
        assert "no deal" in m._retire_weak(m.c())[0]
    assert m._usable_way(1) is None
    assert m._usable_way(2)["id"] == way["id"]  # each tier tries ways on its own


def test_a_plan_without_money_yet_is_never_retired_or_worked(m):
    plan = add_plan(m, proven_way(m), slot=9)  # tier 2: no money until tier 1 ends
    m.c.days(100)
    assert m._retire_weak(m.c()) == [] and m.store.plan(plan["id"])["status"] == "active"
    assert m._workable() == [] and m._work()["summary"] == "No plan has money or goods to work with yet."


def test_reaching_a_million_in_cash_records_the_win_and_starts_over(m):
    plan = funded_plan(m, GOAL_CENTS)
    news = m._check_win(m.c())
    assert "Starting over with run 2" in news[0] and m.run() == 2
    assert m.store.get("wins")[0]["cash_cents"] == GOAL_CENTS and m.store.plan(plan["id"])["status"] == "retired"
    assert m.total() == 0 and m.status()["plans"] == []
    m._grant(m.c())
    assert m.store.grants(2) == 1  # a new run gets the same seed rules


def test_milestones_and_a_daily_report_go_to_the_nexus_bot(m):
    funded_plan(m, 2_600_000)
    m.w.rounds = []
    m.tick()
    assert any("reached $25,000.00" in t for t in m.sent) and any("Daily report" in t for t in m.sent)
    n = len(m.sent)
    m.tick()
    assert not any("Daily report" in t for t in m.sent[n:])  # once a day
    assert all(t.startswith("2 a Million: ") for t in m.sent)


def test_the_rounds_take_turns_and_skip_what_has_nothing_to_do(m):
    m._ensure_started(m.c())
    assert m._next_kind(m.c()) == "discover"
    m.store.add_way("Idea", "x", "x", [], 0, [])
    assert m._next_kind(m.c()) == "verify"  # discover's turn passed; verify has a way waiting
    assert m._next_kind(m.c()) == "compare"
    assert m._next_kind(m.c()) == "plan"
    assert m._next_kind(m.c()) == "discover"  # no plan to work yet


def test_status_and_reports(m):
    plan = funded_plan(m, 50_000)
    s = m.status()
    assert s["plans"][0]["title"] == "Estate-sale antiques" and s["free_slots"] == 23 and s["catalog"] == 1
    assert "practice money" in s["money"] and s["limits"] == ["no GED or high school diploma", "no driver's license"]
    assert m.plan_report()["plans"][0]["way"] == "Antique flipping"
    assert m.plan_report("estate")["plans"][0]["slot"] == plan["slot"]
    with pytest.raises(NotFound):
        m.plan_report("7")
    assert "5,000.00" in " ".join(m.how()["money_rules"])


def test_a_failing_round_is_logged_and_a_brain_outage_is_passed_to_the_clock(m):
    m.w.rounds = [[page(1, "x")]]
    m.t.queue("million discover", LLMError("no model", kind="unavailable"))
    with pytest.raises(LLMError):
        m.tick()


def test_the_clock_waits_while_held_or_off_and_backs_off_when_no_brain_answers(m):
    on, held = [True], [False]
    clock = MillionClock(m, lambda: on[0], lambda: 900)
    clock.hold = lambda: held[0]
    m.w.rounds = []
    assert clock.step() == 900 and clock.rounds == 1
    held[0] = True
    assert clock.step() == 60 and clock.rounds == 1
    held[0], on[0] = False, False
    assert clock.step() == 60
    on[0] = True
    m.store.put("turn", 0)
    m.w.rounds = [[page(1, "x")]]
    m.t.queue("million discover", LLMError("no model", kind="unavailable"))
    assert clock.step() == 60 and clock.failures == 1 and "no model" in m.problem
    clock.start_delay = 3600
    clock.start()
    assert clock.running
    clock.stop()
    assert not clock.running


def test_a_cost_per_unit_is_charged_for_every_unit(m):
    pages = [page(1, "Freight $3.00 per barrel. Broker fee $150.00 per entry.")]
    costs = m._costs([{"label": "freight", "usd": "3", "per_unit": True, "source": 1},
                      {"label": "customs broker", "usd": "150", "source": 1}], pages, 0, 1000)
    assert [c["cents"] for c in costs] == [300_000, 15_000] and costs[0]["each_cents"] == 300
    assert per_unit_on_page("$3.00 USD per barrel", 300) and per_unit_on_page("Freight per barrel: $3.00", 300)
    assert per_unit_on_page("Shipping $3/tripod", 300) and not per_unit_on_page("Storage per month: $150", 15000)
    assert not per_unit_on_page("Gold coin $5 each\n$20 surcharge", 2000)  # a flat fee on the next line
    assert per_unit_on_page("Freight per barrel:\xa0$3", 300)
    assert not per_unit_on_page("Freight $3 per barrel $20 broker fee", 2000)
    assert not per_unit_on_page("Freight HK$3 per barrel $20 broker fee", 2000)  # a label needs ':' right before
    assert not per_unit_on_page("Freight per 100: $20", 2000) and not per_unit_on_page("$20 per 100", 2000)
    assert dollar_amounts("US$3.000,50") == set()  # a decimal comma is never read as $3
    with pytest.raises(Refused, match="for each unit"):  # a fee per entry isn't charged per barrel
        m._costs([{"label": "customs broker", "usd": "150", "per_unit": True, "source": 1}], pages, 0, 1000)


# ---- 8 plans for each tier, and the leaderboard -------------------------------------------------
def tier_plan(m, slot, title, way=None):
    m._ensure_started(m.c())
    way = way or proven_way(m, f"Way for {title}")
    return m.store.add_plan(m.run(), slot, way["id"], title, "x", ["a", "b", "c"], [], "buy", "sell", 0, True)


def test_each_tier_has_its_own_8_plans_and_its_money_only_goes_to_them(m):
    from jarvis_books.million.store import tier_of
    assert SLOTS == 8 and [tier_of(s) for s in (1, 8, 9, 16, 17, 24)] == [1, 1, 2, 2, 3, 3]
    t1, t2, t3 = tier_plan(m, 1, "Tier one plan"), tier_plan(m, 9, "Tier two plan"), tier_plan(m, 17, "Tier three plan")
    m._grant(m.c())
    m._share_pool()
    assert m.store.cash(1, t1["id"]) == GRANT_CENTS // 8 and m.store.cash(1, None, 1) == GRANT_CENTS * 7 // 8
    assert m.store.cash(1, t2["id"]) == 0 and m.store.cash(1, t3["id"]) == 0  # tier 1's money stays in tier 1
    m.c.now = add_months(START, 4)
    m._grant(m.c())
    m._share_pool()
    assert m.store.cash(1, t2["id"]) == TIER2_CENTS // 8 and m.store.cash(1, None, 2) == TIER2_CENTS * 7 // 8
    assert m.store.cash(1, t3["id"]) == TIER3_CENTS // 8 and m.store.cash(1, None, 3) == TIER3_CENTS * 7 // 8
    assert m.store.cash(1, t1["id"]) == GRANT_CENTS * 4 // 8  # tier 1 got only its own 4 payments
    assert m.tier_value(1) == 4 * GRANT_CENTS and m.tier_value(2) == TIER2_CENTS and m.tier_value(3) == TIER3_CENTS
    assert m.total() == m.tier_value(1) + m.tier_value(2) + m.tier_value(3)
    tiers = {t["tier"]: t for t in m.status()["tiers"]}
    assert tiers[2]["payments"] == 1 and tiers[2]["given"] == "$2,000.00" and tiers[2]["slots"] == "9-16"
    with pytest.raises(ValueError):
        with m.store.db.transaction() as conn:
            m.store.record(conn, 1, "grant", None, 100, "a pool move must say its tier")


def test_plans_fill_tier_1_first_then_tiers_2_and_3_each_choosing_ways_on_its_own(m):
    m._ensure_started(m.c())
    way = proven_way(m)
    plan = {"title": "Estate-sale antiques", "summary": "buy and resell", "steps": ["find", "buy", "sell"],
            "risks": [], "buy_search": "estate sale antiques", "sell_search": "antiques sold"}
    for slot in range(1, 9):
        m.store.add_plan(1, slot, way["id"], f"p{slot}", "", ["a", "b", "c"], [], "b", "s", 0, True)
    assert m._free_slot() == 9 and m._usable_way(1) is None
    m.t.queue("million plan", plan)
    r = m._plan()
    made = m.store.plan(r["plan"])
    assert made["slot"] == 9 and made["way_id"] == way["id"]  # tier 2 runs the same way with its own money
    ask = m.t.asked[-1][1]
    assert "slot 9 of 24 (tier 2: $2,000.00 every 2 weeks forever)" in ask and "no money yet" in ask
    assert "$250.00 each per payment" in ask and "New plan 9 in tier 2" in r["news"][0]
    assert m._find_plan("tier 2 plan 1")["id"] == made["id"] == m._find_plan("9")["id"]
    assert m.plan_report("t2 plan 1")["plans"][0]["tier"] == 2


def test_the_leaderboard_ranks_every_plan_and_tier_with_all_details_and_how_long_each_has_run(m):
    good, bad = tier_plan(m, 1, "Good plan"), tier_plan(m, 2, "Bad plan")
    idle = tier_plan(m, 9, "Waiting plan")
    with m.store.db.transaction() as conn:
        m.store.record(conn, 1, "grant", None, 20_000, "money", tier=1)
        m.store.record(conn, 1, "allocate", None, -20_000, "to plans", tier=1)
        m.store.record(conn, 1, "allocate", good["id"], 10_000, "share")
        m.store.record(conn, 1, "allocate", bad["id"], 10_000, "share")
    m.c.days(3)
    m.store.db.execute("INSERT INTO holdings (plan_id, item, quantity, unit_cents, costs_cents, buy_url, bought_at, "
                       "ready_at, sold_at, sale_cents, sale_costs_cents, payout_at, paid) VALUES "
                       "(?, 'bowl', 1, 4000, 500, 'u', ?, ?, ?, 9000, 1000, ?, 1)",
                       (good["id"], m.c(), m.c(), m.c(), m.c()))
    with m.store.db.transaction() as conn:
        m.store.record(conn, 1, "buy", good["id"], -4500, "bought a bowl")
        m.store.record(conn, 1, "payout", good["id"], 8000, "sold the bowl")
        m.store.record(conn, 1, "buy", bad["id"], -3000, "a write-off")
    m.store.touch_plan(good["id"], traded=True)
    m.c.days(40)
    board = m.leaderboard()
    first, second, third = board["plans"]
    assert (first["title"], second["title"], third["title"]) == ("Good plan", "Waiting plan", "Bad plan")
    assert first["rank"] == 1 and first["tier"] == 1 and first["gain"] == "$35.00" and first["return_percent"] == 35.0
    assert first["sales"] == 1 and first["winning_sales"] == 1 and first["best_sale"] == "$35.00"
    assert first["running_for"] == "1 month 13 days" and first["with_money_for"] == "1 month 13 days"
    assert first["since_last_trade"] == "1 month 10 days" and first["status"] == "working"
    assert third["gain"] == "-$30.00" and third["return_percent"] == -30.0
    assert second["with_money_for"] == "no money yet" and second["return_percent"] is None
    assert board["tiers"][0]["tier"] == 1 and board["tiers"][0]["gain"] == "$5.00"
    assert board["tiers"][0]["time_with_money"] == "1 month 13 days"
    assert board["tiers"][1]["starts_in"] and board["run_length"] == "1 month 13 days"
    m.store.retire_plan(good["id"], "test")
    assert m.leaderboard()["plans"][-1]["status"] == "retired"  # retired plans rank after working ones
    assert idle["slot"] == 9


def test_span_says_lengths_of_time_in_plain_words():
    from jarvis_books.million.engine import span
    assert span(30) == "under a minute" and span(3600 + 120) == "1 hour 2 minutes"
    assert span(2 * DAY + 3600 * 5) == "2 days 5 hours" and span(400 * DAY) == "1 year 1 month"


def test_an_old_database_moves_tier_money_to_its_own_tier(tmp_path):
    from jarvis_books.million.store import MIGRATIONS
    from jarvis_books.storage.db import Database
    old = Database(tmp_path / "million.db", migrations={1: MIGRATIONS[1]})
    old.execute("INSERT INTO plans (run, slot, title, started_at) VALUES (1, 3, 'old plan', 0)")
    for kind, plan_id, amount in (("grant", None, 500_000), ("grant2", None, 200_000), ("grant3", None, 1_000_000),
                                  ("allocate", 1, 62_500)):
        old.execute("INSERT INTO ledger (run, at, kind, plan_id, cents) VALUES (1, 0, ?, ?, ?)",
                    (kind, plan_id, amount))
    old.close()
    store = MillionStore(tmp_path)
    assert store.cash(1, None, 2) == 200_000 and store.cash(1, None, 3) == 1_000_000
    assert store.tier_cash(1, 1) == 500_000 + 62_500 and store.cash(1, 1) == 62_500
    store.close()


def test_a_tier_with_no_way_left_to_try_doesnt_stop_the_other_tiers_planning(m):
    m._ensure_started(m.c())
    way = proven_way(m)
    for _ in range(2):  # tier 1 tried this way twice: nothing left for its slot 1
        m.store.retire_plan(m.store.add_plan(1, 1, way["id"], "t", "", ["a", "b", "c"], [], "b", "s", 0, True)["id"],
                            "no deal")
    assert m._free_slot() == 1 and m._usable_way(1) is None
    assert m._slot_and_way() == (9, m.store.way(way["id"]))
    m.t.queue("million plan", {"title": "Tier two try", "summary": "s", "steps": ["a", "b", "c"], "risks": [],
                               "buy_search": "b", "sell_search": "s"})
    assert m.store.plan(m._plan()["plan"])["slot"] == 9


def test_a_retired_plan_keeps_what_it_made_on_the_leaderboard(m):
    winner, loser = tier_plan(m, 1, "Winner"), tier_plan(m, 2, "Loser")
    with m.store.db.transaction() as conn:
        m.store.record(conn, 1, "grant", None, 20_000, "money", tier=1)
        m.store.record(conn, 1, "allocate", None, -20_000, "to plans", tier=1)
        m.store.record(conn, 1, "allocate", winner["id"], 10_000, "share")
        m.store.record(conn, 1, "allocate", loser["id"], 10_000, "share")
        m.store.record(conn, 1, "payout", winner["id"], 5_000, "a good sale")
        m.store.record(conn, 1, "buy", loser["id"], -6_000, "a bad buy")
    m.c.days(31)
    for plan in (winner, loser):  # retiring hands each plan's cash back to tier 1's pool
        cash = m.store.cash(1, plan["id"])
        with m.store.db.transaction() as conn:
            m.store.record(conn, 1, "return", plan["id"], -cash, "back to the pool")
            m.store.record(conn, 1, "return", None, cash, "back from the plan", tier=1)
        m.store.retire_plan(plan["id"], "test")
    rows = {r["title"]: r for r in m.leaderboard()["plans"]}
    assert rows["Winner"]["given"] == "$100.00" and rows["Winner"]["gain"] == "$50.00"
    assert rows["Winner"]["return_percent"] == 50.0 and rows["Winner"]["value"] == "$150.00"
    assert rows["Loser"]["gain"] == "-$60.00" and rows["Loser"]["return_percent"] == -60.0
