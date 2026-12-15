"""Zubzero Studio's game data: real DuckDB over play-test events and assets, the read-only questions, the EventLog
recorder in new and old games, the tools Zubzero calls, and a real headless Godot play-test."""
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import zlib
from pathlib import Path

import pytest

from jarvis_books.assistant.permissions import CHANGE, READ, SAFE, level_of
from jarvis_books.assistant.studio_app_tools import QUICK, STUDIO_DECLARATIONS, StudioAppTools
from jarvis_books.gamedata import EVENT_LOG, GameData, GameDataError, data_root, glb_faces, godot_user_dir, \
    install_event_log, playtest
from jarvis_books.gamedata.store import TEMPLATE_GAME, has_event_log
from jarvis_books.insaneprime.workspace import create_workspace
from jarvis_books.openclaw.games import STAGES
from jarvis_books.studio_apps import StudioApps
from jarvis_books.studio_apps.api import GAME_CALLS
from jarvis_books.studio_apps.godot import GodotControl
from jarvis_books.studio_apps.locate import find_app

GODOT = find_app("godot")
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")
DATA_CALLS = ["game_data_refresh", "game_report", "game_data_query", "game_events_install", "game_playtest"]


def project(tmp_path, name="Snail Race") -> Path:
    game = tmp_path / "game"
    game.mkdir(parents=True)
    (game / "project.godot").write_text(f'config_version=5\n\n[application]\n\nconfig/name="{name}"\n', encoding="utf-8")
    return game


def lines(path: Path, rows, extra: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + extra, encoding="utf-8")
    return path


def run(session, level, deaths=0, won=False, lost=False, secs=60.0, at=(0.0, 0.0)):
    rows = [{"session": session, "t": 0.0, "event": "start", "level": level}]
    rows += [{"session": session, "t": 1.0 + i, "event": "death", "level": level, "x": at[0], "y": 0.0, "z": at[1]}
             for i in range(deaths)]
    rows += [{"session": session, "t": secs, "event": "win" if won else "lose" if lost else "end", "level": level}]
    return rows


@pytest.fixture
def data(tmp_path):
    return GameData(project(tmp_path), user_dir=tmp_path / "user")


def glb(path: Path, triangles: int) -> Path:
    doc = json.dumps({"asset": {"version": "2.0"}, "accessors": [{"count": triangles * 3}, {"count": 8}],
                      "meshes": [{"primitives": [{"indices": 0, "attributes": {"POSITION": 1}},
                                                 {"mode": 1, "indices": 0}]}]}).encode()
    doc += b" " * (-len(doc) % 4)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 20 + len(doc)) + struct.pack("<II", len(doc), 0x4E4F534A) + doc)
    return path


# ---- reading events in
def test_events_from_jarvis_and_real_play_are_read_and_broken_lines_counted(data):
    lines(data.playtests / "headless-1.jsonl", run("h1", "cave", deaths=2))
    lines(data.user_dir / "playtests" / "real.jsonl", run("p1", "cave", won=True),
          extra='not json\n[1, 2]\n{"t": 3}\n')
    r = data.refresh()
    assert (r["files_read"], r["events_added"], r["bad_lines"], r["events"]) == (2, 6, 3, 6)
    s = data.report("summary")
    assert s["play"]["sessions"] == 2 and s["play"]["deaths"] == 2 and s["play"]["wins"] == 1
    assert s["bad_lines"] == 3


def test_refreshing_again_adds_nothing_and_a_changed_file_replaces_its_rows(data):
    f = lines(data.playtests / "a.jsonl", run("a", "cave", deaths=1))
    data.refresh()
    again = data.refresh()
    assert (again["files_read"], again["events_added"], again["events"]) == (0, 0, 3)
    lines(f, run("a", "cave", deaths=4))
    changed = data.refresh()
    assert (changed["files_read"], changed["events"]) == (1, 6)
    assert data.query("select count(*) from events where event = 'death'")["rows"] == [[4]]


