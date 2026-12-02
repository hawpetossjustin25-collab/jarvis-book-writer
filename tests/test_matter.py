"""The Matter Compiler: the world simulation, the save and real-clock pace, the player's moves, the leaderboard,
the Real-World Acceleration evidence rules and Jarvis's tools."""
from __future__ import annotations

import copy
import datetime as dt
import json

import pytest

from jarvis_books.assistant.matter_tools import MATTER_DECLARATIONS
from jarvis_books.assistant.permissions import CHANGE, READ, SAFE, SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.tools import TABS, ToolBox
from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.jobs import JobManager
from jarvis_books.matter import MatterClock, MatterGame, World, new_state, usd
from jarvis_books.matter import data as D
from jarvis_books.matter.world import world_adoption

T0 = 1_800_000_000.0
DAY = D.REAL_SECONDS_PER_DAY


@pytest.fixture
def clock():
    return {"now": T0}


@pytest.fixture
def game(tmp_path, clock):
    g = MatterGame(tmp_path / "game" / "matter.db", clock=lambda: clock["now"], seed=11)
    g.start()
    yield g
    g.close()


def run(state, days):
    w = World(state)
    out = []
    for _ in range(days):
        out += w.step()
    return out


def world_pop(state):
    return sum(r["pop"] for r in state["regions"].values())


# ---- the world -------------------------------------------------------------------------------------
def test_the_opening_world_is_earth_on_distribution_day():
    s = new_state(1, dt.date(2027, 1, 1), T0)
    assert set(s["regions"]) == set(D.REGIONS)
    assert D.POPULATION_X == 3
    assert 3 * 8.0e9 < world_pop(s) < 3 * 8.3e9
    gdp = sum(r["nominal_gdp"] for r in s["regions"].values()) * 365
    assert 3 * 100e12 < gdp < 3 * 115e12  # three times the people with today's income per person
    assert all(r["compilers"] == 0 for r in s["regions"].values())
    assert s["company"]["cash"] == D.COMPANY_CASH and s["day"] == 0
    assert sum(sum(r["cap"].values()) for r in s["regions"].values()) * 365 == pytest.approx(gdp)


def test_free_compilers_go_to_every_region_and_nobody_gets_two():
    s = new_state(2, dt.date(2027, 1, 1), T0)
    run(s, 10)
    c = s["company"]
    held = sum(r["compilers"] for r in s["regions"].values())
    assert held == c["shipped_total"] - s["totals"]["compilers_retired"] > 0  # a dead owner's compiler is retired
    assert all(0 < r["compilers"] <= r["pop"] for r in s["regions"].values())
    # proportional to the people still waiting: India and China get far more than Japan
    assert s["regions"]["India"]["compilers"] > 5 * s["regions"]["Japan"]["compilers"]
    assert held <= 10 * sum(D.START_LINES.values()) * D.LINE_CAPACITY * D.WORK_DAYS_PER_DAY


def test_everyone_eventually_has_one_and_shipping_stops():
    s = new_state(3, dt.date(2027, 1, 1), T0)
    for r in s["regions"].values():
        r["compilers"] = r["pop"] - 10
    run(s, 2)
    assert all(r["pop"] == r["compilers"] for r in s["regions"].values())  # today's babies already have theirs
    shipped = s["company"]["shipped_total"]
    run(s, 1)
    # the next day ships one to each newborn and to each newcomer who didn't bring their own, nothing more
    new = sum(r["births"] + r["moved_in"] - r["carry_in"] for r in s["regions"].values())
    assert s["company"]["shipped_total"] - shipped == new
    assert all(r["pop"] == r["compilers"] for r in s["regions"].values())


