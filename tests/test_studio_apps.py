"""Agent S / Jarvis control of the Game Studio apps: finding them, the guides, real Godot 4.8 and Blender runs
(skipped where the app isn't installed), Krita and Material Maker command lines, the book-to-game pipeline, the
tools behind the yes/no gate, and the Studio API that Agent S is given."""
from __future__ import annotations

import json
import time
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from jarvis_books.agent_s import AgentSConfig, AgentSSession
from jarvis_books.insaneprime.workspace import InsanePrimeError, create_workspace
from jarvis_books.assistant.permissions import CHANGE, READ, SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.studio_app_tools import STUDIO_DECLARATIONS
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager
from jarvis_books.studio_apps import CALLS, StudioApps, agent_s_context, guide
from jarvis_books.studio_apps.__main__ import main as cli
from jarvis_books.studio_apps.api import guide_topics
from jarvis_books.studio_apps.blender import BlenderControl, BlenderError
from jarvis_books.studio_apps.godot import GodotControl, GodotError, _res
from jarvis_books.studio_apps.locate import APPS, find_app, find_project
from jarvis_books.studio_apps.paint import KritaControl, MaterialMakerControl, PaintError

GODOT = find_app("godot")
BLENDER = find_app("blender")
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")
needs_blender = pytest.mark.skipif(not BLENDER, reason="Blender isn't installed here")
POSIX = pytest.mark.skipif(sys.platform.startswith("win"), reason="fake apps are shell scripts")


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "home" / "repos" / "GameStudioFoundation"
    p.mkdir(parents=True)
    (p / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="Test"\n')
    return p


def fake_app(tmp_path: Path, name: str, body: str) -> str:
    exe = tmp_path / name
    exe.write_text(f"#!/bin/sh\n{body}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe)


# ---- finding the apps
def test_apps_are_found_by_env_then_known_folders(tmp_path, monkeypatch):
    home = tmp_path / "h"
    exe = home / "GameDev/Tools/Godot/versions/4.8-beta5/Godot_v4.8-beta5_win64_console.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    (exe.parent / "Godot_v4.8-beta5_win64.exe").write_text("")
    monkeypatch.delenv("JARVIS_GODOT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: None)
    assert find_app("godot", home) == str(exe)  # the console build prints test results
    newest = None
    for v in ("4.8-rc3", "4.8-stable", "4.8.1-stable"):  # the laptop keeps old builds beside new ones
        newest = home / f"GameDev/Tools/Godot/versions/{v}/Godot_v{v}_win64_console.exe"
        newest.parent.mkdir(parents=True)
        newest.write_text("")
        assert find_app("godot", home) == str(newest)
    stable = home / "GameDev/Tools/Godot/versions/4.8-stable/Godot_v4.8-stable_win64_console.exe"
    newest.unlink()
    assert find_app("godot", home) == str(stable)  # a stable build wins over betas and release candidates
    other = tmp_path / "custom-godot"
    other.write_text("")
    monkeypatch.setenv("JARVIS_GODOT", str(other))
    assert find_app("godot", home) == str(other)
    assert find_app("krita", home) is None
    with pytest.raises(ValueError):
        find_app("photoshop", home)


def test_project_is_found_in_the_laptop_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_GAME_PROJECT", raising=False)
    p = tmp_path / "GameDev/GameStudioFoundation"
    p.mkdir(parents=True)
    assert find_project(tmp_path) is None
    (p / "project.godot").write_text("")
    assert find_project(tmp_path) == p


# ---- the guides
@pytest.mark.parametrize("app", APPS)
def test_every_app_has_a_detailed_guide(app):
    topics = guide_topics(app)
    assert {"overview", "safety"} <= set(topics) and len(topics) >= 6
    for t in topics:
        g = guide(app, t)
        assert g["topic"] == t and len(g["text"]) > (60 if t == "safety" else 150), (app, t)


def test_guide_topics_match_loosely_and_unknown_topics_list_the_choices():
    assert guide("godot", "project settings")["topic"] == "project_settings"
    assert guide("blender", "export")["topic"] == "export_gltf"
    assert "rendering/renderer/rendering_method" in guide("godot", "project_settings")["text"]
    bad = guide("krita", "rocket science")
    assert "error" in bad and "export" in bad["topics"]
    assert StudioApps().call("studio_guide", {"app": "photoshop"})["ok"] is False


# ---- Godot
def test_godot_paths_stay_inside_the_project():
    assert _res("scenes/a.tscn", ".tscn") == "res://scenes/a.tscn"
    for bad in ("res://../secret.gd", "res://a;b.gd", "res://x.png"):
        with pytest.raises(GodotError):
            _res(bad, ".gd")


def test_a_check_that_times_out_puts_the_old_script_back(project, monkeypatch):
    g = GodotControl("/bin/true", project)
    (project / "door.gd").write_text("extends Node\n")
    monkeypatch.setattr(g, "check_script", lambda p: (_ for _ in ()).throw(GodotError("Godot didn't finish")))
    with pytest.raises(GodotError):
        g.write_script("res://door.gd", "extends Node3D\n")
    assert (project / "door.gd").read_text() == "extends Node\n"
    with pytest.raises(GodotError):
        g.write_script("res://new.gd", "extends Node3D\n")
    assert not (project / "new.gd").exists()


def test_godot_without_the_app_or_project_says_so(tmp_path):
    with pytest.raises(GodotError, match="Godot 4.8 wasn't found"):
        GodotControl(None, tmp_path).list_files()
    with pytest.raises(GodotError, match="project"):
        GodotControl("/bin/true", tmp_path).list_files()


@needs_godot
def test_real_godot_scripts_scenes_and_settings(project):
    g = GodotControl(GODOT, project, timeout_s=240)
    assert g.run_gdscript("done({'sum': 2 + 3})")["result"] == {"sum": 5}
    good = "extends Node3D\n\nfunc _ready() -> void:\n\tprint('ready')\n"
    assert g.write_script("res://scripts/door.gd", good)["ok"]
    bad = g.write_script("res://scripts/door.gd", "extends Node3D\nfunc broken(:\n")
    assert not bad["ok"] and bad["kept_old"] and bad["errors"]
    assert (project / "scripts/door.gd").read_text() == good  # the broken version was rolled back
    made = g.new_scene("res://levels/level1.tscn", "Node3D", "Level1",
                       [{"type": "MeshInstance3D", "name": "Crate", "mesh": "BoxMesh", "props": {"position": [0, 1, 2]}},
                        {"type": "OmniLight3D", "name": "Lamp", "parent": "Crate",
                         "props": {"light_color": [1, 0.5, 0.2, 1]}}], script="res://scripts/door.gd")
    assert made["ok"] and made["nodes"] == 3, made
    tscn = (project / "levels/level1.tscn").read_text()
    assert 'name="Crate"' in tscn and 'parent="Crate"' in tscn and "door.gd" in tscn and "BoxMesh" in tscn
    assert not g.new_scene("res://levels/x.tscn", "Resource", "X")["ok"]  # not a node type
    with pytest.raises(GodotError, match="already exists"):
        g.new_scene("res://levels/level1.tscn", "Node3D", "Other")
    assert 'name="Crate"' in (project / "levels/level1.tscn").read_text()  # the existing scene is untouched
    assert g.new_scene("res://levels/level1.tscn", "Node2D", "Flat", overwrite=True)["ok"]
    assert g.new_scene("", "Node3D", "BossArena")["path"] == "res://scenes/boss_arena.tscn"
    assert g.set_setting("application/config/name", "Imagination Test")["ok"]
    assert "Imagination Test" in g.get_setting("application/config/name")["value"]
    assert "Imagination Test" in (project / "project.godot").read_text()
    assert g.list_files("scenes")["files"] == ["res://levels/level1.tscn", "res://scenes/boss_arena.tscn"]


@needs_godot
def test_real_godot_test_runner_result_is_read(project):
    (project / "tests").mkdir()
    (project / "tests/runner.gd").write_text(
        "extends Node\n\nfunc _ready() -> void:\n\tprint(\"FAIL test_door: stuck\")\n"
        "\tprint(\"RESULT passed=4 failed=1 skipped=0\")\n\tget_tree().quit(1)\n")
    (project / "tests/test_runner.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://tests/runner.gd" id="1"]\n\n'
        '[node name="Runner" type="Node"]\nscript = ExtResource("1")\n')
    r = GodotControl(GODOT, project, timeout_s=240).run_tests()
    assert (r["passed"], r["failed"], r["ok"]) == (4, 1, False) and r["failures"] == ["FAIL test_door: stuck"]


# ---- Blender
@needs_blender
def test_real_blender_builds_inspects_and_exports_a_model(tmp_path):
    b = BlenderControl(BLENDER, timeout_s=240)
    blend = str(tmp_path / "crate.blend")
    assert b.add_object(blend, "cube", "Crate", location=(0, 0, 0.5), scale=(0.5, 0.5, 0.5), color=(0.5, 0.3, 0.1))["ok"]
    assert b.add_object(blend, "sphere", "Ball", location=(2, 0, 1))["ok"]
    info = b.scene_info(blend)["result"]
    assert info["unit_system"] == "METRIC"
    crate = next(o for o in info["objects"] if o["name"] == "Crate")
    assert crate["dimensions"] == [1.0, 1.0, 1.0] and crate["materials"] == ["Crate_mat"]
    out = tmp_path / "out/crate.glb"
    assert b.export_glb(blend, str(out))["ok"] and out.read_bytes()[:4] == b"glTF"
    failed = b.run_python("raise ValueError('nope')")
    assert not failed["ok"] and failed["error"] == "ValueError: nope"


def test_blender_checks_inputs_before_starting(tmp_path):
    b = BlenderControl("/nonexistent/blender")
    with pytest.raises(BlenderError):
        b.add_object(str(tmp_path / "a.blend"), "dragon", "X")
    with pytest.raises(BlenderError):
        b.add_object(str(tmp_path / "a.blend"), "cube", "bad;name()")
    with pytest.raises(BlenderError):
        b.export_glb(str(tmp_path / "missing.blend"), str(tmp_path / "a.glb"))
    with pytest.raises(BlenderError, match="wasn't found"):
        BlenderControl(None).run_python("pass")


# ---- Krita and Material Maker (their command lines, with stand-in apps)
@POSIX
def test_krita_export_uses_its_command_line(tmp_path):
    exe = fake_app(tmp_path, "krita", 'echo "$@" > "$(dirname "$0")/args"; printf PNG > "$4"')
    src = tmp_path / "badge.kra"
    src.write_text("kra")
    out = tmp_path / "ui/badge.png"
    r = KritaControl(exe).export(str(src), str(out))
    assert r["ok"] and out.read_text() == "PNG"
    assert (tmp_path / "args").read_text().split() == [str(src), "--export", "--export-filename", str(out)]
    with pytest.raises(PaintError):
        KritaControl(exe).export(str(src), str(tmp_path / "badge.exe"))
    broken = fake_app(tmp_path, "krita2", "exit 1")  # fails, leaving the earlier picture
    r = KritaControl(broken).export(str(src), str(out))
    assert not r["ok"] and out.read_text() == "PNG"
    with pytest.raises(PaintError, match="wasn't found"):
        KritaControl(None).export(str(src), str(out))


@POSIX
def test_material_maker_export_collects_the_godot_maps(tmp_path):
    exe = fake_app(tmp_path, "mm", 'for m in albedo orm normal; do printf x > "$5/floor_$m.png"; done')
    src = tmp_path / "floor.ptex"
    src.write_text("{}")
    r = MaterialMakerControl(exe).export(str(src), str(tmp_path / "tex"), "oak", 512)
    assert r["ok"] and sorted(Path(f).name for f in r["files"]) == ["oak_albedo.png", "oak_normal.png", "oak_orm.png"]
    empty = MaterialMakerControl(fake_app(tmp_path, "mm2", "exit 1")).export(str(src), str(tmp_path / "t2"))
    assert not empty["ok"] and "albedo" in empty["error"]
    with pytest.raises(PaintError):
        MaterialMakerControl(exe).export(str(src), str(tmp_path / "t3"), size=999)
    spaced = tmp_path / "Cave Rock.ptex"
    spaced.write_text("{}")
    r = MaterialMakerControl(exe).export(str(spaced), str(tmp_path / "t5"))
    assert r["ok"] and Path(r["files"][0]).name.startswith("Cave_Rock_") and len(r["files"]) == 3
    under = tmp_path / "Cave_Rock.ptex"
    under.write_text("{}")
    r2 = MaterialMakerControl(exe).export(str(under), str(tmp_path / "t5"))
    assert Path(r2["files"][0]).name == "Cave_Rock_albedo.png" and len(list((tmp_path / "t5").iterdir())) == 6
    assert MaterialMakerControl(exe).export(str(spaced), str(tmp_path / "t5"))["files"] == r["files"]
    for bad in ("../../outside", "a/b", "C:\\x"):
        with pytest.raises(PaintError, match="texture name"):
            MaterialMakerControl(exe).export(str(src), str(tmp_path / "t4"), bad)


# ---- the game's pipelines (art sync, book to game)
def runner_for(calls, outputs):
    def run(cmd, **kw):
        calls.append((cmd, kw["cwd"]))
        out = outputs.pop(0)
        return subprocess.CompletedProcess(cmd, 0 if out.get("ok", True) else 1, json.dumps(out), "")
    return run


def test_book_to_game_reads_designs_and_builds_in_order(project, tmp_path):
    (project / "tools/worldcraft").mkdir(parents=True)
    calls = []
    s = StudioApps(home=project.parents[1], runner=runner_for(calls, [
        {"read": 3, "complete": True}, {"design": "d.json", "release_allowed": False},
        {"world": "w.json", "characters": 4, "complete": True}]), books_root=tmp_path / "books")
    r = s.call("book_to_game", {"book": "Salt Engine", "max_chapters": 50})
    assert r["ok"] and r["build"]["characters"] == 4
    steps = [c[c.index("book") + 1] for c, _ in calls]
    assert steps == ["read", "design", "build"]
    assert "--max-chapters" in calls[0][0] and Path(calls[0][1]).parts[-2:] == ("tools", "worldcraft")
    assert all(str(project) in c for c, _ in calls)


def test_book_to_game_stops_at_the_step_that_failed(project, tmp_path):
    (project / "tools/worldcraft").mkdir(parents=True)
    calls = []
    s = StudioApps(home=project.parents[1], runner=runner_for(calls, [{"ok": False, "error": "no such book"}]),
                   books_root=tmp_path)
    r = s.call("book_to_game", {"book": "Nope"})
    assert r["ok"] is False and r["stopped_at"] == "read" and len(calls) == 1
    assert s.call("book_to_game", {"book": "x", "step": "publish"})["ok"] is False
    assert s.call("book_rights", {"book": "x", "status": "mine"})["ok"] is False


BIBLE = """# The Salt Engine - Story Bible

**Genre:** Adventure
**Logline:** A mechanic and her mentor race a cartel for an engine that runs on seawater.

## Characters

- **Nell Harrow**: A stubborn harbour mechanic who builds engines from scrap.
- **Dr. Owen Pike**: A retired engineer and Nell's mentor.
- **Silas Crane**: A ruthless cartel boss who wants the engine for himself.
- **Mara Pike**: Owen's daughter, a loyal friend to Nell.

## Locations

- **Gull Harbour**: A foggy fishing harbour full of rusting boats.
- **Pike Workshop**: Owen's cluttered workshop above the docks.

## Items

- **Salt Engine Plans**: Blueprints for an engine that runs on seawater.
"""
CHAPTERS = [
    ("Fog", "Nell Harrow wiped her hands and looked across Gull Harbour. Inside the engine housing she found the "
            "Salt Engine Plans, folded tight."),
    ("The Mentor", "Dr. Owen Pike unlocked the Pike Workshop. \"Silas Crane will kill for this,\" Owen said. "
                   "Mara Pike nodded from the doorway."),
    ("Fire on the Docks", "Silas Crane's men set the warehouses ablaze. Nell and Mara ran through Gull Harbour "
                          "with the Salt Engine Plans."),
]


def make_book(root: Path) -> None:
    """A book the way Jarvis writes it into the Jarvis Books folder."""
    folder = root / "The Salt Engine [a1b2c3]"
    (folder / "Chapters").mkdir(parents=True)
    (folder / "Story Bible.md").write_text(BIBLE, encoding="utf-8")
    for n, (title, text) in enumerate(CHAPTERS, 1):
        (folder / "Chapters" / f"{n:03d} - {title}.md").write_text(f"# Chapter {n}: {title}\n\n{text}\n",
                                                                     encoding="utf-8")


WORLDCRAFT = Path.home() / "repos/GameStudioFoundation/tools/worldcraft"


@pytest.mark.skipif(not (WORLDCRAFT / "tests/test_bookgame.py").is_file(), reason="the game's Worldcraft isn't here")
def test_real_book_becomes_a_game_world(tmp_path):
    proj = tmp_path / "home/repos/GameStudioFoundation"
    proj.mkdir(parents=True)
    (proj / "project.godot").write_text("")
    shutil.copytree(WORLDCRAFT.parent, proj / "tools", ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    make_book(tmp_path / "books")
    s = StudioApps(home=tmp_path / "home", books_root=tmp_path / "books")
    books = s.call("finished_books")
    assert books["ok"] and [b["title"] for b in books["books"]] == ["The Salt Engine"]
    r = s.call("book_to_game", {"book": "Salt Engine"})
    assert r["ok"], r
    assert r["read"]["chapters_known"] == 3 and r["design"]["release_allowed"] is False  # rights not recorded yet
    world = json.loads(Path(r["build"]["world"]).read_text())
    cast = {"Nell Harrow", "Dr. Owen Pike", "Silas Crane", "Mara Pike"}
    people = {world["book"]["player"]} | {n["name"] for n in world["book"]["npcs"]}
    assert world["book"]["player"] in cast and cast <= people  # every character from the book is in the game
    assert {p["name"] for p in world["book"]["places"]} >= {"Gull Harbour", "Pike Workshop"}
    assert s.call("book_rights", {"book": "Salt Engine", "status": "original"})["rights"] == "original"


def test_art_sync_runs_the_game_pipeline(project):
    (project / "tools/blender").mkdir(parents=True)
    calls = []
    s = StudioApps(home=project.parents[1], runner=runner_for(calls, [{"ok": True, "exported": ["a.blend"]}]))
    assert s.call("send_art_to_game", {"force": True})["exported"] == ["a.blend"]
    assert calls[0][0][1:] == ["-m", "gsf_blender", "sync", "--size", "1024", "--force"]


# ---- the API Agent S uses
def test_calls_reject_unknown_names_and_arguments():
    s = StudioApps()
    assert "unknown call" in s.call("format_disk")["error"]
    assert "unknown argument" in s.call("studio_guide", {"app": "godot", "rm": "-rf"})["error"]


def test_game_calls_work_on_the_named_game(project, tmp_path, monkeypatch):
    godot = tmp_path / "godot"
    godot.write_text("")
    monkeypatch.setenv("JARVIS_GODOT", str(godot))
    monkeypatch.setenv("JARVIS_GAME_PROJECT", str(project))
    (project / "scenes").mkdir()
    (project / "scenes" / "foundation.tscn").write_text("")
    ws = create_workspace("Cube Run", tmp_path / "games")
    plain = tmp_path / "plain"
    (plain / "levels").mkdir(parents=True)
    (plain / "project.godot").write_text("config_version=5\n")
    (plain / "levels" / "one.tscn").write_text("")
    s = StudioApps(games=lambda name: {"cube run": ws.game_dir}[name.lower()])
    scenes = lambda **game: s.call("godot_list", {"kind": "scenes", **game})["files"]
    assert scenes() == ["res://scenes/foundation.tscn"]
    assert scenes(game=str(ws.root)) == scenes(game="Cube Run") == ["res://scenes/main.tscn"]
    assert scenes(game=str(plain)) == ["res://levels/one.tscn"]
    assert s.for_game("Cube Run").path("art/a.png") == ws.game_dir / "art" / "a.png"
    assert s.path("art/a.png") == project / "art" / "a.png"  # the default view is unchanged


def test_the_program_chosen_in_insaneprime_wins(tmp_path, monkeypatch):
    found, picked = tmp_path / "found-godot", tmp_path / "picked-godot"
    found.write_text("")
    picked.write_text("")
    monkeypatch.setenv("JARVIS_GODOT", str(found))
    choice = {"godot": str(picked)}
    s = StudioApps(home=tmp_path, chosen=choice.get)
    assert s.app("godot") == str(picked) and s.for_game(str(_plain_project(tmp_path))).godot().exe == str(picked)
    assert s.status()["apps"]["godot"]["path"] == str(picked)
    choice["godot"] = str(tmp_path / "deleted")
    assert s.app("godot") == str(found)
    assert StudioApps(home=tmp_path).app("godot") == str(found)


def _plain_project(tmp_path):
    (tmp_path / "plain").mkdir(exist_ok=True)
    (tmp_path / "plain" / "project.godot").write_text("config_version=5\n")
    return tmp_path / "plain"


def test_a_game_that_cant_be_found_says_so(tmp_path):
    no_names = StudioApps()
    assert "needs a project.godot" in no_names.call("godot_list", {"game": str(tmp_path)})["error"]
    s = StudioApps(games=lambda name: (_ for _ in ()).throw(InsanePrimeError(f"no game called {name!r}")))
    assert "no game called 'Moon'" in s.call("blender_scene_info", {"blend": "a.blend", "game": "Moon"})["error"]
    empty = StudioApps(games=lambda name: tmp_path)
    assert "has no Godot project" in empty.call("godot_list", {"game": "Moon"})["error"]
    assert "unknown argument(s) game" in s.call("finished_books", {"game": "Moon"})["error"]


def test_command_line_api(capsys):
    assert cli(["studio_guide", '{"app": "krita", "topic": "export"}']) == 0
    assert json.loads(capsys.readouterr().out)["topic"] == "export"
    assert cli(["studio_guide", "{not json"]) == 2


def test_agent_s_is_told_about_the_api_only_when_a_task_needs_it():
    ctx = agent_s_context("make a level in Godot with a crate from Blender")
    assert "StudioApps().call" in ctx and "godot_new_scene" in ctx and "blender_add_object" in ctx
    assert "Godot 4.8 Game Studio:" in ctx and "krita_export" not in ctx
    assert "book_to_game" in agent_s_context("turn my book into a game")
    assert agent_s_context("open notepad and type hello") == ""


def test_agent_s_gets_the_context_in_front_of_its_task(tmp_path):
    seen = []

    class Agent:
        def predict(self, instruction, observation):
            seen.append(instruction)
            return {}, ["DONE"]
    s = AgentSSession(tmp_path, lambda: AgentSConfig(api_key="k"), factory=lambda c, ctl, p: Agent(),
                      screenshot=lambda: b"", execute=lambda c: None, sleep=lambda s: None,
                      screen_size=lambda: (100, 100))
    s.run("build a godot scene", context="API HERE")
    assert seen == ["API HERE\n\nTask: build a godot scene"] and s.state.task == "build a godot scene"


# ---- behind Jarvis's yes/no gate
@pytest.fixture
def box(library):
    gate = PermissionGate(library)
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=gate)
    tools.studio_apps = StudioApps()
    return tools


def test_every_call_is_a_tool_with_a_permission_level():
    assert {d["name"] for d in STUDIO_DECLARATIONS} == set(CALLS)
    assert level_of("studio_guide") == READ and level_of("godot_new_scene") == CHANGE
    assert level_of("book_to_game") == CHANGE and level_of("godot_run_code") == SYSTEM
    assert level_of("blender_run_code") == SYSTEM


def test_reading_a_guide_needs_no_yes(box):
    assert box.call("studio_guide", {"app": "blender", "topic": "materials"})["topic"] == "materials"


def test_changing_the_game_waits_for_a_yes_then_runs(box, monkeypatch):
    ran = []
    monkeypatch.setattr(StudioApps, "call", lambda self, n, a=None: ran.append((n, a)) or {"ok": True})
    r = box.call("godot_new_scene", {"path": "res://a.tscn", "root_type": "Node3D", "root_name": "A"})
    assert r["needs_approval"] and "make the Godot scene res://a.tscn" in r["asking"] and not ran
    started = box.gate.answer(True, r["request_id"])["result"]
    assert started["started"]  # the yes returns at once: the app runs in a job, never on the window's thread
    job = wait_job(box, started["job_id"])
    assert job.status == "done", job.error
    assert ran == [("godot_new_scene", {"path": "res://a.tscn", "root_type": "Node3D", "root_name": "A"})]


def test_only_calls_on_a_games_files_take_a_game_and_the_question_names_it(box, monkeypatch):
    props = {d["name"]: d["parameters"]["properties"] for d in STUDIO_DECLARATIONS}
    assert all("game" in props[n] for n in ("godot_new_scene", "blender_export", "krita_export", "studio_open"))
    assert not any("game" in props[n] for n in ("finished_books", "book_to_game", "send_art_to_game", "studio_guide"))
    monkeypatch.setattr(StudioApps, "call", lambda self, n, a=None: {"ok": True})
    r = box.call("godot_new_scene", {"root_type": "Node3D", "root_name": "Level", "game": "Cube Run"})
    assert r["needs_approval"] and "(game: Cube Run)" in r["asking"]


def wait_job(box, job_id):
    for _ in range(200):
        job = box.jobs.get(job_id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job didn't finish")


def test_a_failed_app_call_fails_its_job(box, monkeypatch):
    monkeypatch.setattr(StudioApps, "call", lambda self, n, a=None: {"ok": False, "error": "Godot crashed"})
    box.gate.full_control = lambda: True
    job = wait_job(box, box._t_godot_import()["job_id"])
    assert job.status == "failed" and "Godot crashed" in job.error


def test_quick_reads_answer_at_once(box):
    assert box._t_studio_guide(app="godot")["topic"] == "overview"


def test_books_go_by_title_not_the_open_jarvis_book(box, monkeypatch):
    ran = []
    monkeypatch.setattr(StudioApps, "call", lambda self, n, a=None: ran.append((n, a)) or {"ok": True})
    r = box.call("book_to_game", {"title": "The Salt Engine"})  # only in the books folder, not the library
    assert r["needs_approval"] and "The Salt Engine" in r["asking"]
    wait_job(box, box.gate.answer(True, r["request_id"])["result"]["job_id"])
    assert ran == [("book_to_game", {"book": "The Salt Engine"})]


@pytest.mark.parametrize("name, code", [
    ("godot_run_code", 'OS.execute("cmd", ["/c", "format c: /q"])'),
    ("blender_run_code", "import os; os.system('diskpart')"),
    ("godot_write_script", 'extends Node\nfunc _ready():\n\tOS.execute("bcdedit", ["/delete"])\n')])
def test_catastrophic_code_is_refused_before_the_question_and_after_it(box, name, code):
    args = {"code": code, **({"path": "res://a.gd"} if name == "godot_write_script" else {})}
    r = box.call(name, args)
    assert "won't run that code" in r["error"] and box.gate.pending is None
    assert "won't run that code" in StudioApps().call(name, args)["error"]  # Agent S's direct route too


def test_a_no_leaves_the_game_alone(box, monkeypatch):
    ran = []
    monkeypatch.setattr(StudioApps, "call", lambda self, n, a=None: ran.append(n) or {"ok": True})
    r = box.call("blender_run_code", {"code": "bpy.ops.wm.quit_blender()"})
    assert "run this Python inside Blender" in r["asking"]
    box.gate.answer(False, r["request_id"])
    assert ran == []


SLEEP = [sys.executable, "-c", "import time; time.sleep(30)"]


def test_a_cancelled_app_command_is_killed():
    from jarvis_books.studio_apps.proc import cancelling, run
    from jarvis_books.writer.pipeline import Cancelled
    import threading
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    t = time.monotonic()
    with cancelling(cancel), pytest.raises(Cancelled):
        run(SLEEP, capture_output=True, text=True, timeout=60)
    assert time.monotonic() - t < 5
    assert run([sys.executable, "-c", "print('hi')"], capture_output=True, text=True).stdout == "hi\n"
    with cancelling(threading.Event()), pytest.raises(subprocess.TimeoutExpired):
        run(SLEEP, timeout=0.5)


def test_a_watched_app_command_stops_on_what_it_prints_or_on_silence(monkeypatch):
    from jarvis_books.studio_apps import proc
    from jarvis_books.writer.pipeline import Cancelled
    import threading
    monkeypatch.setattr(proc, "STOP_GRACE_S", 0.3)
    crash = [sys.executable, "-c", "import time; print('a', flush=True); print('CRASH', flush=True); time.sleep(30)"]
    t = time.monotonic()
    with pytest.raises(proc.Halted) as halted:
        proc.run(crash, stop=lambda text: "it crashed" if "CRASH" in text else None, timeout=60)
    assert time.monotonic() - t < 10 and halted.value.reason == "it crashed" and halted.value.stdout == "a\nCRASH\n"
    with pytest.raises(proc.Halted) as quiet:
        proc.run(SLEEP, quiet_s=0.5, timeout=60)
    assert "printed nothing for 0 seconds" in quiet.value.reason and time.monotonic() - t < 20
    done = proc.run([sys.executable, "-c", "print('hi')"], stop=lambda text: None, quiet_s=30)
    assert (done.returncode, done.stdout) == (0, "hi\n")
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run(SLEEP, quiet_s=30, timeout=0.5)
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    with proc.cancelling(cancel), pytest.raises(Cancelled):
        proc.run(SLEEP, stop=lambda text: None, timeout=60)


@pytest.mark.skipif(sys.platform.startswith("win"), reason="start_new_session is POSIX")
def test_a_watched_command_returns_when_a_helper_keeps_its_pipe_open():
    from jarvis_books.studio_apps import proc
    helper = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'], "
              "start_new_session=True); print('hi', flush=True)")
    t = time.monotonic()
    done = proc.run([sys.executable, "-c", helper], stop=lambda text: None, timeout=60)
    assert (done.returncode, done.stdout) == (0, "hi\n") and time.monotonic() - t < 20


def test_stopping_a_studio_job_stops_the_app(box, monkeypatch):
    from jarvis_books.studio_apps.proc import run
    monkeypatch.setattr(StudioApps, "call", lambda self, n, a=None: {"ok": run(SLEEP).returncode == 0})
    box.gate.full_control = lambda: True
    job_id = box._t_godot_import()["job_id"]
    for _ in range(200):
        if box.jobs.get(job_id).status == "running":
            break
        time.sleep(0.02)
    t = time.monotonic()
    assert box._t_cancel_job(job_id)["cancelled"]
    assert wait_job(box, job_id).status == "cancelled" and time.monotonic() - t < 5


@pytest.mark.skipif(sys.platform.startswith("win"), reason="process groups are POSIX; Windows uses taskkill /T")
def test_stopping_also_stops_the_helpers_an_app_started(tmp_path):
    from jarvis_books.studio_apps.proc import cancelling, run
    from jarvis_books.writer.pipeline import Cancelled
    import threading
    pid_file = tmp_path / "child"
    parent = ("import subprocess, sys, time; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
              f"open({str(pid_file)!r}, 'w').write(str(c.pid)); time.sleep(60)")
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    t = time.monotonic()
    with cancelling(cancel), pytest.raises(Cancelled):
        run([sys.executable, "-c", parent], capture_output=True, text=True)
    assert time.monotonic() - t < 15
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("the helper process was left running")


def test_app_jobs_take_turns_and_their_results_reach_chat(box, library, monkeypatch):
    box.jobs = JobManager(library, workers=2)
    busy, overlap = [], []

    def call(self, n, a=None):
        overlap.append(len(busy))
        busy.append(1)
        time.sleep(0.2)
        busy.pop()
        return {"ok": True, "added": a["name"]}
    monkeypatch.setattr(StudioApps, "call", call)
    box.gate.full_control = lambda: True
    ids = [box._t_blender_add_object(blend="/tmp/x.blend", kind="cube", name=n)["job_id"] for n in ("A", "B")]
    assert all(wait_job(box, i).status == "done" for i in ids) and overlap == [0, 0]
    status = {j["id"]: j for j in box._t_job_status()["jobs"]}
    assert '"added": "A"' in status[ids[0]]["result"] and '"added": "B"' in status[ids[1]]["result"]


# ---- exports
def _game(tmp_path):
    import shutil
    from jarvis_books.insaneprime import workspace
    game = tmp_path / "exportgame"
    shutil.copytree(Path(workspace.__file__).with_name("template") / "game", game)
    return game


def test_export_adds_a_missing_standard_preset_once_and_refuses_unknown_ones(tmp_path):
    from jarvis_books.studio_apps.godot import GodotControl, GodotError
    game = _game(tmp_path)
    g = GodotControl("godot", game)
    assert g.add_preset("Windows Desktop") and not g.add_preset("Windows Desktop")
    assert g.add_preset("Linux")
    assert g.presets() == ["Windows Desktop", "Linux"]
    cfg = (game / "export_presets.cfg").read_text()
    assert '[preset.1]\n\nname="Linux"\nplatform="Linux"' in cfg and "[preset.1.options]" in cfg
    with pytest.raises(GodotError, match="no export preset 'Switch'"):
        g.add_preset("Switch")


def _templates_for(exe):
    import subprocess
    version = subprocess.run([exe, "--headless", "--version"], capture_output=True, text=True).stdout.strip()
    short = ".".join(version.split(".")[:3])  # 4.8.stable.official.x -> 4.8.stable
    return Path.home() / ".local/share/godot/export_templates" / short / "linux_release.x86_64"


@needs_godot
def test_real_godot_exports_a_game_that_runs(tmp_path):
    import subprocess
    if not sys.platform.startswith("linux") or not _templates_for(GODOT).is_file():
        pytest.skip("Godot's Linux export templates for this version aren't installed")
    from jarvis_books.studio_apps.godot import GodotControl
    game = _game(tmp_path)
    out = tmp_path / "exports" / "linux" / "Game.x86_64"
    r = GodotControl(GODOT, game).export("Linux", str(out))
    assert r["ok"], r["output"]
    assert r["preset_added"] and out.stat().st_size > 10_000_000
    ran = subprocess.run([str(out), "--headless", "--quit-after", "30"], capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stdout + ran.stderr
