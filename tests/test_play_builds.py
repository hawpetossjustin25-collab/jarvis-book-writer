"""Playable builds: Justin plays the newest tested version of a game while Zubzero keeps building it."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from jarvis_books.assistant.permissions import OUTSIDE, READ, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.insaneprime.workspace import StudioHub
from jarvis_books.jobs import JobManager
from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.openclaw import play
from jarvis_books.openclaw.play import (AUTOLOAD_FILE, AUTOLOAD_NAME, READY, PlayBuilds, PlayError, add_autoload,
                                        play_godot, tested_commit)
from jarvis_books.openclaw.takeover import RULES, GameTakeover, TakeoverStore
from jarvis_books.openclaw.guide import WORKSPACE_GUIDE
from jarvis_books.studio_apps.locate import find_app

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git isn't installed here")
GODOT = find_app("godot")
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")
PROJECT = ('config_version=5\n\n[application]\n\nconfig/name="Mini"\nrun/main_scene="res://main.tscn"\n\n'
           '[autoload]\n\nEvents="*res://events.gd"\n\n[rendering]\n\nrenderer/rendering_method="gl_compatibility"\n')
MAIN = '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n'


def git(folder, *args, author="Justin"):
    return subprocess.run(["git", "-C", str(folder), "-c", f"user.name={author}", "-c", "user.email=a@b", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def commit(folder, message, author="Justin"):
    with open(folder / "log.txt", "a") as f:  # every save changes the game, as real ones do
        f.write(message + "\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", message, author=author)
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "games" / "Mini Outbreak"
    folder.mkdir(parents=True)
    (folder / "project.godot").write_text(PROJECT)
    (folder / "main.tscn").write_text(MAIN)
    (folder / "events.gd").write_text("extends Node\n")
    (folder / "HANDOFF.md").write_text("# Mini\n\n## Next steps\n\n1. **Step 2: doors**: doors.\n")
    git(folder, "init", "-q")
    return folder


class Run:
    """subprocess.run for Godot's import and the icon: records the calls and makes the .lnk like Windows would."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if cmd[0] == "powershell":
            Path(kw["env"]["JB_LNK"]).write_text("lnk")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def builds(tmp_path, godot="/opt/godot/Godot_v4.8-stable_win64_console.exe", **kw):
    return PlayBuilds(tmp_path / "home", godot, run=kw.pop("run", Run()), start=kw.pop("start", lambda *a, **k: None),
                      clock=lambda: 1000.0, **kw)


# ---- which version is played -----------------------------------------------------------------------------------------
@needs_git
def test_the_played_version_is_the_newest_tested_commit_never_untested_saves(game):
    start = commit(game, "start")
    assert tested_commit(game)["commit"] == start
    step = commit(game, f"{STUDIO}: step 1 of 10 done - Step 2: supplies and progression", STUDIO)
    for untested in (f"{STUDIO}: work saved when the takeover was stopped", f"{STUDIO} game slot 2: work saved before a visit",
                     f"{STUDIO}: work before refinement round 3"):
        commit(game, untested, STUDIO)
    found = tested_commit(game)
    assert found["commit"] == step and found["title"] == "Step 2: supplies and progression"
    slot = commit(game, f"{STUDIO} game slot 2: faster zombies", STUDIO)
    assert {k: tested_commit(game)[k] for k in ("commit", "title")} == {"commit": slot, "title": "faster zombies"}


def test_a_game_without_git_history_has_no_tested_version(tmp_path):
    (tmp_path / "project.godot").write_text(PROJECT)
    assert tested_commit(tmp_path) is None


def test_the_windowed_godot_is_used_to_play_so_no_terminal_opens(tmp_path):
    console = tmp_path / "Godot_v4.8-stable_win64_console.exe"
    console.write_text("")
    assert play_godot(str(console)) == str(console)  # no plain one next to it
    (tmp_path / "Godot_v4.8-stable_win64.exe").write_text("")
    assert play_godot(str(console)) == str(tmp_path / "Godot_v4.8-stable_win64.exe")
    assert play_godot("/usr/bin/godot") == "/usr/bin/godot" and play_godot(None) is None


