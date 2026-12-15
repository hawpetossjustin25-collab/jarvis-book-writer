"""Runs inside the asset kit's own Python (JarvisBooks\\assets3d\\venv), never imported by Jarvis itself.

  python worker.py image   --model DIR --prompt TEXT --out OUT.png [--width N] [--height N] [--tile xy|x|none]
                           [--seed N] [--threads N] [--kind K] [--keep N] [--tries N] [--upscale WEIGHTS] [--maps]
  python worker.py model   --src DIR --weights DIR --image IN.png --out OUT.glb [--height M] [--resolution N]
                           [--faces N] [--bake N]
  python worker.py terrain --heightmap H.png --texture T.png --out OUT.glb [--size M] [--height M] [--tile N]
                           [--grid N] [--normal N.png]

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
PROMPT_TOKENS = 77  # CLIP reads 75 word pieces plus its start and end marks; the rest is cut off without a word
NORMAL_STRENGTH = 6.0  # how steep a full black-to-white step in the texture's brightness is in its normal map
QUERY_CHUNK = 65536  # TripoSR colour queries per batch while baking
UPSCALE_PAD = 34  # pixels wrapped (or mirrored) round the picture before upscaling, trimmed after: 34 3x3 layers see that far


def srgb_to_linear(rgb8):
    """Picture colours (sRGB) as glTF's vertex colours (linear light): without it a red roof shows pink."""
    import numpy as np
    c = np.asarray(rgb8, dtype=np.float64) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.clip(np.round(lin * 255.0), 0, 255).astype(np.uint8)


def tsr_marching_cubes(volume, threshold):
    """torchmcubes' marching cubes for TripoSR, from scikit-image. TripoSR passes density minus its threshold (inside is
    positive: extract_mesh and MarchingCubeHelper each negate it) and swaps x and z itself afterwards. scikit-image
    winds each face the other way from torchmcubes, so the points are swapped back and each face's corners reversed;
    without the reversal every model came out inside out (a one-sided material showed the inside of the back walls)."""
    import numpy as np
    from skimage.measure import marching_cubes as skimage_mc
    v, f, _, _ = skimage_mc(volume, threshold)
    return np.ascontiguousarray(v[:, ::-1]), np.ascontiguousarray(f[:, ::-1])


def signed_volume(vertices, faces) -> float:
    """Positive when the faces of a closed mesh point outward."""
    import numpy as np
    v = np.asarray(vertices, dtype=np.float64)[np.asarray(faces)]
    return float(np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() / 6.0)


def fit_prompt(text: str, keep: int, count) -> tuple[str, list[str]]:
    """Drops the last comma-separated parts (the least important) until `count` says the prompt fits CLIP's 77 word
    pieces. The first `keep` parts (the framing, like "single object, plain white background") and the subject after
    them always stay."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    kept, dropped = list(parts), []
    while len(kept) > keep + 1 and count(", ".join(kept)) > PROMPT_TOKENS:
        dropped.insert(0, kept.pop())
    return ", ".join(kept), dropped


def _bands(gray, wrap: bool):
    """Medium (stone- or plank-sized) and coarse (wall- or patch-sized) contrast of a grey picture in 0..1, and the
    share of speckle pixels: ones far from their 3x3 neighbours' median."""
    import numpy as np
    from scipy.ndimage import gaussian_filter, median_filter
    mode = "wrap" if wrap else "reflect"
    b1, b4, b8 = (gaussian_filter(gray, r, mode=mode) for r in (1, 4, 8))
    speckle = float((np.abs(gray - median_filter(gray, 3, mode=mode)) > 0.1).mean())
    return float(np.abs(b1 - b4).mean()), float(np.abs(b4 - b8).mean()), speckle


def _seam(gray, axis: int) -> float:
    """How the jump across the wrap-round edge compares with the sharpest column-to-column jumps inside (about 1 or
    less: no seam). Compared with the sharp ones, not the average, so a mortar line on the edge isn't a seam."""
    import numpy as np
    a = gray if axis == 1 else gray.T
    inside = float(np.percentile(np.abs(np.diff(a, axis=1)).mean(axis=0), 90)) + 1e-6
    return float(np.abs(a[:, 0] - a[:, -1]).mean()) / inside


def _gray(rgb):
    import numpy as np
    return np.asarray(rgb, dtype=np.float64).mean(axis=2) / 255.0


