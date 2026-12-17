"""UQIE stages 4-6: asset tests read real file formats (glTF, PNG, JPEG, Krita, Material Maker, Godot), the app
adapters run the real apps (skipped where they aren't installed), the Blender -> Godot transfer is compared on both
sides, and the scheduler only starts heavy runs on an idle computer."""
from __future__ import annotations

import re
import json
import struct
import threading
import time
import zipfile
import zlib
from pathlib import Path

import pytest

from jarvis_books.quality import Adapters, QualityClock, QualityEngine, QualityStore
from jarvis_books.quality import assets as A
from jarvis_books.quality.coordinator import asset_tag
from jarvis_books.quality.schedule import Job
from jarvis_books.studio_apps.locate import find_app

T0 = 1_800_000_000.0
CUBE = [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]
QUAD = [0, 1, 2, 0, 2, 3]


def glb(path: Path, positions=CUBE, indices=QUAD, normals=None, uvs=None, times=None, extra=None,
        cut: int = 0) -> Path:
    """A real .glb: one mesh from the given arrays, optionally an animation of node 0."""
    blob, views, accs = b"", [], []

    def add(rows, fmt, kind, ctype, target=None):
        nonlocal blob
        data = b"".join(struct.pack("<" + fmt, *r) for r in rows)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), **({"target": target} if target else {})})
        accs.append({"bufferView": len(views) - 1, "componentType": ctype, "count": len(rows), "type": kind})
        blob += data + b"\x00" * (-len(data) % 4)
        return len(accs) - 1

    attrs = {"POSITION": add(positions, "fff", "VEC3", 5126)}
    if normals is not None:
        attrs["NORMAL"] = add(normals, "fff", "VEC3", 5126)
    if uvs is not None:
        attrs["TEXCOORD_0"] = add(uvs, "ff", "VEC2", 5126)
    prim = {"attributes": attrs, "indices": add([(i,) for i in indices], "H", "SCALAR", 5123), "material": 0}
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"name": "Box", "mesh": 0}],
           "meshes": [{"name": "Box", "primitives": [prim]}], "materials": [{"name": "M"}], "accessors": accs,
           "bufferViews": views}
    if times is not None:
        t = add([(x,) for x in times], "f", "SCALAR", 5126)
        o = add([(x, 0.0, 0.0) for x in times], "fff", "VEC3", 5126)
        doc["animations"] = [{"name": "Slide", "samplers": [{"input": t, "output": o}],
                              "channels": [{"sampler": 0, "target": {"node": 0, "path": "translation"}}]}]
    doc["buffers"] = [{"byteLength": len(blob)}]
    doc.update(extra or {})
    js = json.dumps(doc).encode()
    js += b" " * (-len(js) % 4)
    body = struct.pack("<II", len(js), A.CHUNK_JSON) + js + struct.pack("<II", len(blob), A.CHUNK_BIN) + blob
    raw = struct.pack("<III", A.GLB_MAGIC, 2, 12 + len(body)) + body
    path.write_bytes(raw[:len(raw) - cut] if cut else raw)
    return path


UP = [(0.0, 0.0, 1.0)] * 4
UV = [(0, 0), (1, 0), (1, 1), (0, 1)]


def test_a_healthy_model_passes_geometry_export_and_has_no_animation_to_check(tmp_path):
    f = glb(tmp_path / "box.glb", normals=UP, uvs=UV)
    g = A.mesh_geometry(f)
    assert g.state == "PASSED", g.actual
    assert g.measurements["triangles"] == 2 and g.measurements["size_m"] == [2.0, 2.0, 0.0]
    assert g.measurements["open_edges"] == 4 and g.measurements["collision_shape"] is False
    assert A.mesh_export(f).state == "PASSED"
    assert A.mesh_animation(f).actual == "the model has no animation or skin"