def test_a_file_without_session_names_its_session_after_the_file(data):
    lines(data.playtests / "lonely.jsonl", [{"t": 0, "event": "start", "level": "x"}])
    data.refresh()
    assert data.query("select session from events")["rows"] == [["lonely"]]


def test_two_threads_refreshing_at_once_read_each_file_once(data):
    for i in range(6):
        lines(data.playtests / f"r{i}.jsonl", run(f"s{i}", "cave", deaths=i))
    errors = []

    def go():
        try:
            data.refresh()
        except Exception as exc:  # noqa: BLE001 - the test reports any failure
            errors.append(exc)
    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert data.query("select count(*) from events")["rows"] == [[sum(2 + i for i in range(6))]]


# ---- answers
def test_difficulty_puts_the_level_with_most_deaths_per_play_test_first(data):
    rows = (run("a", "cave", deaths=5, lost=True, secs=120) + run("b", "cave", deaths=3, won=True, secs=60)
            + run("c", "meadow", deaths=0, won=True, secs=30) + run("d", "meadow", deaths=1, won=True, secs=90))
    lines(data.playtests / "all.jsonl", rows)
    levels = data.report("difficulty")["levels"]
    assert [lv["level"] for lv in levels] == ["cave", "meadow"]
    cave, meadow = levels
    assert (cave["sessions"], cave["deaths"], cave["deaths_per_session"], cave["wins"], cave["losses"]) == (2, 8, 4.0, 1, 1)
    assert cave["win_pct"] == 50.0 and cave["minutes"] == 1.5
    assert (meadow["deaths_per_session"], meadow["win_pct"], meadow["minutes"]) == (0.5, 100.0, 1.0)


def test_heatmap_counts_deaths_per_square_and_draws_a_png(data):
    rows = run("a", "cave", deaths=3, at=(12.0, 3.0)) + run("b", "cave", deaths=1, at=(-5.0, 25.0))
    lines(data.playtests / "h.jsonl", rows + run("c", "meadow", deaths=7, at=(0.0, 0.0)))
    h = data.report("heatmap", level="cave", cell=10)
    assert h["count"] == 4
    assert h["cells"][0] == {"x_m": [10.0, 20.0], "z_m": [0.0, 10.0], "count": 3}
    assert h["cells"][1] == {"x_m": [-10.0, 0.0], "z_m": [20.0, 30.0], "count": 1}
    assert h["picture_covers_m"] == {"x": [-10.0, 20.0], "z": [0.0, 30.0]}
    png = Path(h["picture"]).read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    w, ht = struct.unpack(">II", png[16:24])
    assert (w, ht) == (3 * 16, 3 * 16)
    raw = zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
    hottest = 1 + 3 * (2 * 16)  # row 0 (z 0-10), column 2 (x 10-20)
    assert raw[hottest:hottest + 3] == bytes([255, 0, 0])
    assert data.report("heatmap", event="win")["cells"] == []


def test_performance_uses_real_play_only_and_lists_the_slowest_level_first(data):
    real = [{"session": "p", "t": i, "event": "frame", "level": lv, "fps": fps, "ms": 1000 / fps}
            for i, (lv, fps) in enumerate([("cave", 60), ("cave", 20), ("meadow", 60), ("meadow", 58)])]
    fake = [{"session": "h", "t": 0, "event": "frame", "level": "cave", "fps": 600, "ms": 1, "headless": True}]
    lines(data.playtests / "f.jsonl", real + fake)
    levels = data.report("performance")["levels"]
    assert [lv["level"] for lv in levels] == ["cave", "meadow"]
    assert levels[0]["seconds"] == 2 and levels[0]["avg_fps"] == 40.0 and levels[0]["low_fps"] == 22.0


