"""Dark RSI in the games' test suite (Deep Doc 2, sections 11-14): every repair goes through detect -> root cause ->
checkpoint -> isolated repair -> retest original, integration and regression -> compare -> keep or roll back ->
record -> library; the control plane is never a repair target, and the drill never touches the player's world."""
from __future__ import annotations

import dataclasses
import threading

import pytest

from jarvis_books.assistant.permissions import READ, SAFE, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager
from jarvis_books.matter import MatterGame
from jarvis_books.matter import data as D
from jarvis_books.matter.game import KEEP_BACKUPS
from jarvis_books.quality import PROTECTED, STAGES, STRATEGIES, QualityEngine, QualityStore
from jarvis_books.quality import checks as C
from jarvis_books.quality import rsi as R
from jarvis_books.quality.store import BACKFILL

T0 = 1_800_000_000.0


@pytest.fixture
def clock():
    return {"now": T0}


@pytest.fixture
def game(tmp_path, clock):
    g = MatterGame(tmp_path / "game" / "matter.db", clock=lambda: clock["now"], seed=3)
    g.start()
    yield g
    g.close()


def engine(tmp_path, game, clock, **kw):
    return QualityEngine(QualityStore(tmp_path / "quality.db"), game, clock=lambda: clock["now"], **kw)


def _hall(game, name="Hall"):
    return game.design_building("India", name, storeys=2, width="12 m", depth="10 m", bays_x=2, bays_y=2)["id"]


def _float_a_column(game, sid):
    col = next(c for c in game.model.find(parent=sid, type="component", limit=10_000)
               if c["attrs"]["class"] == "column")
    x, y, z = col["position"]
    with game.model.edit(game.state["day"], "test") as ed:
        ed.update(col["id"], position=(f"{x} m", f"{y} m", f"{z + 1.5} m"))
    return col["id"]


def test_the_control_plane_is_never_a_repair_target():
    assert {s.component for s in STRATEGIES.values()}.isdisjoint(PROTECTED)
    s = dataclasses.replace(STRATEGIES["rebuild"], name="x", component="permissions")
    with pytest.raises(PermissionError, match="protected control plane"):
        R.register(s)
    assert "x" not in STRATEGIES


def test_a_damaged_building_is_rebuilt_and_proven_through_every_stage(tmp_path, game, clock):
    sid = _hall(game)
    _hall(game, "Other hall")
    broken = _float_a_column(game, sid)
    q = engine(tmp_path, game, clock)
    r = q.run("structures")
    assert r["failed"][0]["object"] == "matter.buildings"
    assert r["repairs"][0]["action"] == "rebuild" and r["repairs"][0]["outcome"] == "rebuilt"
    assert game.check_structure(sid)["status"] == "geometry valid"
    assert game.model.get(broken) is None  # its parts were regenerated with new ids
    rec = q.store.rsi_repairs(1)[0]
    assert [st["stage"] for st in rec["stages"]] == list(STAGES) and all(st["ok"] for st in rec["stages"])
    assert sid in rec["root_cause"] and "rests on nothing" in rec["root_cause"] or "overlap" in rec["root_cause"]
    assert rec["checkpoint"].startswith("rsi-") and (game.backup_dir / rec["checkpoint"]).is_file()
    assert {p["object_id"]: p["status"] for p in q.store.profiles()}["matter.buildings"] == "PASSED"
    lib = {(t["test"], t["type"]): t for t in q.library()}
    assert lib[("structure.geometry", "building")]["protected"] and lib[("structure.geometry", "building")]["caught"]
    assert not lib[("structure.geometry", "bridge")]["protected"]
    assert q.followups() == [] and q.run("structures")["complete"]