@pytest.mark.parametrize("kw,needle", [
    ({"indices": [0, 1, 1, 0, 2, 3]}, "no area"),
    ({"indices": [0, 1, 9]}, "point past"),
    ({"normals": [(0.0, 0.0, 2.0)] * 4}, "unit length"),
    ({"positions": [(0, 0, 0), (1e-5, 0, 0), (0, 1e-5, 0), (1e-5, 1e-5, 0)]}, "smaller than 1 mm"),
    ({"positions": [(0, 0, 0), (2e4, 0, 0), (0, 2e4, 0), (2e4, 2e4, 0)]}, "more than 10 km"),
    ({"positions": [(0, 0, float("nan")), (1, 0, 0), (0, 1, 0), (1, 1, 0)]}, "NaN"),
])
def test_broken_geometry_fails_with_the_reason(tmp_path, kw, needle):
    c = A.mesh_geometry(glb(tmp_path / "bad.glb", **kw))
    assert c.state == "FAILED" and needle in c.actual, c.actual
    assert c.repair == ""  # no automatic repair: a person or the app that made it must fix it


def test_missing_uvs_and_normals_are_limitations_not_failures(tmp_path):
    c = A.mesh_geometry(glb(tmp_path / "plain.glb"))
    assert c.state == "PASSED WITH LIMITATIONS"
    assert "no UVs" in c.logs and "no normals" in c.logs


def test_a_cut_off_or_badly_referenced_file_fails_export(tmp_path):
    assert "cut off" in A.mesh_export(glb(tmp_path / "cut.glb", cut=8)).actual
    bad = glb(tmp_path / "refs.glb", extra={"images": [{"uri": "gone.png"}], "textures": [{"source": 3}],
                                            "extensionsRequired": ["VENDOR_magic"]})
    c = A.mesh_export(bad)
    assert c.state == "FAILED"
    assert "gone.png" in c.logs and "image 3" in c.logs and "VENDOR_magic" in c.logs


def test_animation_length_and_key_order(tmp_path):
    ok = A.mesh_animation(glb(tmp_path / "a.glb", times=[0.0, 0.5, 1.0]))
    assert ok.state == "PASSED" and ok.measurements["lengths_s"] == {"Slide": 1.0}
    back = A.mesh_animation(glb(tmp_path / "b.glb", times=[0.0, 1.0, 0.5]))
    assert back.state == "FAILED" and "don't go forward" in back.actual
    still = A.mesh_animation(glb(tmp_path / "c.glb", times=[0.0]))
    assert "lasts 0 seconds" in still.actual


def test_a_skin_with_a_missing_bone_fails(tmp_path):
    f = glb(tmp_path / "s.glb", extra={"skins": [{"joints": [0, 7]}]})
    c = A.mesh_animation(f)
    assert c.state == "FAILED" and "don't exist" in c.actual


def test_png_integrity_color_space_and_normal_maps(tmp_path):
    good = A.write_png(tmp_path / "rock_albedo.png", 8, 8, lambda x, y: (x * 30, y * 30, 0, 255))
    c = A.texture_image(good)
    assert c.state == "PASSED" and c.measurements["color_space"] == "sRGB" and c.measurements["power_of_two"]
    odd = A.texture_image(A.write_png(tmp_path / "odd.png", 6, 3, lambda x, y: (1, 2, 3, 255)))
    assert odd.state == "PASSED WITH LIMITATIONS" and "power of two" in odd.actual
    normal = A.texture_image(A.write_png(tmp_path / "rock_normal.png", 4, 4, lambda x, y: (128, 128, 255, 255)))
    assert normal.state == "PASSED WITH LIMITATIONS" and "linear" in normal.actual
    raw = bytearray(good.read_bytes())
    raw[40] ^= 0xFF
    (tmp_path / "broken.png").write_bytes(bytes(raw))
    assert "damaged" in A.texture_image(tmp_path / "broken.png").actual
    (tmp_path / "cut.png").write_bytes(good.read_bytes()[:-12])
    assert "IEND" in A.texture_image(tmp_path / "cut.png").actual


def _png(path: Path, w: int, h: int, pixels: bytes, interlace: int = 0, cut: int = 0) -> Path:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    path.write_bytes(A.PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, interlace))
                     + chunk(b"IDAT", zlib.compress(pixels)[:len(zlib.compress(pixels)) - cut]) + chunk(b"IEND", b""))
    return path


