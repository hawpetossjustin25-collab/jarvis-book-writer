"""Horde3D model checker: the .glb reader and COLLADA writer offline, then real ColladaConv + h3dcheck runs with
the official engine where the Horde3D kit is installed (a real OpenGL screen is needed to draw)."""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from jarvis_books.studio_apps import horde3d
from jarvis_books.studio_apps.api import StudioApps
from jarvis_books.studio_apps.horde3d import (EXE, Horde3DControl, Horde3DError, bounds, box_glb, find_horde3d,
                                              read_glb, write_dae)

KIT = find_horde3d()
needs_kit = pytest.mark.skipif(not KIT, reason="the Horde3D kit isn't installed here")
CUBE = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
TRIS = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 3, 7, 6, 3, 6, 2, 1, 2, 6, 1, 6, 5, 0, 4, 7, 0, 7, 3]


def make_glb(path: Path, nodes=None, color=(0.8, 0.3, 0.1, 1.0), uvs=False, json_patch=None) -> Path:
    pb = b"".join(struct.pack("<3f", *p) for p in CUBE)
    ib = struct.pack(f"<{len(TRIS)}H", *TRIS)
    ib += b"\0" * (-len(ib) % 4)
    tb = b"".join(struct.pack("<2f", (p[0] + 1) / 2, (p[1] + 1) / 2) for p in CUBE) if uvs else b""
    blob = pb + ib + tb
    attrs = {"POSITION": 0}
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(pb)},
             {"buffer": 0, "byteOffset": len(pb), "byteLength": len(TRIS) * 2}]
    accs = [{"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": len(TRIS), "type": "SCALAR"}]
    if uvs:
        attrs["TEXCOORD_0"] = 2
        views.append({"buffer": 0, "byteOffset": len(pb) + len(ib), "byteLength": len(tb)})
        accs.append({"bufferView": 2, "componentType": 5126, "count": 8, "type": "VEC2"})
    nodes = nodes or [{"mesh": 0, "name": "Crate"}]
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": nodes,
            "meshes": [{"primitives": [{"attributes": attrs, "indices": 1, "material": 0}]}],
            "materials": [{"pbrMetallicRoughness": {"baseColorFactor": list(color)}}],
            "buffers": [{"byteLength": len(blob)}], "bufferViews": views, "accessors": accs}
    if json_patch:
        json_patch(gltf)
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                     + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


# ---- reading .glb ---------------------------------------------------------------------------------------------------
def test_reads_triangles_colour_and_flat_normals(tmp_path):
    (m,) = read_glb(make_glb(tmp_path / "c.glb"))
    assert m.name == "Crate" and m.color == (0.8, 0.3, 0.1, 1.0)
    assert len(m.indices) == 36 and len(m.positions) == 36 and len(m.normals) == 36  # one corner set per face
    assert m.normals[0] == (0.0, 0.0, -1.0)
    assert bounds([m]) == ([-1, -1, -1], [1, 1, 1])


def test_applies_parent_and_child_transforms(tmp_path):
    nodes = [{"name": "Root", "translation": [10, 0, 0], "scale": [2, 2, 2], "children": [1]},
             {"name": "Crate", "mesh": 0, "translation": [0, 1, 0], "rotation": [0, 0.7071068, 0, 0.7071068]}]
    lo, hi = bounds(read_glb(make_glb(tmp_path / "c.glb", nodes=nodes)))
    assert [round(x, 4) for x in lo] == [8, 0, -2] and [round(x, 4) for x in hi] == [12, 4, 2]


