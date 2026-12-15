"""More detailed free assets: asset briefs to prompts, best-of-N scores, Real-ESRGAN, normal and roughness maps,
outward-facing models with real colours, baked textures, and the asset_detail setting. The worker's pieces are
tested here with numpy and scipy; the real-tool tests run where the asset kit's Python and its models are."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from jarvis_books.assets3d import pins, prompts
from jarvis_books.assets3d.kit import DETAIL, KINDS, WORKER, AssetError, AssetKit, ai_made
from jarvis_books.openclaw.games import STAGES
from jarvis_books.studio_apps import StudioApps
from tests.test_assets3d import GODOT, REAL_PY, REAL_SDXS, REAL_TSR, _godot_reads, _real_kit, needs_sd, needs_tsr, \
    ready_kit

np = pytest.importorskip("numpy")
REAL_ESR = os.environ.get("JARVIS_TEST_UPSCALER", "")
needs_esr = pytest.mark.skipif(not (Path(REAL_PY).is_file() and Path(REAL_ESR).is_file()),
                               reason="Real-ESRGAN and the kit's Python aren't here (JARVIS_TEST_UPSCALER)")
# Zubzero's real stage-2 prompts from the ball game on Justin's laptop (ai_assets.jsonl, 2026-12-15)
BALL_GAME = {
    "texture": "seamless tileable fresh green grass, small subtle blades, seamless tileable ground texture, "
               "even lighting, no shadows, no objects",
    "heightmap": "gentle green grassy hills with a shallow river valley, cheerful bright daytime, simple rounded "
                 "low-poly shapes, game asset",
    "sky": "bright cheerful blue sky with soft white fluffy clouds, sunny day, seamless wide panorama, game skybox",
}


@pytest.fixture(autouse=True)
def _no_overrides(monkeypatch):
    """Fake kits write their own Python; only the real tests point the kit at the real one."""
    monkeypatch.delenv("JARVIS_ASSETS_PYTHON", raising=False)


@pytest.fixture(scope="module")
def worker():
    spec = importlib.util.spec_from_file_location("asset_worker_detail", WORKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def clip_count(text: str) -> int:
    """A stand-in for CLIP's tokenizer that over-counts (a word piece per word and per comma, plus start and end)."""
    return len(re.findall(r"\w+|[^\w\s]", text)) + 2


# ---- asset briefs to prompts
def test_framing_comes_first_then_subject_style_and_details_in_order():
    text, keep = prompts.build("object", "small medieval cottage", "grey fieldstone walls, red clay tile roof, "
                               "oak door with iron hinges", "stylized hand-painted")
    assert text == ("3d game asset, single object, plain white background, full view, three-quarter view, centred, "
                    "small medieval cottage, stylized hand-painted, grey fieldstone walls, red clay tile roof, "
                    "oak door with iron hinges")
    assert keep == 6 and text.split(", ")[:keep] == prompts.FRAMING["object"].split(", ")


def test_quality_words_and_repeats_of_the_framing_are_left_out():
    text, _ = prompts.build("texture", BALL_GAME["texture"], "small subtle blades, Fresh green grass",
                            "high detail, sharp focus, 4k")
    assert text == "seamless tileable texture, top-down, flat even lighting, fresh green grass, small subtle blades, ground"
    for word in ("high detail", "sharp focus", "4k", "no shadows", "even lighting, no"):
        assert word not in text.split("lighting, ", 1)[1]
    assert text.count("seamless") == 1 and text.count("tileable") == 1


def test_a_heightmap_brief_keeps_the_shape_and_drops_colours_and_mood():
    height, _ = prompts.build("heightmap", BALL_GAME["heightmap"])
    ground, _ = prompts.build("texture", "short grass with dirt patches and small pebbles")
    assert height == ("grayscale heightmap, top-down, smooth gradients, black is low, white is high, gentle grassy "
                      "hills with a shallow river valley, simple rounded shapes")
    assert not set(re.findall(r"\w+", height)) & {"green", "cheerful", "bright", "daytime", "low", "poly"} - {"low"}
    assert height != ground and "grass" in ground


def test_the_ball_games_real_sky_prompt_loses_its_repeats():
    text, keep = prompts.build("sky", BALL_GAME["sky"])
    assert text.startswith("panoramic sky, wide horizon, game skybox, bright cheerful blue sky") and keep == 3
    assert text.count("skybox") == 1 and "seamless wide panorama" not in text