def test_png_pixels_are_never_unpacked_past_what_the_header_promises(tmp_path):
    bomb = A.texture_image(_png(tmp_path / "bomb.png", 8, 8, b"\x00" * 50_000_000))  # 8 x 8 needs 264 bytes
    assert bomb.state == "FAILED" and "bigger than the 264 bytes" in bomb.actual
    huge = A.texture_image(_png(tmp_path / "huge.png", 100_000, 2, b""))
    assert huge.state == "FAILED" and "weren't unpacked" in huge.actual
    need = A._png_bytes(5, 3, 32, True)  # Adam7 passes 1-7 of a 5 x 3 picture: 1x1, 1x1, none, 1x1, 3x1, 2x2, 5x1
    assert need == 5 + 5 + 0 + 5 + 13 + 2 * 9 + 21
    ok = A.texture_image(_png(tmp_path / "laced.png", 5, 3, b"\x00" * need, interlace=1))
    assert ok.state.startswith("PASSED"), ok.actual
    assert "header needs" in A.texture_image(_png(tmp_path / "short.png", 5, 3, b"\x00" * (need - 1), 1)).actual
    cut = A.texture_image(_png(tmp_path / "cut.png", 5, 3, b"\x00" * A._png_bytes(5, 3, 32, False), cut=4))
    assert cut.state == "FAILED" and "zlib checksum" in cut.actual  # every row is there, only the checksum is lost
    assert A._png_bytes(A.MAX_TEXTURE, A.MAX_TEXTURE, 32, False) <= A.MAX_PIXEL_BYTES  # the biggest RGBA8 is read


def test_jpeg_header_is_read(tmp_path):
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 48, 64, 3) + b"\x01\x11\x00"
    (tmp_path / "p.jpg").write_bytes(b"\xff\xd8" + sof + b"\xff\xd9")
    c = A.texture_image(tmp_path / "p.jpg")
    assert c.measurements["width"] == 64 and c.measurements["height"] == 48 and c.state.startswith("PASSED")
    (tmp_path / "q.jpg").write_bytes(b"\xff\xd8" + sof)
    assert "cut off" in A.texture_image(tmp_path / "q.jpg").actual


def kra(path: Path, layers=("layer1",), files=("layer1",), merged=(16, 8)) -> Path:
    merged_png = A.write_png(path.with_suffix(".m.png"), *merged, lambda x, y: (0, 0, 0, 0))
    xml = ('<?xml version="1.0"?><DOC><IMAGE name="Pic" width="16" height="8" colorspacename="RGBA" '
           'profile="sRGB-elle-V2-srgbtrc.icc"><layers>' + "".join(
               f'<layer name="{n}" nodetype="paintlayer" filename="{n}"/>' for n in layers) + "</layers></IMAGE></DOC>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/x-krita")
        z.writestr("maindoc.xml", xml)
        for f in files:
            z.writestr(f"Pic/layers/{f}", b"pixels")
        z.write(merged_png, "mergedimage.png")
    return path


def test_krita_documents(tmp_path):
    ok = A.artwork_kra(kra(tmp_path / "a.kra"))
    assert ok.state == "PASSED" and ok.measurements["paint_layers"] == 1 and ok.measurements["alpha"]
    assert "has no pixels" in A.artwork_kra(kra(tmp_path / "b.kra", layers=("l1", "l2"), files=("l1",))).actual
    assert "flattened picture is 4 x 4" in A.artwork_kra(kra(tmp_path / "c.kra", merged=(4, 4))).actual
    (tmp_path / "d.kra").write_text("not a zip")
    assert A.artwork_kra(tmp_path / "d.kra").state == "FAILED"


def test_material_maker_graphs(tmp_path):
    def ptex(name, nodes, conns):
        p = tmp_path / f"{name}.ptex"
        p.write_text(json.dumps({"type": "graph", "nodes": nodes, "connections": conns}))
        return p
    nodes = [{"name": "Material", "type": "material"}, {"name": "noise", "type": "noise"}]
    good = ptex("good", nodes, [{"from": "noise", "from_port": 0, "to": "Material", "to_port": 0}])
    assert A.material_graph(good).state == "PASSED"
    dangling = ptex("dangling", nodes, [{"from": "ghost", "from_port": 0, "to": "Material", "to_port": 0}])
    assert "ghost" in A.material_graph(dangling).actual
    twice = ptex("twice", nodes, [{"from": "noise", "from_port": 0, "to": "Material", "to_port": 0}] * 2)
    assert "more than one connection" in A.material_graph(twice).actual
    assert "no material output" in A.material_graph(ptex("none", nodes[1:], [])).actual