def test_population_and_money_add_up_every_day():
    s = new_state(4, dt.date(2027, 1, 1), T0)
    run(s, 200)
    for _ in range(30):
        before = {n: r["pop"] for n, r in s["regions"].items()}
        debt = {n: r["gov_debt"] for n, r in s["regions"].items()}
        run(s, 1)
        for n, r in s["regions"].items():
            assert r["pop"] == before[n] + r["births"] - r["deaths"] + r["moved_in"] - r["moved_out"]
            assert r["C"] + r["I"] + r["G"] + r["X"] - r["M"] == pytest.approx(r["nominal_gdp"], rel=1e-9)
            assert r["gov_debt"] - debt[n] == pytest.approx(r["G"] - r["gov_revenue"], rel=1e-9)
            assert r["employed"] <= r["labour_force"]
        assert sum(r["moved_in"] for r in s["regions"].values()) == sum(r["moved_out"] for r in s["regions"].values())
        assert sum(r["X"] for r in s["regions"].values()) == pytest.approx(sum(r["M"] for r in s["regions"].values()))
    for b in s["businesses"]:
        assert b["cash"] == pytest.approx(b["capital"] + b["revenue_total"] - b["cost_total"])


def test_compilers_raise_output_and_prices_follow():
    s = new_state(5, dt.date(2027, 1, 1), T0)
    start = {n: r["real_gdp"] for n, r in s["regions"].items()}
    run(s, 365 * 3)
    assert world_adoption(s) > 0.15  # three times today's people take longer to reach than today's 8 billion
    for n, r in s["regions"].items():
        assert r["real_gdp"] > start[n]
        assert 0.5 < r["price"] < 2.0
    assert s["tallest_m"] >= 828.0


def test_the_same_seed_makes_the_same_world_and_another_seed_a_different_one():
    a, b, c = (new_state(seed, dt.date(2027, 1, 1), T0) for seed in (7, 7, 8))
    run(a, 120)
    run(b, 120)
    run(c, 120)
    assert a == b and a != c


def test_one_long_run_equals_saved_short_runs():
    s = new_state(9, dt.date(2027, 1, 1), T0)
    long_ = copy.deepcopy(s)
    run(long_, 90)
    for _ in range(9):
        s = json.loads(json.dumps(s))
        run(s, 10)
    assert s == long_


def test_research_moves_through_the_stages_in_order_and_medicine_lowers_death_rates():
    s = new_state(12, dt.date(2027, 1, 1), T0)
    for r in s["regions"].values():
        r["compilers"] = r["pop"]
    out = run(s, 365 * 8)
    done = [r for k, r in out if k == "research"]
    assert done and {p["status"] for p in done} <= {"approved", "failed"}
    for p in done + s["research"]:
        stages = [h[1] for h in p["history"]]
        assert stages == list(D.STAGES[:len(stages)])
    approved = [p for p in done if p["status"] == "approved"]
    assert approved and all(p["history"][-1][1] == "approved application" for p in approved)
    if any(p["field"] == "medicine" for p in approved):
        assert s["health"] < 1.0
    assert s["health"] >= 0.75


def test_the_compiler_improves_production_and_remembers_failures():
    s = new_state(13, dt.date(2027, 1, 1), T0)
    cost = s["company"]["unit_cost"]
    out = run(s, 365 * 3)
    entries = [r for k, r in out if k == "knowledge"]
    made = [e for e in entries if e["result"] == "incorporated"]
    failed = [e for e in entries if e["result"] == "failed"]
    assert made and len(failed) == s["totals"]["failed_experiments"]
    for e in made:
        assert s["company"]["knowledge"][e["sector"]][e["process"]] >= e["level"]
        assert 0 < e["gain"] <= 0.03 / e["level"]
    keys = [(e["sector"], e["process"], e["level"]) for e in made]
    assert len(keys) == len(set(keys))  # nothing is discovered twice
    if any(e["sector"] in ("machines", "robotics", "electronics") for e in made):
        assert s["company"]["unit_cost"] < cost
    assert all(v <= D.TECH_CAP for v in s["tech"].values())


def test_businesses_open_grow_and_close_with_honest_books():
    s = new_state(14, dt.date(2027, 1, 1), T0)
    for r in s["regions"].values():
        r["compilers"] = r["pop"] // 2
    out = run(s, 400)
    closed = [r for k, r in out if k == "business"]
    assert s["totals"]["businesses_founded"] == len(s["businesses"]) + len(closed)
    assert all(b["status"] == "closed" and b["cash"] < 0 for b in closed)
    assert len(s["businesses"]) <= D.MAX_NOTABLE_BUSINESSES