def test_a_brief_with_nothing_left_is_refused_and_pictures_keep_their_words():
    with pytest.raises(ValueError, match="say what the picture"):
        prompts.build("texture", "seamless tileable, high detail")
    with pytest.raises(ValueError, match="kind is one of"):
        prompts.build("poster", "x")
    assert prompts.build("picture", "title screen of a snail race, green", "4k") == (
        "title screen of a snail race, green", 0)
    assert set(prompts.FRAMING) == set(KINDS)


def test_the_worker_drops_the_last_details_until_clip_reads_it_all(worker):
    framing = prompts.FRAMING["object"]
    details = ", ".join(f"detail number {i} with extra words" for i in range(20))
    text, dropped = worker.fit_prompt(f"{framing}, red barn, {details}", 6, clip_count)
    assert clip_count(text) <= worker.PROMPT_TOKENS and text.startswith(framing + ", red barn, detail number 0")
    assert dropped and dropped[-1] == "detail number 19 with extra words"
    assert f"{text}, {', '.join(dropped)}" == f"{framing}, red barn, {details}"  # only whole parts, from the end
    short, none = worker.fit_prompt("a, b, c", 1, clip_count)
    assert (short, none) == ("a, b, c", [])
    framing_and_subject, _ = worker.fit_prompt(", ".join(["word"] * 60), 50, clip_count)
    assert len(framing_and_subject.split(", ")) == 51  # the framing and the subject stay even when too long
    subject, gone = worker.fit_prompt(f"{framing}, {' '.join(['huge'] * 70)} barn, red door", 6, clip_count)
    assert subject.endswith("huge barn") and gone == ["red door"]


