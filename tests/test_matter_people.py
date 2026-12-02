"""Numbered people, named innovators and the Collective in the Matter Compiler."""
from __future__ import annotations

import copy
import datetime as dt
import json
import random

import pytest

from jarvis_books.assistant.matter_tools import MATTER_DECLARATIONS
from jarvis_books.assistant.permissions import READ, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.jobs import JobManager
from jarvis_books.matter import MatterGame, World, new_state
from jarvis_books.matter import data as D
from jarvis_books.matter import people as P
from jarvis_books.quality import checks as C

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


@pytest.fixture(scope="module")
def grown():
    """A world 700 days on: named people, a Collective and finished Collective projects."""
    s = new_state(11, dt.date(2026, 1, 1), 0.0)
    w, out = World(s), []
    for _ in range(700):
        out += w.step()
    return s, out


def fresh():
    return new_state(5, dt.date(2026, 1, 1), 0.0)


def solo(monkeypatch, w: World):
    """Make every invention a one-person invention."""
    monkeypatch.setattr(D, "PERSON_SHARE", 1.0)
    w.s["businesses"] = []


def test_everyone_starts_as_a_number_and_babies_get_the_next_ones():
    s = fresh()
    assert s["people"]["issued"] == sum(r["pop"] for r in s["regions"].values())
    assert s["people"]["named"] == {} and s["people"]["collective"]["project"] is None
    issued = s["people"]["issued"]
    World(s).step()
    assert s["people"]["issued"] == issued + s["totals"]["births"] > issued


def test_tags_and_number_parsing():
    assert P.tag(42117) == "#0042117" and P.tag(24_377_107_096) == "#24377107096"
    assert P.parse_number("#0042117") == P.parse_number("person 42117") == P.parse_number("42117") == 42117
    assert P.parse_number("Ada Chen") == 0


def test_names_are_never_shared():
    names = [P.name_for(k) for k in range(P.NAME_BLOCK * 30)]
    assert len(set(names)) == len(names)
    assert P.name_for(0).count(" ") == 1 and ". " in P.name_for(P.NAME_BLOCK)
    assert P.name_for(1) != P.name_for(0)


def test_an_ordinary_invention_keeps_a_number_and_an_innovative_one_earns_a_name(monkeypatch):
    w = World(fresh())
    solo(monkeypatch, w)
    out: list = []
    plain = w.invent(random.Random(1), out, "machines", "Plain Chip", performance=D.INNOVATION_RATING - 1)
    assert plain["person"] and plain["inventor"].startswith(f"person {P.tag(plain['person'])}")
    assert w.s["people"]["named"] == {} and not [r for k, r in out if k == "person"]
    new = w.invent(random.Random(2), out, "machines", "Bright Chip", performance=D.INNOVATION_RATING)
    p = w.s["people"]["named"][str(new["person"])]
    assert new["inventor"] == f"{p['name']} ({P.tag(p['number'])})"
    assert p["named_for"] == new["id"] and p["inventions"] == [new["id"]] and p["best"] == D.INNOVATION_RATING
    assert w.s["people"]["collective"]["skill"] == pytest.approx(p["skill"]) and w.s["totals"]["named"] == 1
    assert any(k == "event" and "earned the name" in r["text"] and p["name"] in r["text"] for k, r in out)
    assert p["born"] < p["named_day"] - D.NAMED_AGE_YEARS[0] * 365


def test_a_named_person_keeps_their_name_when_they_invent_again(monkeypatch):
    w = World(fresh())
    solo(monkeypatch, w)
    first = w.invent(random.Random(2), [], "machines", performance=90.0)
    monkeypatch.setattr(D, "REPEAT_INNOVATOR", 1.0)
    again = w.invent(random.Random(3), [], "software", performance=20.0)
    assert again["person"] == first["person"] and again["inventor"] == first["inventor"]
    p = w.s["people"]["named"][str(first["person"])]
    assert p["inventions"] == [first["id"], again["id"]] and p["best"] == 90.0 and w.s["people"]["names_given"] == 1


