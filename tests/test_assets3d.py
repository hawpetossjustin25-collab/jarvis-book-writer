"""The free picture and 3D model maker: pinned, checked install; pictures, models and land through the worker in the
kit's own Python; the studio calls Zubzero Studio uses; and, where the real tools are here, real pictures and
models that Godot 4.8 imports."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import zipfile
from pathlib import Path

import pytest

from jarvis_books.assets3d import pins
from jarvis_books.assets3d.kit import AI_LOG, KINDS, WORKER, AssetError, AssetKit, ai_made
from jarvis_books.assistant.permissions import CHANGE, READ, SYSTEM, level_of
from jarvis_books.assistant.studio_app_tools import STUDIO_DECLARATIONS
from jarvis_books.openclaw.games import STAGES
from jarvis_books.studio_apps import CALLS, StudioApps
from jarvis_books.studio_apps.api import GAME_CALLS, slug
from jarvis_books.studio_apps.locate import find_app
from jarvis_books.studio_apps.proc import cancelling
from jarvis_books.writer.pipeline import Cancelled

ASSET_CALLS = ("image_make", "model_from_image", "asset_make", "terrain_make")
# real tools for the slow tests: SDXS's folder (diffusers layout), TripoSR (src/ + weights/) and the kit's Python
REAL_SDXS = os.environ.get("JARVIS_TEST_SDXS", "")
REAL_TSR, REAL_PY = os.environ.get("JARVIS_TEST_TRIPOSR", ""), os.environ.get("JARVIS_ASSETS_PYTHON", "")
needs_sd = pytest.mark.skipif(not (Path(REAL_PY).is_file() and Path(REAL_SDXS, "model_index.json").is_file()),
                              reason="SDXS and the kit's Python aren't here (JARVIS_TEST_SDXS, JARVIS_ASSETS_PYTHON)")
needs_py = pytest.mark.skipif(not Path(REAL_PY).is_file(), reason="the asset Python isn't here (JARVIS_ASSETS_PYTHON)")
needs_tsr = pytest.mark.skipif(not (Path(REAL_PY).is_file() and Path(REAL_TSR, "weights", "model.ckpt").is_file()),
                               reason="TripoSR isn't here (JARVIS_TEST_TRIPOSR, JARVIS_ASSETS_PYTHON)")
GODOT = find_app("godot")


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _pin(name: str, data: bytes) -> pins.Pin:
    return pins.Pin(name, f"https://example.test/{name}", hashlib.sha256(data).hexdigest(), len(data), "MIT")


@pytest.fixture
def downloads(monkeypatch):
    """Small stand-ins for every pinned download, with their real SHA-256s, served by a fake fetch."""
    top = f"TripoSR-{pins.TRIPOSR_COMMIT}/"
    files = {
        "unet": b"weights" * 10, "index": b'{"_class_name": "StableDiffusionPipeline"}',
        "tsr": _zip({top + "tsr/system.py": "class TSR: pass\n", top + "LICENSE": "MIT", top + "run.py": "x",
                     top + "examples/big.png": "x"}),
        "ckpt": b"ckpt" * 5, "yaml": b"cond_image_size: 512\n", "dino": b"{}", "esr": b"esrgan" * 3,
    }
    monkeypatch.setattr(pins, "SDXS_FILES", (_pin("unet/diffusion_pytorch_model.safetensors", files["unet"]),
                                             _pin("model_index.json", files["index"])))
    monkeypatch.setattr(pins, "TRIPOSR_CODE", _pin("triposr.zip", files["tsr"]))
    monkeypatch.setattr(pins, "TRIPOSR_WEIGHTS", (_pin("model.ckpt", files["ckpt"]), _pin("config.yaml", files["yaml"])))
    monkeypatch.setattr(pins, "DINO_CONFIG", _pin("dino-vitb16.json", files["dino"]))
    monkeypatch.setattr(pins, "UPSCALER", _pin("realesr-general-x4v3.pth", files["esr"]))
    monkeypatch.delenv("JARVIS_ASSETS_PYTHON", raising=False)
    by_url = {p.url: data for p, data in [(pins.SDXS_FILES[0], files["unet"]), (pins.SDXS_FILES[1], files["index"]),
                                          (pins.TRIPOSR_CODE, files["tsr"]), (pins.TRIPOSR_WEIGHTS[0], files["ckpt"]),
                                          (pins.TRIPOSR_WEIGHTS[1], files["yaml"]), (pins.DINO_CONFIG, files["dino"]),
                                          (pins.UPSCALER, files["esr"])]}
    fetched = []

    def fetch(url, dest, tick):
        fetched.append(url)
        data = by_url[url]
        Path(dest).write_bytes(data)
        tick(len(data))
        return hashlib.sha256(data).hexdigest()
    return fetch, fetched


def pip_runner(calls, windows=sys.platform.startswith("win")):
    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1:3] == ["-m", "venv"]:
            py = Path(cmd[3]) / ("Scripts/python.exe" if windows else "bin/python")
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
            (py.parent / "pip-ok").write_text("")
        elif cmd[1:3] == ["-m", "pip"] and not (Path(cmd[0]).parent / "pip-ok").exists():
            return subprocess.CompletedProcess(cmd, 1, "", "No module named pip")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return run


@pytest.mark.parametrize("windows", [True, False])
def test_install_downloads_checks_unpacks_and_builds_triposrs_python(tmp_path, downloads, windows):
    fetch, fetched = downloads
    calls, said = [], []
    kit = AssetKit(tmp_path, runner=pip_runner(calls, windows), fetch=fetch, windows=windows)
    assert kit.status()["pictures"].startswith("not installed")
    for old in ("sd/sd-cli.exe", "models/sdxs.safetensors"):  # the first kit's picture maker, blocked by Windows
        (kit.root / old).parent.mkdir(parents=True, exist_ok=True)
        (kit.root / old).write_bytes(b"old")
    out = kit.install(lambda f, t: said.append(t))
    assert out["installed"] and kit.images_ready() and kit.models_ready()
    assert (kit.sdxs / "unet" / "diffusion_pytorch_model.safetensors").is_file() and (kit.sdxs / "model_index.json").is_file()
    assert not (kit.root / "sd").exists() and not (kit.root / "models").exists()
    assert sorted(p.name for p in kit.triposr_src.rglob("*") if p.is_file()) == ["LICENSE", "system.py"]
    marker = json.loads((kit.root / "installed.json").read_text())
    assert not (kit.root / "downloads").exists() and marker["sdxs"] == pins.SDXS_REVISION and "sd" not in marker
    pip = [c for c in calls if "pip" in c]
    assert pip[0][-3:] == ["--index-url", pins.TORCH_INDEX, pins.TORCH]
    assert pip[1][-len(pins.VENV_PACKAGES):] == list(pins.VENV_PACKAGES)
    assert all(isinstance(c, list) for c in calls) and "Pictures and 3D models are ready" in said[-1]
    assert len(fetched) == 7 and kit.detail_ready() and kit.ready() and kit.upscaler.read_bytes() == b"esrgan" * 3
    assert marker["upscaler"] == pins.UPSCALER.sha256 and marker["packages"] == list(pins.VENV_PACKAGES)
    kit.install()  # files already there with the right SHA-256 are kept, only the unpacked archives come again
    assert fetched.count(pins.SDXS_FILES[0].url) == 1 and fetched.count(pins.TRIPOSR_WEIGHTS[0].url) == 1


def test_a_download_that_doesnt_match_its_pin_is_thrown_away(tmp_path, downloads):
    fetch, _ = downloads

    def tampered(url, dest, tick):
        digest = fetch(url, dest, tick)
        if url == pins.SDXS_FILES[0].url:
            Path(dest).write_bytes(b"something else")
            return hashlib.sha256(b"something else").hexdigest()
        return digest
    kit = AssetKit(tmp_path, runner=pip_runner([]), fetch=tampered)
    with pytest.raises(AssetError, match="didn't match its pinned SHA-256"):
        kit.install()
    assert not (kit.sdxs / pins.SDXS_FILES[0].name).exists() and not list(kit.root.rglob("*.part"))
    assert not kit.images_ready()


def test_an_archive_with_a_file_outside_its_folder_is_refused(tmp_path, downloads, monkeypatch):
    fetch, _ = downloads
    evil = _zip({"../../evil.txt": b"x", f"TripoSR-{pins.TRIPOSR_COMMIT}/tsr/system.py": b"x"})
    monkeypatch.setattr(pins, "TRIPOSR_CODE", _pin("triposr.zip", evil))
    serve = lambda url, dest, tick: (fetch(url, dest, tick) if url != pins.TRIPOSR_CODE.url else
                                     (Path(dest).write_bytes(evil), hashlib.sha256(evil).hexdigest())[1])
    with pytest.raises(AssetError, match="outside its folder"):
        AssetKit(tmp_path / "home", runner=pip_runner([]), fetch=serve).install()
    assert not (tmp_path / "evil.txt").exists()


def test_an_install_stopped_while_installing_packages_isnt_ready(tmp_path, downloads):
    fetch, _ = downloads
    calls = []
    good = pip_runner(calls)

    def pip_fails(cmd, **kw):
        if "transformers==4.46.3" in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "network went away")
        return good(cmd, **kw)
    kit = AssetKit(tmp_path, runner=pip_fails, fetch=fetch)
    with pytest.raises(AssetError, match="installing the kit's packages failed"):
        kit.install()
    assert kit.venv_python.is_file() and not kit.images_ready() and not kit.models_ready()
    assert kit.status()["3d_models"].startswith("not installed") and kit.status()["pictures"].startswith("not installed")
    AssetKit(tmp_path, runner=good, fetch=fetch).install()
    assert kit.images_ready() and kit.models_ready()


def test_stopping_the_install_stops_the_download_at_once(tmp_path, downloads):
    fetch, fetched = downloads
    stop = threading.Event()

    def big(url, dest, tick):
        fetched.append(url)
        Path(dest).write_bytes(b"part")
        for _ in range(1000):
            if url == pins.SDXS_FILES[0].url:
                stop.set()  # Justin presses Stop while the picture model downloads
            tick(1 << 20)
        raise AssertionError("the download went on after Stop")
    kit = AssetKit(tmp_path, runner=pip_runner([]), fetch=lambda u, d, t: fetch(u, d, t) if u != pins.SDXS_FILES[0].url
                   else big(u, d, t))
    with cancelling(stop), pytest.raises(Cancelled, match="diffusion_pytorch_model"):
        kit.install()
    assert fetched == [pins.SDXS_FILES[0].url]
    assert not list(kit.root.rglob("*.part")) and not (kit.sdxs / pins.SDXS_FILES[0].name).exists()


def test_a_game_build_waits_for_justins_install_and_doesnt_install_twice(tmp_path, downloads):
    fetch, fetched = downloads
    started, go = threading.Event(), threading.Event()

    def slow(url, dest, tick):
        started.set()
        go.wait(10)
        return fetch(url, dest, tick)
    first = AssetKit(tmp_path, runner=pip_runner([]), fetch=slow)
    manual = threading.Thread(target=first.install)
    manual.start()
    started.wait(10)
    second = AssetKit(tmp_path, runner=pip_runner([]), fetch=fetch)
    out = {}
    game = threading.Thread(target=lambda: out.update(second.install(missing_only=True)))
    game.start()
    game.join(0.5)
    assert game.is_alive() and fetched == []  # waiting, not downloading the same files alongside
    go.set()
    manual.join(10), game.join(10)
    assert out["installed"] and second.models_ready()
    assert len(fetched) == len(pins.SDXS_FILES) + len(pins.TRIPOSR_WEIGHTS) + 3  # one install's downloads only


def test_a_venv_left_without_pip_by_a_stopped_install_is_repaired_by_the_next(tmp_path, downloads):
    fetch, _ = downloads
    kit = AssetKit(tmp_path, runner=pip_runner([]), fetch=fetch)
    kit.venv_python.parent.mkdir(parents=True)
    kit.venv_python.write_text("")  # venv made Python, then the install was stopped before pip
    kit.install()
    assert kit.models_ready()


def test_reinstalling_offline_keeps_the_working_kit_ready(tmp_path, downloads):
    fetch, _ = downloads
    kit = AssetKit(tmp_path, runner=pip_runner([]), fetch=fetch)
    kit.install()

    def offline(url, dest, tick):
        raise urllib.error.URLError("no internet")
    with pytest.raises(AssetError, match="couldn't be downloaded"):
        AssetKit(tmp_path, runner=pip_runner([]), fetch=offline).install()
    assert kit.images_ready() and kit.models_ready()


def test_a_failed_download_says_so_without_a_half_file(tmp_path, downloads):
    def offline(url, dest, tick):
        Path(dest).write_bytes(b"half")
        raise OSError("no network")
    with pytest.raises(AssetError, match="couldn't be downloaded"):
        AssetKit(tmp_path, runner=pip_runner([]), fetch=offline).install()
    assert not list((tmp_path / "assets3d").rglob("*.part"))


# ---- making things with a fake worker
def ready_kit(tmp_path, calls, worker_out=None, fail=None, detail="high"):
    def run(cmd, **kw):
        calls.append(cmd)
        if fail:
            return subprocess.CompletedProcess(cmd, 1, "", fail)
        out = cmd[cmd.index("--out") + 1]
        if cmd[2] == "image":
            Path(out).write_bytes(b"\x89PNG")
            arg = lambda flag: int(cmd[cmd.index(flag) + 1])
            x = 4 if "--upscale" in cmd else 1
            tries = arg("--tries")
            result = {"ok": True, "out": out, "seed": 7, "size": [arg("--width") * x, arg("--height") * x],
                      "seeds": list(range(7, 7 + tries)), "scores": [0.1 * i for i in range(tries)],
                      "upscaled": x == 4, "prompt": next(a[9:] for a in cmd if a.startswith("--prompt="))}
            if "--maps" in cmd:
                stem = out[:-4]
                result["maps"] = {"normal": stem + "_normal.png", "roughness": stem + "_rough.png"}
                for m in result["maps"].values():
                    Path(m).write_bytes(b"\x89PNG")
        else:
            Path(out).write_bytes(b"glTF")
            result = worker_out if worker_out is not None else {"ok": True, "out": out, "faces": 1200}
        return subprocess.CompletedProcess(cmd, 0 if result.get("ok") else 1, "loading\n" + json.dumps(result), "")
    assert "JARVIS_ASSETS_PYTHON" not in os.environ, "a fake kit would overwrite the real Python"
    kit = AssetKit(tmp_path / "home", runner=run, threads=2, detail=lambda: detail)
    for p in (kit.venv_python, kit.triposr_src / "tsr" / "system.py", *(kit.sdxs / p.name for p in pins.SDXS_FILES),
              *(kit.weights / p.name for p in (*pins.TRIPOSR_WEIGHTS, pins.DINO_CONFIG)), kit.upscaler):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    (kit.root / "installed.json").write_text(json.dumps({"sdxs": pins.SDXS_REVISION, "triposr": pins.TRIPOSR_COMMIT,
                                                         "torch": pins.TORCH, "upscaler": pins.UPSCALER.sha256,
                                                         "packages": list(pins.VENV_PACKAGES)}))
    return kit


@pytest.fixture(autouse=True)
def _no_overrides(monkeypatch):
    """Fake kits write their own Python; only the real tests point the kit at the real one."""
    monkeypatch.delenv("JARVIS_ASSETS_PYTHON", raising=False)


def test_fake_kits_never_touch_the_real_tools_named_by_the_environment(tmp_path, monkeypatch):
    real = tmp_path / "real-python"
    real.write_bytes(b"the real program")
    monkeypatch.setenv("JARVIS_ASSETS_PYTHON", str(real))
    with pytest.raises(AssertionError):
        ready_kit(tmp_path, [])
    assert real.read_bytes() == b"the real program"


def test_each_kind_of_picture_gets_its_size_tiling_and_prompt(tmp_path):
    calls = []
    kit = ready_kit(tmp_path, calls)
    tex = kit.image("cobblestone road", tmp_path / "t.png", "texture", seed=7)
    sky = kit.image("sunset with clouds", tmp_path / "s.png", "sky")
    kit.image("a red barn", tmp_path / "o.png", "object")
    t, s, o = calls
    arg = lambda cmd, flag: cmd[cmd.index(flag) + 1]
    prompt = lambda cmd: next(a.split("=", 1)[1] for a in cmd if a.startswith("--prompt="))
    assert t[:3] == [str(kit.venv_python), str(WORKER), "image"] and arg(t, "--model") == str(kit.sdxs)
    assert (arg(t, "--width"), arg(t, "--height"), arg(t, "--tile")) == ("512", "512", "xy")
    assert (arg(s, "--width"), arg(s, "--height"), arg(s, "--tile")) == ("1024", "512", "x")
    assert "plain white background" in prompt(o) and arg(o, "--tile") == "none"
    assert arg(t, "--seed") == "7" and arg(t, "--threads") == "2" and arg(s, "--seed") == "-1"
    assert tex["prompt"] == "seamless tileable texture, top-down, flat even lighting, cobblestone road"
    assert prompt(o).startswith("3d game asset, single object, plain white background") and prompt(o).endswith("a red barn")
    assert (tex["size"], sky["size"]) == ("2048x2048", "2048x2048".replace("2048x", "4096x"))  # high: Real-ESRGAN x4
    assert arg(t, "--upscale") == str(kit.upscaler) and "--maps" in t and "--maps" not in s and "--upscale" not in o
    assert arg(t, "--tries") == "3" and arg(t, "--keep") == "3" and arg(o, "--keep") == "6"
    assert tex["seed"] == 7 and all(isinstance(c, list) and all(isinstance(a, str) for a in c) for c in calls)
    assert set(KINDS) == {"texture", "sky", "heightmap", "object", "picture"}


def test_pictures_explain_what_is_wrong(tmp_path):
    calls = []
    kit = ready_kit(tmp_path, calls)
    with pytest.raises(AssetError, match="kind is one of"):
        kit.image("x", tmp_path / "a.png", "poster")
    with pytest.raises(AssetError, match="say what the picture"):
        kit.image("  ", tmp_path / "a.png")
    (kit.sdxs / pins.SDXS_FILES[-1].name).unlink()
    with pytest.raises(AssetError, match="isn't installed yet"):
        kit.image("grass", tmp_path / "a.png")
    broken = ready_kit(tmp_path / "b", [], fail="error: out of memory")
    with pytest.raises(AssetError, match="out of memory"):
        broken.image("grass", tmp_path / "a.png")
    assert calls == []

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    stuck = ready_kit(tmp_path / "c", [], detail="normal")  # one try: 15 minutes (high's 3 tries get 45)
    stuck.runner = slow
    with pytest.raises(AssetError, match="didn't finish within 15 minutes"):
        stuck.image("grass", tmp_path / "a.png")


def test_models_and_land_go_through_the_worker_in_triposrs_python(tmp_path):
    calls = []
    kit = ready_kit(tmp_path, calls)
    pic = tmp_path / "barn.png"
    pic.write_bytes(b"png")
    kit.model(pic, tmp_path / "m" / "barn.glb", height=6)
    kit.terrain(pic, pic, tmp_path / "land.glb", size=300, height=25)
    m, t = calls
    assert m[:3] == [str(kit.venv_python), str(WORKER), "model"] and m[m.index("--height") + 1] == "6.0"
    assert m[m.index("--weights") + 1] == str(kit.weights) and m[m.index("--src") + 1] == str(kit.triposr_src)
    assert t[2] == "terrain" and t[t.index("--size") + 1] == "300.0"
    with pytest.raises(AssetError, match="no picture at"):
        kit.model(tmp_path / "missing.png", tmp_path / "x.glb")
    with pytest.raises(AssetError, match="height is in metres"):
        kit.model(pic, tmp_path / "x.glb", height=0)
    bad = ready_kit(tmp_path / "b", [], worker_out={"ok": False, "error": "ValueError: the picture is all background"})
    with pytest.raises(AssetError, match="all background"):
        bad.model(pic, tmp_path / "x.glb")


# ---- the studio calls Zubzero Studio uses
@pytest.fixture
def game(tmp_path):
    g = tmp_path / "Snail Race"
    g.mkdir()
    (g / "project.godot").write_text("config_version=5\n")
    return g


def test_asset_make_makes_a_picture_then_a_model_and_logs_both_for_valve(tmp_path, game):
    calls = []
    studio = StudioApps(kit=ready_kit(tmp_path, calls))
    out = studio.call("asset_make", {"game": str(game), "prompt": "Old stone house!", "height": 6})
    assert out == {"ok": True, "model": "res://models/old_stone_house.glb", "picture":
                   "res://art/ai/old_stone_house.png", "faces": 1200, "size_m": None, "detail": "high",
                   "prompt": "3d game asset, single object, plain white background, full view, three-quarter view, "
                             "centred, Old stone house!"}
    assert (game / "models" / "old_stone_house.glb").is_file() and (game / "art/ai/old_stone_house.png").is_file()
    log = ai_made(game)
    assert [e["made"] for e in log] == ["object", "3d model"] and (game / AI_LOG).is_file()
    assert log[0]["files"] == ["res://art/ai/old_stone_house.png"] and log[1]["tool"] == "TripoSR"


def test_terrain_make_makes_its_own_heightmap_and_ground_texture(tmp_path, game):
    calls = []
    studio = StudioApps(kit=ready_kit(tmp_path, calls))
    out = studio.call("terrain_make", {"game": str(game), "prompt": "green hills with a river valley"})
    assert out["ok"] and out["out"] == "res://models/terrain.glb"
    assert out["heightmap"] == "res://art/ai/terrain_height.png" and out["texture"] == "res://art/ai/terrain_ground.png"
    sd = [c for c in calls if c[2] == "image"]
    assert "grayscale heightmap" in next(a for a in sd[0] if a.startswith("--prompt=")) and sd[1][sd[1].index("--tile") + 1] == "xy"
    assert [e["made"] for e in ai_made(game)] == ["heightmap", "texture", "terrain"]
    assert studio.call("terrain_make", {"game": str(game)}) == {
        "ok": False, "error": "say what shape the land is (prompt), or give a heightmap"}
    calls.clear()
    studio.call("terrain_make", {"game": str(game), "heightmap": "art/ai/terrain_height.png",
                                 "texture": "art/ai/terrain_ground.png", "out": "models/island.glb"})
    assert [c[2] for c in calls] == ["terrain"]  # given pictures are used, nothing new is drawn


def test_pictures_of_one_prompt_in_different_kinds_get_their_own_files(tmp_path, game):
    studio = StudioApps(kit=ready_kit(tmp_path, []))
    sky = studio.call("image_make", {"game": str(game), "prompt": "stormy dusk", "kind": "sky"})
    tex = studio.call("image_make", {"game": str(game), "prompt": "stormy dusk", "kind": "texture"})
    assert (sky["picture"], tex["picture"]) == ("res://art/ai/stormy_dusk_sky.png", "res://art/ai/stormy_dusk_texture.png")


def test_image_make_without_the_kit_installed_says_how_to_install(tmp_path, game):
    studio = StudioApps(kit=AssetKit(tmp_path / "empty"))
    out = studio.call("image_make", {"game": str(game), "prompt": "a sky", "kind": "sky"})
    assert out == {"ok": False, "error": "the picture maker isn't installed yet (assets_install)"}
    assert studio.call("assets_status")["pictures"].startswith("not installed")


def test_asset_calls_are_declared_gated_and_take_a_game():
    names = {d["name"] for d in STUDIO_DECLARATIONS}
    assert set(ASSET_CALLS) | {"assets_status", "assets_install"} <= names <= set(CALLS)
    assert all(n in GAME_CALLS for n in ASSET_CALLS)
    assert all("game" in d["parameters"]["properties"] for d in STUDIO_DECLARATIONS if d["name"] in ASSET_CALLS)
    assert [level_of(n) for n in ASSET_CALLS] == [CHANGE] * 4
    assert level_of("assets_status") == READ and level_of("assets_install") == SYSTEM
    assert slug("A Big, Red Barn!") == "a_big_red_barn" and slug("!!!") == "asset"


def test_every_game_is_3d_and_zubzero_makes_land_city_and_assets_by_itself():
    assert "Every game is a 3D game" in STAGES[0].prompt
    assets = next(s for s in STAGES if s.key == "assets")
    for words in ("design/assets.json", '"terrain"', '"sky"', '"textures"', '"objects"', "city"):
        assert words in assets.prompt  # the plan Jarvis makes with terrain_make, image_make and asset_make
    assert [s.key for s in STAGES].index("assets") < [s.key for s in STAGES].index("models")
    assert "PanoramaSkyMaterial" in STAGES[-1].prompt and "Camera3D" in STAGES[-1].prompt


# ---- the worker's own steps (numpy) and the real tools
def test_worker_frames_the_object_and_stands_the_model_up():
    np = pytest.importorskip("numpy")
    sys.path.insert(0, str(WORKER.parent))
    try:
        import worker
    finally:
        sys.path.remove(str(WORKER.parent))
    rgba = np.zeros((100, 60, 4), np.uint8)
    rgba[10:30, 20:40] = (200, 10, 10, 255)
    framed = worker.framed(rgba)
    assert framed.shape == (23, 23, 3) and tuple(framed[0, 0]) == (127, 127, 127) and tuple(framed[11, 11]) == (200, 10, 10)
    v = worker.standing([[0, 0, 0], [2, 4, 1]], height=6)  # Z-up 1 tall -> Y-up 6 tall
    assert v[:, 1].min() == 0 and v[:, 1].max() == 6 and v[:, 0].tolist() == [-6.0, 6.0]


def test_worker_cuts_the_object_out_of_its_plain_background():
    np = pytest.importorskip("numpy")
    pytest.importorskip("skimage")
    sys.path.insert(0, str(WORKER.parent))
    try:
        import worker
    finally:
        sys.path.remove(str(WORKER.parent))
    rgb = np.full((50, 50, 3), 250, np.uint8)
    rgb[20:30, 20:30] = (40, 90, 40)
    rgb[23:27, 23:27] = 250  # a white window inside the object stays part of it
    alpha = worker.cut_out(rgb)[..., 3]
    assert alpha[0, 0] == 0 and alpha[25, 25] == 255 and alpha[21, 21] == 255 and (alpha > 0).sum() == 100
    with pytest.raises(ValueError, match="all background"):
        worker.cut_out(np.full((10, 10, 3), 250, np.uint8))


def link(target, link_path) -> None:
    """Points link_path at the real tool. Windows accounts without symlink rights get a junction for a folder and a
    hard link (or a copy, across drives) for a file, none of which need admin."""
    target, link_path = Path(target), Path(link_path)
    try:
        os.symlink(target, link_path, target_is_directory=target.is_dir())
    except OSError:
        if sys.platform != "win32":
            raise
        if target.is_dir():
            import _winapi
            _winapi.CreateJunction(str(target.resolve()), str(link_path))
        else:
            try:
                os.link(target, link_path)
            except OSError:
                import shutil
                shutil.copy2(target, link_path)


def _real_kit(tmp_path, monkeypatch, detail: str = "normal") -> AssetKit:
    """The real tools; detail normal is the first kit's path (tests/test_asset_detail.py runs high)."""
    monkeypatch.setenv("JARVIS_ASSETS_PYTHON", REAL_PY)
    kit = AssetKit(tmp_path / "home", detail=lambda: detail)
    kit.root.mkdir(parents=True)
    link(REAL_SDXS, kit.sdxs) if REAL_SDXS else None
    if REAL_TSR:
        (kit.root / "triposr").mkdir()
        link(Path(REAL_TSR) / "src", kit.triposr_src)
        link(Path(REAL_TSR) / "weights", kit.weights)
    return kit


