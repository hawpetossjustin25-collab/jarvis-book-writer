"""The Matter Compiler's world model (Deep Doc 2 phase 2): explicit units, stable ids, parents and connections,
all-or-nothing edits, edit history, rollback, backups and the world-model integrity test."""
from __future__ import annotations

import math
import sqlite3

import pytest

from jarvis_books.assistant.permissions import CHANGE, READ, SAFE, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.jobs import JobManager
from jarvis_books.matter import MatterClock, MatterGame
from jarvis_books.matter import data as D
from jarvis_books.matter.model import SCHEMA_VERSION
from jarvis_books.matter.store import MatterStore
from jarvis_books.matter.units import Quantity, UnitError, convert, parse, to_base
from jarvis_books.quality import QualityEngine, QualityStore

T0 = 1_800_000_000.0
DAY = D.REAL_SECONDS_PER_DAY


@pytest.fixture
def clock():
    return {"now": T0}


@pytest.fixture
def game(tmp_path, clock):
    g = MatterGame(tmp_path / "game" / "matter.db", clock=lambda: clock["now"], seed=5)
    g.start()
    yield g
    g.close()


def site(game, ed, name="Harbor"):
    return ed.create("site", name, parent=game.region_entity("India"), position=("0 m", "0 m", "0 m"),
                     size=("400 m", "300 m", "50 m"))


# ---- units ---------------------------------------------------------------------------------------------
def test_units_convert_exactly_and_refuse_to_guess():
    assert convert(10, "ft", "m") == pytest.approx(3.048)
    assert parse("12 feet").to("in").value == pytest.approx(144)
    assert parse("90 degrees").base == pytest.approx(math.pi / 2)
    assert to_base("1.5 km", "length") == 1500
    assert (Quantity(1, "m") + Quantity(50, "cm")).value == pytest.approx(1.5)
    assert Quantity(1, "ft") < Quantity(1, "m")
    with pytest.raises(UnitError):
        convert(1, "m", "deg")  # a length is never silently an angle
    with pytest.raises(UnitError):
        Quantity(1, "m") + Quantity(1, "kg")
    with pytest.raises(UnitError):
        to_base(12, "length")  # a bare number has no unit
    with pytest.raises(UnitError):
        to_base("3 deg", "length")
    for bad in ("12", "ft", "1 furlong", "nan m"):
        with pytest.raises(UnitError):
            parse(bad)


# ---- entities, ids, parents and connections ---------------------------------------------------------------
def test_a_new_world_registers_every_region_with_a_stable_id(game):
    regions = game.model.find(type="region", limit=100)
    assert sorted(e["attrs"]["key"] for e in regions) == sorted(D.REGIONS)
    assert all(e["id"].startswith("reg-") and e["schema"] == SCHEMA_VERSION and e["version"] == 1 for e in regions)
    assert game.region_entity("india") == game.region_entity("India")
    with pytest.raises(NotFound):
        game.region_entity("Atlantis")
    assert game.model.audit() == []


def test_entities_are_stored_in_meters_with_parents_connections_and_history(game):
    with game.model.edit(3, "you") as ed:
        s = site(game, ed)
        b = ed.create("building", "Tower One", parent=s, position=("100 ft", "0 m", "0 m"),
                      rotation=("0 deg", "0 deg", "90 deg"), size=("30 m", "30 m", "120 m"),
                      materials=["steel", "glass"], attrs={"floors": 30})
        r = ed.create("road", "Ring Road", parent=s, size=("400 m", "12 m", "0.3 m"))
        ed.connect(r, "road_link", b)
    tower = game.model.get(b)
    assert tower["position"] == pytest.approx([30.48, 0, 0]) and tower["rotation"][2] == pytest.approx(math.pi / 2)
    assert tower["parent"] == s and tower["created_day"] == 3 and tower["version"] == 1
    look = game.model.lookup("Tower One")
    assert look["id"] == b and look["size_m"] == [30, 30, 120]
    assert look["connections"] == [{"from": r, "kind": "road_link", "to": b}]
    assert [h["op"] for h in look["history"]] == ["connect", "create"]
    with game.model.edit(4, "jarvis") as ed:
        ed.update(b, attrs={"floors": 32}, size=("30 m", "30 m", "128 m"))
    t = game.model.get(b)
    assert t["version"] == 2 and t["attrs"] == {"floors": 32} and t["modified_day"] == 4
    assert game.model.counts() == {"entities": {"region": len(D.REGIONS), "site": 1, "building": 1, "road": 1},
                                   "connections": 1}
    assert game.model.audit() == []