def texture_score(rgb, tile: str = "xy") -> float:
    """Clear stone-, plank- or patch-sized shapes score high; speckle (what "high detail, sharp focus" drew on SDXS)
    and flat colour score low; a visible seam where it tiles costs points."""
    g = _bands_of(rgb, tile != "none")
    seams = [_seam(g[3], 1)] + ([_seam(g[3], 0)] if tile == "xy" else [])
    return g[0] + g[1] - g[2] - 0.05 * sum(max(0.0, s - 1.5) for s in seams)


def sky_score(rgb) -> float:
    """Some cloud and colour shape, no speckle, and no seam where the panorama wraps round."""
    mid, coarse, speckle, g = _bands_of(rgb, True)
    return mid + coarse + 0.2 * float(g.std()) - speckle - 0.05 * max(0.0, _seam(g, 1) - 1.5)


def heightmap_score(rgb) -> float:
    """A good heightmap uses most of black to white (real hills and valleys) and changes smoothly."""
    import numpy as np
    mid, _, speckle, g = _bands_of(rgb, False)
    lo, hi = np.percentile(g, [5, 95])
    return float(hi - lo) - 4.0 * mid - 4.0 * speckle


def _bands_of(rgb, wrap: bool):
    g = _gray(rgb)
    return (*_bands(g, wrap), g)