def test_a_company_out_of_credit_stops_shipping_until_it_recovers():
    s = new_state(15, dt.date(2027, 1, 1), T0)
    s["company"]["cash"] = -D.COMPANY_CREDIT - 1
    out = run(s, 1)
    assert s["company"]["paused"] and s["company"]["shipped_total"] == 0
    assert any("paused" in r["text"] for k, r in out if k == "event")
    s["company"]["cash"] = 1e9
    out = run(s, 1)
    assert not s["company"]["paused"] and s["company"]["shipped_total"] > 0


def test_spending_to_the_credit_line_on_day_zero_still_ships(game, clock):
    c = game.state["company"]
    lines = int((c["cash"] + D.COMPANY_CREDIT) // c["line_cost"])
    game.build_lines("India", lines)
    assert c["cash"] - c["line_cost"] < -D.COMPANY_CREDIT  # every dollar of credit is spent
    clock["now"] += DAY
    game.catch_up()
    c = game.state["company"]
    assert c["shipped_total"] > 0 and c["revenue_total"] > 0  # compilers out there earn feedstock money


@pytest.mark.parametrize("days", [1, 30, 365, 3652])
def test_the_world_stays_sound_for_years(days):
    s = new_state(21, dt.date(2027, 1, 1), T0)
    run(s, days)
    assert s["day"] == days
    for r in s["regions"].values():
        assert r["pop"] > 0 and 0 <= r["compilers"] <= r["pop"] and 0.02 <= r["u"] <= 0.6
        assert 0.05 < r["price"] < 50
    assert all(1.0 <= v <= D.TECH_CAP for v in s["tech"].values())


def test_population_levels_off_instead_of_growing_forever():
    # with a game day every 40 s the world lives centuries; fixed birth rates would grow it without end
    s = new_state(3, dt.date(2027, 1, 1), T0)
    w = World(s)
    nigeria = s["regions"]["Nigeria"]["birth_rate"]
    fullest = 0.0
    for _ in range(150):
        for _ in range(365):
            w._population()
        assert all(r["pop"] > 0 for r in s["regions"].values())
        fullest = max([fullest] + [r["pop"] / w.room(r) for r in s["regions"].values()])
    assert 0.9 < fullest <= 1.15  # the fastest-growing regions fill up, overshoot a little and level off
    assert s["regions"]["Nigeria"]["birth_rate"] < nigeria / 2


def test_births_fall_with_prosperity_and_below_replacement_when_crowded():
    s, poorer = new_state(3, dt.date(2027, 1, 1), T0), new_state(3, dt.date(2027, 1, 1), T0)
    w, wp = World(s), World(poorer)
    rich, poor = s["regions"]["Pakistan"], poorer["regions"]["Pakistan"]
    rich["real_gdp"] *= 6  # six times richer per person than at the start
    crowded = s["regions"]["Japan"]
    crowded["pop"] = int(w.room(crowded) * 2)
    start = crowded["pop"]
    for _ in range(30 * 365):
        w._population()
        wp._population()
    assert rich["birth_rate"] < poor["birth_rate"] - 2
    assert crowded["birth_rate"] < crowded["death_rate"] * s["health"]
    assert crowded["pop"] < start


def test_the_economy_levels_off_and_prices_come_back_toward_one():
    # centuries pass in weeks of real time, so neither output per person nor prices may compound without end
    s = new_state(3, dt.date(2027, 1, 1), T0)
    w = World(s)
    rich, dear, cheap = s["regions"]["United States"], s["regions"]["Japan"], s["regions"]["Brazil"]
    for sector in rich["cap"]:
        rich["cap"][sector] *= 3 * D.FRONTIER_INCOME / (sum(rich["cap"].values()) * 365 / rich["pop"])
    dear["price"], cheap["price"] = 40.0, 0.08

    def per_person(r):
        return sum(r["cap"].values()) * 365 / r["pop"]

    above = per_person(rich)
    for _ in range(30 * 365):
        w._economy()
    assert per_person(rich) < above  # past the frontier, capital wears out faster than it is replaced
    assert 0.5 < dear["price"] < 5 and 0.5 < cheap["price"] < 5
    for r in s["regions"].values():
        assert r is rich or per_person(r) < D.FRONTIER_INCOME


def test_old_history_is_thinned_but_memory_board_and_projects_are_kept(game, clock, monkeypatch):
    for name, value in (("KEEP_HISTORY_DAYS", 120), ("KEEP_MAJOR_DAYS", 400), ("KEEP_BOARD", 3),
                        ("PRUNE_EVERY", 50), ("MAX_ACTIVE_INVENTIONS", 40)):
        monkeypatch.setattr(D, name, value)
    clock["now"] += DAY * 60
    game.catch_up()
    old = game.inventions(100)[-1]
    project = game.investigate(old["id"])
    mine = game.submit("Hawpetoss Phone", "phones and communications", "a phone that never drops calls", "justin")
    clock["now"] += DAY * 640
    game.catch_up()
    day, q = game.state["day"], game.store.query
    assert day == 700
    knowledge = q("SELECT count(*) AS n FROM knowledge")[0]["n"]
    assert knowledge == game.state["totals"]["improvements"] + game.state["totals"]["failed_experiments"]
    assert q("SELECT count(*) AS n FROM events WHERE day < ? AND importance < 3", (day - 120 - 50,))[0]["n"] == 0
    assert q("SELECT count(*) AS n FROM events WHERE day < ?", (day - 400 - 50,))[0]["n"] == 0
    assert q("SELECT count(*) AS n FROM events WHERE day >= ?", (day - 120,))[0]["n"] > 0
    assert q("SELECT count(*) AS n FROM research WHERE ended < ?", (day - 120 - 50,))[0]["n"] == 0
    kept = {r["id"] for r in q("SELECT id FROM inventions")}
    assert len(kept) < game.state["totals"]["inventions"]
    assert old["id"] in kept and mine["id"] in kept and {i["id"] for i in game.state["inventions"]} <= kept
    assert game.investigate(old["id"])["id"] == project["id"]
    active = [i["id"] for i in game.state["inventions"]]
    for cat in D.LEADERBOARD:
        spare = q("SELECT count(*) AS n FROM inventions WHERE category=? AND day < ? AND submitted_by='' AND id != ?"
                  " AND id NOT IN (SELECT j.value FROM people, json_each(people.data, '$.inventions') AS j)"
                  " AND id NOT IN (SELECT json_extract(data, '$.named_for') FROM people)"
                  " AND id NOT IN (SELECT json_extract(data, '$.invention') FROM collective_projects)"
                  f" AND id NOT IN ({','.join('?' * len(active))})", (cat, day - 120 - 50, old["id"], *active))
        assert spare[0]["n"] <= 3
    assert all(game.leaderboard(limit=3)["leaderboard"].values())


def test_people_work_two_days_in_every_calendar_day(game, clock):
    assert D.WORK_DAYS_PER_DAY == 2
    s = new_state(6, dt.date(2027, 1, 1), T0)
    s["research"].append({"id": "R999", "field": "materials", "aim": "stronger concrete", "org": "Test Lab",
                          "region": "India", "started": 0, "stage": 0, "days_left": 10,
                          "history": [[0, D.STAGES[0]]], "status": "active", "ended": None})
    run(s, 4)
    assert s["day"] == 4 and s["work_days"] == 8
    lab = [p for p in s["research"] if p["id"] == "R999"]
    assert lab and lab[0]["days_left"] == 2  # 10 work days of research, 8 done in 4 calendar days
    run(s, 1)
    assert not [p for p in s["research"] if p["id"] == "R999" and p["stage"] == 0]  # its stage ended on day 5
    clock["now"] += 3 * DAY
    game.catch_up()
    st = game.status()
    assert st["day"] == 3 and st["work_days"] == 6 and st["work_days_per_day"] == 2
    assert st["company"]["ships_per_day"] == st["company"]["lines_running"] * D.LINE_CAPACITY * 2


def test_aging_follows_the_calendar_not_the_work_days(monkeypatch):
    def first_day(work_days):
        monkeypatch.setattr(D, "WORK_DAYS_PER_DAY", work_days)
        s = new_state(7, dt.date(2027, 1, 1), T0)
        expect = {n: int(r["pop"] * r["death_rate"] * s["health"] / 1000.0 / 365.0) for n, r in s["regions"].items()}
        run(s, 1)
        return s, expect

    one, expect = first_day(1)
    two, _ = first_day(2)
    assert two["work_days"] == 2 * one["work_days"] == 2
    for n in D.REGIONS:  # one calendar day of births and deaths, however many work days people fit into it
        assert two["regions"][n]["deaths"] == one["regions"][n]["deaths"] == expect[n] > 0
        assert two["regions"][n]["births"] == one["regions"][n]["births"] > 0
    assert two["company"]["shipped_total"] > one["company"]["shipped_total"]  # the work itself doubles


def test_a_save_from_before_work_days_counts_one_a_day():
    s = new_state(8, dt.date(2027, 1, 1), T0)
    run(s, 3)
    old = json.loads(json.dumps(s))
    del old["work_days"]
    run(old, 1)
    assert old["day"] == 4 and old["work_days"] == 3 + D.WORK_DAYS_PER_DAY


# ---- the save and the real clock --------------------------------------------------------------------------
def test_game_day_is_forty_real_seconds(game, clock):
    assert DAY == 40
    clock["now"] += DAY - 1
    assert game.due_day() == 0 and game.catch_up()["days"] == 0
    clock["now"] += 1
    assert game.due_day() == 1 and game.catch_up()["days"] == 1
    assert game.status()["date"] == (dt.date.fromtimestamp(T0) + dt.timedelta(days=1)).isoformat()


def test_the_world_catches_up_after_time_away_and_survives_a_restart(tmp_path, clock):
    path = tmp_path / "matter.db"
    g = MatterGame(path, clock=lambda: clock["now"], seed=5)
    g.start()
    g.close()
    clock["now"] += DAY * 365 + DAY // 2  # a year of game time: about 4 hours away
    g2 = MatterGame(path, clock=lambda: clock["now"])
    assert g2.state["day"] == 0 and g2.status()["days_behind"] == 365
    assert g2.catch_up() == {"from_day": 0, "to_day": 365, "days": 365}
    assert g2.catch_up()["days"] == 0  # no day is played twice
    g2.close()
    g3 = MatterGame(path, clock=lambda: clock["now"])
    assert g3.state["day"] == 365
    reference = new_state(5, g3.state and dt.date.fromisoformat(g3.state["start_date"]), T0)
    run(reference, 365)
    assert reference == g3.state  # catching up gives exactly the world that playing live would have
    ids = [r["id"] for r in g3.store.query("SELECT id FROM events")]
    assert len(ids) == len(set(ids))
    g3.close()


def test_briefing_reports_what_changed_since_last_time(game, clock):
    clock["now"] += DAY * 400
    game.catch_up()
    b = game.briefing()
    assert b["days"] == 400 and b["changes"]["compilers"]["now"] > b["changes"]["compilers"]["was"] == 0
    assert all(e["day"] <= 400 for e in b["events"]) and len(b["events"]) <= 12
    assert game.briefing()["days"] == 0  # seen now


def test_clock_runs_in_batches_and_respects_the_switch(game, clock):
    clock["now"] += DAY * 120
    on = {"v": False}
    mc = MatterClock(game, enabled=lambda: on["v"])
    assert mc.tick() is None and game.state["day"] == 0
    on["v"] = True
    batches = []
    game.listeners.append(batches.append)
    assert mc.tick()["days"] == 120
    assert len(batches) == 3  # 50 + 50 + 20


def test_restore_rolls_back_to_a_snapshot_and_forgets_what_came_after(game, clock):
    clock["now"] += DAY * 95
    game.catch_up()
    assert [s["day"] for s in game.store.snapshots()] == [0, 30, 60, 90]
    out = game.restore(60)
    assert out["restored_day"] == 60 and game.state["day"] == 60 and game.due_day() == 60
    assert not game.store.query("SELECT id FROM events WHERE day > 60")
    assert [s["day"] for s in game.store.snapshots()] == [0, 30, 60]
    with pytest.raises(NotFound):
        game.restore(45)


# ---- the player's moves ---------------------------------------------------------------------------------
def test_building_lines_costs_money_and_ships_more_once_built(game, clock):
    cash = game.state["company"]["cash"]
    r = game.build_lines("Brazil", 20)
    assert r["built"] and game.state["company"]["cash"] == pytest.approx(cash - r["cost"])
    assert game.status()["company"]["lines_building"] == 20
    clock["now"] += DAY * 31
    game.catch_up()
    assert game.status()["company"]["lines_running"] == sum(D.START_LINES.values()) + 20
    with pytest.raises(ValidationError):
        game.build_lines("Atlantis", 1)
    with pytest.raises(ValidationError):
        game.build_lines("Brazil", 501)
    with pytest.raises(ValidationError, match="more than the company's cash"):
        game.build_lines("Brazil", 500)


def test_asked_improvements_go_first_and_end_in_the_knowledge_memory(game, clock):
    q = game.improve("vehicles", "assembly")
    assert q["queued"] and q["process"] == "assembly"
    with pytest.raises(ValidationError):
        game.improve("magic")
    clock["now"] += DAY * 400
    game.catch_up()
    k = game.knowledge()
    asked = [e for e in k["entries"] if e["asked"]]
    assert asked and asked[-1]["sector"] == "vehicles" and asked[-1]["process"] == "assembly"
    assert all(e["date"] for e in k["entries"])


def test_company_settings_are_checked(game):
    assert game.configure(rd_budget=5e7, self_evolution=False, name="Justin Compilers")["self_evolution"] is False
    assert game.status()["company"]["name"] == "Justin Compilers"
    with pytest.raises(ValidationError):
        game.configure(rd_budget=-1)


def test_leaderboard_ranks_by_score_and_takes_submissions(game, clock):
    clock["now"] += DAY * 300
    game.catch_up()
    r = game.submit("Hawpetoss Phone", "phones and communications", "a phone that never drops calls", "jarvis")
    assert r["submitted"] and r["submitted_by"] == "Jarvis" and r["evidence"] == "simulated"
    board = game.leaderboard("phones and communications", limit=50)["leaderboard"]["phones and communications"]
    assert any(i["name"] == "Hawpetoss Phone" for i in board)
    scores = [i["score"] for i in board]
    assert scores == sorted(scores, reverse=True)
    assert set(game.leaderboard()["leaderboard"]) == set(D.LEADERBOARD)
    with pytest.raises(ValidationError):
        game.leaderboard("magic")
    with pytest.raises(ValidationError):
        game.submit("", "software")


def test_region_names_work_in_any_case(game):
    assert game.build_lines("india", 2)["region"] == "India"
    with pytest.raises(ValidationError):
        game.build_lines("atlantis", 2)


def test_asking_for_a_process_already_underway_joins_it(game):
    s = game.state
    w = World(s)
    import random
    w._start_project(random.Random(1), "vehicles", "assembly", False)
    game.improve("vehicles", "assembly")
    run(s, 1)
    same = [p for p in s["projects"] if p["sector"] == "vehicles" and p["process"] == "assembly"]
    assert len(same) == 1 and same[0]["asked"] and not s["company"]["queue"]


def test_resuming_lets_the_window_read_the_world_while_it_catches_up(game, clock, monkeypatch):
    import threading
    got = []
    real = game.catch_up

    def catch_up(*a, **k):
        t = threading.Thread(target=lambda: got.append(game.lock.acquire(timeout=2) and game.lock.release() is None))
        t.start()
        t.join()
        return real(*a, **k)
    monkeypatch.setattr(game, "catch_up", catch_up)
    clock["now"] += DAY * 3
    assert game.start()["resumed"] and got == [True]


def test_a_new_world_started_during_a_catch_up_is_not_moved_by_it(game, clock):
    clock["now"] += DAY * 200
    fresh = []

    def pause():
        if not fresh:
            fresh.append(game.start(reset=True))
    out = game.catch_up(pause=pause)
    assert fresh and out["days"] == 50
    assert game.state["day"] == 0 and game.due_day() == 0


# ---- Real-World Acceleration ------------------------------------------------------------------------------
def test_acceleration_only_a_person_moves_past_simulated(game, clock):
    clock["now"] += DAY * 60
    game.catch_up()
    inv = game.inventions(1)[0]
    p = game.investigate(inv["id"])
    assert p["evidence"] == "theoretical" and not p["proven"]
    assert "not real engineering" in p["scores"]["basis"]
    assert game.investigate(inv["id"])["id"] == p["id"]  # opened once
    assert game.simulate(p["id"])["evidence"] == "theoretical"  # needs 30 game days first
    with pytest.raises(ValidationError, match="must be simulated first"):
        game.set_evidence(p["id"], "prototype-tested", "Built a bench prototype at the shop")
    clock["now"] += DAY * 30
    game.catch_up()
    assert game.simulate(p["id"])["evidence"] == "simulated"
    with pytest.raises(ValidationError, match="what was built"):
        game.set_evidence(p["id"], "prototype-tested", "ok")
    with pytest.raises(ValidationError):
        game.set_evidence(p["id"], "simulated", "trying to go backwards here")
    with pytest.raises(ValidationError, match="prototype-tested first"):
        game.set_evidence(p["id"], "independently validated", "A lab checked it independently")
    p = game.set_evidence(p["id"], "prototype-tested", "Built a bench prototype at the shop and ran it")
    assert p["evidence"] == "prototype-tested" and not p["proven"]
    p = game.set_evidence(p["id"], "independently validated", "Checked by an outside lab, report on file")
    assert p["proven"] and [h[1] for h in p["history"]] == list(D.EVIDENCE)
    assert game.acceleration()["projects"][0]["id"] == p["id"]
    with pytest.raises(NotFound):
        game.investigate("I999999")


def test_usd_reads_like_money():
    assert usd(1.5e12) == "$1.50 trillion" and usd(-2e9) == "-$2.00 billion" and usd(950) == "$950"


# ---- Jarvis's tools ---------------------------------------------------------------------------------------
def test_jarvis_tools_play_the_game_behind_the_right_permissions(library, tmp_path, clock):
    names = {d["name"] for d in MATTER_DECLARATIONS}
    assert all(level_of(n) in (READ, SAFE, CHANGE) for n in names - {"game_tests_run_apps"})
    assert level_of("game_tests_run_apps") == SYSTEM  # it starts Blender and Godot
    assert level_of("matter_new_game") == CHANGE and level_of("matter_record_evidence") == CHANGE
    assert level_of("matter_status") == READ and level_of("matter_build_lines") == SAFE
    assert "games" in TABS and "game" not in TABS
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    g = MatterGame(tmp_path / "m.db", clock=lambda: clock["now"], seed=3)
    box.matter = g
    assert box.call("matter_status", {})["started"] is False
    assert box.call("matter_start", {})["started"] is True
    clock["now"] += DAY * 50
    assert box.call("matter_briefing", {})["days"] == 50  # asking for the briefing catches the world up first
    chosen = {d["name"] for d in box.select("what happened while I was gone in the matter compiler world")}
    assert "matter_briefing" in chosen
    assert {"matter_leaderboard"} <= {d["name"] for d in box.select("show the invention leaderboard")}
    assert box.call("matter_build_lines", {"region": "India", "lines": 5})["built"]
    assert box.call("matter_improve", {"sector": "robotics"})["queued"]
    assert len(box.call("matter_regions", {})["regions"]) == len(D.REGIONS)
    assert "error" in box.call("matter_research", {"status": "magic"})
    g.close()