def test_assets_list_size_faces_unused_and_ai_made_files(data):
    game = data.project
    glb(game / "models/house.glb", 1200)
    glb(game / "models/tree.glb", 40)
    (game / "textures").mkdir()
    (game / "textures/road.png").write_bytes(b"x" * 5000)
    (game / "textures/old.png").write_bytes(b"x" * 10)
    (game / ".godot/imported").mkdir(parents=True)
    (game / ".godot/imported/house.png").write_bytes(b"cache")
    (game / "models/tree.glb.import").write_text('source_file="res://models/tree.glb"\n')
    (game / "main.tscn").write_text('[ext_resource path="res://models/house.glb"]\n'
                                    '[ext_resource path="res://textures/road.png"]\n')
    (game / "ai_assets.jsonl").write_text(json.dumps({"made": "model", "prompt": "a stone house", "tool": "TripoSR",
                                                      "files": ["res://models/house.glb"]}) + "\n")
    assert data.refresh()["assets"] == 4
    a = data.report("assets")
    assert a["biggest"][0]["path"] == "res://textures/road.png"
    assert [(r["path"], r["faces"]) for r in a["most_faces"]] == [("res://models/house.glb", 1200),
                                                                  ("res://models/tree.glb", 40)]
    assert sorted(a["unused"]) == ["res://models/tree.glb", "res://textures/old.png"]
    assert a["ai_made"] == [{"made": "model", "files": 1}]
    assert data.query("select prompt, tool from assets where ai_made")["rows"] == [["a stone house", "TripoSR"]]
    assert data.report("summary")["assets"] == {"assets": 4, "bytes": 5010 + (game / "models/house.glb").stat().st_size
                                                + (game / "models/tree.glb").stat().st_size, "ai_made": 1, "unused": 2}


def test_glb_faces_reads_triangles_and_refuses_other_files(tmp_path):
    assert glb_faces(glb(tmp_path / "a.glb", 7)) == 7
    (tmp_path / "b.glb").write_bytes(b"not a glb at all, sorry")
    assert glb_faces(tmp_path / "b.glb") is None
    assert glb_faces(tmp_path / "missing.glb") is None


def test_unknown_report_or_bad_cell_is_refused(data):
    with pytest.raises(GameDataError, match="kind is one of"):
        data.report("everything")
    with pytest.raises(GameDataError, match="cell"):
        data.report("heatmap", cell=0)


# ---- questions
def test_a_query_returns_columns_and_at_most_limit_rows(data):
    lines(data.playtests / "q.jsonl", run("a", "cave", deaths=9))
    r = data.query("select t, event from events order by t", limit=4)
    assert r["columns"] == ["t", "event"] and len(r["rows"]) == 4 and r["more"] is True
    assert data.query("with d as (select * from events where event = 'death') select count(*) from d;")["rows"] == [[9]]


@pytest.mark.parametrize("sql", ["delete from events", "drop table events", "insert into events (event) values ('x')",
                                 "select 1; drop table events", "attach 'other.duckdb'", "copy events to 'x.csv'",
                                 "pragma version", "set threads = 8", ""])
def test_anything_but_one_select_is_refused(data, sql):
    lines(data.playtests / "q.jsonl", run("a", "cave"))
    with pytest.raises(GameDataError, match="only one SELECT"):
        data.query(sql)
    assert data.query("select count(*) from events")["rows"] == [[2]]


@pytest.mark.parametrize("sql", ["select * from read_csv('{f}')", "select * from read_text('{f}')",
                                 "with x as (select 1) select * from glob('{d}/*')"])
def test_a_select_cannot_read_files(data, tmp_path, sql):
    secret = tmp_path / "secret.txt"
    secret.write_text("a,b\n1,2\n")
    with pytest.raises(GameDataError, match="(?i)permission|disabled"):
        data.query(sql.format(f=secret.as_posix(), d=tmp_path.as_posix()))


def test_a_select_that_runs_too_long_is_stopped(data):
    with pytest.raises(GameDataError, match="took longer than 0.5 s"):
        data.query("select count(*) from range(100000000000) a", timeout=0.5)
    assert data.query("select 42")["rows"] == [[42]]


