"""Runs inside the asset kit's own Python (JarvisBooks\\assets3d\\venv), never imported by Jarvis itself.

  python worker.py image   --model DIR --prompt TEXT --out OUT.png [--width N] [--height N] [--tile xy|x|none]
                           [--seed N] [--threads N]
  python worker.py model   --src DIR --weights DIR --image IN.png --out OUT.glb [--height M] [--resolution N]
  python worker.py terrain --heightmap H.png --texture T.png --out OUT.glb [--size M] [--height M] [--tile N]

The last line printed is a JSON object: {"ok": true, ...} or {"ok": false, "error": ...}."""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import types

BACKGROUND_TOLERANCE = 28  # how far (0-255 per channel) a pixel may be from the border colour and still be background
FOREGROUND_RATIO = 0.85  # TripoSR's own default: the object fills 85% of the square it sees
TERRAIN_SMOOTH_PX = 2.0


def cut_out(rgb):
    """The object on its plain background: an RGBA array whose alpha is 0 where the border's colour floods in."""
    import numpy as np
    from skimage.measure import label
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]]).astype(int)
    bg = np.median(border, axis=0)
    near = (np.abs(rgb.astype(int) - bg).max(axis=2) <= BACKGROUND_TOLERANCE)
    regions = label(near, connectivity=1)
    edge = set(np.unique(np.concatenate([regions[0], regions[-1], regions[:, 0], regions[:, -1]]))) - {0}
    background = np.isin(regions, list(edge))
    if background.all():
        raise ValueError("the picture is all background: no object to turn into a model")
    alpha = np.where(background, 0, 255).astype(np.uint8)
    return np.dstack([rgb, alpha])