def test_a_repair_that_breaks_something_else_is_rolled_back_to_its_checkpoint(tmp_path, game, clock, monkeypatch):
    sid = _hall(game)
    bridge = game.design_bridge("India", "Crossing", length="40 m", spans=2)["id"]
    _float_a_column(game, sid)
    real = STRATEGIES["rebuild"]

    def rebuild_and_break_the_bridge(q, sids):
        done = real.apply(q, sids)
        _float_a_column_of_bridge(q.game, bridge)
        return done

    monkeypatch.setitem(STRATEGIES, "rebuild", dataclasses.replace(real, apply=rebuild_and_break_the_bridge))
    q = engine(tmp_path, game, clock)
    r = q.run("structures")
    assert r["repairs"][0]["outcome"] == "not kept"
    assert game.check_structure(bridge)["status"] == "geometry valid"  # the damage only ever hit the copy
    assert game.check_structure(sid)["status"] == "geometry invalid"  # and so did the repair: nothing half-kept
    stages = {st["stage"]: st for st in q.store.rsi_repairs(1)[0]["stages"]}
    assert stages["retest original"]["ok"] and not stages["regression"]["ok"] and not stages["compare"]["ok"]
    assert "matter.bridges structure.geometry FAILED" in stages["regression"]["detail"]
    assert "checkpoint" not in stages and "promote" not in stages
    assert q.human_review()[0]["object"] == "matter.buildings"
    assert q.followups()[0]["test"] == "structure.geometry" and not q.report()["complete"]


def _float_a_column_of_bridge(game, bid):
    pier = next(c for c in game.model.find(parent=bid, type="component", limit=10_000)
                if c["attrs"]["class"] == "pier")
    x, y, z = pier["position"]
    with game.model.edit(game.state["day"], "test") as ed:
        ed.update(pier["id"], position=(f"{x} m", f"{y} m", f"{z + 2} m"))


def test_what_it_cannot_repair_changes_nothing_and_gets_a_follow_up_until_fixed(tmp_path, game, clock):
    bid = game.design_bridge("India", "Crossing", length="40 m", spans=2)["id"]
    road = next(a for a, kind, b in game.model.links(bid) if kind == "road_link"
                and game.model.get(a)["name"].endswith("east approach"))
    where = game.model.get(road)["position"]
    parts = set(game.model.children_ids(bid))
    with game.model.edit(game.state["day"], "test") as ed:
        ed.update(road, position=("500 m", "0 m", "0 m"))
    q = engine(tmp_path, game, clock)
    r = q.run("structures")
    assert r["repairs"][0]["outcome"] == "can't rebuild"
    assert set(game.model.children_ids(bid)) == parts  # the isolated try failed, so nothing was applied
    stages = {st["stage"]: st for st in q.store.rsi_repairs(1)[0]["stages"]}
    assert not stages["isolated repair"]["ok"] and "east end" in stages["isolated repair"]["detail"]
    assert "retest original" not in stages
    assert q.followups()[0]["object"] == "matter.bridges" and q.report()["follow_ups"]
    with game.model.edit(game.state["day"], "you") as ed:
        ed.update(road, position=tuple(f"{v} m" for v in where))
    assert q.run("structures")["complete"] and q.followups() == []  # passing again closes the task


def test_a_world_rollback_goes_through_the_pipeline_with_a_checkpoint(tmp_path, game, clock):
    clock["now"] += D.REAL_SECONDS_PER_DAY * 95
    game.catch_up()
    game.state["regions"]["Japan"]["compilers"] = game.state["regions"]["Japan"]["pop"] + 5
    game.store.save(game.state, [], clock["now"])
    q = engine(tmp_path, game, clock)
    q.store.register_test("structure.geometry", "bridge", "validation", "construction", "a started world", T0)
    q.store.note_result("structure.geometry", "bridge", "FAILED", "", T0)  # caught a defect once: protected
    game.design_bridge("India", "Crossing", length="40 m", spans=2)
    r = q.run("civilization")
    assert r["repairs"][0]["action"] == "rollback" and r["repairs"][0]["outcome"] == "restored"
    rec = q.store.rsi_repairs(1)[0]
    assert rec["strategy"] == "rollback" and all(st["ok"] for st in rec["stages"])
    regression = next(st for st in rec["stages"] if st["stage"] == "regression")["detail"]
    assert "matter.bridges structure.geometry PASSED" in regression  # outside the civilization scope
    assert any(b["backup"] == rec["checkpoint"] for b in game.backups())
    assert game.state["regions"]["Japan"]["compilers"] <= game.state["regions"]["Japan"]["pop"]