# ---- best of N: the scores
def _tiling_texture(seed: int, size: int = 128, cell: int = 16):
    """Stones: cell-sized blocks with mortar lines, tiling exactly."""
    rng = np.random.default_rng(seed)
    blocks = rng.uniform(0.35, 0.75, (size // cell, size // cell))
    g = np.kron(blocks, np.ones((cell, cell)))
    for i in (0, 1):
        g[i::cell, :] = g[:, i::cell] = 0.15  # 2-pixel mortar lines
    return np.repeat((g * 255).astype(np.uint8)[..., None], 3, axis=2)


def test_clean_stones_beat_speckle_noise_flat_colour_and_a_seam(worker):
    clean = _tiling_texture(1)
    speckle = np.clip(clean.astype(int) + np.random.default_rng(2).choice([-90, 0, 90], clean.shape[:2], p=[.1, .8, .1])[..., None], 0, 255).astype(np.uint8)
    flat = np.full_like(clean, 128)
    seam = clean.copy()
    seam[:, -12:] = 250
    scores = {k: worker.texture_score(v, "xy") for k, v in
              {"clean": clean, "speckle": speckle, "flat": flat, "seam": seam}.items()}
    assert scores["clean"] == max(scores.values()), scores
    assert scores["speckle"] < scores["clean"] and scores["flat"] < scores["clean"] and scores["seam"] < scores["clean"]


def test_one_centred_object_beats_one_running_off_the_edge_and_a_scene(worker):
    pytest.importorskip("skimage")
    centred = np.full((128, 128, 3), 250, np.uint8)
    centred[30:100, 35:95] = (150, 60, 40)
    edge = np.full((128, 128, 3), 250, np.uint8)
    edge[40:128, 0:128] = (60, 120, 50)  # ground running to three borders
    edge[20:60, 40:90] = (150, 60, 40)
    scene = np.random.default_rng(3).integers(0, 255, (128, 128, 3)).astype(np.uint8)
    pieces = np.full((128, 128, 3), 250, np.uint8)
    for x in range(10, 120, 20):
        pieces[50:60, x:x + 6] = (40, 40, 40)
    s = {k: worker.object_score(v) for k, v in {"centred": centred, "edge": edge, "scene": scene, "pieces": pieces}.items()}
    assert s["centred"] > s["edge"] and s["centred"] > s["pieces"] and s["scene"] == -1.0, s
    assert worker.score("object", centred) == s["centred"] and worker.score("picture", centred) == 0.0


def test_heightmaps_want_real_hills_and_skies_want_shape(worker):
    y, x = np.mgrid[0:128, 0:128] / 128.0
    hills = ((np.sin(x * 6) * np.cos(y * 5) * 0.5 + 0.5) * 255).astype(np.uint8)
    hills = np.repeat(hills[..., None], 3, axis=2)
    noise = np.random.default_rng(4).integers(0, 255, (128, 128, 3)).astype(np.uint8)
    flat = np.full((128, 128, 3), 128, np.uint8)
    assert worker.heightmap_score(hills) > worker.heightmap_score(flat) > worker.heightmap_score(noise)
    clouds = np.repeat(((np.sin(x * 2 * np.pi * 3) * 0.3 + 0.5) * 255).astype(np.uint8)[..., None], 3, axis=2)
    seam = clouds.copy()
    seam[:, -10:] = 0
    assert worker.sky_score(clouds) > worker.sky_score(seam) and worker.sky_score(clouds) > worker.sky_score(flat)


# ---- normal and roughness maps
def test_normal_maps_tile_like_the_texture_and_flat_is_straight_up(worker):
    normal, rough = worker.material_maps(_tiling_texture(5))
    assert normal.shape == (128, 128, 3) and rough.shape == (128, 128) and normal.dtype == np.uint8
    rolled, _ = worker.material_maps(np.roll(_tiling_texture(5), (37, 51), axis=(0, 1)))
    assert np.array_equal(np.roll(normal, (37, 51), axis=(0, 1)), rolled)  # no edge in a tiling texture's maps
    flat, flat_rough = worker.material_maps(np.full((32, 32, 3), 90, np.uint8))
    assert (flat == (128, 128, 255)).all() and len(np.unique(flat_rough)) == 1
    ramp = np.repeat(np.repeat(np.linspace(0, 255, 64)[None, :, None], 64, 0), 3, 2).astype(np.uint8)
    n, r = worker.material_maps(ramp, wrap=False)
    assert n[32, 32, 0] < 128 and n[32, 32, 2] > 128  # brighter to the right: the surface faces left (glTF/OpenGL)
    assert r[32, 2] > r[32, 60]  # the dark crevice is rougher than the bright top


# ---- models: outward faces, real colours, texture baking
TSR_LIKE = ("import numpy as np\n"
            "def tsr_mesh(worker, r=15, n=20):\n"
            "    z, y, x = np.mgrid[-n:n + 1, -n:n + 1, -n:n + 1]\n"
            "    density = r - np.sqrt(x ** 2 + y ** 2 + z ** 2)  # higher inside, like TripoSR's\n"
            "    v, f = worker.tsr_marching_cubes(density, 0.0)  # what TripoSR's helper passes (negated twice)\n"
            "    return v[:, [2, 1, 0]], f  # and swaps x and z itself (isosurface.py)\n")


def test_marching_cubes_gives_triposr_outward_faces(worker):
    pytest.importorskip("skimage.measure")
    scope = {}
    exec(TSR_LIKE, scope)
    v, f = scope["tsr_mesh"](worker)
    vol = worker.signed_volume(v, f)
    assert vol > 0 and abs(vol - 4 / 3 * np.pi * 15 ** 3) / vol < 0.03
    assert worker.signed_volume(v, f[:, ::-1]) < 0  # the old replacement (no reversal): inside out


def test_picture_colours_become_glTFs_linear_vertex_colours(worker):
    out = worker.srgb_to_linear(np.array([[0, 0, 0], [255, 255, 255], [188, 188, 188], [200, 40, 30]]))
    assert out.tolist()[:3] == [[0, 0, 0], [255, 255, 255], [128, 128, 128]]
    assert out[3, 0] == 147 and out[3, 1] == 5  # a red roof keeps its red instead of washing out to pink


def test_rasterize_puts_each_texel_on_its_point_of_the_face_rows_top_down(worker):
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float)
    uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], float)
    pos, mask = worker.rasterize(v, np.array([[0, 1, 2], [0, 2, 3]]), uv, 8)
    assert mask.all()
    assert np.allclose(pos[0, 0], [1 / 16, 15 / 16, 0]) and np.allclose(pos[7, 7], [15 / 16, 1 / 16, 0])
    half, hmask = worker.rasterize(v, np.array([[0, 1, 2]]), uv * 0.5, 16)
    assert 20 <= hmask.sum() <= 40  # half of an 8x8 quarter
    assert not hmask[:8].any() and not hmask[:, 8:].any()  # the lower-left quarter (v goes up, rows go down)
    assert np.allclose(half[15, 0], [1 / 16, 1 / 16, 0], atol=1e-9)