def test_matrix_nodes_are_column_major(tmp_path):
    nodes = [{"name": "Crate", "mesh": 0, "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1]}]
    lo, hi = bounds(read_glb(make_glb(tmp_path / "c.glb", nodes=nodes)))
    assert lo == [4, 5, 6] and hi == [6, 7, 8]


def test_texture_v_is_flipped_for_collada(tmp_path):
    (m,) = read_glb(make_glb(tmp_path / "c.glb", uvs=True))
    assert len(m.uvs) == 36 and m.uvs[0] == (0.0, 1.0)  # corner 0 is (0, 0) in glTF


@pytest.mark.parametrize("data, why", [(b"not a model at all", "isn't a .glb"),
                                       (b"glTF" + struct.pack("<II", 1, 20) + b"\0" * 8, "complete glTF 2.0")])
def test_rejects_files_that_are_not_glb(tmp_path, data, why):
    (tmp_path / "x.glb").write_bytes(data)
    with pytest.raises(Horde3DError, match=why):
        read_glb(tmp_path / "x.glb")


def test_rejects_broken_models(tmp_path):
    def no_mesh(g):
        g["nodes"] = [{"name": "Empty"}]

    def past_end(g):
        g["accessors"][0]["count"] = 9999

    def bad_index(g):
        g["accessors"][1]["count"] = 35

    def loop(g):
        g["nodes"] = [{"name": "A", "children": [0]}]

    for patch, why in [(no_mesh, "no triangle meshes"), (past_end, "past the end"), (bad_index, "broken triangles"),
                       (loop, "too deep")]:
        with pytest.raises(Horde3DError, match=why):
            read_glb(make_glb(tmp_path / "x.glb", json_patch=patch))


def test_collada_is_valid_xml_with_y_up_and_every_input(tmp_path):
    meshes = read_glb(make_glb(tmp_path / "c.glb", uvs=True))
    root = ET.parse(write_dae(meshes, tmp_path / "out" / "c.dae")).getroot()
    ns = {"c": "http://www.collada.org/2005/11/COLLADASchema"}
    assert root.find("c:asset/c:up_axis", ns).text == "Y_UP"
    tri = root.find(".//c:triangles", ns)
    assert tri.get("count") == "12"
    assert {i.get("semantic") for i in tri.findall("c:input", ns)} == {"VERTEX", "NORMAL", "TEXCOORD"}
    assert len(tri.find("c:p", ns).text.split()) == 36
    assert root.find(".//c:diffuse/c:color", ns).text == "0.8 0.3 0.1 1"


def test_self_test_box_has_its_size_and_colour(tmp_path):
    (m,) = read_glb(box_glb(tmp_path / "b.glb", size=(2, 4, 1), color=(0.1, 0.2, 0.3, 1)))
    assert bounds([m]) == ([-1, -2, -0.5], [1, 2, 0.5]) and m.color == pytest.approx((0.1, 0.2, 0.3, 1))


# ---- InsanePrime's control surface ----------------------------------------------------------------------------------
@pytest.fixture
def studio(tmp_path, monkeypatch):
    for n in horde3d.ENV:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("JARVIS_BOOKS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(horde3d, "default_root", lambda home=None: tmp_path / "no-kit")
    project = tmp_path / "game"
    project.mkdir()
    (project / "project.godot").write_text("config_version=5\n")
    monkeypatch.setenv("JARVIS_GAME_PROJECT", str(project))
    return StudioApps(home=tmp_path)


def test_status_lists_the_checker(studio):
    want = {"label": "Horde3D model checker", "path": None, "ready": False}
    assert studio.call("studio_status")["checkers"]["horde3d"] == want


def test_check_call_explains_a_missing_kit_and_wrong_files(studio, tmp_path):
    assert "wasn't found" in studio.call("horde3d_check")["error"]
    (tmp_path / "game" / "art.blend").write_text("")
    assert "isn't a .glb" in studio.call("horde3d_check", {"model": "art.blend"})["error"]
    assert "isn't a .glb" in studio.call("horde3d_check", {"model": "missing.glb"})["error"]
    assert "unknown argument" in studio.call("horde3d_check", {"file": "x"})["error"]


# ---- finding the kit ------------------------------------------------------------------------------------------------
def test_finds_the_kit_from_the_setting_only_when_both_programs_are_there(tmp_path, monkeypatch):
    monkeypatch.setattr(horde3d, "default_root", lambda home=None: tmp_path / "none")
    for n in horde3d.ENV:
        monkeypatch.delenv(n, raising=False)
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / f"h3dcheck{EXE}").write_bytes(b"")
    monkeypatch.setenv("JARVIS_HORDE3D", str(kit))
    assert find_horde3d() is None
    (kit / f"ColladaConv{EXE}").write_bytes(b"")
    assert find_horde3d() == str(kit)


def test_check_says_when_horde3d_is_missing(tmp_path):
    with pytest.raises(Horde3DError, match="wasn't found"):
        Horde3DControl(None).check_model(make_glb(tmp_path / "c.glb"), tmp_path / "w")


def test_reads_the_last_report_line_after_engine_logs():
    assert horde3d._last_json("[h3d] Loading\n{\"ok\": true}\n") == {"ok": True}
    assert horde3d._last_json("[h3d] crashed") is None


# ---- the real engine ------------------------------------------------------------------------------------------------
def _h3dcheck(*args):
    env = dict(os.environ, LD_LIBRARY_PATH=KIT)
    r = subprocess.run([*horde3d.program(Path(KIT), "h3dcheck"), *args], capture_output=True, text=True,
                       timeout=120, env=env)
    return r.returncode, horde3d._last_json(r.stdout)


@needs_kit
def test_h3dcheck_refuses_missing_arguments():
    code, rep = _h3dcheck("--scene", "x.scene.xml")
    assert code == 2 and rep["ok"] is False and "--content" in rep["why"]


@needs_kit
def test_real_horde3d_draws_a_model_at_its_size(tmp_path):
    node = {"mesh": 0, "name": "Crate", "translation": [3, 0, 0], "scale": [1, 2, 0.5]}
    glb = make_glb(tmp_path / "crate.glb", nodes=[node])
    r = Horde3DControl(KIT, timeout_s=120).check_model(glb, tmp_path / "work")
    if r["no_gpu"]:
        pytest.skip(f"no OpenGL screen here: {r['why']}")
    assert r["ok"], r
    assert r["loaded"] and not r["errors"] and r["size_ok"] and r["expected_size"] == [2, 4, 1]
    assert r["coverage"] > 0.05 and r["brightness"] > 0.1 and r["triangles"] == 12
    shot = Path(r["screenshot"])
    assert shot.read_bytes()[2] == 2 and shot.stat().st_size == 18 + r["width"] * r["height"] * 3  # 24-bit TGA


@needs_kit
def test_real_horde3d_frames_the_whole_model_and_sees_its_colour(tmp_path):
    ctl = Horde3DControl(KIT, timeout_s=120)
    bright = ctl.check_model(make_glb(tmp_path / "orange.glb"), tmp_path / "w1")
    if bright["no_gpu"]:
        pytest.skip(f"no OpenGL screen here: {bright['why']}")
    dark = ctl.check_model(make_glb(tmp_path / "dark.glb", color=(0, 0, 0, 1)), tmp_path / "w2")
    assert 0.05 < bright["coverage"] < 0.6  # the whole crate is in view, with background around it
    assert dark["brightness"] < bright["brightness"] / 2  # the material's colour reaches the picture


@needs_kit
def test_real_horde3d_reports_a_scene_that_wont_load(tmp_path):
    code, rep = _h3dcheck("--content", str(tmp_path), "--scene", "models/nothere/x.scene.xml", "--out",
                          str(tmp_path / "x.tga"))
    if code == 2:
        pytest.skip(f"no OpenGL screen here: {rep and rep['why']}")
    assert code == 1 and rep["loaded"] is False and any("nothere" in w for w in rep["warnings"])


@needs_kit
def test_real_check_through_the_studio_keeps_the_screenshot(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_BOOKS_HOME", str(tmp_path / "data"))
    project = tmp_path / "game"
    box_glb(project / "assets" / "export" / "crate.glb", size=(1, 1, 1))
    (project / "project.godot").write_text("config_version=5\n")
    monkeypatch.setenv("JARVIS_GAME_PROJECT", str(project))
    monkeypatch.setenv("JARVIS_HORDE3D", KIT)
    s = StudioApps(home=tmp_path)
    r = s.call("horde3d_check", {"model": "assets/export/crate.glb"})
    if r.get("no_gpu"):
        pytest.skip(f"no OpenGL screen here: {r['why']}")
    assert r["ok"], r
    assert Path(r["screenshot"]).is_file() and Path(r["screenshot"]).is_relative_to(tmp_path / "data")
    assert s.call("horde3d_check")["ok"] and s.call("studio_status")["checkers"]["horde3d"]["ready"]


# ---- installing the kit ---------------------------------------------------------------------------------------------
def _kit_zip(tmp_path: Path, files: dict) -> tuple[Path, str]:
    import hashlib
    import zipfile
    z = tmp_path / "kit.zip"
    with zipfile.ZipFile(z, "w") as f:
        for name, data in files.items():
            f.writestr(name, data)
    return z, hashlib.sha256(z.read_bytes()).hexdigest()


GOOD_KIT = {f"h3dcheck{EXE}": "a", f"ColladaConv{EXE}": "b", "Content/shaders/model.shader": "c",
            "kit.json": json.dumps({"horde3d": "v2.1.0", "commit": "8c1e91f"})}


def test_install_checks_the_sha_and_replaces_the_old_kit(tmp_path):
    dest = tmp_path / "InsanePrimeStudio" / "horde3d"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old")
    z, sha = _kit_zip(tmp_path, GOOD_KIT)
    with pytest.raises(Horde3DError, match="doesn't match"):
        horde3d.install_kit(z, "0" * 64, dest)
    with pytest.raises(Horde3DError, match="SHA-256 is needed"):
        horde3d.install_kit(z, "", dest)
    assert (dest / "old.txt").is_file()  # a refused kit leaves the old one alone
    r = horde3d.install_kit(z, sha.upper(), dest)
    assert r == {"ok": True, "kit": str(dest), "horde3d": "v2.1.0", "commit": "8c1e91f"}
    assert not (dest / "old.txt").exists() and (dest / "Content/shaders/model.shader").read_text() == "c"
    assert not dest.with_name("horde3d.new").exists() and not dest.with_name("horde3d.old").exists()


@pytest.mark.parametrize("files, why", [({"Content/x": "1"}, "no h3dcheck or ColladaConv"),
                                        ({k: v for k, v in GOOD_KIT.items() if not k.startswith("Content/")},
                                         "no Content folder"),
                                        ({**GOOD_KIT, "../escape.txt": "x"}, "outside its folder")])
def test_install_refuses_kits_without_programs_or_with_escaping_paths(tmp_path, files, why):
    dest = tmp_path / "kit"
    z, sha = _kit_zip(tmp_path, files)
    with pytest.raises(Horde3DError, match=why):
        horde3d.install_kit(z, sha, dest)
    assert not dest.exists() and not (tmp_path / "escape.txt").exists()


def test_command_line_installs_and_checks(tmp_path, monkeypatch, capsys):
    from jarvis_books.studio_apps.__main__ import main
    monkeypatch.setattr(horde3d, "default_root", lambda home=None: tmp_path / "kit")
    for n in horde3d.ENV:
        monkeypatch.delenv(n, raising=False)
    z, sha = _kit_zip(tmp_path, GOOD_KIT)
    assert main(["horde3d_install", json.dumps({"zip": str(z), "sha256": sha})]) == 0
    assert json.loads(capsys.readouterr().out)["kit"] == str(tmp_path / "kit")
    (tmp_path / "kit" / f"h3dcheck{EXE}").unlink()
    assert main(["horde3d_check"]) == 1
    assert "wasn't found" in json.loads(capsys.readouterr().out)["error"]


# ---- review fixes: bounded reads, mirrored and stretched models, odd names, folders --------------------------------
def test_refuses_accessors_whose_elements_overlap_or_are_too_many(tmp_path):
    def overlap(g):
        g["bufferViews"][0]["byteStride"] = 4
    with pytest.raises(Horde3DError, match="bad stride"):
        read_glb(make_glb(tmp_path / "o.glb", json_patch=overlap))

    def huge(g):
        g["accessors"][0]["count"] = horde3d.MAX_ELEMENTS + 1
    with pytest.raises(Horde3DError, match="too many elements"):
        read_glb(make_glb(tmp_path / "h.glb", json_patch=huge))


def _outward(m) -> bool:
    for t in range(0, len(m.indices), 3):
        a, b, c = (m.positions[i] for i in m.indices[t:t + 3])
        u, v = [b[k] - a[k] for k in range(3)], [c[k] - a[k] for k in range(3)]
        n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        if sum(n[k] * (a[k] + b[k] + c[k]) for k in range(3)) <= 0:
            return False
    return True


@pytest.mark.parametrize("scale", [(1, 1, 1), (-1, 1, 1), (2, -3, 0.5)])
def test_mirrored_models_keep_their_faces_pointing_out(tmp_path, scale):
    (m,) = read_glb(make_glb(tmp_path / "m.glb", nodes=[{"mesh": 0, "name": "Crate", "scale": list(scale)}]))
    assert _outward(m)


def test_stretched_models_keep_normals_at_right_angles():
    nm = horde3d._normal_matrix([[2, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])
    n = [sum(nm[r][c] * v for c, v in enumerate((1, 1, 0))) for r in range(3)]
    assert n[0] / n[1] == pytest.approx(0.5) and n[2] == 0  # the plane x + y = 0 becomes x/2 + y = 0
    mirrored = horde3d._normal_matrix([[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])
    assert [mirrored[r][r] for r in range(3)] == [-1, 1, 1]


def test_names_with_quotes_still_make_valid_collada(tmp_path):
    meshes = read_glb(make_glb(tmp_path / "q.glb", nodes=[{"mesh": 0, "name": 'Big "Crate" <1> & co'}]))
    root = ET.parse(write_dae(meshes, tmp_path / "q.dae")).getroot()
    geo = root.find(".//{http://www.collada.org/2005/11/COLLADASchema}geometry")
    assert geo.get("name") == 'Big "Crate" <1> & co'


def test_textures_and_transparency_are_marked_as_not_checked(tmp_path):
    def textured(g):
        g["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
        g["materials"][0]["alphaMode"] = "MASK"
    (m,) = read_glb(make_glb(tmp_path / "t.glb", json_patch=textured))
    assert m.unchecked == ["texture", "transparency"]
    (plain,) = read_glb(make_glb(tmp_path / "p.glb"))
    assert plain.unchecked == []


def test_a_relative_kit_path_still_works_from_the_scratch_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert Horde3DControl("kit").root == tmp_path / "kit"


def test_each_model_gets_its_own_check_folder(tmp_path):
    a, b = tmp_path / "a" / "crate.glb", tmp_path / "b" / "crate.glb"
    names = {horde3d.check_folder(a), horde3d.check_folder(b), horde3d.check_folder(tmp_path / "selftest.glb"),
             horde3d.check_folder(None)}
    assert len(names) == 4 and horde3d.check_folder(a) == horde3d.check_folder(a)
    assert horde3d.check_folder(a).startswith("crate-")


@needs_kit
@pytest.mark.parametrize("gl, glsl, fell_back", [("3.3", "330", False), ("4.3", "130", True)])
def test_real_horde3d_falls_back_to_opengl2(tmp_path, monkeypatch, gl, glsl, fell_back):
    """3.3: no OpenGL 4 window at all. 4.3 with old GLSL: the window opens but Horde3D's OpenGL 4 start-up fails,
    so it is released and started again on OpenGL 2."""
    if not sys.platform.startswith("linux"):
        pytest.skip("Mesa (Linux) can pretend to be an older OpenGL driver; other drivers can't")
    monkeypatch.setenv("MESA_GL_VERSION_OVERRIDE", gl)
    monkeypatch.setenv("MESA_GLSL_VERSION_OVERRIDE", glsl)
    r = Horde3DControl(KIT, timeout_s=120).check_model(make_glb(tmp_path / "c.glb"), tmp_path / "work")
    if r["no_gpu"]:
        pytest.skip(r["why"])
    assert r["device"] == "OpenGL2" and r["ok"] and r["errors"] == [], r
    assert any("OpenGL 4 didn't start" in w for w in r["warnings"]) == fell_back


@needs_kit
def test_real_check_warns_that_textures_are_not_checked(tmp_path):
    def textured(g):
        g["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    r = Horde3DControl(KIT, timeout_s=120).check_model(make_glb(tmp_path / "t.glb", json_patch=textured),
                                                       tmp_path / "work")
    if r["no_gpu"]:
        pytest.skip(r["why"])
    assert r["ok"] and any("texture aren't checked" in w for w in r["warnings"])


# ---- Jarvis's Game Tests (UQIE app adapters) -------------------------------------------------------------------------
def test_game_tests_block_horde3d_when_the_kit_is_missing(tmp_path, monkeypatch):
    from jarvis_books.quality.apps import Adapters
    for n in horde3d.ENV:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # a kit really installed on this Windows computer
    c = Adapters(home=tmp_path, workdir=tmp_path / "w").integration("horde3d")
    assert c.state == "BLOCKED" and "isn't installed" in c.actual


def test_game_tests_block_horde3d_without_a_screen(tmp_path, monkeypatch):
    from jarvis_books.quality.apps import Adapters
    monkeypatch.setattr(Horde3DControl, "self_test", lambda self, work: {"ok": False, "no_gpu": True,
                                                                         "why": "no OpenGL 2 context"})
    kit = tmp_path / "kit"
    kit.mkdir()
    for n in ("h3dcheck", "ColladaConv"):
        (kit / f"{n}{EXE}").write_text("")
    monkeypatch.setenv("JARVIS_HORDE3D", str(kit))
    c = Adapters(home=tmp_path, workdir=tmp_path / "w").integration("horde3d")
    assert c.state == "BLOCKED" and "OpenGL 2 screen" in c.actual


def test_game_tests_fail_a_horde3d_check_that_goes_wrong(tmp_path, monkeypatch):
    from jarvis_books.quality.apps import Adapters
    monkeypatch.setattr(Horde3DControl, "self_test", lambda self, work: {
        "ok": False, "no_gpu": False, "why": "the picture is black: lighting or materials are broken",
        "errors": ["shader failed"]})
    kit = tmp_path / "kit"
    kit.mkdir()
    for n in ("h3dcheck", "ColladaConv"):
        (kit / f"{n}{EXE}").write_text("")
    monkeypatch.setenv("JARVIS_HORDE3D", str(kit))
    c = Adapters(home=tmp_path, workdir=tmp_path / "w").integration("horde3d")
    assert c.state == "FAILED" and "black" in c.actual and "shader failed" in c.actual


@needs_kit
def test_real_game_test_draws_the_box_with_horde3d(tmp_path):
    from jarvis_books.quality.apps import Adapters
    c = Adapters(workdir=tmp_path).integration("horde3d")
    if c.state == "BLOCKED":
        pytest.skip(c.actual)
    assert c.state == "PASSED", c.actual
    assert c.measurements["size_m"] == [2, 4, 1] and c.measurements["coverage"] > 0.05


# ---- review fixes: sparse accessors, strips and fans, broken kit.json ----------------------------------------------
def _raw_glb(path: Path, prims: list, accs: list, views: list, blob: bytes) -> Path:
    blob += b"\0" * (-len(blob) % 4)
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": "M"}],
            "meshes": [{"primitives": prims}], "buffers": [{"byteLength": len(blob)}], "bufferViews": views,
            "accessors": accs}
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                     + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


QUAD = [(0, 0, 0), (1, 0, 0), (0, 2, 0), (1, 2, 0)]


def test_sparse_positions_are_applied_with_and_without_a_base_buffer(tmp_path):
    base = b"".join(struct.pack("<3f", *p) for p in QUAD)
    ids, vals = struct.pack("<2H", 1, 3), struct.pack("<6f", 5, 0, 0, 5, 2, 0)
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": 48}, {"buffer": 0, "byteOffset": 48, "byteLength": 4},
             {"buffer": 0, "byteOffset": 52, "byteLength": 24}]
    sparse = {"count": 2, "indices": {"bufferView": 1, "componentType": 5123}, "values": {"bufferView": 2}}
    acc = {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3", "sparse": sparse}
    m, = read_glb(_raw_glb(tmp_path / "s.glb", [{"attributes": {"POSITION": 0}, "mode": 5}], [acc], views,
                           base + ids + vals))
    assert bounds([m])[1] == pytest.approx((5, 2, 0))  # the overridden corners move the model to x = 5
    zero = {k: v for k, v in acc.items() if k != "bufferView"}
    m, = read_glb(_raw_glb(tmp_path / "z.glb", [{"attributes": {"POSITION": 0}, "mode": 5}], [zero], views,
                           base + ids + vals))
    assert bounds([m]) == (pytest.approx((0, 0, 0)), pytest.approx((5, 2, 0)))
    bad = dict(acc, sparse=dict(sparse, count=9))
    with pytest.raises(Horde3DError, match="sparse"):
        read_glb(_raw_glb(tmp_path / "b.glb", [{"attributes": {"POSITION": 0}}], [bad], views, base + ids + vals))


@pytest.mark.parametrize("mode, tris", [(5, [0, 1, 2, 1, 3, 2]), (6, [1, 2, 0, 2, 3, 0])])
def test_triangle_strips_and_fans_are_drawn_too(tmp_path, mode, tris):
    pos = b"".join(struct.pack("<3f", *p) for p in QUAD)
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": 48}]
    accs = [{"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3"}]
    prims = [{"attributes": {"POSITION": 0}, "mode": mode}, {"attributes": {"POSITION": 0}, "mode": 1}]
    meshes = read_glb(_raw_glb(tmp_path / "q.glb", prims, accs, views, pos))
    assert len(meshes) == 1 and len(meshes[0].indices) == 6  # lines (mode 1) still aren't triangles
    corners = [tuple(meshes[0].positions[i]) for i in meshes[0].indices]
    assert corners == [QUAD[i] for i in tris]
    assert horde3d._triangle_list([0, 1, 1, 2, 3], 5) == [1, 2, 3]  # degenerate strip joins are dropped


def test_a_kit_with_a_broken_kit_json_keeps_the_old_kit(tmp_path):
    dest = tmp_path / "horde3d"
    dest.mkdir()
    (dest / "old.txt").write_text("old")
    z, sha = _kit_zip(tmp_path, {**GOOD_KIT, "kit.json": "{broken"})
    with pytest.raises(Horde3DError, match="kit.json is broken"):
        horde3d.install_kit(z, sha, dest)
    assert (dest / "old.txt").is_file() and not dest.with_name("horde3d.new").exists()


def test_sparse_values_past_their_buffer_view_are_refused(tmp_path):
    base = b"".join(struct.pack("<3f", *p) for p in QUAD)
    ids, vals = struct.pack("<2H", 1, 3), struct.pack("<6f", 5, 0, 0, 5, 2, 0)
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": 48}, {"buffer": 0, "byteOffset": 48, "byteLength": 4},
             {"buffer": 0, "byteOffset": 52, "byteLength": 12}]  # room for one value, not two
    sparse = {"count": 2, "indices": {"bufferView": 1, "componentType": 5123}, "values": {"bufferView": 2}}
    acc = {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3", "sparse": sparse}
    with pytest.raises(Horde3DError, match="runs past the end"):
        read_glb(_raw_glb(tmp_path / "s.glb", [{"attributes": {"POSITION": 0}, "mode": 5}], [acc], views,
                          base + ids + vals))


def test_compressed_models_are_refused_instead_of_drawn_flat(tmp_path):
    def draco(g):
        g["extensionsRequired"] = g["extensionsUsed"] = ["KHR_draco_mesh_compression"]
    with pytest.raises(Horde3DError, match="KHR_draco_mesh_compression.*without mesh compression"):
        read_glb(make_glb(tmp_path / "d.glb", json_patch=draco))
    assert read_glb(make_glb(tmp_path / "t.glb", json_patch=lambda g: g.update(
        extensionsRequired=["KHR_texture_transform", "KHR_mesh_quantization"])))  # integer vertices are read
    (m,) = read_glb(make_glb(tmp_path / "u.glb", json_patch=lambda g: g.update(
        extensionsRequired=["KHR_materials_unlit", "KHR_texture_basisu"])))  # looks only: geometry still checked
    assert len(m.indices) == 36 and {"KHR_materials_unlit", "KHR_texture_basisu"} <= set(m.unchecked)


def test_quantized_skinned_models_use_their_bind_pose(tmp_path):
    """KHR_mesh_quantization: a skinned mesh dequantizes through its inverse bind matrices, not its node."""
    pb = b"".join(struct.pack("<3h", *(100 * c for c in p)) for p in CUBE)
    pb += b"\0" * (-len(pb) % 4)
    ib = struct.pack(f"<{len(TRIS)}H", *TRIS)
    jb = struct.pack("<4B", 0, 0, 0, 0) * 8
    wb = struct.pack("<4f", 1, 0, 0, 0) * 8
    ibm = struct.pack("<16f", 0.01, 0, 0, 0, 0, 0.02, 0, 0, 0, 0, 0.01, 0, 0, 0, 0, 1)  # column-major
    parts, views, off = [pb, ib, jb, wb, ibm], [], 0
    for b in parts:
        views.append({"buffer": 0, "byteOffset": off, "byteLength": len(b)})
        off += len(b)
    blob = b"".join(parts)
    accs = [{"bufferView": 0, "componentType": 5122, "count": 8, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": len(TRIS), "type": "SCALAR"},
            {"bufferView": 2, "componentType": 5121, "count": 8, "type": "VEC4"},
            {"bufferView": 3, "componentType": 5126, "count": 8, "type": "VEC4"},
            {"bufferView": 4, "componentType": 5126, "count": 1, "type": "MAT4"}]
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0, 1]}],
            "extensionsUsed": ["KHR_mesh_quantization"], "extensionsRequired": ["KHR_mesh_quantization"],
            "nodes": [{"mesh": 0, "skin": 0, "scale": [50, 50, 50]}, {"name": "Root", "translation": [0, 3, 0]}],
            "skins": [{"joints": [1], "inverseBindMatrices": 4}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "JOINTS_0": 2, "WEIGHTS_0": 3}, "indices": 1}]}],
            "buffers": [{"byteLength": len(blob)}], "bufferViews": views, "accessors": accs}
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    p = tmp_path / "skinned.glb"
    p.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                  + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    (m,) = read_glb(p)
    xs, ys, zs = zip(*m.positions)
    assert tuple(round(v, 6) for v in (min(xs), max(xs), min(zs), max(zs))) == (-1, 1, -1, 1)  # 100 * 0.01, the node's scale of 50 is ignored
    assert (round(min(ys), 6), round(max(ys), 6)) == (1, 5)  # 100 * 0.02 around the joint at y = 3
    gltf["skins"][0]["joints"] = [7]
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    p.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                  + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    with pytest.raises(Horde3DError, match="skin 0 is broken"):
        read_glb(p)