def framed(rgba, ratio: float = FOREGROUND_RATIO):
    """Crop to the object, pad it square and centre it on TripoSR's grey, like TripoSR's resize_foreground."""
    import numpy as np
    ys, xs = np.where(rgba[..., 3] > 0)
    fg = rgba[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    side = max(fg.shape[:2])
    full = int(side / ratio)
    canvas = np.zeros((full, full, 4), dtype=np.uint8)
    y0, x0 = (full - fg.shape[0]) // 2, (full - fg.shape[1]) // 2
    canvas[y0:y0 + fg.shape[0], x0:x0 + fg.shape[1]] = fg
    a = canvas[..., 3:4].astype(np.float32) / 255.0
    return (canvas[..., :3].astype(np.float32) * a + 127.5 * (1 - a)).astype(np.uint8)


def standing(vertices, height: float):
    """TripoSR's Z-up mesh as Godot's Y-up, centred on x/z, feet on y=0 and `height` metres tall."""
    import numpy as np
    v = np.asarray(vertices, dtype=np.float64)
    v = np.stack([v[:, 0], v[:, 2], -v[:, 1]], axis=1)
    v[:, 0] -= (v[:, 0].min() + v[:, 0].max()) / 2
    v[:, 2] -= (v[:, 2].min() + v[:, 2].max()) / 2
    v[:, 1] -= v[:, 1].min()
    tall = v[:, 1].max()
    return v * (height / tall) if tall > 0 else v


def seamless(model, x: bool = True, y: bool = True) -> int:
    """Makes every padded convolution in `model` wrap round its left/right (x) and top/bottom (y) edges, so the
    picture it draws tiles without seams. Returns how many convolutions were changed."""
    import torch
    import torch.nn.functional as F
    changed = 0
    for conv in model.modules():
        if not isinstance(conv, torch.nn.Conv2d) or conv.padding == (0, 0) or isinstance(conv.padding, str):
            continue
        ph, pw = conv.padding
        conv.padding = (0, 0)

        def forward(inp, conv=conv, ph=ph, pw=pw):
            inp = F.pad(inp, (pw, pw, 0, 0), mode="circular" if x else "constant")
            inp = F.pad(inp, (0, 0, ph, ph), mode="circular" if y else "constant")
            return conv._conv_forward(inp, conv.weight, conv.bias)
        conv.forward = forward
        changed += 1
    return changed


def make_image(a) -> dict:
    """SDXS draws in one step, with no guidance (it was distilled that way)."""
    os.environ["HF_HUB_OFFLINE"] = "1"  # everything is in --model; never reach for the internet
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    import torch
    from diffusers import StableDiffusionPipeline
    torch.set_num_threads(max(1, a.threads))
    pipe = StableDiffusionPipeline.from_pretrained(a.model, torch_dtype=torch.float32, safety_checker=None,
                                                   requires_safety_checker=False, local_files_only=True)
    pipe.set_progress_bar_config(disable=True)
    if a.tile != "none":
        for part in (pipe.unet, pipe.vae):
            seamless(part, x=True, y=a.tile == "xy")
    seed = a.seed if a.seed >= 0 else random.randrange(2 ** 31)
    with torch.no_grad():
        picture = pipe(a.prompt, num_inference_steps=1, guidance_scale=0.0, width=a.width, height=a.height,
                       generator=torch.Generator().manual_seed(seed)).images[0]
    picture.save(a.out)
    return {"ok": True, "out": a.out, "seed": seed, "size": list(picture.size)}


def _offline_triposr(src: str, weights: str) -> None:
    """TripoSR imports rembg and the compiled torchmcubes and fetches DINO's config from the internet; Jarvis gives it
    scikit-image's marching cubes, its own cut-out, and the pinned config instead."""
    import numpy as np
    import torch
    from skimage.measure import marching_cubes as skimage_mc

    def marching_cubes(volume, threshold):
        v, f, _, _ = skimage_mc(volume.detach().cpu().numpy(), threshold)
        return (torch.from_numpy(np.ascontiguousarray(v[:, ::-1])).float(),
                torch.from_numpy(f.astype(np.int64)))

    mc = types.ModuleType("torchmcubes")
    mc.marching_cubes = marching_cubes
    sys.modules["torchmcubes"] = mc
    sys.modules.setdefault("rembg", types.ModuleType("rembg"))
    sys.path.insert(0, src)
    import tsr.models.tokenizers.image as image_tokenizer
    dino = os.path.join(weights, "dino-vitb16.json")
    image_tokenizer.hf_hub_download = lambda repo_id, filename, **kw: dino


def make_model(a) -> dict:
    import numpy as np
    import torch
    import trimesh
    from PIL import Image
    torch.set_num_threads(max(1, os.cpu_count() or 1))
    _offline_triposr(a.src, a.weights)
    from tsr.system import TSR
    picture = framed(cut_out(np.array(Image.open(a.image).convert("RGB"))))
    model = TSR.from_pretrained(a.weights, config_name="config.yaml", weight_name="model.ckpt")
    model.renderer.set_chunk_size(8192)
    with torch.no_grad():
        codes = model([Image.fromarray(picture)], device="cpu")
    mesh = model.extract_mesh(codes, True, resolution=a.resolution)[0]
    if len(mesh.faces) == 0:
        raise ValueError("TripoSR found no solid shape in the picture")
    out = trimesh.Trimesh(standing(mesh.vertices, a.height), mesh.faces,
                          vertex_colors=mesh.visual.vertex_colors, process=False)
    out.export(a.out)
    return {"ok": True, "out": a.out, "faces": int(len(out.faces)), "size_m": [round(float(x), 3) for x in out.extents]}


def make_terrain(a) -> dict:
    import numpy as np
    import trimesh
    from PIL import Image, ImageFilter
    n = a.grid + 1
    hm = Image.open(a.heightmap).convert("L").filter(ImageFilter.GaussianBlur(TERRAIN_SMOOTH_PX))
    h = np.asarray(hm.resize((n, n), Image.BILINEAR), dtype=np.float64) / 255.0
    lin = np.linspace(-a.size / 2, a.size / 2, n)
    xs, zs = np.meshgrid(lin, lin)
    vertices = np.stack([xs.ravel(), (h * a.height).ravel(), zs.ravel()], axis=1)
    idx = np.arange(n * n).reshape(n, n)
    tl, tr, bl, br = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    faces = np.concatenate([np.stack([tl, bl, tr], 1), np.stack([tr, bl, br], 1)])
    uv = np.stack([(xs.ravel() / a.size + 0.5) * a.tile, (zs.ravel() / a.size + 0.5) * a.tile], axis=1)
    texture = Image.open(a.texture).convert("RGB")
    material = trimesh.visual.material.PBRMaterial(baseColorTexture=texture, roughnessFactor=0.95,
                                                   metallicFactor=0.0)
    mesh = trimesh.Trimesh(vertices, faces, visual=trimesh.visual.TextureVisuals(uv=uv, material=material),
                           process=False)
    mesh.export(a.out)
    return {"ok": True, "out": a.out, "faces": int(len(faces)), "size_m": a.size,
            "height_m": round(float(h.max() - h.min()) * a.height, 2)}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="job", required=True)
    i = sub.add_parser("image")
    i.add_argument("--model", required=True)
    i.add_argument("--prompt", required=True)
    i.add_argument("--out", required=True)
    i.add_argument("--width", type=int, default=512)
    i.add_argument("--height", type=int, default=512)
    i.add_argument("--tile", choices=("xy", "x", "none"), default="none")
    i.add_argument("--seed", type=int, default=-1)
    i.add_argument("--threads", type=int, default=max(1, os.cpu_count() or 1))
    m = sub.add_parser("model")
    m.add_argument("--src", required=True)
    m.add_argument("--weights", required=True)
    m.add_argument("--image", required=True)
    m.add_argument("--out", required=True)
    m.add_argument("--height", type=float, default=2.0)
    m.add_argument("--resolution", type=int, default=160)
    t = sub.add_parser("terrain")
    t.add_argument("--heightmap", required=True)
    t.add_argument("--texture", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--size", type=float, default=200.0)
    t.add_argument("--height", type=float, default=20.0)
    t.add_argument("--grid", type=int, default=128)
    t.add_argument("--tile", type=float, default=16.0)
    return p


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    try:
        result = {"image": make_image, "model": make_model, "terrain": make_terrain}[a.job](a)
    except Exception as exc:  # the caller reads the reason from the JSON line
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