def test_the_live_update_autoload_goes_into_the_play_copy_once(tmp_path):
    with_section, without = tmp_path / "a.godot", tmp_path / "b.godot"
    with_section.write_text(PROJECT)
    without.write_text('config_version=5\n\n[application]\n\nconfig/name="B"\n')
    for f in (with_section, without):
        add_autoload(f)
        add_autoload(f)
        text = f.read_text()
        assert text.count(f'{AUTOLOAD_NAME}="*res://{AUTOLOAD_FILE}"') == 1 and text.count("[autoload]") == 1
    assert 'Events="*res://events.gd"' in with_section.read_text()


# ---- publishing --------------------------------------------------------------------------------------------------------
@needs_git
def test_publishing_exports_only_the_tested_commit_and_points_latest_at_it(tmp_path, game):
    first = commit(game, "start")
    (game / ".godot" / "imported").mkdir(parents=True)
    (game / ".godot" / "imported" / "x.ctex").write_text("cache")
    (game / ".godot" / "editor").mkdir()
    (game / "half_done.gd").write_text("broken(")  # Zubzero's edit in progress, not committed
    b = builds(tmp_path)
    info = b.publish(game)
    build = Path(info["build"])
    assert info["commit"] == first and build.name == first[:12] and (build / READY).read_text() == first
    assert not (build / "half_done.gd").exists() and (build / "main.tscn").read_text() == MAIN
    assert (build / ".godot" / "imported" / "x.ctex").read_text() == "cache" and not (build / ".godot" / "editor").exists()
    assert f'{AUTOLOAD_NAME}="*res://{AUTOLOAD_FILE}"' in (build / "project.godot").read_text()
    assert "F5" in (build / AUTOLOAD_FILE).read_text()
    assert f'{AUTOLOAD_NAME}' not in (game / "project.godot").read_text()  # the game's own files are untouched
    (imp, kw), = b.run.calls
    assert imp[1:4] == ["--headless", "--import", "--path"] and Path(imp[4]).name.startswith(build.name + ".part-")
    assert not Path(imp[4]).exists()
    assert kw["timeout"] == play.IMPORT_TIMEOUT_S
    latest = json.loads(b.latest_file(game).read_text())
    assert latest["commit"] == first and latest["run"] == [
        "/opt/godot/Godot_v4.8-stable_win64_console.exe", "--path", str(build), "--",
        f"--zubzero-latest={b.latest_file(game)}", f"--zubzero-build={first}"]
    assert b.publish(game)["build"] == str(build) and len(b.run.calls) == 1  # the same version isn't exported twice


@needs_git
def test_old_builds_are_pruned_but_the_newest_few_are_kept(tmp_path, game):
    b = builds(tmp_path)
    shas = []
    for n in range(5):
        (game / "events.gd").write_text(f"extends Node\n# {n}\n")
        shas.append(commit(game, f"{STUDIO}: step {n + 1} of 9 done - step {n}", STUDIO))
        b.publish(game)
    left = sorted(d.name for d in (b.folder(game) / "builds").iterdir())
    assert len(left) == play.KEEP_BUILDS and shas[-1][:12] in left


@needs_git
def test_nothing_to_play_says_why(tmp_path, game):
    with pytest.raises(PlayError, match="no saved, tested version"):
        builds(tmp_path).publish(game)
    commit(game, "start")
    with pytest.raises(PlayError, match="Godot 4.8 isn't installed"):
        builds(tmp_path, godot=None).publish(game)