def test_software_failures_are_recorded_and_handed_to_the_self_upgrade(tmp_path, game, clock):
    q = engine(tmp_path, game, clock, app_root=tmp_path, run_suite=lambda root: (False, "1 failed: tests/test_x.py"),
               start_upgrade=lambda req: {"started": False, "why": "self-fix is off"})
    q.run("software")
    rec = q.store.rsi_repairs(1)[0]
    assert rec["strategy"] == "self-upgrade" and rec["outcome"] == "not started"
    assert [st["stage"] for st in rec["stages"]] == list(STAGES)
    assert q.followups()[0]["test"] == "software.suite"
    assert {t["test"]: t for t in q.library()}["software.suite"]["protected"]


def test_every_test_in_the_library_has_an_owner_category_and_history(tmp_path, game, clock):
    q = engine(tmp_path, game, clock)
    q.run("today")
    q.run("today")
    lib = q.library()
    assert len(lib) >= 15
    for t in lib:
        assert t["category"] and t["owner"] and t["preconditions"] and t["expected"]
        assert t["runs"] == 2 and t["last"] == "PASSED" and not t["protected"]


def test_the_drill_repairs_a_controlled_failure_on_a_copy_and_leaves_the_world_alone(tmp_path, game, clock):
    before = game.model.counts()
    q = engine(tmp_path, game, clock)
    d = q.drill()
    assert d["drill"] == "passed", d
    assert d["repair"] == "rebuilt" and d["after"] == "geometry valid" and "floats" in d["fault"]
    assert d["found"] and len(d["stages"]) == len(STAGES) and "copy of your world" in d["world"]
    assert game.model.counts() == before and not any(s["name"] == "Dark RSI drill hall" for s in game.structures())
    assert q.store.rsi_repairs() == [] and not game.backups()


def test_checkpoints_never_overwrite_each_other_and_only_the_newest_are_kept(game):
    names = [game.backup(label="rsi")["backup"] for _ in range(KEEP_BACKUPS + 2)]
    assert len(set(names)) == len(names)
    assert len([b for b in game.backups() if b["backup"].startswith("rsi-")]) == KEEP_BACKUPS
    with pytest.raises(Exception, match="letters and digits"):
        game.backup(label="../x")


def test_jarvis_reads_dark_rsi_and_runs_a_drill(library, tmp_path, game, clock):
    assert level_of("game_tests_rsi") == READ and level_of("game_tests_library") == READ
    assert level_of("game_tests_drill") == SAFE
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    box.quality = engine(tmp_path, game, clock)
    assert {"game_tests_drill"} <= {d["name"] for d in box.select("run a dark rsi drill")}
    assert box.call("game_tests_drill", {})["drill"] == "passed"
    assert box.call("game_tests_rsi", {}) == {"repairs": [], "open_follow_ups": []}
    box.quality.run("structures")
    assert box.call("game_tests_library", {})["tests"][0]["test"] == "structure.geometry"