def test_the_collective_works_on_one_project_and_beats_one_person(grown):
    s, out = grown
    projects = [r for k, r in out if k == "collective"]
    assert len(projects) >= 3 and s["totals"]["collective_projects"] == len(projects)
    solos = [i["performance"] for i in s["inventions"] if i["person"] and not i["collective"]]
    together = [p["performance"] for p in projects]
    assert min(together) > sum(solos) / len(solos) + 15  # the Collective's work is far better than one person's
    for p in projects:
        assert p["members"] >= D.COLLECTIVE_MIN
        assert D.COLLECTIVE_WORK_DAYS[0] <= p["work_days"] <= p["finished_wd"] - p["started_wd"]
        assert 0.99 <= sum(t["share"] for t in p["top"]) <= 1.001 or len(p["top"]) == 10
        made = [i for i in s["inventions"] if i["id"] == p["invention"]]  # old ones leave the live list
        assert all(i["collective"] == p["id"] and i["inventor"].startswith("the Collective (") for i in made)
        assert any(k == "event" and r["ref"] == p["invention"] and "Collective finished" in r["text"] for k, r in out)
    assert all(m["projects"] >= 1 for m in s["people"]["named"].values() if m["named_day"] < projects[0]["started"])


def certain_death_past(monkeypatch, age):
    monkeypatch.setattr(P, "mortality", lambda years, health: 1.0 if years > age else 0.0)


def test_named_people_age_with_the_calendar_and_their_record_outlives_them(monkeypatch):
    certain_death_past(monkeypatch, 130)
    w = World(fresh())
    solo(monkeypatch, w)
    inv = w.invent(random.Random(2), [], "machines", performance=80.0)
    p = w.s["people"]["named"][str(inv["person"])]
    p["born"] = w.s["day"] - 140 * 365  # far past any lifespan: dies on the next calendar day
    out = w.step()
    assert str(p["number"]) not in w.s["people"]["named"] and w.s["totals"]["named_deaths"] == 1
    assert ("person", p) in out and p["status"] == "died" and p["died"] == w.s["day"]
    assert any(k == "event" and "died aged" in r["text"] for k, r in out)
    monkeypatch.undo()
    assert P.mortality(30, 1.0) < P.mortality(80, 1.0) < P.mortality(100, 1.0) <= 1 / 365.25
    assert P.mortality(80, 0.5) < P.mortality(80, 1.0)


def test_named_people_are_the_same_after_a_save_catch_up_and_restart(tmp_path, clock):
    path = tmp_path / "matter.db"
    g = MatterGame(path, clock=lambda: clock["now"], seed=11)
    g.start()
    clock["now"] += DAY * 400
    g.catch_up()
    named = copy.deepcopy(g.state["people"])
    who = g.people(5)
    assert who["named_alive"] >= 3 and who["people"][0]["number"].startswith("#")
    g.close()
    g2 = MatterGame(path, clock=lambda: clock["now"], seed=99)
    g2.resume()
    assert g2.state["people"] == named
    first = who["people"][-1]
    assert g2.person(first["number"])["name"] == first["name"] == g2.person(first["name"].upper())["name"]
    ref = new_state(11, dt.date.fromisoformat(g2.state["start_date"]), T0)
    w = World(ref)
    for _ in range(400):
        w.step()
    assert ref["people"] == named  # one long run in memory = the saved, caught-up world
    g2.close()


def test_looking_people_up(game, clock, monkeypatch):
    clock["now"] += DAY * 300
    game.catch_up()
    assert game.person("#0000007") == {"number": "#0000007", "name": "", "status": "numbered",
                                       "note": "an ordinary person: known by number until they make something "
                                               "innovative"}
    with pytest.raises(ValidationError):
        game.person(f"#{game.state['people']['issued'] + 1}")
    with pytest.raises(NotFound):
        game.person("Nobody Atall")
    with pytest.raises(ValidationError):
        game.person("  ")
    with pytest.raises(ValidationError):
        game.people(region="Atlantis")
    p = next(iter(game.state["people"]["named"].values()))
    p["born"] = game.state["day"] - 140 * 365
    certain_death_past(monkeypatch, 130)
    clock["now"] += DAY
    game.catch_up()
    gone = game.person(P.tag(p["number"]))
    assert gone["status"] == "died" and gone["name"] == p["name"] and "died_on" in gone
    assert game.person(p["name"])["status"] == "died"
    assert all(x["name"] != p["name"] for x in game.people(100)["people"])