def test_gaps_take_the_nearest_painted_colour(worker):
    img = np.zeros((6, 6, 3))
    mask = np.zeros((6, 6), bool)
    img[1, 1], mask[1, 1] = (1, 0, 0), True
    img[4, 4], mask[4, 4] = (0, 0, 1), True
    filled = worker.fill_gaps(img, mask)
    assert tuple(filled[0, 0]) == (1, 0, 0) and tuple(filled[5, 5]) == (0, 0, 1) and tuple(filled[1, 1]) == (1, 0, 0)
    assert worker.fill_gaps(img, np.zeros((6, 6), bool)) is img


# ---- the kit: detail levels, install, arguments
def test_detail_levels_decide_tries_upscaling_maps_faces_texture_and_land(tmp_path):
    assert DETAIL["normal"].tries == 1 and not DETAIL["normal"].upscale and DETAIL["normal"].bake == 0
    assert (DETAIL["high"].tries, DETAIL["high"].faces, DETAIL["high"].bake) == (3, 20000, 1024)
    assert (DETAIL["max"].tries, DETAIL["max"].bake, DETAIL["max"].grid) == (5, 2048, 256)
    pic = tmp_path / "barn.png"
    pic.write_bytes(b"png")
    for level, faces, bake, grid in (("normal", "0", "0", "128"), ("high", "20000", "1024", "192"),
                                     ("max", "40000", "2048", "256")):
        calls = []
        kit = ready_kit(tmp_path / level, calls, detail=level)
        made = kit.model(pic, tmp_path / level / "barn.glb", 6)
        kit.terrain(pic, pic, tmp_path / level / "land.glb")
        m, t = calls
        arg = lambda cmd, flag: cmd[cmd.index(flag) + 1]
        assert (arg(m, "--faces"), arg(m, "--bake"), arg(t, "--grid")) == (faces, bake, grid) and made["detail"] == level
    with pytest.raises(AssetError, match="detail is one of"):
        ready_kit(tmp_path / "x", []).image("grass", tmp_path / "g.png", "texture", detail="ultra")


def test_normal_detail_draws_one_plain_picture_like_the_first_kit(tmp_path):
    calls = []
    kit = ready_kit(tmp_path, calls, detail="normal")
    out = kit.image("mossy cobblestone road", tmp_path / "road.png", "texture")
    (c,) = calls
    assert c[c.index("--tries") + 1] == "1" and "--upscale" not in c and "--maps" not in c
    assert out["size"] == "512x512" and "maps" not in out and out["detail"] == "normal"


def test_an_older_kit_without_the_detail_tools_asks_for_one_more_install(tmp_path):
    calls = []
    kit = ready_kit(tmp_path, calls)
    marker = json.loads((kit.root / "installed.json").read_text())
    (kit.root / "installed.json").write_text(json.dumps({k: marker[k] for k in ("sdxs", "triposr", "torch")}))
    assert kit.images_ready() and kit.models_ready() and not kit.detail_ready() and not kit.ready()
    assert kit.status()["detail_tools"].startswith("not installed")
    with pytest.raises(AssetError, match="detail tools .* aren't installed yet"):
        kit.image("grass", tmp_path / "g.png", "texture")
    with pytest.raises(AssetError, match="detail tools"):
        kit.model(tmp_path / "g.png" if (tmp_path / "g.png").exists() else _png(tmp_path), tmp_path / "m.glb")
    assert kit.image("grass", tmp_path / "g.png", "texture", detail="normal")["ok"] and len(calls) == 1
    kit.upscaler.unlink()
    (kit.root / "installed.json").write_text(json.dumps(marker))
    assert not kit.detail_ready()


def _png(tmp_path: Path) -> Path:
    p = tmp_path / "pic.png"
    p.write_bytes(b"\x89PNG")
    return p


def test_a_wrong_upscaler_download_is_thrown_away(tmp_path, monkeypatch):
    good = b"real weights"
    monkeypatch.setattr(pins, "UPSCALER", pins.Pin("realesr-general-x4v3.pth", "https://example.test/esr",
                                                   hashlib.sha256(good).hexdigest(), len(good), "BSD-3-Clause"))
    kit = AssetKit(tmp_path)

    def fetch(url, dest, tick):
        Path(dest).write_bytes(b"tampered")
        return hashlib.sha256(b"tampered").hexdigest()
    kit.fetch = fetch
    with pytest.raises(AssetError, match="didn't match its pinned SHA-256"):
        kit._download(pins.UPSCALER, kit.upscaler, lambda f, t: None, 0.7)
    assert not kit.upscaler.exists() and not list(kit.root.rglob("*.part"))


