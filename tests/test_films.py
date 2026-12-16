"""AceBot Films inside Jarvis: film projects (Godot scenes per shot, film.json, a test suite), rendering with Godot's
movie recorder and FFmpeg, the five film slots Zubzero works in, and Zubzero reaching all of it through the bridge."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from jarvis_books.assistant.permissions import CHANGE, OUTSIDE, READ, SAFE, SYSTEM, level_of
from jarvis_books.films import FilmError, assemble, create_film, read_film, render_film, render_shot, shots
from jarvis_books.openclaw.bridge import JarvisBridge
from jarvis_books.openclaw.slots import FILM_FOCUS, FOCUS, GameSlots, SlotError
from jarvis_books.openclaw.takeover import run_game_tests
from tests.test_game_slots import PASS, Results, Zubzero, box, games, make_game, runner  # noqa: F401

GODOT = shutil.which("godot") or next((str(p) for p in Path.home().glob("tools/godot48s/Godot_v4.8-stable_linux*")
                                       if p.is_file()), None)
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")


class FilmZubzero(Zubzero):
    """Edits the film's script like its tools would."""

    def ask(self, text, session):
        self.asked.append((text, session))
        if text.startswith("You are working"):
            folder = Path(text.split(" in ", 1)[1].split(" for AceBot Films")[0])
            (folder / "story" / "script.md").write_text(f"# draft {len(self.asked)}\n")
        return "Wrote the opening scene."


class Proc:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


# ---- film projects -----------------------------------------------------------------------------------------------
def test_a_new_film_is_a_godot_project_with_its_story_shots_and_tests(tmp_path):
    folder = create_film(tmp_path, "Night Shift", "series", "A starship crew keeps a dying station alive")
    film = read_film(folder)
    assert film["title"] == "Night Shift" and film["form"] == "series" and film["episodes"] == []
    assert film["fps"] == 24 and film["resolution"] == [1280, 720]
    assert shots(folder) == [{"scene": "res://shots/shot_001.tscn", "seconds": 4.0, "index": 1}]
    for rel in ("project.godot", "tests/test_runner.tscn", "tests/test_runner.gd", "story/outline.md",
                "storyboard/boards.md", "assets/library", "renders", "tests/checks"):
        assert (folder / rel).exists(), rel
    assert "gl_compatibility" in (folder / "project.godot").read_text()
    assert "dying station" in (folder / "story/outline.md").read_text()
    with pytest.raises(FilmError, match="already exists"):
        create_film(tmp_path, "Night Shift")
    with pytest.raises(FilmError, match="movie or a series"):
        create_film(tmp_path, "X", "musical")
    with pytest.raises(FilmError, match="title"):
        create_film(tmp_path, ' /:* ')
    assert create_film(tmp_path, 'Bad: "Name"/Here').name == "Bad Name Here"


def test_shots_skip_missing_scenes_and_bad_lengths(tmp_path):
    folder = create_film(tmp_path, "Gaps")
    film = read_film(folder)
    film["shots"] += [{"scene": "res://shots/missing.tscn", "seconds": 3}, {"scene": "res://shots/shot_001.tscn",
                                                                             "seconds": "x"}, "junk"]
    (folder / "film.json").write_text(json.dumps(film))
    assert len(shots(folder)) == 1
    (folder / "film.json").write_text("{}")
    with pytest.raises(FilmError, match="no title"):
        read_film(folder)