def _godot_reads(game: Path, files: list[str]) -> str:
    script = game / "check.gd"
    script.write_text("extends SceneTree\nfunc _init():\n" + "".join(
        f'\tvar s{i} = load("{f}").instantiate()\n\tfor n in s{i}.find_children("*", "MeshInstance3D", true, false):\n'
        f'\t\tvar m = n.mesh.surface_get_material(0)\n'
        f'\t\tprint("MESH {f} ", n.mesh.get_aabb().size, " ", m.vertex_color_use_as_albedo, " ", m.albedo_texture != null)\n'
        for i, f in enumerate(files)) + "\tquit()\n")
    subprocess.run([GODOT, "--headless", "--path", str(game), "--import"], capture_output=True, timeout=300)
    return subprocess.run([GODOT, "--headless", "--path", str(game), "-s", "res://check.gd"], capture_output=True,
                          text=True, timeout=120).stdout


@needs_sd
@needs_py
def test_real_land_from_real_pictures_imports_into_godot(tmp_path, game, monkeypatch):
    out = StudioApps(kit=_real_kit(tmp_path, monkeypatch)).call("terrain_make", {"game": str(game), "prompt": "rolling green hills",
                                                                    "size": 120, "height": 15})
    assert out["ok"], out
    assert out["faces"] == 2 * 128 * 128 and 0 < out["height_m"] <= 15
    assert (game / "art/ai/terrain_ground.png").read_bytes()[:4] == b"\x89PNG"
    if GODOT:
        seen = _godot_reads(game, ["res://models/terrain.glb"])
        assert re.search(r"MESH res://models/terrain\.glb \(120(\.0)?, [\d.]+, 120(\.0)?\) false true", seen), seen