def _skinned_glb(path: Path, joints: list, ibms: list, sets: list, nodes: list) -> Path:
    """A float cube skinned to `joints`; `sets` is one (joints, weights) VEC4 pair per JOINTS_n/WEIGHTS_n, per vertex."""
    pb = b"".join(struct.pack("<3f", *p) for p in CUBE)
    ib = struct.pack(f"<{len(TRIS)}H", *TRIS)
    parts = [pb, ib, b"".join(struct.pack("<16f", *m) for m in ibms)]
    accs = [{"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": len(TRIS), "type": "SCALAR"},
            {"bufferView": 2, "componentType": 5126, "count": len(ibms), "type": "MAT4"}]
    attrs = {"POSITION": 0}
    for n, (j, w) in enumerate(sets):
        parts += [b"".join(struct.pack("<4B", *v) for v in j), b"".join(struct.pack("<4f", *v) for v in w)]
        accs += [{"bufferView": len(parts) - 2, "componentType": 5121, "count": 8, "type": "VEC4"},
                 {"bufferView": len(parts) - 1, "componentType": 5126, "count": 8, "type": "VEC4"}]
        attrs[f"JOINTS_{n}"], attrs[f"WEIGHTS_{n}"] = len(accs) - 2, len(accs) - 1
    views, off = [], 0
    for b in parts:
        views.append({"buffer": 0, "byteOffset": off, "byteLength": len(b)})
        off += len(b)
    blob = b"".join(parts)
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": list(range(len(nodes)))}], "nodes": nodes,
            "skins": [{"joints": joints, "inverseBindMatrices": 2}],
            "meshes": [{"primitives": [{"attributes": attrs, "indices": 1}]}],
            "buffers": [{"byteLength": len(blob)}], "bufferViews": views, "accessors": accs}
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                     + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