def test_the_real_upscaler_pin_is_the_official_release():
    assert pins.UPSCALER.url.startswith("https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/")
    assert pins.UPSCALER.sha256 == "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292"
    assert {"xatlas==0.0.9", "fast-simplification==0.2.0"} <= set(pins.VENV_PACKAGES)


def test_terrain_puts_the_textures_normal_map_on_the_land(tmp_path):
    calls = []
    kit = ready_kit(tmp_path, calls)
    tex, hm = tmp_path / "ground.png", _png(tmp_path)
    tex.write_bytes(b"\x89PNG")
    kit.terrain(hm, tex, tmp_path / "a.glb")
    (tmp_path / "ground_normal.png").write_bytes(b"\x89PNG")
    kit.terrain(hm, tex, tmp_path / "b.glb")
    assert "--normal" not in calls[0] and calls[1][calls[1].index("--normal") + 1] == str(tmp_path / "ground_normal.png")


# ---- the studio calls Zubzero uses
@pytest.fixture
def game(tmp_path):
    g = tmp_path / "Stone Town"
    g.mkdir()
    (g / "project.godot").write_text("config_version=5\n")
    return g


def test_image_make_logs_the_maps_tries_and_upscaler_for_valve(tmp_path, game):
    studio = StudioApps(kit=ready_kit(tmp_path, []))
    out = studio.call("image_make", {"game": str(game), "prompt": "mossy cobblestone road", "kind": "texture",
                                     "details": "rounded grey stones, dark mortar", "style": "stylized"})
    assert out["maps"] == {"normal": "res://art/ai/mossy_cobblestone_road_texture_normal.png",
                           "roughness": "res://art/ai/mossy_cobblestone_road_texture_rough.png"}
    assert out["size"] == "2048x2048" and [t["seed"] for t in out["tries"]] == [7, 8, 9]
    (entry,) = ai_made(game)
    assert entry["tool"] == "SDXS-512 (diffusers) + Real-ESRGAN x4" and len(entry["files"]) == 3
    assert entry["how"]["detail"] == "high" and len(entry["how"]["tries"]) == 3
    assert entry["prompt"].endswith("mossy cobblestone road, stylized, rounded grey stones, dark mortar")


def test_terrain_make_draws_the_shape_and_the_ground_from_their_own_words(tmp_path, game):
    calls = []
    studio = StudioApps(kit=ready_kit(tmp_path, calls))
    out = studio.call("terrain_make", {"game": str(game), "prompt": "rolling green hills with a wide river valley",
                                       "ground": "short grass with dirt patches and small pebbles"})
    assert out["ok"] and out["detail"] == "high"
    height, ground, land = calls
    prompt = lambda cmd: next(a[9:] for a in cmd if a.startswith("--prompt="))
    assert prompt(height).endswith("rolling hills with a wide river valley") and "green" not in prompt(height)
    assert prompt(ground).endswith("short grass with dirt patches and small pebbles") and "valley" not in prompt(ground)
    assert land[land.index("--normal") + 1].endswith("terrain_ground_normal.png") and land[land.index("--grid") + 1] == "192"


def test_asset_make_says_when_the_model_kept_corner_colours(tmp_path, game):
    note = "texture baking failed (ValueError: x); kept per-corner colours"
    studio = StudioApps(kit=ready_kit(tmp_path, [], worker_out={"ok": True, "faces": 20000, "note": note}))
    out = studio.call("asset_make", {"game": str(game), "prompt": "well", "details": "round stone wall, wooden roof"})
    assert out["ok"] and out["note"] == note and out["faces"] == 20000
    assert ai_made(game)[-1]["how"] == {"detail": "high", "faces": 20000, "note": note}


def test_zubzero_writes_an_asset_brief_and_jarvis_picks_the_detail():
    assets = next(s for s in STAGES if s.key == "assets").prompt
    for words in ("asset brief", "details", "style", "ground", "high detail", "Leave detail out"):
        assert words in assets
    assert "_normal.png" in next(s for s in STAGES if s.key == "art").prompt