def test_real_material_maker_examples_pass_the_graph_test():
    exe = find_app("material_maker")
    examples = sorted((Path(exe).parent / "examples").glob("*.ptex"))[:10] if exe else []
    if not examples:
        pytest.skip("Material Maker isn't installed")
    for e in examples:
        assert A.material_graph(e).state != "FAILED", (e.name, A.material_graph(e).actual)


def test_godot_scenes_and_materials_reference_real_files(tmp_path):
    (tmp_path / "project.godot").write_text("config_version=5\n")
    (tmp_path / "art").mkdir()
    A.write_png(tmp_path / "art" / "rock.png", 4, 4, lambda x, y: (1, 1, 1, 255))
    mat = tmp_path / "rock.tres"
    mat.write_text('[gd_resource type="StandardMaterial3D" load_steps=2 format=3]\n\n'
                   '[ext_resource type="Texture2D" path="res://art/rock.png" id="1"]\n\n[resource]\n'
                   'albedo_texture = ExtResource("1")\nroughness = 0.7\n')
    assert A.kind_of(mat) == "material"
    assert A.run_test("material.graph", mat, tmp_path).state == "PASSED"
    mat.write_text(mat.read_text().replace("rock.png", "gone.png").replace("0.7", "1.7"))
    c = A.run_test("material.graph", mat, tmp_path)
    assert c.state == "FAILED" and "gone.png" in c.actual and "roughness is 1.7" in c.actual
    scene = tmp_path / "main.tscn"
    scene.write_text('[gd_scene format=3]\n\n[ext_resource type="Script" path="res://main.gd" id="1"]\n\n'
                     '[node name="Main" type="Node3D"]\nscript = ExtResource("1")\nmesh = ExtResource("2")\n')
    c = A.run_test("scene.references", scene, tmp_path)
    assert "res://main.gd" in c.actual and "aren't declared: 2" in c.actual


def test_discovery_skips_editor_caches_and_names_every_kind(tmp_path):
    glb(tmp_path / "models" / "box.glb", normals=UP, uvs=UV) if (tmp_path / "models").mkdir() is None else None
    (tmp_path / ".godot").mkdir()
    A.write_png(tmp_path / ".godot" / "cache.png", 2, 2, lambda x, y: (0, 0, 0, 255))
    A.write_png(tmp_path / "t.png", 2, 2, lambda x, y: (0, 0, 0, 255))
    (tmp_path / "readme.txt").write_text("not an asset")
    found = {p.name: kind for p, kind, _ in A.discover([tmp_path, tmp_path])}
    assert found == {"box.glb": "3d model", "t.png": "texture"}


def engine(tmp_path, roots, **kw):
    return QualityEngine(QualityStore(tmp_path / "q.db"), None, clock=lambda: T0, asset_roots=lambda: roots, **kw)


