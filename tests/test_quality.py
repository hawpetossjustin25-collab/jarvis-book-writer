"""The games' test suite (UQIE step 1): profiles chosen by object type, the official states, evidence for every
result, repairs (rollback, self-upgrade, or a person) and reports that never say complete while anything fails."""
from __future__ import annotations

import threading

import pytest

from jarvis_books.assistant.permissions import READ, SAFE, SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager
from jarvis_books.matter import MatterGame
from jarvis_books.matter import data as D
from jarvis_books.quality import STATES, TEMPLATES, QualityEngine, QualityStore, TestProfile
from jarvis_books.quality import assets as A
from jarvis_books.quality import checks as C

T0 = 1_800_000_000.0


@pytest.fixture
def clock():
    return {"now": T0}


@pytest.fixture
def world(tmp_path, clock):
    g = MatterGame(tmp_path / "matter.db", clock=lambda: clock["now"], seed=4)
    g.start()
    clock["now"] += D.REAL_SECONDS_PER_DAY * 95
    g.catch_up()
    yield g
    g.close()


def engine(tmp_path, game, clock, **kw):
    return QualityEngine(QualityStore(tmp_path / "quality.db"), game, clock=lambda: clock["now"], **kw)


def test_the_nine_official_states_and_type_templates():
    assert STATES == ("NOT TESTED", "TESTING", "PASSED", "PASSED WITH LIMITATIONS", "FAILED", "BLOCKED",
                      "REQUIRES HUMAN REVIEW", "APPROVED FOR GAME RELEASE", "INDEPENDENTLY VALIDATED")
    p = TestProfile("x", "economy", "test", "Jarvis", "1", "money")
    assert p.tests == TEMPLATES["economy"] and p.criteria == list(TEMPLATES["economy"])
    assert "time.long_run" not in TEMPLATES["invention"]  # an invention doesn't get world tests
    with pytest.raises(ValueError):
        TestProfile("x", "vehicle", "test", "Jarvis", "1", "no template yet")
    with pytest.raises(ValueError):
        TestProfile("x", "economy", "t", "J", "1", "p", status="DONE")
    every = {t for ts in TEMPLATES.values() for t in ts}
    handled = set(C.WORLD_TESTS) | {"software.suite", "compiler.knowledge_memory", "compiler.failures_kept",
                                    "compiler.evidence_levels", "compiler.bounded_gains", "research.stage_order",
                                    "invention.fields", "invention.evidence", "model.integrity", "structure.geometry",
                                    "app.integration", "pipeline.transfer"} | set(A.TESTS)
    assert every <= handled


def test_a_healthy_world_passes_and_every_result_keeps_its_evidence(tmp_path, world, clock):
    q = engine(tmp_path, world, clock)
    r = q.run("today")
    assert r["complete"] and r["counts"] == {"PASSED": r["tests"]} and r["tests"] > 10
    row = q.store.results(limit=1)[0]
    for key in ("test_id", "object_id", "software_version", "suite_version", "tested_at", "environment", "inputs",
                "expected", "actual", "state", "measurements", "reproduce"):
        assert row[key] not in (None, "")
    assert row["inputs"]["world_day"] == 95
    rep = q.report()
    assert rep["complete"] and rep["by_state"] == {"PASSED": rep["objects"]}
    assert "not proof" in rep["note"]


def test_world_checked_from_one_day_to_a_hundred_years_without_touching_the_game(tmp_path, world, clock):
    before = world.state["day"]
    r = C.long_run(world.state)
    assert r.state == "PASSED", r.actual
    assert list(r.measurements["marks"]) == ["1 day", "1 month", "1 year", "10 years", "100 years"]
    assert r.measurements["marks"]["100 years"]["population"] > 0
    assert world.state["day"] == before  # the tests ran on a copy


def test_a_broken_world_fails_and_is_rolled_back_to_a_snapshot_that_passes(tmp_path, world, clock):
    world.state["regions"]["Japan"]["compilers"] = world.state["regions"]["Japan"]["pop"] + 5  # impossible
    world.store.save(world.state, [], clock["now"])
    q = engine(tmp_path, world, clock)
    r = q.run("civilization")
    assert not r["complete"] or r["repairs"]
    assert any(f["test"] == "population.consistency" for f in r["failed"])
    assert r["repairs"][0]["action"] == "rollback" and r["repairs"][0]["outcome"] == "restored"
    assert world.state["day"] == 90
    assert world.state["regions"]["Japan"]["compilers"] <= world.state["regions"]["Japan"]["pop"]
    assert q.store.repairs()[0]["action"] == "rollback"
    assert {p["status"] for p in q.store.profiles()} == {"PASSED WITH LIMITATIONS"}
    assert q.run("civilization")["complete"]  # re-tested after the repair