@needs_godot
def test_the_film_test_suite_runs_in_real_godot_and_catches_a_shot_without_a_camera(tmp_path):
    folder = create_film(tmp_path, "Real Film")
    first = run_game_tests(GODOT, folder)
    assert first["ok"] and first["passed"] == 3, first
    (folder / "shots/shot_002.tscn").write_text('[gd_scene format=3]\n\n[node name="Empty" type="Node3D"]\n')
    (folder / "tests/checks/has_logline.gd").write_text(
        'extends RefCounted\n\n\nfunc check() -> String:\n\treturn "write a logline"\n')
    second = run_game_tests(GODOT, folder)
    assert not second["ok"] and second["failed"] == 2
    assert any("has no camera" in f for f in second["failures"]) and any("logline" in f for f in second["failures"])
    (folder / "shots/shot_002.tscn").unlink()
    (folder / "tests/checks/has_logline.gd").unlink()
    (folder / "shots/ep01").mkdir()
    (folder / "shots/ep01/shot_001.tscn").write_text('[gd_scene format=3]\n\n[node name="Empty" type="Node3D"]\n')
    nested = run_game_tests(GODOT, folder)
    assert not nested["ok"] and any("ep01/shot_001.tscn - has no camera" in f for f in nested["failures"]), nested
    (folder / "shots/ep01/shot_001.tscn").unlink()
    (folder / "tests/checks/lib").mkdir()
    (folder / "tests/checks/lib/helper.gd").write_text('extends RefCounted\n\n\nfunc logline() -> String:\n\treturn ""\n')
    (folder / "tests/checks/uses_helper.gd").write_text(
        'extends RefCounted\n\n\nfunc check() -> String:\n\treturn load("res://tests/checks/lib/helper.gd").new().logline()\n')
    helped = run_game_tests(GODOT, folder)
    assert helped["ok"] and helped["passed"] == 4, helped


@needs_godot
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg isn't installed here")
def test_a_real_render_makes_each_shot_and_the_joined_mp4(tmp_path):
    folder = create_film(tmp_path, "Rendered")
    out = render_film(GODOT, shutil.which("ffmpeg"), folder)
    assert out["ok"], out
    assert out["shots"][0]["frames"] == 96 and Path(out["shots"][0]["file"]).stat().st_size > 0
    video = Path(out["video"]["file"])
    assert video.name == "Rendered.mp4"
    probe = subprocess.run(["ffmpeg", "-i", str(video)], capture_output=True, text=True)
    assert "1280x720" in probe.stderr and "h264" in probe.stderr


# ---- rendering (without Godot) -----------------------------------------------------------------------------------
def test_render_shot_runs_the_movie_recorder_and_checks_the_video(tmp_path):
    calls = []

    def run(args, **kw):
        calls.append(args)
        Path(args[args.index("--write-movie") + 1]).write_bytes(b"RIFF....AVI ")
        return Proc()
    out = render_shot("godot", tmp_path, "res://shots/a.tscn", tmp_path / "r/a.avi", 2.5, fps=24, run=run)
    assert out["ok"] and out["frames"] == 60
    args = calls[0]
    assert args[args.index("--quit-after") + 1] == "60" and args[args.index("--fixed-fps") + 1] == "24"
    assert args[-1] == "res://shots/a.tscn" and "opengl3" in args and "1280x720" in args
    nothing = render_shot("godot", tmp_path, "res://shots/a.tscn", tmp_path / "r/b.avi", 1, run=lambda a, **k: Proc())
    assert not nothing["ok"] and "no video" in nothing["error"]

    def broken(args, **kw):
        Path(args[args.index("--write-movie") + 1]).write_bytes(b"x")
        return Proc(0, "SCRIPT ERROR: Parse Error: bad")
    assert "SCRIPT ERROR" in render_shot("godot", tmp_path, "s", tmp_path / "c.avi", 1, run=broken)["error"]
    assert not render_shot("", tmp_path, "s", tmp_path / "d.avi", 1)["ok"]

    def slow(args, **kw):
        raise subprocess.TimeoutExpired(args, 1)
    assert "longer" in render_shot("godot", tmp_path, "s", tmp_path / "e.avi", 1, run=slow)["error"]


def test_render_film_renders_listed_shots_then_joins_them_and_stops_on_failure(tmp_path):
    folder = create_film(tmp_path, "Joined")
    film = read_film(folder)
    (folder / "shots/shot_002.tscn").write_text("x")
    film["shots"].append({"scene": "res://shots/shot_002.tscn", "seconds": 2})
    (folder / "film.json").write_text(json.dumps(film))
    rendered, joined = [], []

    def render(godot, project, scene, out, seconds, fps, size):
        rendered.append((scene, seconds, fps, size))
        return {"ok": True, "scene": scene, "file": str(out)}

    def join(ffmpeg, clips, out):
        joined.append(([c.name for c in clips], out.name))
        return {"ok": True, "file": str(out)}
    out = render_film("godot", "ffmpeg", folder, render=render, join=join)
    assert out["ok"] and [r[0] for r in rendered] == ["res://shots/shot_001.tscn", "res://shots/shot_002.tscn"]
    assert rendered[0][2:] == (24, (1280, 720)) and joined == [(["001_shot_001.avi", "002_shot_002.avi"], "Joined.mp4")]
    one = render_film("godot", "ffmpeg", folder, "shot_002", render=render, join=join)
    assert one["ok"] and "video" not in one and len(joined) == 1
    with pytest.raises(FilmError, match="isn't one of"):
        render_film("godot", "ffmpeg", folder, "nope", render=render, join=join)
    bad = render_film("godot", "ffmpeg", folder, render=lambda *a, **k: {"ok": False, "scene": a[2], "error": "x"},
                      join=join)
    assert not bad["ok"] and bad["failed"] == 2 and "video" not in bad


