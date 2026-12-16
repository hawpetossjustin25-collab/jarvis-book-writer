"""The Menu & Interface Studio: menus, HUDs and settings kept in the asset repository, rebuilt in any game as real
Godot controls with a settings service, checked in real Godot, and reached by Jarvis and Zubzero."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from jarvis_books.assetrepo import AssetRepository
from jarvis_books.assetrepo.menus import (AUTOLOAD_LINE, GAME_UI, PRESETS, MenuError, MenuStudio, check_menu,
                                         check_setting, check_theme)
from jarvis_books.assistant.permissions import CHANGE, OUTSIDE, READ, level_of
from jarvis_books.openclaw.bridge import JarvisBridge
from jarvis_books.openclaw.slots import FOCUS
from jarvis_books.openclaw.takeover import RULES
from tests.test_asset_repo import png
from tests.test_game_slots import box, games, make_game  # noqa: F401

TEMPLATE = Path(__file__).resolve().parents[1] / "jarvis_books" / "insaneprime" / "template" / "game"
GODOT = shutil.which("godot") or next((str(p) for p in Path.home().glob("tools/godot48s/Godot_v4.8-stable_linux*")
                                       if p.is_file()), None)
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")

MAIN = {"name": "Main Menu", "type": "main", "title": "STARSHIP", "buttons": [
    {"text": "New Game", "action": "start_game"}, {"text": "Settings", "action": "open_menu", "target": "Settings"},
    {"text": "Quit", "action": "quit"}]}
SETTINGS = {"name": "Settings", "type": "settings", "back": "main_menu", "back_target": "Main Menu",
            "settings": ["audio.master_volume", "graphics.camera_shake", "controls.invert_y",
                         {"setting_id": "graphics.quality", "type": "choice", "choices": ["low", "medium", "high"],
                          "default": "medium", "description": "How detailed the ship looks."},
                         {"setting_id": "interface.hud_colour", "type": "color", "default": "#3ec5ff"},
                         {"setting_id": "gameplay.squad_name", "type": "text", "default": "Vanguard"},
                         {"setting_id": "gameplay.squad_size", "type": "int", "default": 4, "minimum": 1,
                          "maximum": 8}],
            "buttons": [{"text": "Restore Defaults", "action": "reset_settings"},
                        {"text": "Back", "action": "main_menu", "target": "Main Menu"}]}


@pytest.fixture
def repo(tmp_path):
    r = AssetRepository(tmp_path / "home")
    yield r
    r.close()


@pytest.fixture
def studio(repo):
    return MenuStudio(repo)


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "games" / "Vanguard"
    shutil.copytree(TEMPLATE, folder)
    return folder


# ---- checking menus, settings and themes -------------------------------------------------------------------------
def test_a_menu_is_checked_and_filled_in():
    menu = check_menu(MAIN)
    assert menu["slug"] == "main_menu" and menu["layout"] == "vertical" and menu["align"] == "center"
    assert [b["action"] for b in menu["buttons"]] == ["start_game", "open_menu", "quit"]
    assert menu["settings"] == [] and menu["schema"] == 1 and menu["title"] == "STARSHIP"


@pytest.mark.parametrize("change, words", [
    ({"name": ""}, "name"),
    ({"type": "spaceship"}, "type must be"),
    ({"layout": "spiral"}, "layout"),
    ({"buttons": []}, "at least one button"),
    ({"buttons": [{"text": "Go", "action": "quit"}, {"text": "go", "action": "quit"}]}, "two buttons"),
    ({"buttons": [{"text": "Go", "action": "fly"}]}, "action must be"),
    ({"buttons": [{"text": "Go", "action": "open_menu"}]}, "target is that menu"),
    ({"buttons": [{"text": "Go", "action": "start_game", "target": "res://x.png"}]}, ".tscn"),
    ({"back": "explode"}, "back"),
    ({"background": "C:/pic.png"}, "background"),
    ({"theme_overrides": {"colors": {"accent": "blue"}}}, "#1a2b3c"),
])
def test_broken_menus_are_refused_with_the_reason(change, words):
    with pytest.raises(MenuError, match=words):
        check_menu({**MAIN, **change})


def test_settings_have_real_types_limits_defaults_and_bindings():
    assert check_setting("audio.master_volume") == PRESETS["audio.master_volume"]
    shake = check_setting({"setting_id": "graphics.camera_shake", "default": 0.25})
    assert shake["default"] == 0.25 and shake["maximum"] == 1.0 and shake["runtime_binding"].startswith("group:")
    size = check_setting({"setting_id": "gameplay.squad_size", "type": "int", "default": 4, "minimum": 1,
                          "maximum": 8})
    assert size["step"] == 1 and size["scope"] == "local_player" and size["display_name"] == "Squad Size"


@pytest.mark.parametrize("setting, words", [
    ("audio.loudness", "isn't a preset"),
    ({"setting_id": "Graphics", "type": "bool", "default": True}, "category.name"),
    ({"setting_id": "network.tick_rate", "type": "int", "default": 30, "minimum": 10, "maximum": 60,
      "scope": "server"}, "server"),
    ({"setting_id": "graphics.ray_tracing", "type": "bool", "default": False,
      "runtime_binding": "rendering:raytracing"}, "can't do runtime_binding"),
    ({"setting_id": "audio.music", "type": "bool", "default": True, "runtime_binding": "audio_bus:Music"}, "number"),
    ({"setting_id": "gameplay.lives", "type": "int", "default": 9, "minimum": 1, "maximum": 5}, "isn't between"),
    ({"setting_id": "gameplay.lives", "type": "int", "default": 1, "minimum": 5, "maximum": 5}, "below maximum"),
    ({"setting_id": "gameplay.mode", "type": "choice", "choices": ["a", "b"], "default": "c"}, "one of its choices"),
    ({"setting_id": "gameplay.mode", "type": "choice", "choices": ["a", "a"], "default": "a"}, "repeat"),
    ({"setting_id": "gameplay.flag", "type": "bool", "default": "yes"}, "true or false"),
    ({"setting_id": "interface.tint", "type": "color", "default": "red"}, "colour"),
    ({"setting_id": "weird.thing", "type": "bool", "default": True}, "category must be"),
])
def test_settings_the_game_cant_really_do_are_explained(setting, words):
    with pytest.raises(MenuError, match=words):
        check_setting(setting)


def test_themes_fill_in_from_the_default_and_check_their_values():
    theme = check_theme({"name": "Red Alert", "colors": {"accent": "#ff3030"}, "font_size": 30})
    assert theme["colors"]["accent"] == "#ff3030" and theme["colors"]["text"] == "#e8f4ff" and theme["font_size"] == 30
    for bad, words in (({"colors": {"glow": "#ffffff"}}, "isn't one of"), ({"font_size": 4}, "between"),
                       ({"panel_opacity": "lots"}, "number")):
        with pytest.raises(MenuError, match=words):
            check_theme(bad)


# ---- the repository ----------------------------------------------------------------------------------------------
def test_menus_are_repository_assets_with_versions(studio, repo):
    out = studio.create(MAIN, "the Vanguard's main menu", ["sci-fi"])
    asset = repo.get(out["asset_id"])
    assert out["asset_id"].startswith("ZG-MENU-MENU-MAIN-") and asset["kind"] == "menu"
    assert asset["license"] == "original" and asset["releasable"] and asset["generator"] == "Menu & Interface Studio"
    assert {"menu", "main", "sci-fi"} <= set(asset["tags"]) and studio.read(out["asset_id"])["title"] == "STARSHIP"
    changed = studio.revise(out["asset_id"], {**MAIN, "title": "VANGUARD"}, "new title")
    assert changed["version"] == "1.1.0" and studio.read(out["asset_id"])["title"] == "VANGUARD"
    assert [v["version"] for v in repo.info(out["asset_id"])["versions"]] == ["1.0.0", "1.1.0"]
    assert not list(studio.work.glob("*/*.zmenu"))  # the bundles were only on their way into the repository


def test_a_non_menu_asset_isnt_read_as_a_menu(studio, repo, tmp_path):
    picture = repo.add(png(tmp_path / "bg.png"), "Background", license="original")["asset_id"]
    with pytest.raises(MenuError, match="not a menu"):
        studio.read(picture)


# ---- installing into a game ----------------------------------------------------------------------------------------
def test_install_rebuilds_the_menu_in_the_game_fitted_to_it(studio, repo, game):
    main = studio.create(MAIN)["asset_id"]
    out = studio.install(main, game, title="VANGUARD", make_main=True)
    assert out["installed"] and out["scene"] == f"res://{GAME_UI}/menus/main_menu/main_menu.tscn"
    ui = game / GAME_UI
    assert (ui / "menu.gd").is_file() and (ui / "settings.gd").is_file() and (ui / "theme.json").is_file()
    menu = json.loads((ui / "menus/main_menu/menu.json").read_text())
    assert menu["title"] == "VANGUARD" and menu["asset_id"] == main and menu["version"] == "1.0.0"
    by_text = {b["text"]: b for b in menu["buttons"]}
    assert by_text["New Game"]["target"] == "res://scenes/main.tscn"
    assert by_text["Settings"]["target"] == f"res://{GAME_UI}/menus/settings/settings.tscn"
    scene = (ui / "menus/main_menu/main_menu.tscn").read_text()
    assert f'path="res://{GAME_UI}/menu.gd"' in scene and 'node name="MainMenu"' in scene
    config = (game / "project.godot").read_text()
    assert config.count(AUTOLOAD_LINE) == 1 and 'EventLog="*res://addons/zubzero/event_log.gd"' in config
    assert f'run/main_scene="{out["scene"]}"' in config
    assert [u["asset_id"] for u in repo.usage(main)] == [main]
    # installing again (the main scene is now the menu itself) keeps Start going to the game
    studio.install(main, game, make_main=True)
    menu = json.loads((ui / "menus/main_menu/menu.json").read_text())
    assert {b["text"]: b for b in menu["buttons"]}["New Game"]["target"] == "res://scenes/main.tscn"
    assert (game / "project.godot").read_text().count(AUTOLOAD_LINE) == 1


def test_the_game_keeps_one_theme_unless_a_new_one_is_given(studio, game):
    main, settings = studio.create(MAIN)["asset_id"], studio.create(SETTINGS)["asset_id"]
    studio.install(main, game, theme={"name": "Red Alert", "colors": {"accent": "#ff3030"}})
    assert studio.install(settings, game)["theme"] == "Red Alert"
    assert studio.install(settings, game, theme={"name": "Calm"})["theme"] == "Calm"


def test_settings_join_the_games_schema_and_a_changed_one_raises_its_version(studio, game):
    settings = studio.create(SETTINGS)["asset_id"]
    assert studio.install(settings, game)["settings_added"] == 7
    schema_file = game / GAME_UI / "settings_schema.json"
    schema = json.loads(schema_file.read_text())
    assert schema["version"] == 1 and len(schema["settings"]) == 7
    assert studio.install(settings, game)["settings_added"] == 0
    assert json.loads(schema_file.read_text())["version"] == 1
    changed = {**SETTINGS, "settings": [{"setting_id": "graphics.camera_shake", "default": 0.1}]}
    studio.revise(settings, changed)
    studio.install(settings, game)
    schema = json.loads(schema_file.read_text())
    assert schema["version"] == 2 and len(schema["settings"]) == 7
    assert next(s for s in schema["settings"] if s["setting_id"] == "graphics.camera_shake")["default"] == 0.1


def test_a_broken_settings_schema_is_kept_aside_and_rebuilt(studio, game):
    (game / GAME_UI).mkdir(parents=True)
    (game / GAME_UI / "settings_schema.json").write_text("{not json")
    studio.install(studio.create(SETTINGS)["asset_id"], game)
    assert (game / GAME_UI / "settings_schema.json.bad").read_text() == "{not json"
    assert len(json.loads((game / GAME_UI / "settings_schema.json").read_text())["settings"]) == 7


def test_a_repository_background_goes_into_the_game(studio, repo, game, tmp_path):
    picture = repo.add(png(tmp_path / "bridge.png"), "Bridge background", license="original")["asset_id"]
    main = studio.create({**MAIN, "background": picture})["asset_id"]
    studio.install(main, game)
    menu = json.loads((game / GAME_UI / "menus/main_menu/menu.json").read_text())
    assert menu["background"] == f"res://assets/library/{picture}/bridge.png"
    assert (game / "assets/library" / picture / "bridge.png").is_file()


def test_install_needs_a_game_and_somewhere_for_start_to_go(studio, tmp_path):
    main = studio.create(MAIN)["asset_id"]
    with pytest.raises(MenuError, match="isn't a Godot game"):
        studio.install(main, tmp_path)
    bare = make_game(tmp_path / "games", "Bare")
    with pytest.raises(MenuError, match="no first scene"):
        studio.install(main, bare)
    out = studio.install(studio.create({**MAIN, "buttons": [{"text": "Quit", "action": "quit"}]})["asset_id"], bare)
    assert "[autoload]" in (bare / "project.godot").read_text() and out["installed"]


def test_two_installs_into_the_same_game_at_once_dont_trample_each_other(studio, game):
    main, settings = studio.create(MAIN)["asset_id"], studio.create(SETTINGS)["asset_id"]
    errors = []

    def go(asset):
        try:
            for _ in range(5):
                studio.install(asset, game)
        except Exception as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)
    threads = [threading.Thread(target=go, args=(a,)) for a in (main, settings)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert (game / "project.godot").read_text().count(AUTOLOAD_LINE) == 1
    assert {m["menu"] for m in studio.installed(game)} == {"main_menu", "settings"}


# ---- the check ------------------------------------------------------------------------------------------------------
def fake_godot(report):
    def run(args, timeout):
        assert args[0] == "--script" and Path(args[1]).read_text().count("res://ui/zubzero_menus/menus/")
        return 0, "Godot Engine v4.8\nMENU_CHECK:" + json.dumps(report) + "\n"
    return run


def test_a_passing_check_marks_the_menu_finished_for_later_games(studio, repo, game):
    main = studio.create(MAIN)["asset_id"]
    studio.install(main, game)
    assert studio.finished() == []
    good = {"focused": "Button", "buttons": ["New Game", "Settings", "Quit"], "settings": 0, "moved": True,
            "roundtrip_failed": []}
    out = studio.check(None, game, "Main Menu", run=fake_godot(good))
    assert out["ok"] and out["repository"]["state"] == "approved"
    assert [m["id"] for m in studio.finished("main")] == [main] == [m["id"] for m in studio.finished(menu_type="main")]
    assert studio.finished(menu_type="pause") == []


@pytest.mark.parametrize("change, words", [
    ({"focused": ""}, "nothing has focus"),
    ({"moved": False}, "D-pad"),
    ({"roundtrip_failed": ["audio.master_volume"]}, "audio.master_volume"),
    ({"buttons": ["New Game"]}, "buttons aren't"),
])
def test_a_failing_check_says_why_and_marks_the_version_failed(studio, repo, game, change, words):
    main = studio.create(MAIN)["asset_id"]
    studio.install(main, game)
    report = {"focused": "Button", "buttons": ["New Game", "Settings", "Quit"], "settings": 0, "moved": True,
              "roundtrip_failed": [], **change}
    out = studio.check(None, game, "main_menu", run=fake_godot(report))
    assert not out["ok"] and words in " ".join(out["problems"]) and repo.get(main)["validation"] == "failed"
    assert studio.finished() == []


def test_a_check_of_an_older_installed_version_doesnt_mark_the_newer_one(studio, repo, game):
    main = studio.create(MAIN)["asset_id"]
    studio.install(main, game)
    studio.revise(main, {**MAIN, "title": "NEW"})
    good = {"focused": "Button", "buttons": ["New Game", "Settings", "Quit"], "settings": 0, "moved": True,
            "roundtrip_failed": []}
    out = studio.check(None, game, "main_menu", run=fake_godot(good))
    assert out["ok"] and "repository" not in out and repo.get(main)["validation"] == "unchecked"


def test_a_menu_that_doesnt_open_fails(studio, game):
    studio.install(studio.create(MAIN)["asset_id"], game)
    out = studio.check(None, game, "main_menu", run=lambda args, t: (1, "SCRIPT ERROR: Parse Error: bad"))
    assert not out["ok"] and any("didn't open" in p for p in out["problems"])
    with pytest.raises(MenuError, match="isn't installed"):
        studio.check(None, game, "pause")
    with pytest.raises(MenuError, match="Godot isn't installed"):
        studio.check(None, game, "main_menu")


@needs_godot
def test_real_godot_opens_both_menus_works_them_with_the_controller_and_saves_settings(studio, game):
    main, settings = studio.create(MAIN)["asset_id"], studio.create(SETTINGS)["asset_id"]
    studio.install(main, game, title="VANGUARD", make_main=True)
    studio.install(settings, game)
    first = studio.check(GODOT, game, "main_menu")
    assert first["ok"], first
    assert first["report"]["focused"] == "Button" and first["report"]["moved"]
    second = studio.check(GODOT, game, "settings")
    assert second["ok"], second
    assert second["report"]["settings"] == 7 and second["report"]["roundtrip_failed"] == []
    assert {m["id"] for m in studio.finished()} == {main, settings}


@needs_godot
def test_real_godot_settings_service_validates_recovers_migrates_and_applies(studio, game, tmp_path):
    studio.install(studio.create(SETTINGS)["asset_id"], game)
    save = tmp_path / "player.cfg"
    save.write_text("[settings\nthis isn't a config file")
    script = tmp_path / "service_check.gd"
    script.write_text(f'''extends SceneTree
var frame := 0
var service
var probe


func _initialize() -> void:
	var probe_script := GDScript.new()
	probe_script.source_code = "extends Node3D\\nvar shake_intensity := 0.0\\n"
	probe_script.reload()
	probe = Node3D.new()
	probe.set_script(probe_script)
	probe.add_to_group("camera_effects")
	root.add_child(probe)
	service = load("res://{GAME_UI}/settings.gd").new()
	service.save_path = "{save.as_posix()}"
	root.add_child(service)


func _process(_d: float) -> bool:
	frame += 1
	if frame > 600:
		print("SERVICE_TIMEOUT")
		return true
	if frame < 2:
		return false
	var out := {{}}
	out["recovered"] = service.recovered
	out["default_shake"] = service.get_value("graphics.camera_shake")
	out["probe_default"] = probe.shake_intensity
	out["too_big"] = service.set_value("gameplay.squad_size", 99)
	out["clamped"] = service.get_value("gameplay.squad_size")
	out["wrong_type"] = service.set_value("controls.invert_y", "yes")
	out["bad_choice"] = service.set_value("graphics.quality", "ultra")
	out["stepped"] = service.set_value("graphics.camera_shake", 0.33)
	out["shake"] = service.get_value("graphics.camera_shake")
	out["probe"] = probe.shake_intensity
	out["volume_db"] = AudioServer.get_bus_volume_db(0)
	service.set_value("audio.master_volume", 0.0)
	out["muted"] = AudioServer.is_bus_mute(0)
	service.reset_defaults("graphics")
	out["reset_shake"] = service.get_value("graphics.camera_shake")
	out["kept_size"] = service.get_value("gameplay.squad_size")
	var cfg := ConfigFile.new()
	cfg.load(service.save_path)
	cfg.set_value("settings", "gameplay.squad_size", "lots")
	cfg.set_value("settings", "old.removed", 3)
	cfg.save(service.save_path)
	service.load_settings()
	out["migrated_size"] = service.get_value("gameplay.squad_size")
	var saved := ConfigFile.new()
	saved.load(service.save_path)
	out["dropped_old"] = saved.has_section_key("settings", "gameplay.squad_size") and \
			not saved.has_section_key("settings", "old.removed")
	out["ui_down_pad"] = InputMap.action_has_event("ui_down", _motion())
	print("SERVICE:" + JSON.stringify(out))
	return true


func _motion() -> InputEventJoypadMotion:
	var m := InputEventJoypadMotion.new()
	m.axis = JOY_AXIS_LEFT_Y
	m.axis_value = 1.0
	return m
''')
    proc = subprocess.run([GODOT, "--headless", "--path", str(game), "--script", str(script)], capture_output=True,
                          text=True, timeout=240)
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("SERVICE:")), None)
    assert line, proc.stdout + proc.stderr
    res = json.loads(line[len("SERVICE:"):])
    assert res["recovered"] and Path(str(save) + ".bad").read_text().startswith("[settings")
    assert res["default_shake"] == 0.5 and res["probe_default"] == 0.5
    assert res["too_big"] and res["clamped"] == 8
    assert not res["wrong_type"] and not res["bad_choice"]
    assert res["stepped"] and res["shake"] == pytest.approx(0.35) and res["probe"] == pytest.approx(0.35)
    assert res["volume_db"] == pytest.approx(20 * __import__("math").log10(0.8), abs=0.01) and res["muted"]
    assert res["reset_shake"] == 0.5 and res["kept_size"] == 8
    assert res["migrated_size"] == 4 and res["dropped_old"] and res["ui_down_pad"]


# ---- Jarvis's and Zubzero's tools ------------------------------------------------------------------------------------
def test_jarvis_makes_installs_checks_and_lists_menus(box, games, monkeypatch):
    game = games[0]
    (game / "project.godot").write_text('config_version=5\n\n[application]\n\nrun/main_scene="res://main.tscn"\n')
    (game / "main.tscn").write_text("[gd_scene format=3]\n\n[node name=\"Main\" type=\"Node3D\"]\n")
    made = box._t_menu_create(json.dumps(MAIN), "main menu", "sci-fi, holo")
    assert made["added"] and "asset" not in made
    asset_id = made["asset_id"]
    assert box._t_menu_show(asset_id)["menu"]["name"] == "Main Menu"
    assert "isn't valid JSON" in box._t_menu_create("{nope")["error"]
    assert "JSON object" in box._t_menu_create("[1]")["error"]
    assert "type must be" in box._t_menu_create(json.dumps({**MAIN, "type": "x"}))["error"]
    assert box._t_menu_revise(asset_id, json.dumps({**MAIN, "title": "B"}), "title")["version"] == "1.1.0"
    out = box._t_menu_install(asset_id, "Starship Outbreak", "VANGUARD", json.dumps({"name": "Holo"}), True)
    assert out["installed"] and out["theme"] == "Holo" and out["main_scene"]
    assert "no game" in box._t_menu_install(asset_id, "Nope")["error"]
    assert box._t_menu_check("Starship Outbreak")["menus"][0]["menu"] == "main_menu"
    seen = []
    monkeypatch.setattr(MenuStudio, "check", lambda self, godot, folder, menu: seen.append((folder, menu)) or {"ok": 1})
    assert box._t_menu_check("Starship Outbreak", "main_menu") == {"ok": 1} and seen == [(game, "main_menu")]
    assert box._t_menu_finished()["count"] == 0
    request = box._t_menu_concept("a starship bridge at night, panel on the left", "Starship Outbreak")
    queued = box.asset_repo().requests()[0]
    assert request["request_id"] == queued["id"] and queued["kind"] == "image" and queued["category"] == "MENU-CONCEPT"
    assert queued["description"].startswith("game menu art: a starship bridge")


def test_menu_tools_have_the_right_permissions_and_zubzero_can_reach_them(box):
    assert level_of("menu_create") == CHANGE and level_of("menu_install") == CHANGE
    assert level_of("menu_check") == OUTSIDE and level_of("menu_finished") == READ and level_of("menu_show") == READ
    assert level_of("menu_concept") == CHANGE and level_of("menu_revise") == CHANGE
    bridge = JarvisBridge(box, lambda: "t" * 40, lambda: False, port=0)
    wanted = ["menu_create", "menu_revise", "menu_show", "menu_finished", "menu_install", "menu_check",
              "menu_concept"]
    found = bridge.find(names=wanted)
    assert sorted(t["name"] for t in found["tools"]) == sorted(wanted) and not found.get("unknown")
    assert "menu_finished" in [t["name"] for t in bridge.find("reuse a finished pause menu", limit=20)["tools"]]


def test_zubzero_is_told_to_reuse_finished_menus():
    builds = dict((key, text) for key, _label, text in FOCUS)["builds"]
    assert "menu_finished" in builds and "menu_check" in builds
    assert "menu_finished" in RULES and "menu_install" in RULES