@needs_sd
@needs_tsr
def test_real_building_from_words_is_a_coloured_3d_model_godot_imports(tmp_path, game, monkeypatch):
    out = StudioApps(kit=_real_kit(tmp_path, monkeypatch)).call("asset_make", {"game": str(game), "prompt": "a small medieval "
                                                                  "stone house with a red roof", "height": 6})
    assert out["ok"], out
    assert out["faces"] > 1000 and out["size_m"][1] == 6.0
    if GODOT:
        seen = _godot_reads(game, ["res://models/a_small_medieval_stone_house_with_a_red.glb"])
        assert re.search(r"MESH \S+ \([\d.]+, 6(\.0)?, [\d.]+\) true false", seen), seen


@needs_py
def test_seamless_convolutions_wrap_round_the_edges_they_are_told_to():
    """A wrapped convolution of a shifted picture is the shifted convolution: no edge, so no seam."""
    script = ("import sys, torch; sys.path.insert(0, sys.argv[1]); import worker\n"
              "torch.manual_seed(0)\n"
              "net = torch.nn.Sequential(torch.nn.Conv2d(3, 4, 3, padding=1), torch.nn.Conv2d(4, 2, 3, padding=1))\n"
              "x = torch.rand(1, 3, 16, 24)\n"
              "plain = net(x)\n"
              "assert worker.seamless(net, x=True, y=False) == 2\n"
              "roll_x = torch.allclose(net(x.roll(5, 3)), net(x).roll(5, 3), atol=1e-5)\n"
              "roll_y = torch.allclose(net(x.roll(5, 2)), net(x).roll(5, 2), atol=1e-5)\n"
              "inner = torch.allclose(net(x)[..., 2:-2, 2:-2], plain[..., 2:-2, 2:-2], atol=1e-5)\n"
              "print(roll_x, roll_y, inner)\n")
    out = subprocess.run([REAL_PY, "-c", script, str(WORKER.parent)], capture_output=True, text=True, timeout=300)
    assert out.stdout.split() == ["True", "False", "True"], out.stderr[-2000:]