def test_a_reused_scene_renders_once_per_entry_and_a_missing_scene_stops_the_whole_film(tmp_path):
    folder = create_film(tmp_path, "Reused")
    film = read_film(folder)
    film["shots"].append({"scene": "res://shots/shot_001.tscn", "seconds": 2})
    (folder / "film.json").write_text(json.dumps(film))
    rendered = []

    def render(godot, project, scene, out, seconds, fps, size):
        rendered.append((out.name, seconds))
        return {"ok": True, "scene": scene, "file": str(out)}
    out = render_film("godot", "ffmpeg", folder, render=render, join=lambda f, clips, o: {"ok": True, "file": str(o)})
    assert out["ok"] and rendered == [("001_shot_001.avi", 4.0), ("002_shot_001.avi", 2.0)]
    film["shots"].append({"scene": "res://shots/gone.tscn", "seconds": 3})
    (folder / "film.json").write_text(json.dumps(film))
    with pytest.raises(FilmError, match="scene is missing"):
        render_film("godot", "ffmpeg", folder, render=render)
    assert render_film("godot", "ffmpeg", folder, "shot_001", render=render)["ok"]


def test_assemble_needs_ffmpeg_and_clips(tmp_path):
    assert "FFmpeg" in assemble(None, [tmp_path / "a.avi"], tmp_path / "o.mp4")["error"]
    assert "no rendered" in assemble("ffmpeg", [], tmp_path / "o.mp4")["error"]
    seen = []

    def run(args, **kw):
        seen.append(Path(args[args.index("-i") + 1]).read_text())
        Path(args[-1]).write_bytes(b"mp4")
        return Proc()
    out = assemble("ffmpeg", [tmp_path / "it's.avi"], tmp_path / "o.mp4", run=run)
    assert out["ok"] and "it'\\''s.avi" in seen[0]


# ---- film slots --------------------------------------------------------------------------------------------------
def test_film_slots_hold_five_films_with_their_own_kinds_of_work(tmp_path):
    films = [create_film(tmp_path / "films", f"Film {i}") for i in range(6)]
    slots = GameSlots(tmp_path / "film_slots", kind="film")
    assert slots.label == "Film slot" and slots.focus is FILM_FOCUS
    for f in films:
        slots.assign(f)
    status = slots.status()
    assert [s["game"] for s in status["slots"]] == [f"Film {i}" for i in range(5)]
    assert status["waiting_games"] == ["Film 5"] and status["slots"][0]["next_focus"] == "story and script"
    with pytest.raises(SlotError):
        GameSlots(tmp_path / "x", kind="book")


def test_shared_film_slots_are_film_slots(tmp_path):
    films = GameSlots.shared(tmp_path / "shared_films", kind="film")
    assert films.kind == "film" and films.focus == FILM_FOCUS and films.label == "Film slot"
    assert GameSlots.shared(tmp_path / "shared_films", kind="film") is films
    assert GameSlots.shared(tmp_path / "shared_games").focus == FOCUS


def test_a_film_visit_asks_for_film_work_and_keeps_it_only_when_its_tests_pass(tmp_path):
    film = create_film(tmp_path / "films", "Night Shift", "series")
    slots = GameSlots(tmp_path / "film_slots", kind="film")
    slots.assign(film)
    zub = FilmZubzero()
    r, said = runner(GameSlots(tmp_path / "game_slots"), zub, Results(), films=slots)
    for _ in range(len(FILM_FOCUS)):
        assert r.visit(1, threading.Event(), slots)["result"] == "kept"
    prompts = [p for p, _session in zub.asked]
    assert "series Night Shift" in prompts[0] and "AceBot Films" in prompts[0] and "film slot 1" in prompts[0]
    assert "story/episodes/episode_NN.md" in prompts[0]
    assert f"project set to {film.resolve()}" in prompts[1] and f"film set to {film.resolve()}" in prompts[3]
    assert all(s.startswith("film-1-night-shift") for _p, s in zub.asked)
    assert slots.get(1)["version"] == "0.1.5"
    assert not said or all(m.startswith("Film slot 1 (Night Shift)") for m in said)