def test_asset_detail_is_a_setting_jarvis_can_change(tmp_path):
    from jarvis_books.assistant.tools import SETTING_CHOICES, SETTING_KEYS, ToolBox
    from jarvis_books.studio import Studio
    assert Studio.DEFAULTS["asset_detail"] == "high" and "asset_detail" in SETTING_KEYS
    assert SETTING_CHOICES["asset_detail"] == ("normal", "high", "max")
    assert ToolBox._setting_value("asset_detail", "MAX") == "max"
    with pytest.raises(ValueError, match="asset_detail must be one of"):
        ToolBox._setting_value("asset_detail", "ultra")
    seen = []
    kit = AssetKit(tmp_path, detail=lambda: seen.append(1) or "max")
    assert kit.level() == ("max", DETAIL["max"]) and kit.level("normal")[0] == "normal" and seen


# ---- real tools
def _run_py(code: str, *args: str, timeout: int = 600) -> str:
    out = subprocess.run([REAL_PY, "-c", code, str(WORKER.parent), *args], capture_output=True, text=True,
                         timeout=timeout)
    assert out.returncode == 0, out.stderr[-3000:]
    return out.stdout


@needs_esr
def test_real_esrgan_makes_a_texture_4x_bigger_and_keeps_it_seamless(tmp_path):
    """Upscaling a tiling texture moved half-way round gives the same picture moved half-way round: no edge anywhere.
    Without wrapping, the edges come out different."""
    from PIL import Image
    tex = _tiling_texture(6, 64, 8)
    Image.fromarray(tex).save(tmp_path / "t.png")
    Image.fromarray(np.roll(tex, (32, 32), axis=(0, 1))).save(tmp_path / "r.png")
    _run_py("import sys; sys.path.insert(0, sys.argv[1]); import worker; from PIL import Image\n"
            "for name in ('t', 'r'):\n"
            "    for tile in ('xy', 'none'):\n"
            "        worker.upscale(Image.open(f'{sys.argv[2]}/{name}.png'), sys.argv[3], tile).save(\n"
            "            f'{sys.argv[2]}/{name}_{tile}.png')\n", str(tmp_path), REAL_ESR)
    big = {n: np.asarray(Image.open(tmp_path / f"{n}.png").convert("RGB"), float)
           for n in ("t_xy", "r_xy", "t_none", "r_none")}
    assert big["t_xy"].shape == (256, 256, 3)
    moved = lambda a: np.roll(a, (128, 128), axis=(0, 1))
    assert np.abs(moved(big["t_xy"]) - big["r_xy"]).mean() < 0.5
    assert np.abs(moved(big["t_none"]) - big["r_none"]).mean() > 2


@needs_sd
@needs_esr
def test_real_high_detail_texture_is_2048_with_maps_from_the_best_of_3(tmp_path, monkeypatch):
    kit = _real_kit(tmp_path, monkeypatch)
    kit.upscaler.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(REAL_ESR, kit.upscaler)
    out = kit.image("mossy cobblestone road", tmp_path / "road.png", "texture", seed=11,
                    details="rounded grey stones, dark mortar, moss in the cracks", detail="high")
    from PIL import Image
    assert out["size"] == "2048x2048" and Image.open(tmp_path / "road.png").size == (2048, 2048)
    assert [t["seed"] for t in out["tries"]] == [11, 12, 13] and out["seed"] in (11, 12, 13)
    assert max(t["score"] for t in out["tries"]) == next(t["score"] for t in out["tries"] if t["seed"] == out["seed"])
    for m in ("road_normal.png", "road_rough.png"):
        assert Image.open(tmp_path / m).size == (2048, 2048)
    road = np.asarray(Image.open(tmp_path / "road.png").convert("L"), float)
    assert np.abs(road[:, 0] - road[:, -1]).mean() < 2 * np.abs(np.diff(road, axis=1)).mean()