def test_failing_jarvis_tests_go_to_the_self_upgrade_loop(tmp_path, world, clock):
    asked = []
    q = engine(tmp_path, world, clock, app_root=tmp_path,
               run_suite=lambda root: (False, "1 failed: tests/test_x.py\nboom"),
               start_upgrade=lambda req: asked.append(req) or {"started": True})
    r = q.run("software")
    assert r["counts"] == {"FAILED": 1} and not r["complete"]
    assert asked and "keep going until the full test suite passes" in asked[0] and "boom" in asked[0]
    assert r["repairs"] == [{"action": "self-upgrade", "object": "jarvis", "outcome": "started"}]
    q2 = engine(tmp_path / "b", world, clock, app_root=tmp_path, run_suite=lambda root: (True, "80 passed"))
    assert q2.run("software")["complete"]


def test_an_upgrade_that_did_not_start_is_not_reported_as_started(tmp_path, world, clock):
    q = engine(tmp_path, world, clock, app_root=tmp_path, run_suite=lambda root: (False, "1 failed: tests/test_x.py"),
               start_upgrade=lambda req: {"started": False, "why": "self-fix is turned off in Settings"})
    r = q.run("software")
    assert r["repairs"] == [{"action": "self-upgrade", "object": "jarvis", "outcome": "not started"}]
    assert q.store.repairs()[0]["outcome"] == "not started"
    assert q.human_review()[0]["object"] == "jarvis" and not q.report()["complete"]


def test_a_compiler_failure_never_rolls_back_to_an_unchecked_snapshot(tmp_path, world, clock, monkeypatch):
    monkeypatch.setattr(C, "knowledge_memory", lambda s, e: C.Check("FAILED", "memory kept", "memory lost", {},
                                                                    repair="rollback"))
    day = world.state["day"]
    q = engine(tmp_path, world, clock)
    r = q.run("compiler")
    assert not r["complete"] and world.state["day"] == day
    assert not any(x["action"] == "rollback" for x in r["repairs"])
    assert any(x["action"] == "none" and x["outcome"] == "needs a person" for x in q.store.repairs())


def test_the_same_real_event_twice_in_a_day_is_not_a_duplicate(world):
    s = world.state
    for f in s["company"]["factories"][:1]:
        s["company"]["factories"].append(dict(f, ready_day=s["day"] + 1))
        s["company"]["factories"].append(dict(f, ready_day=s["day"] + 1))
    assert C.no_duplicate_events(s).state == "PASSED"


def test_a_brand_new_world_passes_population_consistency(tmp_path, clock):
    g = MatterGame(tmp_path / "new.db", clock=lambda: clock["now"], seed=9)
    g.start()
    assert C.population_consistency(g.state).state == "PASSED"
    g.close()


def test_without_a_safe_repair_it_waits_for_a_person_and_is_never_complete(tmp_path, world, clock):
    world.state["research"].append({"id": "R999", "field": "medicine", "aim": "x", "org": "o", "region": "Japan",
                                    "started": world.state["day"], "stage": 3, "days_left": 9,
                                    "history": [[1, D.STAGES[0]], [2, D.STAGES[3]]], "status": "active",
                                    "ended": None})
    q = engine(tmp_path, world, clock)
    r = q.run("research")
    assert not r["complete"] and r["failed"][0]["object"] == "R999"
    assert q.human_review() == [{"object": "R999", "type": "research program", "purpose": "medicine: x"}]
    rep = q.report()
    assert not rep["complete"] and rep["by_state"]["REQUIRES HUMAN REVIEW"] == 1
    assert q.failures()[0]["test"] == "research.stage_order"


def test_a_crashing_test_is_a_failed_test_with_its_error(tmp_path, world, clock, monkeypatch):
    monkeypatch.setitem(C.WORLD_TESTS, "economy.prices", lambda s: 1 / 0)
    q = engine(tmp_path, world, clock)
    r = q.run("economy", repair=False)
    assert any(f["test"] == "economy.prices" and "crashed" in f["found"] for f in r["failed"])


def test_only_one_run_at_a_time(tmp_path, world, clock):
    gate, inside = threading.Event(), threading.Event()

    def slow_suite(root):
        inside.set()
        gate.wait(5)
        return True, "ok"

    q = engine(tmp_path, world, clock, app_root=tmp_path, run_suite=slow_suite)
    t = threading.Thread(target=q.run, args=("software",))
    t.start()
    assert inside.wait(5)
    assert q.run("economy") == {"started": False, "why": "a test run is already going (software)"}
    gate.set()
    t.join(5)
    assert q.run("economy")["complete"]
    with pytest.raises(ValueError):
        q.profiles_for("bridges")


def test_jarvis_runs_the_tests_and_reads_the_report(library, tmp_path, world, clock):
    assert level_of("game_tests_run") == SAFE and level_of("game_tests_report") == READ
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    box.quality = engine(tmp_path, world, clock)
    assert {"game_tests_run"} <= {d["name"] for d in box.select("test everything we created today")}
    r = box.call("game_tests_run", {"scope": "compiler"})
    assert r["complete"] and r["tests"] == 4
    assert box.call("game_tests_report", {})["objects"] == 1
    assert level_of("game_tests_run_apps") == SYSTEM  # Blender and Godot run code, so that waits for a yes
    assert "game_tests_run_apps" in box.call("game_tests_run", {"scope": "apps"})["error"]
    assert box.call("game_tests_failures", {}) == {"failures": []}
    assert box.call("game_tests_review", {}) == {"needs_review": []}