def test_the_collective_view_and_status(game, clock):
    early = game.collective()
    assert early["members"] == 0 and early["project"] is None and early["made"] == []
    clock["now"] += DAY * 700
    game.catch_up()
    col = game.collective(5)
    st = game.status()["people"]
    assert col["members"] == st["collective_members"] == len(game.state["people"]["named"]) >= D.COLLECTIVE_MIN
    assert col["finished"] == st["collective_finished"] == len(col["made"]) or len(col["made"]) == 5
    assert col["made"][0]["rating"] >= 60 and col["made"][0]["top_contributors"]
    assert st["numbered"] == game.state["people"]["issued"]
    if col["project"]:
        assert 0 <= col["project"]["progress"] <= 1 and col["project"]["days_left"] >= 0
    made = {i["collective"] for i in game.inventions(100_000) if i["collective"]}
    assert {m["id"] for m in col["made"]} <= made


def test_a_rollback_forgets_names_earned_after_it(game, clock):
    clock["now"] += DAY * 300
    game.catch_up()
    before = copy.deepcopy(game.store.snapshot_state(240)["people"])
    game.restore(240)
    assert game.state["people"] == before
    rows = game.store.query("SELECT number, status FROM people")
    assert {r["number"] for r in rows if r["status"] == "alive"} == {int(k) for k in before["named"]}


def test_an_old_save_gets_numbers_for_everyone_who_ever_lived(game, clock):
    clock["now"] += DAY * 20
    game.catch_up()
    old = copy.deepcopy(game.state)
    del old["people"]
    del old["next"]["C"]
    for k in ("named", "named_deaths", "collective_projects"):
        del old["totals"][k]
    World(old)
    assert old["people"]["issued"] == sum(r["pop"] for r in old["regions"].values()) + old["totals"]["deaths"]
    assert old["next"]["C"] == 1 and old["totals"]["named"] == 0
    World(old).step()
    game.state = copy.deepcopy(old)
    del game.state["people"]
    assert game.status()["people"]["named_alive"] == 0  # the game migrates an old state on first read too


def test_the_game_test_checks_named_people(grown):
    s, _ = grown
    assert C.people_named(s).state == "PASSED"
    bad = copy.deepcopy(s)
    a, b = list(bad["people"]["named"].values())[:2]
    b["name"] = a["name"]
    assert C.people_named(bad).state == "FAILED"
    bad = copy.deepcopy(s)
    bad["people"]["collective"]["skill"] += 1
    assert C.people_named(bad).state == "FAILED"
    assert "people.named" in C.WORLD_TESTS


def test_jarvis_can_ask_about_people_and_the_collective(library, tmp_path, clock):
    names = {d["name"] for d in MATTER_DECLARATIONS}
    assert {"matter_people", "matter_person", "matter_collective"} <= names
    assert all(level_of(n) == READ for n in ("matter_people", "matter_person", "matter_collective"))
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    g = MatterGame(tmp_path / "m.db", clock=lambda: clock["now"], seed=11)
    box.matter = g
    box.call("matter_start", {})
    clock["now"] += DAY * 400
    g.catch_up()
    assert "matter_collective" in {d["name"] for d in box.select("what is the collective working on")}
    people = box.call("matter_people", {"limit": 3})
    assert len(people["people"]) == 3 and "permanent name" in people["rule"]
    one = people["people"][0]
    assert box.call("matter_person", {"who": one["number"]})["name"] == one["name"]
    assert box.call("matter_collective", {})["members"] == people["named_alive"]
    g.close()