@needs_sd
@needs_tsr
@needs_esr
def test_real_high_detail_building_is_outward_textured_and_within_its_face_budget(tmp_path, monkeypatch):
    kit = _real_kit(tmp_path, monkeypatch)
    kit.upscaler.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(REAL_ESR, kit.upscaler)
    game = tmp_path / "Town"
    game.mkdir()
    (game / "project.godot").write_text("config_version=5\n")
    out = StudioApps(kit=kit).call("asset_make", {
        "game": str(game), "prompt": "small medieval cottage", "height": 6, "detail": "high",
        "details": "grey fieldstone walls, red clay tile roof, oak door with iron hinges", "style": "stylized"})
    assert out["ok"], out
    assert 1000 < out["faces"] <= 20000 and out["texture"] == 1024 and "note" not in out and out["size_m"][1] == 6.0
    check = _run_py("import sys, trimesh, numpy as np; sys.path.insert(0, sys.argv[1]); import worker\n"
                    "m = trimesh.load(sys.argv[2], force='mesh')\n"
                    "tex = np.asarray(m.visual.material.baseColorTexture.convert('RGB'))\n"
                    "print(worker.signed_volume(m.vertices, m.faces) > 0, tex.shape[0], round(float(tex.std()), 1))\n",
                    str(game / "models" / "small_medieval_cottage.glb"))
    outward, size, spread = check.split()
    assert outward == "True" and size == "1024" and float(spread) > 10  # painted, not one flat colour
    if GODOT:
        seen = _godot_reads(game, ["res://models/small_medieval_cottage.glb"])
        assert re.search(r"MESH \S+ \([\d.]+, 6(\.0)?, [\d.]+\) false true", seen), seen


@pytest.mark.skipif(not (Path(REAL_PY).is_file() and Path(REAL_TSR, "weights", "model.ckpt").is_file()),
                    reason="the kit's Python isn't here")
def test_real_packages_cut_a_mesh_to_its_face_budget(tmp_path):
    out = _run_py("import sys; sys.path.insert(0, sys.argv[1]); import worker\n" + TSR_LIKE +
                  "v, f = tsr_mesh(worker, 30, 40)\n"
                  "v2, f2 = worker.decimate(v, f, 2000)\n"
                  "print(len(f), len(f2), worker.signed_volume(v2, f2) > 0)\n")
    before, after, outward = out.split()
    assert int(before) > 20000 and 1500 <= int(after) <= 2000 and outward == "True"


def test_a_model_kept_at_full_size_needs_no_simplifier(worker, monkeypatch):
    """detail=normal on a kit from before the detail tools: no fast_simplification, and none needed."""
    monkeypatch.setitem(sys.modules, "fast_simplification", None)
    v, f = np.eye(3), np.array([[0, 1, 2]])
    v2, f2 = worker.decimate(v, f, 0)
    assert (v2 == v).all() and (f2 == f).all()
    assert worker.decimate(v, f, 5)[1].shape == (1, 3)


def test_a_texture_made_again_without_maps_doesnt_get_the_old_bumps_on_the_land(tmp_path):
    calls = []
    tex, hm = tmp_path / "ground.png", _png(tmp_path)
    ready_kit(tmp_path, calls).image("short grass", tex, "texture")
    ready_kit(tmp_path, calls, detail="normal").image("dry sand", tex, "texture")
    old = tex.stat().st_mtime - 60
    for m in ("ground_normal.png", "ground_rough.png"):
        os.utime(tmp_path / m, (old, old))  # the maps are the grass's, older than the sand
    kit = ready_kit(tmp_path, calls, detail="normal")
    kit.terrain(hm, tex, tmp_path / "land.glb")
    assert "--normal" not in calls[-1]
    assert (tmp_path / "ground_normal.png").is_file()  # never deleted: another material may use it


def test_terrain_make_with_a_heightmap_only_needs_the_ground_words(tmp_path, game):
    calls = []
    studio = StudioApps(kit=ready_kit(tmp_path, calls))
    (game / "hills.png").write_bytes(b"\x89PNG")
    out = studio.call("terrain_make", {"game": str(game), "heightmap": "hills.png", "ground": "dry cracked mud"})
    assert out["ok"] and [c[2] for c in calls] == ["image", "terrain"]
    assert next(a for a in calls[0] if a.startswith("--prompt=")).endswith("dry cracked mud")
    assert StudioApps(kit=ready_kit(tmp_path, [])).call("terrain_make", {"game": str(game), "heightmap": "hills.png"}) \
        == {"ok": False, "error": "say what covers the ground (ground or prompt), or give a texture"}
    assert StudioApps(kit=ready_kit(tmp_path, [])).call("terrain_make", {"game": str(game), "ground": "mud"}) \
        == {"ok": False, "error": "say what shape the land is (prompt), or give a heightmap"}
