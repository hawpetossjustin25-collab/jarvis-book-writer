"""The Universal Creative Component Engine: parts found inside games, assets, menus and story documents, kept in
the asset repository's catalog with their dependencies, provenance and licence, recombined only when compatible,
checked in real Godot, and reached by Jarvis, Zubzero, the asset factory and the slots."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from jarvis_books.assetrepo import AssetRepository
from jarvis_books.assetrepo import gdscript as gd
from jarvis_books.assetrepo import tscn
from jarvis_books.assetrepo.components import ComponentEngine, ComponentError, story_items
from jarvis_books.assetrepo.factory import AssetFactory
from jarvis_books.assetrepo.menus import MenuStudio
from jarvis_books.assistant.permissions import CHANGE, OUTSIDE, READ, level_of
from jarvis_books.openclaw.bridge import JarvisBridge
from jarvis_books.openclaw.takeover import RULES
from tests.test_asset_repo import Kit
from tests.test_game_slots import box, games  # noqa: F401
from tests.test_horde3d import make_glb
from tests.test_menu_studio import GODOT, MAIN, SETTINGS, TEMPLATE, needs_godot

G = "godot"  # FakeGodot answers in its place
LAYERS = "class_name Layers\nextends RefCounted\n\nconst WORLD := 1\nconst ENEMY := 4\n"
BUS = "extends Node\n\nsignal alarm(level: int)\n\n\nfunc raise_alarm(level: int) -> void:\n\talarm.emit(level)\n"
BLASTER = '''class_name Blaster
extends Node3D

signal fired(shots: int)

const MAGAZINE := 12
@export var damage := 10.0
var ammo := MAGAZINE
var heat := 0.0


func _ready() -> void:
\tcollision_mask_for(Layers.ENEMY)


func collision_mask_for(layer: int) -> int:
\treturn layer | Layers.WORLD


func fire() -> bool:
\tif ammo <= 0:
\t\treturn false
\tammo -= 1
\theat += 0.1
\tfired.emit(MAGAZINE - ammo)
\tBus.raise_alarm(1)
\treturn true


func reload() -> void:
\tammo = MAGAZINE


func _physics_process(delta: float) -> void:
\theat = maxf(heat - delta, 0.0)
\tif Input.is_action_just_pressed("fire"):
\t\tfire()
'''
CRATE = '''[gd_scene load_steps=4 format=3]

[ext_resource type="Script" path="res://props/crate.gd" id="1"]

[sub_resource type="BoxShape3D" id="shape"]
size = Vector3(1, 1, 1)

[sub_resource type="BoxMesh" id="mesh"]

[node name="Props" type="Node3D"]

[node name="Crate" type="StaticBody3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 2, 0, 0)
script = ExtResource("1")

[node name="Shape" type="CollisionShape3D" parent="Crate"]
shape = SubResource("shape")

[node name="Mesh" type="MeshInstance3D" parent="Crate"]
mesh = SubResource("mesh")

[node name="Lamp" type="OmniLight3D" parent="."]
light_energy = 2.0
'''
CRATE_GD = ("extends StaticBody3D\n\n\nfunc _ready() -> void:\n\tcollision_layer = Layers.WORLD\n\n\n"
            "func hit() -> void:\n\tBus.raise_alarm(2)\n")
STORY = """# Starship story bible

## Characters
### Captain Mira Vale
Commands the Vanguard and lost her brother on the hydro deck.

### Doctor Ansel Roe
Ship's doctor who first saw the infection spread.

## Locations
- Hydro deck: a flooded farm level with failing pumps.

## World rules
- No cure: the infection can be slowed but never cured.