# ---- where it lives
def test_a_workspace_keeps_game_data_in_its_notes_and_a_bare_project_in_a_hidden_folder(tmp_path):
    ws = create_workspace("Moon Base", tmp_path)
    assert data_root(ws.game_dir) == (ws.root / "notes").resolve()
    bare = project(tmp_path / "bare")
    gd = GameData(bare, user_dir=tmp_path / "u")
    gd.refresh()
    assert gd.db == bare / ".jarvis" / "game.duckdb" and gd.db.is_file()
    assert (bare / ".jarvis" / ".gdignore").is_file()  # Godot skips it


def test_not_a_godot_project_is_refused(tmp_path):
    with pytest.raises(GameDataError, match="project.godot"):
        GameData(tmp_path)


def test_godot_user_folder_follows_godots_rules(tmp_path, monkeypatch):
    game = project(tmp_path, "Snail Race")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert godot_user_dir(game) == tmp_path / "Roaming" / "Godot" / "app_userdata" / "Snail Race"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    assert godot_user_dir(game) == tmp_path / "share" / "godot" / "app_userdata" / "Snail Race"
    (game / "project.godot").write_text('[application]\n\nconfig/name="Snail Race"\nconfig/use_custom_user_dir=true\n'
                                        'config/custom_user_dir_name="ZubzeroSnail"\n', encoding="utf-8")
    assert godot_user_dir(game) == tmp_path / "share" / "ZubzeroSnail"


# ---- the recorder
def test_new_games_have_the_recorder_and_a_player_in_the_player_group(tmp_path):
    ws = create_workspace("Moon Base", tmp_path)
    assert has_event_log(ws.game_dir)
    assert (ws.game_dir / EVENT_LOG).read_bytes() == (TEMPLATE_GAME / EVENT_LOG).read_bytes()
    assert 'groups=["player"]' in (ws.game_dir / "scenes/main.tscn").read_text(encoding="utf-8")
    assert 'event("death"' in (ws.game_dir / "scripts/player.gd").read_text(encoding="utf-8")


def test_install_adds_the_recorder_to_an_old_game_once_and_keeps_its_autoloads(tmp_path):
    game = project(tmp_path)
    r = install_event_log(game)
    assert r["autoload"] == "added" and r["script_updated"] and has_event_log(game)
    text = (game / "project.godot").read_text(encoding="utf-8")
    assert text.count('EventLog="*res://addons/zubzero/event_log.gd"') == 1 and text.count("[autoload]") == 1
    again = install_event_log(game)
    assert again["autoload"] == "already there" and not again["script_updated"]
    assert (game / "project.godot").read_text(encoding="utf-8") == text

    other = project(tmp_path / "other")
    (other / "project.godot").write_text('[application]\n\nconfig/name="X"\n\n[autoload]\n\nMusic="*res://music.gd"\n'
                                         '\n[display]\n\nwindow/size/viewport_width=640\n', encoding="utf-8")
    install_event_log(other)
    text = (other / "project.godot").read_text(encoding="utf-8")
    assert 'Music="*res://music.gd"' in text and text.count("[autoload]") == 1
    assert text.index("EventLog=") < text.index("[display]")


def test_a_play_test_needs_the_recorder_and_a_sensible_length(data):
    ctl = GodotControl("godot", data.project)
    with pytest.raises(GameDataError, match="no play-test recorder"):
        playtest(ctl, data, 10)
    with pytest.raises(GameDataError, match="1 to 600"):
        playtest(ctl, data, 0)


def test_the_scenes_stage_tells_zubzero_to_record_deaths_and_wins():
    prompt = STAGES[-1].prompt
    assert 'EventLog.event("death")' in prompt and "'player' group" in prompt


# ---- the tools
def test_game_data_calls_are_declared_take_a_game_and_have_their_levels():
    decls = {d["name"]: d for d in STUDIO_DECLARATIONS}
    assert set(DATA_CALLS) <= set(decls) and set(DATA_CALLS) <= GAME_CALLS
    assert all("game" in decls[n]["parameters"]["properties"] for n in DATA_CALLS)
    assert decls["game_data_query"]["parameters"]["required"] == ["sql"]
    assert [level_of(n) for n in DATA_CALLS] == [SAFE, READ, READ, CHANGE, SAFE]
    assert {"game_report", "game_data_query"} <= QUICK and not {"game_playtest", "game_data_refresh"} & QUICK
    assert "12 s" in StudioAppTools.describe_studio(None, "game_playtest", {"seconds": 12})