IDENT16 = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def test_more_than_four_joint_influences_are_all_used(tmp_path):
    joints = list(range(1, 6))
    nodes = [{"mesh": 0, "skin": 0}] + [{"translation": [0, 0, 0]}] * 4 + [{"translation": [5, 0, 0]}]
    sets = [([(0, 1, 2, 3)] * 8, [(0.1, 0.1, 0.1, 0.1)] * 8), ([(4, 0, 0, 0)] * 8, [(0.6, 0, 0, 0)] * 8)]
    (m,) = read_glb(_skinned_glb(tmp_path / "five.glb", joints, [IDENT16] * 5, sets, nodes))
    xs = [p[0] for p in m.positions]
    assert (round(min(xs), 6), round(max(xs), 6)) == (2, 4)  # 0.6 of the way to the joint at x = 5


def test_only_triangles_moved_by_a_mirrored_joint_are_turned(tmp_path):
    mirror = (-1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    nodes = [{"mesh": 0, "skin": 0}, {}, {}]
    side = [1 if p[0] < 0 else 0 for p in CUBE]  # the first corner (x = -1) follows the mirrored joint, x = +1 the plain one
    sets = [([(j, 0, 0, 0) for j in side], [(1, 0, 0, 0)] * 8)]
    (m,) = read_glb(_skinned_glb(tmp_path / "mirror.glb", [1, 2], [IDENT16, mirror], sets, nodes))
    (plain,) = read_glb(make_glb(tmp_path / "plain.glb", nodes=[{"mesh": 0}]))
    for t in range(0, 36, 3):
        corners = TRIS[t:t + 3]
        tri, ref = m.positions[t:t + 3], plain.positions[t:t + 3]
        if all(CUBE[i][0] > 0 for i in corners):  # untouched by the mirror: same winding as the plain cube
            assert tri == ref
        elif all(CUBE[i][0] < 0 for i in corners):  # mirrored: turned back so it still faces out
            assert tri == [(-x, y, z) for x, y, z in (ref[0], ref[2], ref[1])]


def test_a_triangle_whose_joints_disagree_is_turned_only_if_its_face_really_flips():
    flip_x = [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    same = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    raw = [(0, 0, 0), (0, 1, 0), (1, 0, 0)]
    mats = [flip_x, flip_x, same]  # two corners on the mirror plane: nothing moves, the face still points the same way
    assert not horde3d._turned(raw, raw, mats, [True, True, False], [0, 1, 2])
    moved = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]  # corners swapped: the face now points the other way
    assert horde3d._turned(raw, moved, [flip_x, same, same], [True, False, False], [0, 1, 2])
    wide_flip = [[50, 0, 0, 0], [0, 50, 0, 0], [0, 0, -1, 0], [0, 0, 0, 1]]  # a scaled mirror still counts as one corner
    assert not horde3d._turned(raw, raw, [same, same, wide_flip], [False, False, True], [0, 1, 2])
    assert horde3d._turned(raw, raw, [flip_x] * 3, [True] * 3, [0, 1, 2])
    assert not horde3d._turned(raw, raw, [same] * 3, [False] * 3, [0, 1, 2])



def _keyed_glb(path: Path, accs: list, views: list, blob: bytes, mesh_weights=None, node_weights=None) -> Path:
    blob += b"\0" * (-len(blob) % 4)
    mesh = {"primitives": [{"attributes": {"POSITION": 0}, "mode": 5, "targets": [{"POSITION": 1}]}]}
    node = {"mesh": 0, "name": "M"}
    if mesh_weights is not None:
        mesh["weights"] = mesh_weights
    if node_weights is not None:
        node["weights"] = node_weights
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [node], "meshes": [mesh],
            "buffers": [{"byteLength": len(blob)}], "bufferViews": views, "accessors": accs}
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                     + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