def test_innovators_are_adults_and_a_babys_number_is_never_named(monkeypatch):
    s = fresh()
    w = World(s)
    for _ in range(3 * 365):
        w.step()
    ppl = s["people"]
    assert len(ppl["marks"]) == 3 and ppl["opening"] < ppl["marks"][0] < ppl["marks"][2] <= ppl["issued"]
    assert P.adults(ppl, s["day"]) == (1, ppl["opening"])  # no one born in the game is 20 yet
    later = s["day"] + int(30 * 365.25)
    ppl["marks"] += [ppl["issued"] + 1000 * k for k in range(1, 31)]
    first, last = P.adults(ppl, later)
    assert first == 1 and ppl["opening"] < last <= P.issued_by(ppl, later - int(20 * 365.25))
    born = P.born_day(ppl, ppl["marks"][4], later, random.Random(1))
    assert 4 * 365 <= born < 5 * 365  # a number tells the year its owner was born
    assert P.born_day(ppl, 7, s["day"], random.Random(1)) <= 0
    solo(monkeypatch, w)
    inv = w.invent(random.Random(4), [], "machines", performance=90.0)
    assert inv["person"] <= ppl["opening"]
    assert ppl["named"][str(inv["person"])]["born"] <= 0


def test_joining_mid_project_shares_the_work_and_a_death_keeps_its_credit(monkeypatch):
    w = World(fresh())
    solo(monkeypatch, w)
    monkeypatch.setattr(D, "REPEAT_INNOVATOR", 0.0)
    for k in range(D.COLLECTIVE_MIN):
        w.invent(random.Random(10 + k), [], "machines", performance=80.0)
    w._collective(random.Random(1), [])
    p = w.s["people"]["collective"]["project"]
    need, end = p["need"], p["started_wd"] + p["work_days"]
    for _ in range(10):
        w.s["work_days"] += 1
        w._collective(random.Random(1), [])
    newcomer = w.invent(random.Random(30), [], "machines", performance=80.0)
    assert p["need"] > need  # the newcomer's share of the remaining work is added, so the end doesn't move
    gone = next(m for m in w.s["people"]["named"].values() if m["number"] != newcomer["person"])
    gone["born"] = w.s["day"] - 140 * 365
    certain_death_past(monkeypatch, 130)
    w._named_aging([])
    assert p["departed"][0]["person"] is gone and p["departed"][0]["work"] > 0
    out: list = []
    while w.s["people"]["collective"]["project"] is not None:
        w.s["work_days"] += 1
        w._collective(random.Random(1), out)
    assert w.s["work_days"] >= end
    done = next(r for k, r in out if k == "collective")
    assert gone["number"] in {t["number"] for t in done["top"]} and gone["projects"] == 1
    assert ("person", gone) in out and "departed" not in done


def test_pruning_keeps_the_inventions_people_and_the_collective_point_at(game, clock, monkeypatch):
    clock["now"] += DAY * 700
    game.catch_up()
    monkeypatch.setattr(D, "KEEP_HISTORY_DAYS", 1)
    monkeypatch.setattr(D, "KEEP_BOARD", 0)
    game.store.save(game.state, [], clock["now"])
    game.store.prune(game.state["day"], [])
    kept = {r["id"] for r in game.store.query("SELECT id FROM inventions")}
    for r in game.store.query("SELECT data FROM people"):
        p = json.loads(r["data"])
        assert p["named_for"] in kept and set(p["inventions"]) <= kept
    for r in game.store.query("SELECT data FROM collective_projects"):
        assert json.loads(r["data"])["invention"] in kept


def test_an_old_save_past_85_years_still_finds_an_unnamed_inventor():
    s = fresh()
    del s["people"]
    s["day"] = 100 * 365
    World(s)
    ppl = s["people"]
    assert ppl["marks"] == [ppl["issued"]] * 100
    assert P.adults(ppl, s["day"]) == (1, ppl["opening"])
    ppl["issued"] += 5000  # babies born after the migration are never picked
    ppl["marks"].append(ppl["issued"])
    first, last = P.adults(ppl, s["day"] + 365)
    assert last == ppl["opening"]
    assert last - first + 1 > len(ppl["named"])


def test_saving_puts_back_the_record_of_someone_who_died_during_the_active_project(game):
    s = game.state
    gone = {"number": 77, "name": "Ada Abara", "region": next(iter(s["regions"])), "named_day": 0,
            "status": "dead", "projects": 0, "inventions": [], "named_for": ""}
    s["people"]["collective"]["project"] = {"departed": [{"work": 5.0, "person": dict(gone)}]}
    game.store.save(s, [("person", dict(gone, projects=1))], 0)
    game.store.save(s, [], 0)
    row = game.store.query("SELECT data FROM people WHERE number=77")[0]
    assert json.loads(row["data"])["projects"] == 0