def test_a_bad_edit_saves_nothing_at_all(game):
    before = game.model.counts()
    with pytest.raises(ValidationError, match="can't be inside"):
        with game.model.edit(1, "you") as ed:
            s = site(game, ed)
            ed.create("building", "Fine", parent=s, size=("10 m", "10 m", "10 m"))
            ed.create("machine", "Lost press", parent=game.region_entity("India"), size=("1 m", "1 m", "1 m"))
    assert game.model.counts() == before
    with pytest.raises(ValidationError, match="zero or less"):
        with game.model.edit(1, "you") as ed:
            site(game, ed)
            ed.create("building", "Flat", parent=ed.model.find(type="region")[0]["id"],
                      size=("10 m", "0 m", "10 m"))
    with pytest.raises(ValidationError, match="needs a unit"):
        with game.model.edit(1, "you") as ed:
            ed.create("site", "No units", parent=game.region_entity("India"), size=(10, 10, 10))
    with pytest.raises(ValidationError, match="can't lives in"):
        with game.model.edit(1, "you") as ed:
            s = site(game, ed)
            ed.connect(game.region_entity("India"), "lives_in", s)
    with pytest.raises(ValidationError, match="doesn't exist"):
        with game.model.edit(1, "you") as ed:
            ed.create("business", "Ghost Co", parent="reg-999999")
    with pytest.raises(ValidationError, match="has no position"):
        with game.model.edit(1, "you") as ed:
            ed.create("person", "#0000001", parent=game.region_entity("India"), size=("1 m", "1 m", "2 m"))
    assert game.model.counts() == before and game.model.audit() == []


def test_parents_cannot_loop_and_parts_must_go_before_their_container(game):
    with game.model.edit(1, "you") as ed:
        s = site(game, ed)
        b = ed.create("building", "Hall", parent=s, size=("20 m", "20 m", "8 m"))
        m = ed.create("machine", "Press", parent=b, size=("2 m", "2 m", "2 m"))
    with pytest.raises(ValidationError, match="still has 1 part"):
        with game.model.edit(2, "you") as ed:
            ed.delete(b)
    with game.model.edit(2, "you") as ed:  # delete the part and its container together
        ed.delete(m)
        ed.delete(b)
    assert game.model.get(b) is None and game.model.get(m) is None
    assert game.model.audit() == []


def test_deleting_removes_its_connections_and_ids_are_never_reused(game):
    with game.model.edit(1, "you") as ed:
        biz = ed.create("business", "Compiler Works", parent=game.region_entity("India"))
        p = ed.create("person", "#0000042", parent=game.region_entity("India"))
        ed.connect(p, "works_at", biz)
    with game.model.edit(2, "you") as ed:
        ed.delete(p)
    assert game.model.links(biz) == []
    with game.model.edit(3, "you") as ed:
        p2 = ed.create("person", "#0000043", parent=game.region_entity("India"))
    assert p2 != p and int(p2.split("-")[1]) > int(p.split("-")[1])
    assert game.model.audit() == []


# ---- rollback, restart and integrity ------------------------------------------------------------------------
def test_a_world_rollback_rewinds_the_model_to_that_day(game, clock):
    clock["now"] += DAY * 31
    game.catch_up()
    keep_day = max(s["day"] for s in game.store.snapshots())
    with game.model.edit(keep_day, "you") as ed:
        s = site(game, ed)
        biz = ed.create("business", "Keep Co", parent=game.region_entity("India"))
    with game.model.edit(keep_day + 1, "you") as ed:
        ed.update(s, name="Harbor Renamed")
        b = ed.create("building", "Later", parent=s, size=("5 m", "5 m", "5 m"))
        ed.connect(biz, "occupies", b)
    with game.model.edit(keep_day + 2, "you") as ed:
        ed.disconnect(biz, "occupies", b)
        ed.delete(biz)
    game.restore(keep_day)
    assert game.model.get(s)["name"] == "Harbor" and game.model.get(s)["version"] == 1
    assert game.model.get(b) is None and game.model.get(biz)["name"] == "Keep Co"
    assert game.model.links(biz) == []
    assert game.model.audit() == []