def test_zubzero_asks_a_named_game_through_studio_apps(tmp_path):
    ws = create_workspace("Moon Base", tmp_path)
    lines(ws.root / "notes" / "playtests" / "a.jsonl", run("a", "base", deaths=2))
    apps = StudioApps(home=tmp_path / "home")
    r = apps.call("game_report", {"game": str(ws.game_dir), "kind": "difficulty"})
    assert r["ok"] and r["levels"][0]["deaths"] == 2
    q = apps.call("game_data_query", {"game": str(ws.game_dir), "sql": "select count(*) n from events", "limit": 5})
    assert q["rows"] == [[4]]
    bad = apps.call("game_data_query", {"game": str(ws.game_dir), "sql": "delete from events"})
    assert bad["ok"] is False and "only one SELECT" in bad["error"]
    assert apps.call("game_events_install", {"game": str(ws.game_dir)})["autoload"] == "already there"


# ---- real Godot
@needs_godot
def test_real_headless_play_test_records_a_fall_and_where_it_happened(tmp_path):
    ws = create_workspace("Cliff Run", tmp_path)
    scene = ws.game_dir / "scenes/main.tscn"
    start = 'groups=["player"]]\ntransform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1.1, 0)'
    text = scene.read_text(encoding="utf-8")
    assert start in text
    scene.write_text(text.replace(start, start.replace("0, 1.1, 0)", "33, 1.1, 0)")), encoding="utf-8")  # off the floor
    r = StudioApps().call("game_playtest", {"game": str(ws.game_dir), "seconds": 6})
    assert r["ok"], r
    assert r["errors"] == [] and r["bad_lines"] == 0
    assert r["events"]["start"] == 1 and r["events"]["end"] == 1 and r["events"]["frame"] == 6
    assert r["events"]["death"] >= 2
    assert r["deaths"][0]["cause"] == "fell" and r["deaths"][0]["level"] == "main"
    assert r["deaths"][0]["x"] == 33.0 and r["deaths"][0]["y"] < -20
    h = GameData(ws.game_dir).report("heatmap")
    assert h["cells"][0]["x_m"] == [30.0, 40.0] and Path(h["picture"]).is_file()