def _edge_jump(path: Path, axis: int) -> tuple[float, float]:
    """How much the picture changes across its wrap-round edge, and between neighbouring rows/columns inside."""
    np = pytest.importorskip("numpy")
    from PIL import Image
    a = np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)
    a = a if axis == 1 else a.transpose(1, 0, 2)
    inside = np.abs(np.diff(a, axis=1)).mean()
    return float(np.abs(a[:, 0] - a[:, -1]).mean()), float(inside)


@needs_sd
def test_real_pictures_are_drawn_and_textures_tile_without_seams(tmp_path, monkeypatch):
    kit = _real_kit(tmp_path, monkeypatch)
    tex = kit.image("mossy cobblestone road", tmp_path / "road.png", "texture", seed=7)
    sky = kit.image("sunset with soft clouds", tmp_path / "sky.png", "sky", seed=7)
    assert tex["seed"] == 7 and tex["size"] == "512x512" and sky["size"] == "1024x512"
    from PIL import Image
    assert Image.open(tmp_path / "road.png").size == (512, 512) and Image.open(tmp_path / "sky.png").size == (1024, 512)
    for axis in (0, 1):
        edge, inside = _edge_jump(tmp_path / "road.png", axis)
        assert edge < 2 * inside, (axis, edge, inside)
    edge, inside = _edge_jump(tmp_path / "sky.png", 1)
    assert edge < 2 * inside, (edge, inside)


def test_a_prompt_that_looks_like_an_option_is_still_the_prompt(tmp_path):
    """argparse would read "-style" as an option; "--prompt=-style" keeps it the prompt."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("asset_worker", WORKER)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    calls = []
    kit = ready_kit(tmp_path, calls)
    kit.image("-style", tmp_path / "p.png")
    args = worker.parser().parse_args([str(a) for a in calls[0][2:]])
    assert args.prompt == "-style" and args.job == "image"


def test_link_falls_back_to_a_hard_link_for_a_file_without_symlink_rights(tmp_path, monkeypatch):
    target = tmp_path / "model.pth"
    target.write_bytes(b"weights")

    def refused(*a, **k):
        raise OSError(1314, "A required privilege is not held by the client")
    monkeypatch.setattr(os, "symlink", refused)
    monkeypatch.setattr(sys, "platform", "win32")
    link(target, tmp_path / "kit.pth")
    assert (tmp_path / "kit.pth").read_bytes() == b"weights" and not (tmp_path / "kit.pth").is_symlink()
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OSError):
        link(target, tmp_path / "other.pth")