@needs_git
def test_launch_starts_the_newest_build_and_falls_back_to_the_last_one(tmp_path, game, monkeypatch):
    commit(game, "start")
    started = []
    b = builds(tmp_path, start=lambda cmd, **kw: started.append((cmd, kw)))
    info = b.launch(game)
    assert started[-1][0] == info["run"] and started[-1][1]["cwd"] == info["build"]
    monkeypatch.setattr(play, "tested_commit", lambda g: None)  # git broken right now: the last build still plays
    assert b.launch(game)["commit"] == info["commit"] and len(started) == 2


@needs_git
def test_tested_saves_only_publish_games_justin_plays(tmp_path, game):
    commit(game, "start")
    b = builds(tmp_path)
    assert b.saved(game) is None and not b.latest_file(game).exists()
    b.folder(game).mkdir(parents=True)
    t = b.saved(game)
    t.join(10)
    assert b.latest(game)["commit"] == git(game, "rev-parse", "HEAD")


# ---- Zubzero's saves reach the play copy ------------------------------------------------------------------------------
class Zubzero:
    def unavailable(self):
        return None

    def ask(self, text, channel):
        return "STEP DONE"


@needs_git
def test_a_finished_step_is_handed_to_the_play_builds(tmp_path, game):
    commit(game, "start")
    saved = []
    passing = {"ok": True, "passed": 3, "failed": 0, "skipped": 0, "exit": 0, "failures": [], "errors": []}
    t = GameTakeover(Zubzero(), TakeoverStore(tmp_path / "takeovers"), lambda g: passing, None,
                     saved=lambda g, c: saved.append((g, c)), retry_first_s=0.01, retry_most_s=0.02)
    state = t.prepare(game, refine_rounds=0)
    (game / "doors.gd").write_text("extends Node\n")
    t.run(game, lambda f, m: None, threading.Event())
    assert state["steps"][0]["title"] == "Step 2: doors"
    assert saved == [(game.resolve(), git(game, "rev-parse", "HEAD"))]


def test_zubzero_is_told_it_can_give_justin_a_play_icon():
    assert "insaneprime_play_icon" in RULES and "live update" in RULES
    assert "insaneprime_play_icon" in WORKSPACE_GUIDE and "F5" in WORKSPACE_GUIDE


# ---- the tools ------------------------------------------------------------------------------------------------------------
@pytest.fixture
def box(library, tmp_path):
    hub = StudioHub(tmp_path / "home", default_parent=tmp_path / "games",
                    find=lambda app: "/opt/godot/Godot_v4.8-stable_win64_console.exe" if app == "godot" else None)
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.insaneprime = hub
    return tools


@needs_git
def test_the_play_icon_tool_makes_the_icon_and_the_first_build(box, game, tmp_path, monkeypatch):
    assert level_of("insaneprime_play_icon") == OUTSIDE and level_of("insaneprime_play_status") == READ
    commit(game, f"{STUDIO}: step 1 of 3 done - Step 2: doors", STUDIO)
    run = Run()
    monkeypatch.setattr(play, "on_windows", lambda: True)
    monkeypatch.setenv("OneDrive", str(tmp_path / "OneDrive"))
    (tmp_path / "OneDrive" / "Desktop").mkdir(parents=True)
    box._play_builds = PlayBuilds(box.insaneprime.home, box.insaneprime.app_path("godot"), run=run)
    r = box._t_insaneprime_play_icon("Mini Outbreak")
    assert r["icon"] == str(tmp_path / "OneDrive" / "Desktop" / "Mini Outbreak.lnk") and r["version"] == "Step 2: doors"
    assert "F5" in r["say"]
    env = run.calls[0][1]["env"]
    assert env["JB_ARGS"] == f'-m jarvis_books.openclaw.play launch "{game}"'
    assert Path(env["JB_APP"], "jarvis_books", "openclaw", "play.py").is_file()
    for _ in range(200):  # the first build is made in the background
        if box._play_builds.latest(game):
            break
        threading.Event().wait(0.05)
    status = box._t_insaneprime_play_status("Mini Outbreak")
    assert status["icon"] and status["playing"]["title"] == "Step 2: doors" and not status["waiting"]
    commit(game, f"{STUDIO}: step 2 of 3 done - Step 3: lights", STUDIO)
    assert box._t_insaneprime_play_status("Mini Outbreak")["waiting"]