def test_the_model_survives_a_restart(tmp_path, clock):
    path = tmp_path / "matter.db"
    g = MatterGame(path, clock=lambda: clock["now"], seed=2)
    g.start()
    with g.model.edit(0, "you") as ed:
        biz = ed.create("business", "Stays Co", parent=g.region_entity("Japan"))
    g.close()
    g2 = MatterGame(path, clock=lambda: clock["now"], seed=2)
    g2.start()
    assert g2.model.get(biz)["name"] == "Stays Co" and g2.model.audit() == []
    g2.close()


def test_worlds_saved_before_the_model_get_their_regions_on_resume(tmp_path, clock):
    path = tmp_path / "matter.db"
    g = MatterGame(path, clock=lambda: clock["now"], seed=2)
    g.start()
    with g.store.db.transaction() as con:  # a PR #10 save: no entities yet
        con.execute("DELETE FROM entities")
        con.execute("DELETE FROM entity_history")
    g.close()
    g2 = MatterGame(path, clock=lambda: clock["now"], seed=2)
    g2.start()
    assert len(g2.model.find(type="region", limit=100)) == len(D.REGIONS) and g2.model.audit() == []
    g2.close()


def test_the_background_clock_backs_up_and_upgrades_an_old_save_before_catching_up(tmp_path, clock):
    path = tmp_path / "matter.db"
    g = MatterGame(path, clock=lambda: clock["now"], seed=2)
    g.start()
    with g.store.db.transaction() as con:
        con.execute("DELETE FROM entities")
        con.execute("DELETE FROM entity_history")
    g.close()
    clock["now"] += DAY * 3
    g2 = MatterGame(path, clock=lambda: clock["now"], seed=2)  # Jarvis opens: only the clock runs, no start()
    MatterClock(g2).tick()
    autos = [b["backup"] for b in g2.backups()]
    assert autos == ["auto-day0-" + autos[0].split("-", 2)[2]]  # saved before the 3 days were applied
    assert g2.state["day"] == 3 and len(g2.model.find(type="region", limit=100)) == len(D.REGIONS)
    MatterClock(g2).tick()
    g2.start()
    assert len(g2.backups()) == 1  # once per run
    g2.close()


def test_a_failed_automatic_backup_does_not_stop_the_world(tmp_path, clock):
    path = tmp_path / "matter.db"
    MatterGame(path, clock=lambda: clock["now"], seed=2).start()
    (tmp_path / "matter_backups").write_text("a file where the backup folder should be")
    clock["now"] += DAY * 2
    g = MatterGame(path, clock=lambda: clock["now"], seed=2)
    MatterClock(g).tick()
    assert g.state["day"] == 2
    g.close()


def test_a_save_that_fails_mid_catch_up_replays_those_days_next_time(tmp_path, clock, monkeypatch):
    path = tmp_path / "matter.db"
    g = MatterGame(path, clock=lambda: clock["now"], seed=2)
    g.start()
    clock["now"] += DAY * 5
    real = g.store.save

    def full_disk(*a, **k):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(g.store, "save", full_disk)
    with pytest.raises(sqlite3.OperationalError):
        g.catch_up()
    assert g.state["day"] == 0 and g.store.load()["day"] == 0
    monkeypatch.setattr(g.store, "save", real)
    assert g.catch_up()["days"] == 5 and g.state["day"] == 5
    ref = MatterGame(tmp_path / "ref" / "matter.db", clock=lambda: clock["now"], seed=2)
    clock["now"] -= DAY * 5
    ref.start()
    clock["now"] += DAY * 5
    ref.catch_up()
    assert g.state["regions"] == ref.state["regions"]  # same world as if the disk had never filled
    g.close()
    ref.close()


def test_the_integrity_test_finds_damage_and_sends_it_for_review(tmp_path, game, clock):
    q = QualityEngine(QualityStore(tmp_path / "quality.db"), game, clock=lambda: clock["now"])
    assert q.run("world model")["complete"]
    with game.model.edit(0, "you") as ed:
        biz = ed.create("business", "Broken Co", parent=game.region_entity("India"))
    game.store.db.execute("UPDATE entities SET parent='reg-777777' WHERE id=?", (biz,))  # damage outside the API
    r = q.run("world model")
    assert not r["complete"] and "reg-777777" in r["failed"][0]["found"]
    assert q.human_review()[0]["object"] == "matter.world_model"
    assert any(p.object_type == "world model" for p in q.profiles_for("everything"))