def test_the_assets_scope_tests_every_file_and_a_broken_one_waits_for_a_person(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    glb(game / "box.glb", normals=UP, uvs=UV)
    A.write_png(game / "rock_albedo.png", 8, 8, lambda x, y: (9, 9, 9, 255))
    q = engine(tmp_path, [game])
    r = q.run("assets")
    assert r["complete"] and r["tests"] == 4, r
    glb(game / "box.glb", indices=[0, 1, 9])
    r = q.run("assets")
    assert not r["complete"] and r["failed"][0]["object"] == f"asset:{asset_tag(game)}/box.glb"
    assert q.followups()[0]["test"] == "mesh.geometry"
    assert {t["owner"] for t in q.library()} == {"assets"}
    assert q.report()["complete"] is False
    glb(game / "box.glb", normals=UP, uvs=UV)
    assert q.run("assets")["complete"] and not q.followups()  # fixed, so the follow-up closes


def test_two_games_with_the_same_folder_name_keep_their_own_records(tmp_path):
    a, b = tmp_path / "one" / "game", tmp_path / "two" / "game"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    glb(a / "box.glb", normals=UP, uvs=UV)
    glb(b / "box.glb", indices=[0, 1, 9])  # broken
    q = engine(tmp_path, [a, b])
    r = q.run("assets")
    assert r["tests"] == 6 and r["failed"][0]["object"] == f"asset:{asset_tag(b)}/box.glb"
    status = {p["object_id"]: p["status"] for p in q.store.profiles()}
    assert status == {f"asset:{asset_tag(a)}/box.glb": "PASSED", f"asset:{asset_tag(b)}/box.glb": "REQUIRES HUMAN REVIEW"}
    assert q.report()["complete"] is False


def test_a_deleted_asset_leaves_the_report_and_its_follow_up_closes(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    glb(game / "box.glb", normals=UP, uvs=UV)
    glb(game / "broken.glb", indices=[0, 1, 9])
    other = tmp_path / "elsewhere"
    other.mkdir()
    glb(other / "kept.glb", normals=UP, uvs=UV)
    roots = [game, other]
    q = engine(tmp_path, roots)
    assert not q.run("assets")["complete"] and q.followups()
    (game / "broken.glb").unlink()
    roots.remove(other)  # a folder that wasn't scanned keeps its files' records while they exist
    assert q.run("assets")["complete"]
    assert q.followups() == [] and q.report()["complete"]
    assert {p["object_id"] for p in q.store.profiles()} == {f"asset:{asset_tag(game)}/box.glb",
                                                           f"asset:{asset_tag(other)}/kept.glb"}
    (other / "kept.glb").unlink()
    q.run("assets")
    assert {p["object_id"] for p in q.store.profiles()} == {f"asset:{asset_tag(game)}/box.glb"}
    assert q.failures()  # the old failure stays in the history


def test_assets_past_the_scan_limit_keep_their_failures_and_follow_ups(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    glb(game / "a_broken.glb", indices=[0, 1, 9])
    glb(game / "b_box.glb", normals=UP, uvs=UV)
    q = engine(tmp_path, [game])
    q.run("assets")
    opened = q.followups()
    assert opened
    monkeypatch.setattr(A, "MAX_ASSETS", 1)  # the folder now has more files than one scan reads
    q.run("assets")
    assert q.followups() == opened and len(q.store.profiles()) == 2


def test_apps_that_are_not_installed_are_blocked_never_passed(tmp_path, monkeypatch):
    for v in ("JARVIS_GODOT", "JARVIS_BLENDER", "JARVIS_KRITA", "JARVIS_MATERIAL_MAKER", "JARVIS_HORDE3D",
              "INSANEPRIME_HORDE3D"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # a Horde3D kit really installed on this Windows computer
    q = engine(tmp_path, [], adapters=Adapters(home=tmp_path))
    r = q.run("apps")
    assert r["counts"] == {"BLOCKED": 6} and not r["complete"]
    assert all(re.search(r"(isn|aren)'t installed", f["found"]) for f in r["failed"])
    assert any("Blender and Godot 4.8 aren't installed" in f["found"] for f in r["failed"])


@pytest.mark.parametrize("output,no_gpu", [
    ("WARNING: Your video card drivers seem not to support the required Vulkan version, switching to OpenGL 3.", True),
    ("ERROR: Required Vulkan instance extension VK_KHR_surface not found.", True),
    ("qt.qpa.xcb: could not connect to display", True),
    ("Unable to initialize Vulkan video driver.", True),
    ("ERROR: X11 Display is not available", True),
    ("Wayland display server is not available.", True),
    # Material Maker on a working laptop GPU prints its renderer, then stopped before writing the maps
    ("Godot Engine v4.7.2 - https://godotengine.org\nVulkan 1.3.215 - Forward+ - Using Device #0: Intel(R) HD "
     "Graphics 620\n\nCannot open user://export_targets\nExporting...\nCurrent dir: C:/Tools/MaterialMaker", False),
])
def test_only_a_real_graphics_start_up_failure_counts_as_no_gpu(output, no_gpu):
    from jarvis_books.quality.apps import NO_GPU
    assert bool(NO_GPU.search(output)) is no_gpu


def test_the_app_the_author_chose_in_insaneprime_is_the_one_tested(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_KRITA", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    exe = tmp_path / "apps" / "my-krita.exe"
    exe.parent.mkdir()
    exe.write_text("")
    picked = {"krita": str(exe), "godot": str(tmp_path / "gone.exe")}
    a = Adapters(home=tmp_path, chosen=picked.get)
    assert a.path("krita") == str(exe)
    assert a.path("godot") is None  # a chosen file that is gone falls back to the usual search


def test_everything_from_chat_leaves_the_studio_apps_out(tmp_path):
    q = engine(tmp_path, [], adapters=Adapters(home=tmp_path))
    assert not [p for p in q.profiles_for("everything", apps=False) if p.object_type == "studio app"]
    assert len([p for p in q.profiles_for("everything") if p.object_type == "studio app"]) == 5


needs_blender_godot = pytest.mark.skipif(not (find_app("blender") and find_app("godot")),
                                         reason="Blender and Godot aren't installed")


@needs_blender_godot
def test_real_blender_export_arrives_in_godot_unchanged(tmp_path):
    a = Adapters(workdir=tmp_path)
    b = a.integration("blender")
    assert b.state == "PASSED", b.actual
    assert b.measurements["size_m"] == [2.0, 1.0, 4.0]  # 2 x 4 x 1 m in Blender (Z up) is 2 x 1 x 4 in glTF (Y up)
    g = a.integration("godot")
    assert g.state in ("PASSED", "PASSED WITH LIMITATIONS"), g.actual
    p = a.pipeline()
    assert p.state == "PASSED", p.actual
    assert [round(v, 3) for v in p.measurements["godot_size_m"]] == [2.0, 1.0, 4.0]
    assert list(tmp_path.iterdir()) == []  # the throwaway folders are gone


class FakeEngine:
    def __init__(self, store):
        self.store, self.running, self.runs = store, "", []

    def run(self, scope, stop=lambda: False):
        self.runs.append(scope)
        rid = self.store.start_run(scope, "t", self.now)
        result = {"tests": 1, "counts": {"FAILED": 1} if scope == "apps" else {"PASSED": 1},
                  "complete": scope != "apps", "failed": [{"object": "app:x", "test": "t", "found": "no"}]
                  if scope == "apps" else []}
        self.store.finish_run(rid, result, self.now)
        return result


def test_the_scheduler_waits_for_an_idle_computer_and_reports_incomplete_runs(tmp_path):
    store = QualityStore(tmp_path / "q.db")
    eng, said, load = FakeEngine(store), [], {"cpu_percent": 80.0, "memory_free_gb": 4.0}
    eng.now = T0
    jobs = (Job("today", 86_400, 50, 1), Job("apps", 7 * 86_400, 30, 2))
    clock = QualityClock(eng, lambda: True, said.append, measure=lambda: load, clock=lambda: eng.now, jobs=jobs)
    assert clock.tick() is None and "80% busy" in clock.last_skip  # busy: nothing starts
    load["cpu_percent"] = 40.0
    assert clock.tick()["scope"] == "today"  # the light job fits
    assert clock.tick() is None and "apps waits" in clock.last_skip  # the heavy one needs under 30%
    load["cpu_percent"] = 10.0
    assert clock.tick()["scope"] == "apps" and "aren't complete" in said[0]
    assert clock.tick() is None  # both ran recently
    eng.now += 86_400
    assert clock.tick()["scope"] == "today" and clock.tick() is None  # the weekly job isn't due yet
    eng.running = "everything"
    eng.now += 86_400
    assert clock.tick() is None and "another test run" in clock.last_skip
    off = QualityClock(eng, lambda: False, measure=lambda: load, clock=lambda: eng.now, jobs=jobs)
    assert off.tick() is None
    store.close()


def test_quitting_stops_a_scheduled_run_after_the_current_object_and_saves_it(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    for n in range(3):
        glb(game / f"box{n}.glb", normals=UP, uvs=UV)
    q = engine(tmp_path, [game])
    clock = QualityClock(q, lambda: True, measure=lambda: {"cpu_percent": 1.0, "memory_free_gb": 8.0},
                         jobs=(Job("assets", 86_400, 50, 1),), start_delay=0)
    real, seen = A.run_test, []

    def slow(test_id, path, root):
        seen.append(path.name)
        if len(seen) == 1:
            threading.Thread(target=clock.stop, daemon=True).start()  # Jarvis quits during the first object
            time.sleep(0.3)
        return real(test_id, path, root)

    import jarvis_books.quality.coordinator as coord
    coord.A.run_test = slow
    try:
        clock.start()
        clock._thread.join(timeout=10)
    finally:
        coord.A.run_test = real
    assert not clock._thread.is_alive()
    last = q.store.runs(1)[0]
    assert last["finished_at"] and set(seen) == {"box0.glb"}  # finished the object it was on, then stopped
    assert "closing" in last["summary"]["stopped"] and last["summary"]["complete"] is False
    assert [j.scope for j in clock.due()] == ["assets"]  # the objects it never reached are tested next time