def test_shape_keys_are_drawn_and_measured_at_their_default_weights(tmp_path):
    """Morph targets (Blender shape keys) at the mesh's weights, or the node's when it has its own."""
    blob = b"".join(struct.pack("<3f", *p) for p in QUAD)
    blob += b"".join(struct.pack("<3f", 0, 4 * (p[1] > 0), 0) for p in QUAD)  # the top corners go up by 4
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": 48}, {"buffer": 0, "byteOffset": 48, "byteLength": 48}]
    accs = [{"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5126, "count": 4, "type": "VEC3"}]

    def top(**weights):
        (m,) = read_glb(_keyed_glb(tmp_path / "k.glb", accs, views, blob, **weights))
        return round(bounds([m])[1][1], 6)

    assert top() == 2  # no weights: the plain shape
    assert top(mesh_weights=[0.5]) == 4  # half the shape key: 2 + 0.5 * 4
    assert top(mesh_weights=[0.5], node_weights=[1.0]) == 6  # the node's weights win over the mesh's
    with pytest.raises(Horde3DError, match="shape key"):
        read_glb(_keyed_glb(tmp_path / "s.glb", [accs[0], dict(accs[1], count=2)], views, blob, mesh_weights=[1.0]))


# ---- h3dkit: the kit's programs inside Python (Smart App Control) --------------------------------------------------
RUNNER = Path(horde3d.__file__).with_name("horde3d_run.py")


def test_a_kit_with_h3dkit_runs_its_programs_inside_python(tmp_path):
    (tmp_path / f"h3dcheck{EXE}").write_text("x")
    assert horde3d.program(tmp_path, "h3dcheck") == [str(tmp_path / f"h3dcheck{EXE}")]
    (tmp_path / horde3d.LIB).write_text("x")
    assert horde3d.program(tmp_path, "ColladaConv") == [horde3d.python_exe(), str(RUNNER), str(tmp_path),
                                                        "ColladaConv"]


@pytest.mark.parametrize("build", ["win-arm64", "linux-aarch64", "win32"])
def test_a_python_that_cannot_load_the_x64_library_runs_the_programs(tmp_path, monkeypatch, build):
    (tmp_path / horde3d.LIB).write_text("x")
    monkeypatch.setattr(horde3d.sysconfig, "get_platform", lambda: build)
    assert horde3d.program(tmp_path, "h3dcheck") == [str(tmp_path / f"h3dcheck{EXE}")]


def test_a_32_bit_python_on_an_x64_build_runs_the_programs(tmp_path, monkeypatch):
    (tmp_path / horde3d.LIB).write_text("x")
    monkeypatch.setattr(horde3d.sysconfig, "get_platform", lambda: "linux-x86_64")
    monkeypatch.setattr(horde3d.struct, "calcsize", lambda fmt: 4)
    assert horde3d.program(tmp_path, "h3dcheck") == [str(tmp_path / f"h3dcheck{EXE}")]


def test_pythonw_hands_the_kit_to_its_console_python(tmp_path, monkeypatch):
    (tmp_path / "python.exe").write_text("x")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pythonw.exe"))
    assert horde3d.python_exe() == str(tmp_path / "python.exe")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python3"))
    assert horde3d.python_exe() == str(tmp_path / "python3")


def test_the_runner_refuses_other_programs_and_says_when_h3dkit_is_missing(tmp_path):
    r = subprocess.run([sys.executable, str(RUNNER), str(tmp_path), "cmd"], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 2 and "usage" in r.stderr
    r = subprocess.run([sys.executable, str(RUNNER), str(tmp_path), "h3dcheck"], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 3 and horde3d.LIB in r.stderr


needs_lib = pytest.mark.skipif(not KIT or not (Path(KIT) / horde3d.LIB).is_file(),
                               reason="the Horde3D kit here has no h3dkit")


@needs_lib
def test_real_h3dkit_and_the_programs_draw_the_same_model(tmp_path):
    import shutil
    programs = tmp_path / "programs"
    shutil.copytree(KIT, programs)
    (programs / horde3d.LIB).unlink()
    glb = make_glb(tmp_path / "crate.glb", nodes=[{"mesh": 0, "name": "Crate", "scale": [1, 2, 0.5]}])
    lib = Horde3DControl(KIT, timeout_s=120).check_model(glb, tmp_path / "lib")
    if lib["no_gpu"]:
        pytest.skip(f"no OpenGL screen here: {lib['why']}")
    try:
        exe = Horde3DControl(str(programs), timeout_s=120).check_model(glb, tmp_path / "exe")
    except OSError as e:
        if getattr(e, "winerror", None) == 4551:
            pytest.skip("Windows Smart App Control blocks the kit's programs here (h3dkit is why it has one)")
        raise
    assert lib["ok"] and exe["ok"], (lib, exe)
    for k in ("size", "coverage", "brightness", "device", "loaded"):
        assert lib[k] == exe[k], k
    geo = [(tmp_path / w / "models" / "crate" / "crate.geo").read_bytes() for w in ("lib", "exe")]
    assert geo[0][:4] == b"H3DG" and len(geo[0]) == len(geo[1])  # same vertices and triangles


@needs_lib
def test_real_h3dkit_passes_the_program_exit_code_and_report(tmp_path):
    r = subprocess.run([sys.executable, str(RUNNER), KIT, "h3dcheck", "--scene", "x.scene.xml"],
                       capture_output=True, text=True, timeout=120)
    rep = horde3d._last_json(r.stdout)
    assert r.returncode == 2 and rep["ok"] is False and "--content" in rep["why"]