def test_the_world_stays_free_while_a_repair_is_proven_and_locked_while_applied(tmp_path, game, clock, monkeypatch):
    sid = _hall(game)
    _float_a_column(game, sid)
    real, blocked = STRATEGIES["rebuild"], []

    def apply_while_someone_tries_to_edit(q, sids):
        def other():
            got = game.lock.acquire(timeout=0.2)
            blocked.append((q.game is game, not got))
            if got:
                game.lock.release()
        t = threading.Thread(target=other)
        t.start()
        t.join()
        return real.apply(q, sids)

    monkeypatch.setitem(STRATEGIES, "rebuild", dataclasses.replace(real, apply=apply_while_someone_tries_to_edit))
    assert engine(tmp_path, game, clock).run("structures")["repairs"][0]["outcome"] == "rebuilt"
    # proving on the copy leaves the world free for the window; applying it to the world locks everyone else out
    assert blocked == [(False, False), (True, True)]
    assert game.lock.acquire(timeout=1)  # and it is released afterwards
    game.lock.release()


def test_tests_that_failed_before_the_library_existed_are_protected(tmp_path, game, clock):
    sid = _hall(game)
    _float_a_column(game, sid)
    q = engine(tmp_path, game, clock)
    q.run("structures", repair=False)
    q.store.db.execute("DELETE FROM library")  # as on a save from before the library
    q.store.db.execute(BACKFILL)
    lib = {(t["test_id"], t["object_type"]): t for t in q.store.library()}
    assert lib[("structure.geometry", "building")]["protected"]
    assert not lib[("structure.geometry", "bridge")]["protected"]
    q.run("structures", repair=False)
    assert {t["test"]: t for t in q.library() if t["type"] == "building"}["structure.geometry"]["category"] \
        == "validation"  # the next run fills in the real owner and category


def test_a_world_edited_during_the_proof_is_not_overwritten_by_it(tmp_path, game, clock, monkeypatch):
    sid = _hall(game)
    _float_a_column(game, sid)
    real = STRATEGIES["rebuild"]

    def apply_while_the_player_builds(q, sids):
        if q.game is not game:
            _hall(game, "Built meanwhile")
        return real.apply(q, sids)

    monkeypatch.setitem(STRATEGIES, "rebuild", dataclasses.replace(real, apply=apply_while_the_player_builds))
    q = engine(tmp_path, game, clock)
    assert q.run("structures")["repairs"][0]["outcome"] == "world changed"
    assert "Built meanwhile" in {st["name"] for st in game.structures()}
    assert game.check_structure(sid)["status"] == "geometry invalid"  # nothing applied
    assert q.followups()[0]["object"] == "matter.buildings"
    monkeypatch.setitem(STRATEGIES, "rebuild", real)
    assert q.run("structures")["repairs"][0]["outcome"] == "rebuilt" and q.followups() == []


class PassingApps:
    """Studio app adapters whose tests pass, for proving world repairs aren't judged by app tests."""

    def __init__(self):
        self.runs = 0

    def path(self, app):
        return f"/apps/{app}"

    def integration(self, app):
        self.runs += 1
        return C.Check("PASSED", f"{app} works", "it works")

    def pipeline(self):
        self.runs += 1
        return C.Check("PASSED", "the transfer works", "it works")


def test_passing_app_tests_never_block_a_world_repair(tmp_path, game, clock):
    sid = _hall(game)
    _float_a_column(game, sid)
    apps = PassingApps()
    q = engine(tmp_path, game, clock, adapters=apps)
    whole = q.profiles_for  # "everything", without the slow world tests that have nothing to do with this
    q.profiles_for = lambda scope, apps=True: [p for p in whole(scope, apps)
                                               if p.object_type in ("building", "studio app", "asset pipeline")]
    r = q.run("everything")
    assert r["repairs"][0]["action"] == "rebuild" and r["repairs"][0]["outcome"] == "rebuilt", r["repairs"]
    assert apps.runs == 6  # each app test ran once, on the real run, never on the world's copy
    regression = next(st for st in q.store.rsi_repairs(1)[0]["stages"] if st["stage"] == "regression")
    assert "app:" not in regression["detail"] and "pipeline:" not in regression["detail"]
    assert game.check_structure(sid)["status"] == "geometry valid"