# ---- backups ----------------------------------------------------------------------------------------------
def test_backups_are_checked_before_they_replace_the_world(game, clock, tmp_path):
    with game.model.edit(0, "you") as ed:
        biz = ed.create("business", "Before Co", parent=game.region_entity("India"))
    made = game.backup()
    clock["now"] += DAY * 20
    game.catch_up()
    with game.model.edit(game.state["day"], "you") as ed:
        ed.delete(biz)
    assert game.state["day"] == 20
    out = game.restore_backup(made["backup"])
    assert out["day"] == 0 and game.state["day"] == 0 and game.model.get(biz)["name"] == "Before Co"
    assert out["world_model_problems"] == [] and game.due_day() == 0  # it carries on from the backup's day
    junk = game.backup_dir / "junk.db"
    junk.write_bytes(b"not a database at all")
    with pytest.raises(ValidationError):
        game.restore_backup("junk.db")
    empty = game.backup_dir / "empty.db"
    sqlite3.connect(empty).close()
    with pytest.raises(ValidationError, match="not a Matter Compiler save"):
        game.restore_backup("empty.db")
    with pytest.raises(ValidationError, match="no backup file"):
        game.restore_backup("missing.db")
    partial = game.backup_dir / "partial.db"
    game.store.backup(partial)
    con = sqlite3.connect(partial)
    con.execute("DROP TABLE businesses")
    con.commit()
    con.close()
    with pytest.raises(ValidationError, match="missing part of the save: businesses"):
        game.restore_backup("partial.db")
    hollow = game.backup_dir / "hollow.db"
    game.store.backup(hollow)
    con = sqlite3.connect(hollow)
    con.execute("UPDATE world SET state='{\"day\": 0}'")
    con.commit()
    con.close()
    with pytest.raises(ValidationError, match="no complete world"):
        game.restore_backup("hollow.db")
    assert game.state["day"] == 0 and game.model.get(biz) is not None  # failed restores changed nothing
    with pytest.raises(ValidationError, match="newer Jarvis"):
        newer = game.backup_dir / "newer.db"
        game.store.backup(newer)
        con = sqlite3.connect(newer)
        con.execute("PRAGMA user_version=99")
        con.close()
        MatterStore.check_backup(newer)


def test_each_resume_keeps_a_few_automatic_backups(tmp_path, clock):
    path = tmp_path / "matter.db"
    MatterGame(path, clock=lambda: clock["now"], seed=2).start()
    for _ in range(7):
        clock["now"] += DAY
        g = MatterGame(path, clock=lambda: clock["now"], seed=2)
        g.start()
        g.close()
    autos = [b for b in g.backups() if b["backup"].startswith("auto-")]
    assert len(autos) == 5 and autos[0]["backup"].startswith("auto-day")


def test_backups_work_in_folders_with_a_hash_in_the_name(tmp_path, clock):
    g = MatterGame(tmp_path / "C# & more" / "matter.db", clock=lambda: clock["now"], seed=2)
    g.start()
    made = g.backup()
    assert g.restore_backup(made["backup"])["day"] == 0
    g.close()


# ---- Jarvis -------------------------------------------------------------------------------------------------
def test_jarvis_looks_up_and_backs_up_behind_the_right_permissions(library, game):
    assert level_of("matter_lookup") == READ and level_of("matter_backups") == READ
    assert level_of("matter_backup") == SAFE and level_of("matter_restore_backup") == CHANGE
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    box.matter = game
    rid = game.region_entity("Brazil")
    assert box.call("matter_lookup", {"key": rid})["attrs"] == {"key": "Brazil"}
    assert "error" in box.call("matter_lookup", {"key": "nothing-here"})
    made = box.call("matter_backup", {})
    assert box.call("matter_backups", {})["backups"][0]["backup"] == made["backup"]
    assert box.call("matter_restore_backup", {"name": made["backup"]})["needs_approval"]  # waits for your yes
    assert box.run("matter_restore_backup", {"name": made["backup"]})["day"] == 0
    assert "error" in box.run("matter_restore_backup", {"name": "../matter.db"})
    assert "matter_lookup" in {d["name"] for d in box.select("look up reg-000003 in the world model")}