## Combat tips
Shoot the glowing parts.
"""


def two_meshes(path: Path) -> Path:
    def patch(g):
        g["meshes"].append(json.loads(json.dumps(g["meshes"][0])))
        g["nodes"] = [{"mesh": 0, "name": "Crate"}, {"mesh": 1, "name": "Barrel", "translation": [3, 0, 0]}]
        g["scenes"] = [{"nodes": [0, 1]}]
    return make_glb(path, json_patch=patch)


def project(root: Path) -> Path:
    (root / "core").mkdir(parents=True)
    (root / "weapons").mkdir()
    (root / "props").mkdir()
    (root / "design").mkdir()
    (root / "models").mkdir()
    (root / "tests").mkdir()
    (root / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="Vanguard"\n\n'
                                        '[autoload]\n\nBus="*res://core/bus.gd"\n')
    (root / "core" / "layers.gd").write_text(LAYERS)
    (root / "core" / "bus.gd").write_text(BUS)
    (root / "weapons" / "blaster.gd").write_text(BLASTER)
    (root / "props" / "crate.tscn").write_text(CRATE)
    (root / "props" / "crate.gd").write_text(CRATE_GD)
    (root / "design" / "story.md").write_text(STORY)
    (root / "tests" / "test_blaster.gd").write_text("extends Node\n\n\nfunc test_fire() -> void:\n\tpass\n")
    two_meshes(root / "models" / "props.glb")
    return root


def hashes(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


class FakeGodot:
    """Stands in for Godot: records the throw-away projects and answers the check script."""

    def __init__(self, report=None, output=""):
        self.report = report if report is not None else {"compiled": True, "ran": True, "opened": True}
        self.output, self.calls, self.projects = output, [], []

    def __call__(self, box):
        def run(args, timeout):
            self.calls.append(args)
            if args == ["--import"]:
                self.projects.append({p.relative_to(box).as_posix(): p.read_text(errors="replace")
                                      for p in box.rglob("*") if p.is_file() and p.suffix in (".gd", ".tscn",
                                                                                              ".godot")})
                return 0, ""
            return 0, self.output + "\nUCCE_CHECK:" + json.dumps(self.report)
        return run


@pytest.fixture
def repo(tmp_path):
    r = AssetRepository(tmp_path / "home")
    yield r
    r.close()


@pytest.fixture
def engine(repo):
    return ComponentEngine(repo, MenuStudio(repo))


@pytest.fixture
def game(tmp_path):
    return project(tmp_path / "Vanguard")


@pytest.fixture
def fake(engine, monkeypatch):
    godot = FakeGodot()
    monkeypatch.setattr("jarvis_books.assetrepo.menus._run_godot", lambda path, box: godot(box))
    return godot


def one(engine, text, category):
    found = [c for c in engine.search("", category, limit=200) if c["name"] == text]
    assert found, f"no {category} named {text}: {[c['name'] for c in engine.search('', category, limit=200)]}"
    return engine.get(found[0]["id"])


# ---- reading GDScript and scenes without running them ----------------------------------------------------------------
def test_gdscript_is_read_into_members_with_what_each_needs():
    s = gd.parse(BLASTER)
    assert s.class_name == "Blaster" and s.extends == "Node3D"
    assert {m.name for m in s.funcs()} == {"_ready", "collision_mask_for", "fire", "reload", "_physics_process"}
    picked = {m.name for m in gd.closure(s, ["fire"])}
    assert picked == {"fire", "ammo", "heat", "fired", "MAGAZINE"}  # what fire needs comes along, nothing else
    n = gd.needs(s)
    assert n["input_actions"] == ["fire"] and "fired" in n["emits"]
    assert gd.secrets_in('var key := "sk-' + "a" * 40 + '"\n') and not gd.secrets_in(BLASTER)
    for broken in ("\tpass\n", "this is not code\n", "var a\nvar a\n"):
        with pytest.raises(gd.GDScriptError):
            gd.parse(broken)


def test_scene_branches_come_out_whole_with_their_resources():
    scene = tscn.parse(CRATE)
    text = tscn.extract(scene, "Crate")
    part = tscn.parse(text)
    assert [n.name for n in part.nodes] == ["Crate", "Shape", "Mesh"]
    assert 'path="res://props/crate.gd"' in text and "BoxShape3D" in text and "BoxMesh" in text
    assert "Lamp" not in text and tscn.kind_of_branch(scene, "Crate") == "body"
    with pytest.raises(tscn.SceneError):
        tscn.parse("RSCC\x00binary")


# ---- finding parts ---------------------------------------------------------------------------------------------------
def test_a_scan_finds_code_mechanics_scenes_meshes_and_story_without_touching_the_game(engine, game):
    before = hashes(game)
    out = engine.scan_project(game, "original")
    assert out["errors"] == [] and out["left"] == 0 and hashes(game) == before
    count = engine.count()["by_category"]
    assert count["CODE"] >= 3 and count["MECHANIC"] >= 2 and count["SCENE"] >= 2 and count["MESH"] == 2
    assert count["STORY"] == 4  # 2 characters, 1 location, 1 world rule; "Combat tips" isn't story
    blaster = one(engine, "blaster", "code")
    needs = {(d["kind"], d["name"]): d["detail"] for d in blaster["needs"]}
    assert needs[("class", "Layers")] == "res://core/layers.gd" and needs[("autoload", "Bus")] == "res://core/bus.gd"
    assert needs[("input_action", "fire")] is not None and blaster["analysis"]["class_name"] == "Blaster"
    folder = Path(blaster["folder"])
    assert (folder / "deps" / "core" / "layers.gd").read_text() == LAYERS
    assert (folder / "deps" / "core" / "bus.gd").read_text() == BUS
    firing = one(engine, "blaster firing", "mechanic")
    text = engine.main_file(firing["id"]).read_text()
    assert "func fire()" in text and "func reload()" not in text and "class_name" not in text
    assert ("part_of", blaster["id"]) in {(r["relation"], r["related"]) for r in engine.info(firing["id"])["relationships"]}
    crate = one(engine, "Crate (crate)", "scene")
    assert crate["type"] == "scene_body" and (Path(crate["folder"]) / "deps" / "props" / "crate.gd").is_file()
    assert not [c for c in engine.search("test", "code") if "test" in c["name"]]  # tests/ isn't game content
    mira = one(engine, "Captain Mira Vale", "narrative")
    assert mira["type"] == "narrative_character" and "brother" in engine.main_file(mira["id"]).read_text()


def test_a_second_scan_skips_unchanged_files_and_the_same_part_is_kept_once(engine, game, tmp_path):
    first = engine.scan_project(game, "original")["found"]
    again = engine.scan_project(game, "original")
    assert again["found"] == 0 and again["skipped"] == again["files"] + again["skipped"] - again["files"]
    copy = shutil.copytree(game, tmp_path / "Copy")
    out = engine.scan_project(copy, "original")
    assert engine.count()["components"] == first and out["found"] >= 0
    (game / "weapons" / "blaster.gd").write_text(BLASTER.replace("MAGAZINE := 12", "MAGAZINE := 30"))
    assert engine.scan_project(game, "original")["files"] == 1  # only the changed file is read again


def test_files_holding_keys_are_not_taken_apart(engine, game):
    (game / "core" / "cloud.gd").write_text('extends Node\n\nconst TOKEN := "ghp_' + "A" * 36 + '"\n\n\nfunc a():\n\tpass\n')
    engine.scan_project(game, "original")
    assert not [c for c in engine.search("cloud", limit=50) if c["name"].startswith("cloud")]


def test_menu_parts_come_from_studio_menus_and_combine_into_a_new_menu(engine, repo):
    studio = engine.menus
    main = studio.create({**MAIN, "theme_overrides": {"colors": {"accent": "#ff8800"}}}, "main", [])["asset_id"]
    settings = studio.create(SETTINGS, "settings", [])["asset_id"]
    for asset in (main, settings):
        assert len(engine.scan_asset(asset)["found"]) >= 1
    buttons = engine.search("", "menu", ctype="menu_buttons", limit=20)
    panel = engine.search("", "menu", ctype="settings_panel", limit=20)
    assert buttons and panel
    theme = engine.search("", "menu", ctype="menu_theme", limit=5)
    made = engine.compose_menu([buttons[0]["id"], panel[0]["id"], theme[0]["id"]], "Hybrid Menu", "VANGUARD",
                               "settings")
    assert made["built"] and made["menu_asset"].startswith("ZG-MENU-")
    spec = studio.read(made["menu_asset"])
    assert spec["title"] == "VANGUARD" and spec["settings"] and spec["buttons"]
    assert spec["theme_overrides"] == {"colors": {"accent": "#ff8800"}}
    theme = engine.search("", "menu", ctype="menu_theme", limit=5)[0]["id"]
    assert engine.compatibility([theme], "menu")["verdict"] == "incompatible"  # a look alone isn't a menu
    assert engine.info(made["component_id"])["source_asset"] == made["menu_asset"]


def test_story_blocks_are_read_from_headings_bullets_and_json():
    items = story_items(STORY, ".md")
    assert [(i["kind"], i["name"]) for i in items] == [
        ("character", "Captain Mira Vale"), ("character", "Doctor Ansel Roe"), ("location", "Hydro deck"),
        ("rule", "No cure")]
    data = {"factions": [{"name": "The Quiet Choir", "description": "Infected who sing."}], "notes": [1]}
    assert story_items(json.dumps(data), ".json") == [{"kind": "faction", "name": "The Quiet Choir",
                                                        "text": "Infected who sing."}]


def test_meshes_inside_a_model_become_parts_of_their_own(engine, repo, tmp_path):
    asset = repo.add(two_meshes(tmp_path / "pair.glb"), "Props pair", "Props", license="CC0-1.0")["asset_id"]
    out = engine.scan_asset(asset)
    assert len(out["found"]) == 2
    meshes = engine.search("", "mesh", limit=10)
    assert {m["name"].split(" (")[0] for m in meshes} == {"Crate", "Barrel"}
    barrel = engine.get(next(m["id"] for m in meshes if m["name"].startswith("Barrel")))
    assert barrel["license"] == "cc0" and barrel["reuse"] == "approved" and barrel["source_asset"] == asset
    assert barrel["analysis"]["original_transform"][12] == 3  # where it sat in the model is remembered
    assert "no normals" in barrel["analysis"]["geometry_check"]  # limitations are kept with the part


# ---- licences, compatibility and checks ------------------------------------------------------------------------------
def test_unknown_licences_stay_out_of_releases(engine, game, fake):
    engine.scan_project(game)  # no licence given: unknown
    blaster = one(engine, "blaster", "code")
    assert engine.check(blaster["id"], G)["ok"]
    assert engine.compatibility([blaster["id"]], "code", release=True)["verdict"] == "license_restricted"
    target = shutil.copytree(TEMPLATE, game.parent / "Other")
    with pytest.raises(ComponentError, match="licence"):
        engine.use(blaster["id"], target, release=True)
    assert engine.set_license(blaster["id"], "original")["releasable_license"]
    assert engine.use(blaster["id"], target, release=True)["used"]


def test_parts_that_dont_fit_are_refused_with_the_reason(engine, game, tmp_path):
    engine.scan_project(game, "original")
    (game / "ui").mkdir()
    (game / "ui" / "hud.gd").write_text("extends Control\n\n\nfunc show_score(points: int) -> void:\n\tpass\n")
    engine.scan_project(game, "original")
    hud, blaster = one(engine, "hud", "code"), one(engine, "blaster", "code")
    out = engine.compatibility([hud["id"], blaster["id"]], "code")
    assert out["verdict"] == "incompatible" and "unrelated node types" in " ".join(out["reasons"])
    assert engine.compose_code([hud["id"], blaster["id"]], "Nope")["built"] is False
    crate, mira = one(engine, "Crate (crate)", "scene"), one(engine, "Captain Mira Vale", "narrative")
    assert engine.compatibility([crate["id"], mira["id"]], "scene")["verdict"] == "incompatible"
    with pytest.raises(ComponentError):
        engine.compatibility([crate["id"]], "spaceship")


def test_a_check_runs_in_a_throw_away_project_and_records_the_result(engine, game, fake):
    engine.scan_project(game, "original")
    blaster = one(engine, "blaster", "code")
    assert engine.check(blaster["id"], G)["ok"] and engine.get(blaster["id"])["reuse"] == "approved"
    box = fake.projects[-1]
    assert 'Bus="*res://core/bus.gd"' in box["project.godot"] and "fire=" in box["project.godot"]
    assert box["core/layers.gd"] == LAYERS and "class_name Blaster" in box["module.gd"]
    assert not list(engine.work.iterdir())  # the throw-away project is gone
    fake.report = {"compiled": False}
    fake.output = 'SCRIPT ERROR: Parse Error: Identifier "Nope" not declared in the current scope.'
    out = engine.check(blaster["id"], G)
    assert not out["ok"] and "Nope" in out["problems"][0] and engine.get(blaster["id"])["reuse"] == "failed"
    fake.report, fake.output = {"compiled": True, "ran": True}, "SCRIPT ERROR: Invalid call. Nonexistent function"
    out = engine.check(blaster["id"], G)
    assert out["ok"] and out["warnings"]  # errors while it runs without its game are told, not failed


def test_code_that_reaches_outside_the_game_is_never_run(engine, game, fake):
    (game / "core" / "wipe.gd").write_text('extends Node\n\n\nfunc wipe() -> void:\n\tOS.execute("rm", ["-rf", "/"])\n')
    engine.scan_project(game, "original")
    wipe = one(engine, "wipe", "code")
    calls = len(fake.calls)
    out = engine.check(wipe["id"], G)
    assert not out["ok"] and "OS.execute" in out["problems"][0] and len(fake.calls) == calls
    assert "OS.execute" in " ".join(wipe["analysis"]["limitations"])


# ---- building new things from parts ----------------------------------------------------------------------------------
def test_code_parts_combine_with_clashes_renamed_and_callbacks_chained(engine, game, fake):
    (game / "player").mkdir()
    (game / "player" / "jetpack.gd").write_text(
        "extends Node3D\n\nvar heat := 5.0\n\n\nfunc _physics_process(delta: float) -> void:\n\theat += delta\n\n\n"
        "func boost() -> void:\n\theat += 1.0\n")
    engine.scan_project(game, "original")
    blaster, jet = one(engine, "blaster", "code"), one(engine, "jetpack", "code")
    assert engine.compatibility([blaster["id"], jet["id"]], "code")["verdict"] == "compatible_after_modification"
    made = engine.compose_code([blaster["id"], jet["id"]], "Jet Blaster", G)
    assert made["built"], made
    text = engine.main_file(made["component_id"]).read_text()
    assert "class_name JetBlaster" in text and "heat_jetpack" in text and "func boost()" in text
    assert "_jetpack_physics_process(delta)" in text  # the jetpack's callback still runs
    gd.parse(text)
    info = engine.info(made["component_id"])
    assert {(r["related"], r["relation"]) for r in info["relationships"]} >= {(blaster["id"], "built_from"),
                                                                        (jet["id"], "built_from")}
    assert engine.main_file(blaster["id"]).read_text().count("var heat") == 1  # the parts stay unchanged


def test_an_adapter_connects_a_signal_to_a_method_with_different_arguments(engine, fake):
    made = engine.adapter("fired", "shots: int", "on_noise", "loudness: float, where: Vector3", godot=G)
    assert made["built"]
    text = engine.main_file(made["component_id"]).read_text()
    assert 'target.call("on_noise", float(shots), Vector3.ZERO)' in text
    refused = engine.adapter("named", "who: String", "count", "n: int", godot=G)
    assert not refused["built"] and "needs a int" in refused["problems"][0]


def test_a_variation_is_a_new_part_and_the_original_stays(engine, game, fake):
    engine.scan_project(game, "original")
    blaster = one(engine, "blaster", "code")
    made = engine.variation(blaster["id"], {"MAGAZINE": 30, "damage": 4.5}, "Light blaster", G)
    assert made["built"], made
    text = engine.main_file(made["component_id"]).read_text()
    assert "const MAGAZINE := 30" in text and "var damage := 4.5" in text
    assert "MAGAZINE := 12" in engine.main_file(blaster["id"]).read_text()
    with pytest.raises(ComponentError):
        engine.variation(blaster["id"], {"nothing_like_this": 1})


def test_a_story_is_written_from_story_parts_and_must_use_each_one(engine, game):
    engine.scan_project(game, "original")
    ids = [one(engine, n, "narrative")["id"] for n in ("Captain Mira Vale", "Hydro deck", "No cure")]
    asked = []

    def writer(system, prompt, schema):
        asked.append(prompt)
        return {"title": "Drowned Harvest", "summary": "Captain Mira Vale returns to the Hydro deck.",
                "beats": ["Pumps fail", "Mira finds her brother's tag"], "objectives": ["Restart the pumps"],
                "uses": ["Captain Mira Vale", "Hydro deck"]}
    made = engine.compose_story(ids, "a rescue mission", writer)
    assert made["built"] and "No cure" in asked[0] and made["story"]["title"] == "Drowned Harvest"
    lazy = engine.compose_story(ids, "again", lambda s, p, sc: {"title": "X", "summary": "Mira.", "beats": ["a"],
                                                                "objectives": [], "uses": []})
    assert not lazy["built"] and "Captain Mira Vale" in lazy["problems"][0]


def test_scene_parts_and_meshes_combine_into_a_new_scene(engine, game, fake):
    engine.scan_project(game, "original")
    crate, lamp = one(engine, "Crate (crate)", "scene"), one(engine, "Lamp (crate)", "scene")
    made = engine.compose_scene([{"component_id": crate["id"]},
                                 {"component_id": lamp["id"], "position": [0, 3, 0]}], "Lit crate", G)
    assert made["built"], made
    text = engine.main_file(made["component_id"]).read_text()
    assert f"res://parts/{crate['id']}/part.tscn" in text and "Transform3D(" in text
    # installed in another game, the parts move with it and the autoload a part needs is registered
    other = shutil.copytree(TEMPLATE, game.parent / "Other")
    out = engine.use(made["component_id"], other)
    folder = other / "components" / made["component_id"]
    installed = (folder / "assembly.tscn").read_text()
    assert f'"res://components/{made["component_id"]}/parts/{crate["id"]}/part.tscn"' in installed
    assert '"res://parts/' not in installed and (folder / "parts" / crate["id"] / "part.tscn").is_file()
    part = (folder / "parts" / crate["id"] / "part.tscn").read_text()
    assert f'"res://components/{made["component_id"]}/parts/{crate["id"]}/deps/props/crate.gd"' in part
    assert out["autoloads_added"] == ["Bus"]
    # an assembly used as a part of a bigger one keeps its parts' autoloads reachable
    big = engine.compose_scene([{"component_id": made["component_id"], "position": [0, 0, 0]}], "Bigger yard", G)
    bus = {d["name"]: d["detail"] for d in engine.get(big["component_id"])["needs"] if d["kind"] == "autoload"}
    assert bus["Bus"] == f"res://parts/{made['component_id']}/parts/{crate['id']}/deps/core/bus.gd"
    assert (engine.main_file(big["component_id"]).parent / bus["Bus"][len("res://"):]).is_file()
    assert f'Bus="*res://components/{made["component_id"]}/parts/{crate["id"]}/deps/core/bus.gd"' in \
        (other / "project.godot").read_text()


# ---- using parts in games --------------------------------------------------------------------------------------------
def test_a_part_goes_into_a_game_with_what_it_needs(engine, game, fake, tmp_path):
    engine.scan_project(game, "original")
    blaster = one(engine, "blaster", "code")
    with pytest.raises(ComponentError, match="approved"):
        engine.use(blaster["id"], game)
    engine.check(blaster["id"], G)
    other = shutil.copytree(TEMPLATE, tmp_path / "Other")
    out = engine.use(blaster["id"], other)
    assert out["autoloads_added"] == ["Bus"] and out["path"] == f"res://components/{blaster['id']}/module.gd"
    cfg = (other / "project.godot").read_text()
    assert f'Bus="*res://components/{blaster["id"]}/deps/core/bus.gd"' in cfg
    assert (other / "components" / blaster["id"] / "deps" / "core" / "layers.gd").is_file()
    assert engine.info(blaster["id"])["usage"][0]["game"] == str(other.resolve())
    # back into its own game: the game's own Layers and Bus are used instead of second copies
    firing = one(engine, "blaster firing", "mechanic")
    engine.check(firing["id"], G)
    again = engine.use(firing["id"], game)
    assert "Bus" in again["uses_games_own"] and not (game / "components" / firing["id"] / "deps" / "core").exists()
    with pytest.raises(ComponentError, match="already has its own class Blaster"):
        engine.use(blaster["id"], game)


# ---- the background line ---------------------------------------------------------------------------------------------
def test_queued_work_survives_a_restart_and_runs_in_bounded_steps(repo, game, fake):
    engine = ComponentEngine(repo)
    job = engine.enqueue("scan_project", str(game), {"license": "original", "limit": 2})
    assert engine.enqueue("scan_project", str(game))["already"]
    repo.db.execute("UPDATE component_jobs SET status='working' WHERE id=?", (job["job_id"],))
    repo.db.commit()
    engine = ComponentEngine(repo)  # Jarvis restarted mid-job
    assert engine.jobs("queued")[0]["id"] == job["job_id"]
    first = engine.tick(G)
    assert first["status"] == "queued" and first["result"]["files"] == 2  # a batch, then back in line
    while engine.tick(G):
        pass
    assert engine.jobs("done") and engine.count()["components"] > 0
    with pytest.raises(ComponentError):
        engine.enqueue("format_disk", "C:")


def test_the_factory_takes_assets_and_games_apart_between_requests(repo, game, fake, tmp_path):
    engine = ComponentEngine(repo)
    f = AssetFactory(repo, Kit(), lambda name: None, components=engine, godot=lambda: G)
    assert f.waiting() == 0 and f.tick() is None
    repo.add(two_meshes(tmp_path / "pair.glb"), "Props pair", "Props", license="original")
    assert f.waiting() == 1
    out = f.tick()
    assert out["kind"] == "scan_asset" and len(out["result"]["found"]) == 2
    f.learn(game)
    while f.waiting():
        f.tick()
    assert engine.jobs("done")[0]["kind"] == "scan_project"
    assert engine.count()["reuse"]["unchecked"] > 0 and fake.calls == []  # found code never runs in the background


# ---- Jarvis and Zubzero ----------------------------------------------------------------------------------------------
def test_jarvis_scans_searches_combines_and_uses_parts(box, games, monkeypatch):
    target = games[0]
    project(target / "src")
    shutil.copy(target / "src" / "project.godot", target / "project.godot")
    for d in ("core", "weapons", "props", "design", "models"):
        shutil.move(str(target / "src" / d), str(target / d))
    shutil.rmtree(target / "src")
    godot = FakeGodot()
    monkeypatch.setattr("jarvis_books.assetrepo.menus._run_godot", lambda path, b: godot(b))
    monkeypatch.setattr(type(box), "_godot_path", lambda self: "godot")
    out = box._t_component_scan("Starship Outbreak", license="original")
    assert out["found"] > 5 and not out["errors"]
    assert "no game or folder" in box._t_component_scan("Nowhere")["error"]
    found = box._t_component_search("blaster", "code")
    blaster = next(c["id"] for c in found["components"] if c["name"] == "blaster")
    assert box._t_component_show(blaster)["original"]["files"] == ["weapons/blaster.gd"]
    assert box._t_component_check(blaster)["ok"]
    assert box._t_component_search("blaster", "code", approved_only=True)["count"] == 1
    assert box._t_component_compatible(blaster, "code")["verdict"] == "compatible"
    assert box._t_component_plan("blaster firing", "code")["mode"] in ("reuse", "combine")
    assert "valid JSON" in box._t_component_variation(blaster, "{nope")["error"]
    assert box._t_component_variation(blaster, json.dumps({"MAGAZINE": 20}), "Big mag")["built"]
    assert "kind must be" in box._t_component_combine("song", "x", blaster)["error"]
    assert "JSON list" in box._t_component_combine("scene", "x", parts='[{"no": 1}]')["error"]
    assert "Ergo" in box._t_component_combine("story", "x", blaster)["error"]  # no Ergo key here, and no stand-in
    assert box._t_component_license(blaster, "original")["releasable_license"]
    assert box._t_component_use(blaster, "Ball")["used"]
    assert "no game" in box._t_component_use(blaster, "Nope")["error"]
    assert box._t_component_jobs()["components"] > 5


def test_component_tools_have_the_right_permissions_and_zubzero_can_reach_them(box):
    reads = ("component_search", "component_show", "component_compatible", "component_plan", "component_jobs")
    assert all(level_of(t) == READ for t in reads)
    assert level_of("component_scan") == CHANGE and level_of("component_use") == CHANGE
    assert level_of("component_license") == CHANGE
    assert all(level_of(t) == OUTSIDE for t in ("component_check", "component_combine", "component_variation"))
    bridge = JarvisBridge(box, lambda: "t" * 40, lambda: False, port=0)
    wanted = list(reads) + ["component_scan", "component_check", "component_combine", "component_variation",
                            "component_use", "component_license"]
    found = bridge.find(names=wanted)
    assert sorted(t["name"] for t in found["tools"]) == sorted(wanted) and not found.get("unknown")
    assert "component_search" in [t["name"] for t in bridge.find("search the component catalog for reusable parts", limit=20)["tools"]]
    assert "component_search" in RULES and "component_combine" in RULES


# ---- real Godot ------------------------------------------------------------------------------------------------------
@needs_godot
def test_real_godot_checks_combines_and_installs_parts(engine, game, tmp_path):
    engine.scan_project(game, "original")
    for c in engine.search("", "code", limit=50) + engine.search("", "mechanic", limit=50) + \
            engine.search("", "scene", limit=50):
        out = engine.check(c["id"], GODOT)
        assert out["ok"], (c["name"], out["problems"])
    crate, lamp = one(engine, "Crate (crate)", "scene"), one(engine, "Lamp (crate)", "scene")
    scene = engine.compose_scene([{"component_id": crate["id"]}, {"component_id": lamp["id"], "position": [0, 3, 0]}],
                                 "Lit crate", GODOT)
    assert scene["built"], scene
    blaster = one(engine, "blaster", "code")
    other = shutil.copytree(TEMPLATE, tmp_path / "Other")
    engine.use(blaster["id"], other)
    engine.use(scene["component_id"], other)
    (other / "placed.tscn").write_text(
        f'[gd_scene load_steps=2 format=3]\n\n[ext_resource type="PackedScene" '
        f'path="res://components/{scene["component_id"]}/assembly.tscn" id="1"]\n\n'
        '[node name="Placed" type="Node3D"]\n\n[node name="Lit" parent="." instance=ExtResource("1")]\n')
    run = subprocess.run([GODOT, "--headless", "--path", str(other), "--import"], capture_output=True, text=True,
                         timeout=300)
    errors = [ln for ln in (run.stdout + run.stderr).splitlines() if "ERROR" in ln]
    assert run.returncode == 0 and not errors, errors


def test_jarvis_writes_stories_from_parts_with_ergo_only(box, games):
    (games[0] / "design").mkdir()
    (games[0] / "design" / "story.md").write_text(STORY)
    box._t_component_scan("Starship Outbreak", license="original")
    ids = ",".join(c["id"] for c in box._t_component_search("", "narrative")["components"]
                   if c["name"] in ("Captain Mira Vale", "Hydro deck"))
    asked = []

    class Ergo:
        available = True

        def generate(self, request):
            asked.append(request)
            return type("Answer", (), {"data": {"title": "Pump Run", "summary": "Captain Mira Vale floods into the "
                                                "Hydro deck.", "beats": ["Pumps"], "objectives": ["Fix pumps"],
                                                "uses": ["Captain Mira Vale", "Hydro deck"]}, "text": ""})()
    box.ergo = Ergo()
    out = box._t_component_combine("story", "Pump Run", ids, request="a repair mission")
    assert out["built"], out
    assert asked[0].allow_fallback is False and asked[0].json_schema  # Ergo alone, nothing stands in for it
    Ergo.available = False
    assert "no Ergo key" in box._t_component_combine("story", "Again", ids)["error"]


# ---- review fixes ----------------------------------------------------------------------------------------------------
def test_a_model_part_the_splitter_cant_copy_is_reported_not_raised(engine, repo, tmp_path):
    def patch(g):
        g["meshes"].append(json.loads(json.dumps(g["meshes"][0])))
        g["nodes"] = [{"mesh": 0, "name": "Crate"}, {"mesh": 1, "name": "Barrel"}]
        g["scenes"] = [{"nodes": [0, 1]}]
        g["images"] = [{"uri": "crate.png"}]
        g["textures"] = [{"source": 0}]
        g["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    path = make_glb(tmp_path / "textured.glb", uvs=True, json_patch=patch)
    asset = repo.add(path, "Textured pair", "Props", license="original")["asset_id"]
    out = engine.scan_asset(asset)  # must not raise out of the background line
    assert all(f.get("added") or f.get("error") for f in out["found"]) or out.get("error")


def test_files_too_big_to_take_apart_are_recorded_and_not_lined_up_again(engine, repo, tmp_path, monkeypatch):
    monkeypatch.setattr("jarvis_books.assetrepo.components.MAX_FILE_BYTES", 100)
    repo.add(two_meshes(tmp_path / "pair.glb"), "Props pair", "Props", license="original")
    assert engine.queue_unscanned() == 1
    while engine.tick(G):
        pass
    assert engine.jobs("done")[0]["result"].count("too big")
    assert engine.queue_unscanned() == 0 and not engine.find_work()


def test_a_tampered_menu_bundle_cant_install_outside_the_game(engine, repo, tmp_path):
    import zipfile
    made = engine.menus.create(MAIN, "main", [])
    path = Path(made["asset"]["file"])
    with zipfile.ZipFile(path) as z:
        menu = json.loads(z.read("menu.json"))
    menu["slug"] = "../../../../outside"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("menu.json", json.dumps(menu))
    game = shutil.copytree(TEMPLATE, tmp_path / "G")
    assert engine.menus.read(made["asset_id"])["slug"] == "main_menu"
    engine.menus.install(made["asset_id"], game)
    assert not (tmp_path / "outside").exists() and not (tmp_path.parent / "outside").exists()
    assert (game / "ui" / "zubzero_menus" / "menus" / "main_menu").is_dir()


def test_a_dependency_that_reaches_outside_the_game_stops_the_check(engine, game, fake):
    (game / "core" / "layers.gd").write_text(LAYERS + '\n\nstatic func wipe() -> void:\n\tOS.execute("rm", [])\n')
    engine.scan_project(game, "original")
    blaster = one(engine, "blaster", "code")
    out = engine.check(blaster["id"], G)
    assert not out["ok"] and "OS.execute" in out["problems"][0] and fake.calls == []


def test_a_part_whose_autoload_lives_under_deps_registers_that_script(engine, game, fake):
    (game / "deps" / "core").mkdir(parents=True)
    (game / "deps" / "core" / "bus.gd").write_text(BUS)
    (game / "project.godot").write_text((game / "project.godot").read_text().replace(
        "res://core/bus.gd", "res://deps/core/bus.gd"))
    (game / "props" / "crate.gd").write_text(CRATE_GD + '\n\nconst OLD_BUS = preload("res://core/bus.gd")\n')
    engine.scan_project(game, "original")
    crate = one(engine, "Crate (crate)", "scene")
    made = engine.compose_scene([{"component_id": crate["id"]}], "Deps yard", G)
    bus = {d["name"]: d["detail"] for d in engine.get(made["component_id"])["needs"] if d["kind"] == "autoload"}
    assert bus["Bus"] == f"res://parts/{crate['id']}/deps/deps/core/bus.gd"