def object_score(rgb) -> float:
    """TripoSR's best input: one object that cuts out cleanly, isn't tiny or filling the frame, and doesn't run off
    the edges (ground spreading to the borders). A picture whose background can't be cut out scores -1."""
    import numpy as np
    from skimage.measure import label
    try:
        alpha = cut_out(np.asarray(rgb))[..., 3] > 0
    except ValueError:
        return -1.0
    fill = float(alpha.mean())
    if fill > 0.97:
        return -1.0  # no plain background: a scene, not an object
    parts = label(alpha, connectivity=2)
    main = float(np.bincount(parts.ravel())[1:].max()) / max(1, int(alpha.sum()))
    m = max(2, alpha.shape[0] // 50)
    edge = np.concatenate([alpha[:m].ravel(), alpha[-m:].ravel(), alpha[:, :m].ravel(), alpha[:, -m:].ravel()]).mean()
    return main - 0.5 * max(0.0, fill - 0.6) - 0.5 * max(0.0, 0.15 - fill) - float(edge)


SCORES = {"texture": texture_score, "sky": sky_score, "heightmap": heightmap_score, "object": object_score}


def score(kind: str, rgb, tile: str = "none") -> float:
    if kind == "texture":
        return texture_score(rgb, tile)
    return SCORES[kind](rgb) if kind in SCORES else 0.0


def material_maps(rgb, strength: float = NORMAL_STRENGTH, wrap: bool = True):
    """A normal map (which way each pixel faces, so light catches mortar lines and wood grain; OpenGL/glTF style,
    green up) and a roughness map (crevices rougher), both from the texture's brightness and both tiling like it."""
    import numpy as np
    g = _gray(rgb)
    if wrap:
        dx = (np.roll(g, -1, 1) - np.roll(g, 1, 1)) * 0.5
        dy = (np.roll(g, -1, 0) - np.roll(g, 1, 0)) * 0.5
    else:
        dy, dx = np.gradient(g)
    n = np.dstack([-dx * strength, dy * strength, np.ones_like(g)])
    n /= np.linalg.norm(n, axis=2, keepdims=True)
    normal = np.round((n * 0.5 + 0.5) * 255).astype(np.uint8)
    lo, hi = np.percentile(g, [2, 98])
    t = np.clip((g - lo) / max(1e-6, hi - lo), 0, 1)
    rough = np.round((0.95 - 0.35 * t) * 255).astype(np.uint8)
    return normal, rough


def rasterize(vertices, faces, uvs, res: int):
    """Each texel's 3D point on the mesh (rows top-down, the way glTF reads pictures) and which texels a face covers."""
    import numpy as np
    v = np.asarray(vertices, dtype=np.float64)
    pos = np.zeros((res, res, 3), dtype=np.float64)
    mask = np.zeros((res, res), dtype=bool)
    px = np.stack([np.asarray(uvs)[:, 0] * res - 0.5, (1.0 - np.asarray(uvs)[:, 1]) * res - 0.5], axis=1)
    for a, b, c in np.asarray(faces):
        pa, pb, pc = px[a], px[b], px[c]
        x0, x1 = int(max(0, np.floor(min(pa[0], pb[0], pc[0])))), int(min(res - 1, np.ceil(max(pa[0], pb[0], pc[0]))))
        y0, y1 = int(max(0, np.floor(min(pa[1], pb[1], pc[1])))), int(min(res - 1, np.ceil(max(pa[1], pb[1], pc[1]))))
        if x1 < x0 or y1 < y0:
            continue
        area = (pb[0] - pa[0]) * (pc[1] - pa[1]) - (pb[1] - pa[1]) * (pc[0] - pa[0])
        if abs(area) < 1e-12:
            continue
        ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        w1 = ((xs - pa[0]) * (pc[1] - pa[1]) - (ys - pa[1]) * (pc[0] - pa[0])) / area
        w2 = ((pb[0] - pa[0]) * (ys - pa[1]) - (pb[1] - pa[1]) * (xs - pa[0])) / area
        w0 = 1.0 - w1 - w2
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        if not inside.any():
            continue
        yy, xx = ys[inside], xs[inside]
        pos[yy, xx] = w0[inside, None] * v[a] + w1[inside, None] * v[b] + w2[inside, None] * v[c]
        mask[yy, xx] = True
    return pos, mask


def fill_gaps(image, mask):
    """Every texel no face covers takes the colour of the nearest covered one, so the blurrier, smaller copies of the
    texture a game draws far away don't bleed black round the pieces' edges."""
    from scipy.ndimage import distance_transform_edt
    if mask.all() or not mask.any():
        return image
    _, (iy, ix) = distance_transform_edt(~mask, return_indices=True)
    return image[iy, ix]


def welded(vertices, faces):
    """Marching cubes repeats a point where cubes meet; one point each (and no faces left with two equal corners)
    makes the mesh closed, which simplification needs to reach its target."""
    import numpy as np
    points, index = np.unique(np.round(np.asarray(vertices, np.float64), 6), axis=0, return_inverse=True)
    f = index.reshape(-1)[np.asarray(faces)]
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    return points, f


def decimate(vertices, faces, target: int):
    """The shape cut to at most `target` faces (quadric simplification), for a game's frame rate."""
    import numpy as np
    if target <= 0 or len(faces) <= target:
        return np.asarray(vertices), np.asarray(faces)
    import fast_simplification  # only here: a kit from before the detail tools doesn't have it
    v, f = welded(vertices, faces)
    v, f = v.astype(np.float32), f.astype(np.int32)
    aim = int(target)
    for _ in range(4):  # its target is approximate on an open mesh: aim lower until it's within budget
        v, f = fast_simplification.simplify(v, f, target_count=aim)
        if len(f) <= target:
            break
        aim = max(4, int(aim * target / len(f)) - 1)
    return np.asarray(v, np.float64), np.asarray(f, np.int64)


class _SRVGG:
    """Real-ESRGAN's SRVGGNetCompact (realesr-general-x4v3: 64 features, 32 layers, x4), built on first use."""

    def __new__(cls, feat: int = 64, conv: int = 32, up: int = 4):
        import torch.nn as nn
        import torch.nn.functional as F

        class Net(nn.Module):
            def __init__(self):
                super().__init__()
                self.up = up
                body = [nn.Conv2d(3, feat, 3, 1, 1), nn.PReLU(feat)]
                for _ in range(conv):
                    body += [nn.Conv2d(feat, feat, 3, 1, 1), nn.PReLU(feat)]
                body.append(nn.Conv2d(feat, 3 * up * up, 3, 1, 1))
                self.body = nn.ModuleList(body)
                self.shuffle = nn.PixelShuffle(up)

            def forward(self, x):
                out = x
                for layer in self.body:
                    out = layer(out)
                return self.shuffle(out) + F.interpolate(x, scale_factor=self.up, mode="nearest")
        return Net()


def upscale(picture, weights: str, tile: str = "none"):
    """Four times the size with Real-ESRGAN. The picture is wrapped round (tiling textures, skies left/right) or
    mirrored by a few pixels first and trimmed after, so edges don't get a seam."""
    import numpy as np
    import torch
    import torch.nn.functional as F
    from PIL import Image
    net = _SRVGG()
    net.load_state_dict(torch.load(weights, map_location="cpu", weights_only=True)["params"])
    net.eval()
    x = torch.from_numpy(np.asarray(picture.convert("RGB"), dtype=np.float32) / 255.0).permute(2, 0, 1)[None]
    p = UPSCALE_PAD
    x = F.pad(x, (p, p, 0, 0), mode="circular" if tile in ("x", "xy") else "reflect")
    x = F.pad(x, (0, 0, p, p), mode="circular" if tile == "xy" else "reflect")
    with torch.no_grad():
        y = net(x).clamp(0, 1)[0, :, 4 * p:-4 * p, 4 * p:-4 * p]
    return Image.fromarray(np.round(y.permute(1, 2, 0).numpy() * 255).astype(np.uint8))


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
    """SDXS draws in one step, with no guidance (it was distilled that way). With --tries it draws that many seeds
    and keeps the one the kind's score likes best; --upscale makes it 4 times bigger; --maps adds normal and
    roughness maps beside a texture."""
    os.environ["HF_HUB_OFFLINE"] = "1"  # everything is in --model; never reach for the internet
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    import numpy as np
    import torch
    from diffusers import StableDiffusionPipeline
    from PIL import Image
    torch.set_num_threads(max(1, a.threads))
    pipe = StableDiffusionPipeline.from_pretrained(a.model, torch_dtype=torch.float32, safety_checker=None,
                                                   requires_safety_checker=False, local_files_only=True)
    pipe.set_progress_bar_config(disable=True)
    if a.tile != "none":
        for part in (pipe.unet, pipe.vae):
            seamless(part, x=True, y=a.tile == "xy")
    prompt, dropped = fit_prompt(a.prompt, a.keep, lambda t: len(pipe.tokenizer(t).input_ids))
    first = a.seed if a.seed >= 0 else random.randrange(2 ** 31 - 64)
    tries = max(1, a.tries) if a.kind in SCORES else 1
    best = None
    seeds, scores = [], []
    for seed in range(first, first + tries):
        with torch.no_grad():
            picture = pipe(prompt, num_inference_steps=1, guidance_scale=0.0, width=a.width, height=a.height,
                           generator=torch.Generator().manual_seed(seed)).images[0]
        mark = round(score(a.kind, np.asarray(picture), a.tile), 4) if tries > 1 else 0.0
        seeds.append(seed)
        scores.append(mark)
        if best is None or mark > best[0]:
            best = (mark, seed, picture)
    _, seed, picture = best
    del pipe
    if a.upscale:
        picture = upscale(picture, a.upscale, a.tile)
    picture.save(a.out)
    result = {"ok": True, "out": a.out, "seed": seed, "size": list(picture.size), "prompt": prompt,
              "dropped": dropped, "seeds": seeds, "scores": scores, "upscaled": bool(a.upscale)}
    if a.maps:
        normal, rough = material_maps(np.asarray(picture), wrap=a.tile == "xy")
        stem, _ = os.path.splitext(a.out)
        Image.fromarray(normal).save(stem + "_normal.png")
        Image.fromarray(rough).save(stem + "_rough.png")
        result["maps"] = {"normal": stem + "_normal.png", "roughness": stem + "_rough.png"}
    return result


def _offline_triposr(src: str, weights: str) -> None:
    """TripoSR imports rembg and the compiled torchmcubes and fetches DINO's config from the internet; Jarvis gives it
    scikit-image's marching cubes, its own cut-out, and the pinned config instead."""
    import numpy as np
    import torch

    def marching_cubes(volume, threshold):
        v, f = tsr_marching_cubes(volume.detach().cpu().numpy(), threshold)
        return torch.from_numpy(v.copy()).float(), torch.from_numpy(f.astype(np.int64))

    mc = types.ModuleType("torchmcubes")
    mc.marching_cubes = marching_cubes
    sys.modules["torchmcubes"] = mc
    sys.modules.setdefault("rembg", types.ModuleType("rembg"))
    sys.path.insert(0, src)
    import tsr.models.tokenizers.image as image_tokenizer
    dino = os.path.join(weights, "dino-vitb16.json")
    image_tokenizer.hf_hub_download = lambda repo_id, filename, **kw: dino


def _colours(model, code, points):
    """TripoSR's own colour (sRGB, 0..1) at each 3D point, in batches."""
    import numpy as np
    import torch
    out = []
    with torch.no_grad():
        for i in range(0, len(points), QUERY_CHUNK):
            chunk = torch.as_tensor(np.asarray(points[i:i + QUERY_CHUNK]), dtype=torch.float32)
            out.append(model.renderer.query_triplane(model.decoder, chunk, code)["color"].numpy())
    return np.clip(np.concatenate(out) if out else np.zeros((0, 3)), 0, 1)


def baked(model, code, vertices, faces, res: int):
    """The mesh unwrapped flat (xatlas) and TripoSR's colours painted into a res x res texture: (vertices, faces,
    uvs, texture picture). Colours stay sRGB, the way glTF reads a base colour texture."""
    import numpy as np
    import xatlas
    from PIL import Image
    atlas = xatlas.Atlas()
    atlas.add_mesh(np.asarray(vertices, np.float32), np.asarray(faces, np.uint32))
    pack = xatlas.PackOptions()
    pack.resolution = res
    pack.padding = max(2, res // 256)
    pack.bilinear = True
    atlas.generate(pack_options=pack)
    vmap, idx, uvs = atlas[0]
    v = np.asarray(vertices)[vmap]
    pos, mask = rasterize(v, idx, uvs, res)
    colour = np.zeros((res, res, 3))
    colour[mask] = _colours(model, code, pos[mask])
    colour = fill_gaps(colour, mask)
    texture = Image.fromarray(np.round(colour * 255).astype(np.uint8))
    return v, np.asarray(idx, np.int64), np.asarray(uvs, np.float64), texture


def make_model(a) -> dict:
    """TripoSR's shape; with --faces cut to that many faces; with --bake a res x res colour texture instead of
    per-corner colours. If baking fails the model keeps per-corner colours and says why in "note"."""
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
    mesh = model.extract_mesh(codes, False, resolution=a.resolution)[0]
    if len(mesh.faces) == 0:
        raise ValueError("TripoSR found no solid shape in the picture")
    v, f = decimate(mesh.vertices, mesh.faces, a.faces)
    result, out = {}, None
    if a.bake:
        try:
            bv, bf, uvs, texture = baked(model, codes[0], v, f, a.bake)
            material = trimesh.visual.material.PBRMaterial(baseColorTexture=texture, roughnessFactor=0.9,
                                                           metallicFactor=0.0)
            out = trimesh.Trimesh(standing(bv, a.height), bf,
                                  visual=trimesh.visual.TextureVisuals(uv=uvs, material=material), process=False)
            result["texture"] = a.bake
        except Exception as exc:  # the game still gets the model, with per-corner colours
            result["note"] = f"texture baking failed ({type(exc).__name__}: {exc}); kept per-corner colours"
    if out is None:
        rgb = srgb_to_linear(np.round(_colours(model, codes[0], v) * 255))
        colours = np.hstack([rgb, np.full((len(rgb), 1), 255, np.uint8)])
        out = trimesh.Trimesh(standing(v, a.height), f, vertex_colors=colours, process=False)
    out.export(a.out)
    return {"ok": True, "out": a.out, "faces": int(len(out.faces)),
            "size_m": [round(float(x), 3) for x in out.extents], **result}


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
    normal = Image.open(a.normal).convert("RGB") if a.normal else None
    material = trimesh.visual.material.PBRMaterial(baseColorTexture=texture, normalTexture=normal,
                                                   roughnessFactor=0.95, metallicFactor=0.0)
    mesh = trimesh.Trimesh(vertices, faces, visual=trimesh.visual.TextureVisuals(uv=uv, material=material),
                           process=False)
    mesh.export(a.out)
    return {"ok": True, "out": a.out, "faces": int(len(faces)), "size_m": a.size,
            "height_m": round(float(h.max() - h.min()) * a.height, 2), "normal_map": bool(a.normal)}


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
    i.add_argument("--kind", default="picture")
    i.add_argument("--keep", type=int, default=1)
    i.add_argument("--tries", type=int, default=1)
    i.add_argument("--upscale", default="")
    i.add_argument("--maps", action="store_true")
    m = sub.add_parser("model")
    m.add_argument("--src", required=True)
    m.add_argument("--weights", required=True)
    m.add_argument("--image", required=True)
    m.add_argument("--out", required=True)
    m.add_argument("--height", type=float, default=2.0)
    m.add_argument("--resolution", type=int, default=160)
    m.add_argument("--faces", type=int, default=0)
    m.add_argument("--bake", type=int, default=0)
    t = sub.add_parser("terrain")
    t.add_argument("--heightmap", required=True)
    t.add_argument("--texture", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--size", type=float, default=200.0)
    t.add_argument("--height", type=float, default=20.0)
    t.add_argument("--grid", type=int, default=128)
    t.add_argument("--tile", type=float, default=16.0)
    t.add_argument("--normal", default="")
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