def test_the_job_visits_game_slots_then_film_slots(tmp_path, games):
    film = create_film(tmp_path / "films", "Reel")
    game_slots, film_slots = GameSlots(tmp_path / "gs"), GameSlots(tmp_path / "fs", kind="film")
    game_slots.assign(games[0])
    film_slots.assign(film)
    cancel, order = threading.Event(), []
    r, _ = runner(game_slots, Zubzero(), Results(), films=film_slots)

    def visit(n, c, g=None):
        order.append((g.kind, n))
        if len(order) == 4:
            cancel.set()
        return {"result": "kept"}
    r.visit = visit
    with pytest.raises(Exception):
        r.run(lambda f, m: None, cancel)
    assert order == [("game", 1), ("film", 1), ("game", 1), ("film", 1)]
    assert not game_slots.running and not film_slots.running


# ---- from Jarvis and from Zubzero --------------------------------------------------------------------------------
def test_jarvis_makes_a_film_puts_it_in_a_film_slot_and_renders_it(box, tmp_path, monkeypatch):
    out = box._t_film_slot_new("Night Shift", "movie", "a crew on a dying station")
    folder = Path(out["folder"])
    assert out["slot"] == 1 and folder.parent == box.films_folder() and (folder / "film.json").is_file()
    assert folder.parent.name == "AceBot Films" and out["job"].get("started") or out["job"].get("already")
    assert box._t_film_slots_status()["slots"][0]["game"] == "Night Shift"
    assert "error" in box._t_film_slot_new("Night Shift")
    taken = box._t_film_slot_new("Second Act", slot=1)
    assert "already has Night Shift" in taken["error"] and not (box.films_folder() / "Second Act").exists()
    assert box._t_film_slot_new("Second Act", slot=2)["slot"] == 2
    assert box._t_film_slot_task(1, "write the opening scene")["place"] == 1
    assert box._t_film_slot_control(1, "pause")["paused"] and "error" in box._t_film_slot_control(1, "dance")
    assert box._film_folder("night shift") == folder.resolve() == box._film_folder(str(folder))
    assert box._film_folder("Night") is None and box._film_folder("") is None
    calls = []
    monkeypatch.setattr("jarvis_books.films.render_film",
                        lambda godot, ffmpeg, f, only: calls.append((f, only)) or {"ok": True})
    assert box._t_film_render("Night Shift", "shot_001") == {"ok": True} and calls == [(folder.resolve(), "shot_001")]
    assert "no film" in box._t_film_render("Nope")["error"]


def test_film_tools_have_the_right_permissions_and_zubzero_can_reach_them_and_the_assets(box):
    assert level_of("film_slot_new") == SYSTEM and level_of("film_render") == OUTSIDE
    assert level_of("film_slots_status") == READ and level_of("film_slot_control") == CHANGE
    assert level_of("film_slot_task") == SAFE and level_of("asset_repo_request") == CHANGE
    bridge = JarvisBridge(box, lambda: "t" * 40, lambda: False, port=0)
    wanted = ["film_slot_new", "film_slots_status", "film_slot_task", "film_render", "asset_repo_request",
              "asset_repo_search", "asset_repo_use", "game_slot_assign"]
    found = bridge.find(names=wanted)
    assert sorted(t["name"] for t in found["tools"]) == sorted(wanted) and not found.get("unknown")
    by_words = bridge.find("make a tv series with film slots", limit=20)
    assert "film_slot_new" in [t["name"] for t in by_words["tools"]]
    area = next(a for a in bridge.overview()["areas"] if a["area"].startswith("Asset repository"))
    assert area["tools"] >= 17


def test_jarvis_restarts_the_slot_job_for_running_film_slots_alone(box, tmp_path):
    film = create_film(box.films_folder(), "Solo")
    box.film_slots().assign(film)
    box.film_slots().set_running(True)
    assert box.resume_game_slots()["started"]
    assert FOCUS != FILM_FOCUS