@needs_git
def test_the_play_icon_tool_says_plainly_when_it_cant(box, game):
    assert "no saved, tested version" in box._t_insaneprime_play_icon("Mini Outbreak")["error"]
    commit(game, "start")
    if not sys.platform.startswith("win"):
        assert "made on Windows" in box._t_insaneprime_play_icon("Mini Outbreak")["error"]


# ---- a real Godot run ------------------------------------------------------------------------------------------------
@needs_git
@needs_godot
def test_real_godot_a_running_build_sees_the_newer_tested_build(tmp_path, game):
    first = commit(game, "start")
    b = PlayBuilds(tmp_path / "home", GODOT)
    old = b.publish(game)
    (game / "events.gd").write_text("extends Node\n# doors\n")
    newer = commit(game, f"{STUDIO}: step 1 of 3 done - Step 2: doors", STUDIO)
    new = b.publish(game)
    assert (old["commit"], new["commit"]) == (first, newer) and Path(new["build"], ".godot").is_dir()
    cmd = [GODOT, "--headless", "--quit-after", "120", *old["run"][1:], "--zubzero-check=0.05"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert f"ZUBZERO UPDATE READY {newer}" in out.stdout, out.stdout[-2000:] + out.stderr[-2000:]
    assert "SCRIPT ERROR" not in out.stderr + out.stdout


# ---- review fixes: builds in play, two publishers ------------------------------------------------------
@needs_git
def test_the_build_being_played_is_kept_when_old_ones_are_pruned(tmp_path, game):
    b = builds(tmp_path)
    commit(game, "start")
    played = Path(b.publish(game)["build"])
    (played / play.PLAYING).write_text("1000")
    import os
    os.utime(played / play.PLAYING, (1000.0 - 5, 1000.0 - 5))  # touched 5 seconds ago by the running game
    for n in range(4):
        (game / "events.gd").write_text(f"extends Node\n# {n}\n")
        commit(game, f"{STUDIO}: step {n + 1} of 9 done - step {n}", STUDIO)
        b.publish(game)
    assert played.is_dir()
    os.utime(played / play.PLAYING, (1000.0 - play.PLAYING_FRESH_S - 1,) * 2)  # the game was closed
    (game / "events.gd").write_text("extends Node\n# last\n")
    commit(game, "last")
    b.publish(game)
    assert not played.exists()


@needs_git
def test_two_publishers_of_the_same_version_dont_break_each_other(tmp_path, game):
    sha = commit(game, "start")
    other = builds(tmp_path)

    class OtherFinishesFirst(Run):
        def __call__(self, cmd, **kw):
            self.calls.append((cmd, kw))
            if cmd[1:3] == ["--headless", "--import"] and len(self.calls) == 1:
                other.publish(game)  # the desktop icon's process publishes while this import runs
            return subprocess.CompletedProcess(cmd, 0, "", "")

    b = builds(tmp_path, run=OtherFinishesFirst())
    info = b.publish(game)
    build = Path(info["build"])
    assert (build / READY).read_text() == sha and (build / "main.tscn").read_text() == MAIN
    assert [d.name for d in build.parent.iterdir()] == [sha[:12]]


@needs_git
def test_a_copy_left_by_a_stopped_publisher_is_cleaned_up_later(tmp_path, game):
    import os
    commit(game, "start")
    b = builds(tmp_path)
    parts = b.folder(game) / "builds"
    stale, busy = parts / "abc.part-old", parts / "abc.part-now"
    for d in (stale, busy):
        d.mkdir(parents=True)
    os.utime(stale, (1000.0 - play.IMPORT_TIMEOUT_S * 2 - 1,) * 2)
    os.utime(busy, (1000.0 - 60,) * 2)  # another process may still be importing it
    b.publish(game)
    assert not stale.exists() and busy.exists()