# ---- review fixes
def _link(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this account can't make directory links")


def test_a_notes_folder_linked_outside_the_game_is_refused(tmp_path):
    ws = create_workspace("Moon Base", tmp_path / "games")
    shutil.rmtree(ws.root / "notes")
    _link(ws.root / "notes", tmp_path / "elsewhere")
    with pytest.raises(GameDataError, match="outside the game"):
        GameData(ws.game_dir)
    bare = project(tmp_path / "bare")
    _link(bare / ".jarvis", tmp_path / "other")
    with pytest.raises(GameDataError, match="links outside the game"):
        GameData(bare)
    assert not any((tmp_path / "elsewhere").iterdir()) and not any((tmp_path / "other").iterdir())


def test_a_heatmap_too_spread_out_for_a_picture_asks_for_a_bigger_cell(data):
    lines(data.playtests / "far.jsonl", run("a", "cave", deaths=1, at=(0.0, 0.0)) + run("b", "cave", deaths=1,
                                                                                         at=(1000.0, 1000.0)))
    h = data.report("heatmap", cell=0.5)
    assert h["picture"] is None and "bigger cell" in h["note"] and h["count"] == 2 and len(h["cells"]) == 2
    wide = data.report("heatmap", cell=10)  # 101 squares across -> 10 pixels each
    png = Path(wide["picture"]).read_bytes()
    assert struct.unpack(">II", png[16:24]) == (101 * 10, 101 * 10)


def test_install_keeps_a_recorder_the_game_already_changed(tmp_path):
    game = project(tmp_path)
    install_event_log(game)
    mine = (game / EVENT_LOG).read_text(encoding="utf-8") + "\n# my own tweak\n"
    (game / EVENT_LOG).write_text(mine, encoding="utf-8")
    assert install_event_log(game)["script_updated"] is False
    assert (game / EVENT_LOG).read_text(encoding="utf-8") == mine


def test_moving_a_game_does_not_count_its_play_tests_twice(tmp_path):
    ws = create_workspace("Moon Base", tmp_path / "a")
    lines(ws.root / "notes" / "playtests" / "p.jsonl", run("p", "base", deaths=3))
    assert GameData(ws.game_dir, user_dir=tmp_path / "u").refresh()["events"] == 5
    moved = tmp_path / "b" / "Moon Base"
    moved.parent.mkdir()
    shutil.move(str(ws.root), str(moved))
    again = GameData(moved / "game", user_dir=tmp_path / "u").refresh()
    assert (again["files_read"], again["events"]) == (0, 5)


class FakeGodot:
    """Stands in for GodotControl._run: writes the events a run would write, ends with `code`."""
    _errors = staticmethod(GodotControl._errors)

    def __init__(self, rows, code=0):
        self.rows, self.code = rows, code

    def _run(self, args, timeout=None):
        events = [a.split("=", 1)[1] for a in args if a.startswith("--events=")]
        if events:
            lines(Path(events[0]), self.rows)
            return subprocess.CompletedProcess(args, self.code, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")


def test_a_play_test_whose_scene_never_starts_or_godot_fails_is_not_ok(data):
    install_event_log(data.project)
    good = run("s", "main", deaths=1)
    assert playtest(FakeGodot(good), data, 2)["ok"] is True
    failed = playtest(FakeGodot(good, code=1), data, 2)
    assert failed["ok"] is False and "exit code 1" in failed["errors"][-1]
    no_scene = playtest(FakeGodot([{"session": "x", "t": 0, "event": "start", "level": ""},
                                   {"session": "x", "t": 2, "event": "end", "level": ""}]), data, 2)
    assert no_scene["ok"] is False and "main scene didn't start" in no_scene["errors"][-1]
    assert no_scene["levels"] == []


@needs_godot
def test_real_headless_godot_without_events_records_nothing(tmp_path):
    ws = create_workspace("Quiet Check", tmp_path / "games")
    env = {**os.environ, "XDG_DATA_HOME": str(tmp_path / "share"), "APPDATA": str(tmp_path / "share")}
    for args in (["--import"], ["--quit-after", "30"]):
        subprocess.run([GODOT, "--headless", "--path", str(ws.game_dir), *args], env=env, capture_output=True,
                       timeout=300, check=False)
    assert not list((tmp_path / "share").rglob("*.jsonl"))


@needs_godot
def test_real_play_test_of_a_scene_built_in_code_names_it_by_its_node(tmp_path):
    ws = create_workspace("Code Arena", tmp_path / "games")
    (ws.game_dir / "scripts/boot.gd").write_text(
        "extends Node\n\nfunc _ready() -> void:\n\t_swap.call_deferred()\n\n"
        "func _swap() -> void:\n\tvar arena := Node3D.new()\n\tarena.name = \"Arena\"\n"
        "\tget_tree().root.add_child(arena)\n\tvar old := get_tree().current_scene\n"
        "\tget_tree().current_scene = arena\n\told.queue_free()\n", encoding="utf-8")
    (ws.game_dir / "scenes/boot.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://scripts/boot.gd" id="1"]\n\n'
        '[node name="Boot" type="Node"]\nscript = ExtResource("1")\n', encoding="utf-8")
    godot = ws.game_dir / "project.godot"
    godot.write_text(godot.read_text(encoding="utf-8").replace("res://scenes/main.tscn", "res://scenes/boot.tscn"),
                     encoding="utf-8")
    r = StudioApps().call("game_playtest", {"game": str(ws.game_dir), "seconds": 3})
    assert r["ok"], r
    assert r["levels"] == ["Arena", "boot"]  # boot.tscn first, then the scene it built
