"""The asset tests of the Universal Super Test Suite (UQIE stages 5 and 6): 3D models with their geometry, UVs,
materials and animation (glTF 2.0, .glb or .gltf), textures and artwork (PNG, JPEG), Krita documents (.kra),
Material Maker graphs (.ptex) and Godot scenes and materials (.tscn, .tres). Everything here reads the files
directly with the standard library, so it runs on the laptop without Blender, Godot or Krita open.

A file that loads in an app is not automatically right: the model can still have triangles with no area, normals
that aren't unit length, UVs that point nowhere, a texture its material can't find, or an animation whose keys go
backwards in time. Each test returns a quality.checks.Check, so its result is stored as evidence like every other."""
from __future__ import annotations

import base64
import json
import math
import re
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Callable, Optional
from xml.etree import ElementTree

from jarvis_books.quality.checks import Check

# ---- budgets (one game asset on the laptop's integrated graphics) ------------------------------------------------
MAX_TRIANGLES = 500_000
MIN_SIZE_M, MAX_SIZE_M = 0.001, 10_000.0
MAX_TEXTURE = 16_384
MAX_PIXEL_BYTES = MAX_TEXTURE * (MAX_TEXTURE * 4 + 1)  # 16,384 x 16,384 RGBA, 8-bit, plus each row's filter byte
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
NORMAL_TOL = 0.01
SKIP_DIRS = {".git", ".godot", ".import", ".worldcraft", "__pycache__", "node_modules", ".jarvis-uqie"}
MAX_ASSETS = 2_000

KINDS = {".glb": "3d model", ".gltf": "3d model", ".png": "texture", ".jpg": "texture", ".jpeg": "texture",
         ".kra": "artwork", ".ptex": "material", ".tscn": "game scene", ".tres": "game scene"}
GLB_MAGIC, CHUNK_JSON, CHUNK_BIN = 0x46546C67, 0x4E4F534A, 0x004E4942
COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
CTYPES = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
SUPPORTED_EXTENSIONS = {"KHR_materials_emissive_strength", "KHR_texture_transform", "KHR_materials_unlit",
                        "KHR_mesh_quantization", "KHR_lights_punctual", "KHR_materials_ior",
                        "KHR_materials_specular", "KHR_materials_transmission", "KHR_materials_clearcoat",
                        "KHR_materials_sheen", "KHR_materials_volume", "KHR_texture_basisu", "EXT_texture_webp"}
INTERPOLATIONS = {"LINEAR", "STEP", "CUBICSPLINE"}
PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
NORMAL_NAME = re.compile(r"(^|[_\-. ])(normal|nrm|nor|n)([_\-. ]|$)", re.I)
EXT_RESOURCE = re.compile(r'\[ext_resource\b([^\]]*)\]')
ATTR = re.compile(r'(\w+)="([^"]*)"')
MATERIAL_TYPES = {"StandardMaterial3D", "ORMMaterial3D", "ShaderMaterial", "CanvasItemMaterial"}
UNIT = re.compile(r"^\s*(\w+)\s*=\s*(-?[0-9.]+(?:e-?\d+)?)\s*$", re.M)


class AssetError(Exception):
    """The file can't be read as the format it claims to be."""


def _verdict(expected: str, problems: list[str], limits: list[str], fine: str, **measurements) -> Check:
    if problems:
        return Check("FAILED", expected, "; ".join(problems[:8]), measurements,
                     logs="\n".join(problems + limits), repair="")
    if limits:
        return Check("PASSED WITH LIMITATIONS", expected, "; ".join(limits[:8]), measurements,
                     logs="\n".join(limits))
    return Check("PASSED", expected, fine, measurements)


def _unreadable(expected: str, exc: Exception) -> Check:
    return Check("FAILED", expected, f"the file can't be read: {exc}", logs=repr(exc), repair="")


# ---- glTF 2.0 -------------------------------------------------------------------------------------------------------
class Gltf:
    """A parsed glTF 2.0 file (.glb or .gltf with its buffers) with typed accessor reads."""

    def __init__(self, path: Path):
        self.path = Path(path)
        raw = self.path.read_bytes()
        self.problems: list[str] = []
        if self.path.suffix.lower() == ".glb":
            self.doc, bin_chunk = self._glb(raw)
        else:
            try:
                self.doc, bin_chunk = json.loads(raw.decode("utf-8")), None
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AssetError(f"the .gltf isn't JSON: {exc}")
        if not isinstance(self.doc, dict):
            raise AssetError("the glTF JSON isn't an object")
        self.buffers: list[Optional[bytes]] = []
        for i, b in enumerate(self.doc.get("buffers", [])):
            self.buffers.append(self._buffer(i, b, bin_chunk))

    @staticmethod
    def _glb(raw: bytes) -> tuple[dict, Optional[bytes]]:
        if len(raw) < 20:
            raise AssetError("the .glb is shorter than its 12-byte header and first chunk")
        magic, version, length = struct.unpack_from("<III", raw, 0)
        if magic != GLB_MAGIC:
            raise AssetError("the .glb doesn't start with 'glTF'")
        if version != 2:
            raise AssetError(f"the .glb is glTF version {version}, Godot needs 2")
        if length != len(raw):
            raise AssetError(f"the .glb header says {length} bytes but the file has {len(raw)} (cut off?)")
        doc, bin_chunk, at = None, None, 12
        while at + 8 <= len(raw):
            size, kind = struct.unpack_from("<II", raw, at)
            body = raw[at + 8:at + 8 + size]
            if len(body) != size:
                raise AssetError("a .glb chunk runs past the end of the file")
            if kind == CHUNK_JSON and doc is None:
                try:
                    doc = json.loads(body.decode("utf-8").rstrip(" \x00"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise AssetError(f"the .glb JSON chunk isn't JSON: {exc}")
            elif kind == CHUNK_BIN and bin_chunk is None:
                bin_chunk = body
            at += 8 + size
        if doc is None:
            raise AssetError("the .glb has no JSON chunk")
        return doc, bin_chunk

    def _buffer(self, i: int, b: dict, bin_chunk: Optional[bytes]) -> Optional[bytes]:
        uri, length = b.get("uri"), b.get("byteLength", 0)
        data: Optional[bytes] = None
        if uri is None:
            data = bin_chunk if i == 0 else None
            if data is None:
                self.problems.append(f"buffer {i} has no uri and isn't the .glb's binary chunk")
        elif uri.startswith("data:"):
            try:
                data = base64.b64decode(uri.split(",", 1)[1])
            except (IndexError, ValueError):
                self.problems.append(f"buffer {i}'s embedded data isn't valid base64")
        else:
            f = self.path.parent / uri
            if f.is_file():
                data = f.read_bytes()
            else:
                self.problems.append(f"buffer {i} points at {uri}, which is missing")
        if data is not None and len(data) < length:
            self.problems.append(f"buffer {i} is {len(data)} bytes but says {length}")
            data = None
        return data

    def items(self, key: str) -> list:
        v = self.doc.get(key, [])
        return v if isinstance(v, list) else []

    def accessor(self, index: int) -> list[tuple]:
        """The accessor's elements as tuples; raises AssetError when it reads outside its buffer."""
        accs = self.items("accessors")
        if not isinstance(index, int) or not 0 <= index < len(accs):
            raise AssetError(f"accessor {index} doesn't exist")
        a = accs[index]
        n, ncomp = a.get("count", 0), COMPONENTS.get(a.get("type"))
        fmt = CTYPES.get(a.get("componentType"))
        if ncomp is None or fmt is None:
            raise AssetError(f"accessor {index} has an unknown type {a.get('type')}/{a.get('componentType')}")
        if "sparse" in a:
            raise AssetError(f"accessor {index} is sparse, which these tests don't read yet")
        if "bufferView" not in a:
            return [tuple([0] * ncomp)] * n
        views = self.items("bufferViews")
        v = a["bufferView"]
        if not isinstance(v, int) or not 0 <= v < len(views):
            raise AssetError(f"accessor {index} uses buffer view {v}, which doesn't exist")
        view = views[v]
        b = view.get("buffer", 0)
        data = self.buffers[b] if isinstance(b, int) and 0 <= b < len(self.buffers) else None
        if data is None:
            raise AssetError(f"accessor {index}'s buffer {b} couldn't be read")
        code, size = fmt
        elem = ncomp * size
        stride = view.get("byteStride") or elem
        start = view.get("byteOffset", 0) + a.get("byteOffset", 0)
        end_view = view.get("byteOffset", 0) + view.get("byteLength", 0)
        need = start + (n - 1) * stride + elem if n else start
        if end_view > len(data) or need > end_view:
            raise AssetError(f"accessor {index} reads {need} bytes but its buffer view ends at "
                             f"{min(end_view, len(data))}")
        unpack = struct.Struct("<" + code * ncomp).unpack_from
        return [unpack(data, start + k * stride) for k in range(n)]


def _finite(rows: list[tuple]) -> bool:
    return all(math.isfinite(x) for row in rows for x in row)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _len(v) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _triangles(g: Gltf, prim: dict, count: int, label: str, problems: list[str]) -> list[tuple[int, int, int]]:
    mode = prim.get("mode", 4)
    if mode != 4:
        return []
    if "indices" in prim:
        idx = [r[0] for r in g.accessor(prim["indices"])]
        bad = [i for i in idx if i >= count]
        if bad:
            problems.append(f"{label}: {len(bad)} indices point past its {count} vertices (first {bad[0]})")
            return []
    else:
        idx = list(range(count))
    if len(idx) % 3:
        problems.append(f"{label}: {len(idx)} indices isn't a whole number of triangles")
    return [(idx[k], idx[k + 1], idx[k + 2]) for k in range(0, len(idx) - 2, 3)]


def mesh_geometry(path: Path) -> Check:
    """Geometry integrity, degenerate triangles, normals, UVs, polygon count, size, non-manifold edges and the
    collision shape Godot builds from a -col or -colonly node."""
    expected = ("every mesh reads inside its buffers, has no triangles without area, unit-length normals, UVs, at "
                f"most {MAX_TRIANGLES:,} triangles and a size between 1 mm and 10 km")
    try:
        g = Gltf(path)
    except (AssetError, OSError) as exc:
        return _unreadable(expected, exc)
    problems, limits = list(g.problems), []
    tris_total = degenerate = no_uv = bad_normals = uv_outside = 0
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    nonmanifold = open_edges = 0
    meshes = g.items("meshes")
    if not meshes:
        problems.append("the file has no meshes")
    for mi, mesh in enumerate(meshes):
        for pi, prim in enumerate(mesh.get("primitives", [])):
            label = f"mesh {mesh.get('name') or mi} part {pi}"
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                problems.append(f"{label} has no POSITION attribute")
                continue
            try:
                pos = g.accessor(attrs["POSITION"])
                if not _finite(pos):
                    problems.append(f"{label} has NaN or infinite vertex positions")
                    continue
                for v in pos:
                    for k in range(3):
                        lo[k], hi[k] = min(lo[k], v[k]), max(hi[k], v[k])
                tris = _triangles(g, prim, len(pos), label, problems)
                tris_total += len(tris)
                edges: dict[tuple, int] = {}
                key = {i: tuple(round(c, 5) for c in pos[i]) for i in range(len(pos))}
                for a, b, c in tris:
                    if _len(_cross(_sub(pos[b], pos[a]), _sub(pos[c], pos[a]))) <= 1e-12:
                        degenerate += 1
                        continue
                    for e in ((a, b), (b, c), (c, a)):
                        k2 = tuple(sorted((key[e[0]], key[e[1]])))
                        edges[k2] = edges.get(k2, 0) + 1
                nonmanifold += sum(1 for n in edges.values() if n > 2)
                open_edges += sum(1 for n in edges.values() if n == 1)
                if "NORMAL" in attrs:
                    normals = g.accessor(attrs["NORMAL"])
                    if len(normals) != len(pos):
                        problems.append(f"{label} has {len(normals)} normals for {len(pos)} vertices")
                    bad_normals += sum(1 for n in normals if not math.isfinite(_len(n))
                                       or abs(_len(n) - 1) > NORMAL_TOL)
                else:
                    limits.append(f"{label} has no normals, so Godot works them out on import")
                if "TEXCOORD_0" in attrs:
                    uv = g.accessor(attrs["TEXCOORD_0"])
                    if len(uv) != len(pos):
                        problems.append(f"{label} has {len(uv)} UVs for {len(pos)} vertices")
                    elif not _finite(uv):
                        problems.append(f"{label} has NaN or infinite UVs")
                    else:
                        uv_outside += sum(1 for u in uv if not (-1e-4 <= u[0] <= 1.0001 and -1e-4 <= u[1] <= 1.0001))
                else:
                    no_uv += 1
                mat = prim.get("material")
                if mat is not None and not (isinstance(mat, int) and 0 <= mat < len(g.items("materials"))):
                    problems.append(f"{label} uses material {mat}, which doesn't exist")
            except AssetError as exc:
                problems.append(f"{label}: {exc}")
    if degenerate:
        problems.append(f"{degenerate} triangles have no area (degenerate)")
    if bad_normals:
        problems.append(f"{bad_normals} normals aren't unit length")
    if tris_total > MAX_TRIANGLES:
        problems.append(f"{tris_total:,} triangles is over the {MAX_TRIANGLES:,} budget for one asset")
    size = [round(hi[k] - lo[k], 4) for k in range(3)] if tris_total or math.isfinite(lo[0]) else [0, 0, 0]
    if math.isfinite(lo[0]):
        biggest = max(size)
        if biggest < MIN_SIZE_M:
            problems.append(f"the model is {biggest} m across, smaller than 1 mm (wrong export scale?)")
        elif biggest > MAX_SIZE_M:
            problems.append(f"the model is {biggest:,.0f} m across, more than 10 km (wrong export scale?)")
    if no_uv:
        limits.append(f"{no_uv} mesh parts have no UVs, so textures can't be placed on them")
    if uv_outside:
        limits.append(f"{uv_outside} UVs are outside 0-1 (fine for tiling, wrong for an atlas)")
    if nonmanifold:
        limits.append(f"{nonmanifold} edges are shared by more than 2 triangles (non-manifold)")
    names = [str(n.get("name", "")) for n in g.items("nodes")]
    collision = any(re.search(r"-(col|colonly|convcol|convcolonly)$", n) for n in names)
    lods = sum(1 for n in names if re.search(r"(_|-)lod\d+$", n, re.I))
    return _verdict(expected, problems, limits, f"{tris_total:,} triangles, {size[0]} x {size[1]} x {size[2]} m",
                    triangles=tris_total, size_m=size, degenerate=degenerate, open_edges=open_edges,
                    nonmanifold_edges=nonmanifold, collision_shape=collision, lod_levels=lods,
                    meshes=len(meshes), materials=len(g.items("materials")))


def mesh_export(path: Path) -> Check:
    """What an importer checks first: the glTF version, the extensions it must understand, and every buffer,
    image, texture and node reference."""
    expected = "glTF 2.0 with every buffer, image, texture, sampler, material and node reference resolving"
    try:
        g = Gltf(path)
    except (AssetError, OSError) as exc:
        return _unreadable(expected, exc)
    problems, limits = list(g.problems), []
    version = str(g.doc.get("asset", {}).get("version", ""))
    if not version.startswith("2."):
        problems.append(f"asset.version is {version or 'missing'}, Godot imports 2.0")
    unknown = set(g.doc.get("extensionsRequired", [])) - SUPPORTED_EXTENSIONS
    if unknown:
        problems.append(f"needs extensions Godot doesn't support: {', '.join(sorted(unknown))}")
    n = {k: len(g.items(k)) for k in ("bufferViews", "images", "textures", "samplers", "nodes", "meshes", "skins",
                                       "materials", "cameras", "scenes")}
    for i, v in enumerate(g.items("bufferViews")):
        b = v.get("buffer")
        if not (isinstance(b, int) and 0 <= b < len(g.buffers)):
            problems.append(f"buffer view {i} uses buffer {b}, which doesn't exist")
        elif g.buffers[b] is not None and v.get("byteOffset", 0) + v.get("byteLength", 0) > len(g.buffers[b]):
            problems.append(f"buffer view {i} runs past the end of buffer {b}")
    for i, im in enumerate(g.items("images")):
        if "uri" in im and not im["uri"].startswith("data:"):
            if not (g.path.parent / im["uri"]).is_file():
                problems.append(f"image {i} points at {im['uri']}, which is missing")
        elif "bufferView" in im and not 0 <= im["bufferView"] < n["bufferViews"]:
            problems.append(f"image {i} uses buffer view {im['bufferView']}, which doesn't exist")
        elif "uri" not in im and "bufferView" not in im:
            problems.append(f"image {i} has neither a uri nor a buffer view")
    for i, t in enumerate(g.items("textures")):
        if "source" in t and not 0 <= t["source"] < n["images"]:
            problems.append(f"texture {i} uses image {t['source']}, which doesn't exist")
        if "sampler" in t and not 0 <= t["sampler"] < n["samplers"]:
            problems.append(f"texture {i} uses sampler {t['sampler']}, which doesn't exist")
    for i, m in enumerate(g.items("materials")):
        pbr = m.get("pbrMetallicRoughness", {})
        refs = [pbr.get("baseColorTexture"), pbr.get("metallicRoughnessTexture"), m.get("normalTexture"),
                m.get("occlusionTexture"), m.get("emissiveTexture")]
        for r in refs:
            if r is not None and not 0 <= r.get("index", -1) < n["textures"]:
                problems.append(f"material {m.get('name') or i} uses texture {r.get('index')}, which doesn't exist")
        for key in ("metallicFactor", "roughnessFactor"):
            if key in pbr and not 0 <= pbr[key] <= 1:
                problems.append(f"material {m.get('name') or i} {key} is {pbr[key]}, outside 0-1")
    for i, nd in enumerate(g.items("nodes")):
        for c in nd.get("children", []):
            if not 0 <= c < n["nodes"]:
                problems.append(f"node {i} has child {c}, which doesn't exist")
        for key, total in (("mesh", n["meshes"]), ("skin", n["skins"]), ("camera", n["cameras"])):
            if key in nd and not 0 <= nd[key] < total:
                problems.append(f"node {i} uses {key} {nd[key]}, which doesn't exist")
    for i, s in enumerate(g.items("scenes")):
        for r in s.get("nodes", []):
            if not 0 <= r < n["nodes"]:
                problems.append(f"scene {i} has root node {r}, which doesn't exist")
    if not n["scenes"]:
        limits.append("the file has no scene, so importers pick the nodes themselves")
    return _verdict(expected, problems, limits, f"glTF {version}, {n['nodes']} nodes, {n['materials']} materials, "
                    f"{n['images']} images", version=version, **n)


def mesh_animation(path: Path) -> Check:
    """Animation keys and skins: channels point at real nodes, key times go forward, every key has its value,
    every clip has a length, and a skin's bones are real, unique and joined in one hierarchy."""
    expected = ("every animation channel targets a real node with keys that go forward in time and a value per "
                "key; every skin's bones exist, are unique and hang from one root")
    try:
        g = Gltf(path)
    except (AssetError, OSError) as exc:
        return _unreadable(expected, exc)
    problems, limits = list(g.problems), []
    nodes = g.items("nodes")
    parent = {c: i for i, nd in enumerate(nodes) for c in nd.get("children", [])}
    clips = {}
    width = {"translation": 3, "rotation": 4, "scale": 3}
    for ai, anim in enumerate(g.items("animations")):
        name = anim.get("name") or f"animation {ai}"
        samplers = anim.get("samplers", [])
        length = 0.0
        for si, s in enumerate(samplers):
            if s.get("interpolation", "LINEAR") not in INTERPOLATIONS:
                problems.append(f"{name} sampler {si} has interpolation {s.get('interpolation')}")
            try:
                times = [r[0] for r in g.accessor(s.get("input"))]
                values = g.accessor(s.get("output"))
            except AssetError as exc:
                problems.append(f"{name} sampler {si}: {exc}")
                continue
            if not times:
                problems.append(f"{name} sampler {si} has no keys")
                continue
            if any(not math.isfinite(t) or t < 0 for t in times):
                problems.append(f"{name} sampler {si} has a negative or broken key time")
            if any(b <= a for a, b in zip(times, times[1:])):
                problems.append(f"{name} sampler {si} has key times that don't go forward")
            per = 3 if s.get("interpolation") == "CUBICSPLINE" else 1
            if len(values) % (len(times) * per):
                problems.append(f"{name} sampler {si} has {len(values)} values for {len(times)} keys")
            if not _finite(values):
                problems.append(f"{name} sampler {si} has NaN or infinite values")
            length = max(length, times[-1])
        for ci, ch in enumerate(anim.get("channels", [])):
            t = ch.get("target", {})
            if not 0 <= ch.get("sampler", -1) < len(samplers):
                problems.append(f"{name} channel {ci} uses sampler {ch.get('sampler')}, which doesn't exist")
            if "node" in t and not 0 <= t["node"] < len(nodes):
                problems.append(f"{name} channel {ci} moves node {t['node']}, which doesn't exist")
            path_ = t.get("path")
            if path_ not in ("translation", "rotation", "scale", "weights"):
                problems.append(f"{name} channel {ci} animates {path_!r}")
            elif path_ in width and 0 <= ch.get("sampler", -1) < len(samplers):
                acc = g.items("accessors")
                out = samplers[ch["sampler"]].get("output")
                if isinstance(out, int) and 0 <= out < len(acc) and COMPONENTS.get(acc[out].get("type")) != width[path_]:
                    problems.append(f"{name} channel {ci} animates {path_} with {acc[out].get('type')} values")
        if length <= 0:
            problems.append(f"{name} lasts 0 seconds")
        clips[name] = round(length, 4)
    for si, skin in enumerate(g.items("skins")):
        joints = skin.get("joints", [])
        label = skin.get("name") or f"skin {si}"
        missing = [j for j in joints if not 0 <= j < len(nodes)]
        if missing:
            problems.append(f"{label} uses bones {missing[:5]}, which don't exist")
            continue
        if len(set(joints)) != len(joints):
            problems.append(f"{label} lists a bone twice")
        if not joints:
            problems.append(f"{label} has no bones")
            continue
        roots = {j for j in joints if parent.get(j) not in joints}
        if len(roots) > 1:
            problems.append(f"{label}'s bones hang from {len(roots)} separate roots, not one hierarchy")
        if "inverseBindMatrices" in skin:
            try:
                ibm = g.accessor(skin["inverseBindMatrices"])
                if len(ibm) != len(joints):
                    problems.append(f"{label} has {len(ibm)} bind matrices for {len(joints)} bones")
            except AssetError as exc:
                problems.append(f"{label}: {exc}")
        skinned = [m for nd in nodes if nd.get("skin") == si for m in [g.items("meshes")[nd["mesh"]]]
                   if 0 <= nd.get("mesh", -1) < len(g.items("meshes"))]
        for m in skinned:
            for p in m.get("primitives", []):
                if not {"JOINTS_0", "WEIGHTS_0"} <= set(p.get("attributes", {})):
                    problems.append(f"{label}'s mesh {m.get('name', '')} has no bone weights (JOINTS_0/WEIGHTS_0)")
    if not clips and not g.items("skins"):
        return Check("PASSED", expected, "the model has no animation or skin", {"animations": 0, "skins": 0})
    return _verdict(expected, problems, limits, ", ".join(f"{k} {v} s" for k, v in clips.items()) or "skins valid",
                    animations=len(clips), lengths_s=clips, skins=len(g.items("skins")))


# ---- textures and artwork ---------------------------------------------------------------------------------------------
def _png_bytes(w: int, h: int, bits_per_pixel: int, interlaced: bool) -> int:
    """How many bytes a PNG's pixel data unpacks to: one filter byte per row, per Adam7 pass when interlaced."""
    passes = ADAM7 if interlaced else ((0, 0, 1, 1),)
    total = 0
    for x0, y0, dx, dy in passes:
        pw, ph = (w - x0 + dx - 1) // dx, (h - y0 + dy - 1) // dy
        if pw > 0 and ph > 0:
            total += ph * ((pw * bits_per_pixel + 7) // 8 + 1)
    return total


def png_info(raw: bytes) -> dict:
    """Header facts of a PNG, after checking its signature, every chunk's CRC and that the pixel data unpacks to
    exactly the size its header says."""
    if not raw.startswith(PNG_SIG):
        raise AssetError("not a PNG (wrong signature)")
    at, chunks, idat, info = 8, [], b"", {}
    while at + 12 <= len(raw):
        size, kind = struct.unpack_from(">I4s", raw, at)
        body = raw[at + 8:at + 8 + size]
        if len(body) != size or at + 12 + size > len(raw):
            raise AssetError(f"the {kind.decode('latin-1')} chunk runs past the end of the file")
        (crc,) = struct.unpack_from(">I", raw, at + 8 + size)
        if zlib.crc32(kind + body) & 0xFFFFFFFF != crc:
            raise AssetError(f"the {kind.decode('latin-1')} chunk is damaged (CRC mismatch)")
        chunks.append(kind.decode("latin-1"))
        if kind == b"IHDR":
            w, h, depth, color, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
            info.update(width=w, height=h, bit_depth=depth, color_type=color, interlaced=bool(interlace))
        elif kind == b"IDAT":
            idat += body
        at += 12 + size
        if kind == b"IEND":
            break
    if not chunks or chunks[0] != "IHDR":
        raise AssetError("the PNG doesn't start with its IHDR header")
    if "IEND" not in chunks:
        raise AssetError("the PNG has no IEND, so it was cut off")
    if info["color_type"] not in PNG_CHANNELS:
        raise AssetError(f"PNG color type {info['color_type']} doesn't exist")
    channels = PNG_CHANNELS[info["color_type"]]
    w, h = info["width"], info["height"]
    if not (1 <= w <= MAX_TEXTURE and 1 <= h <= MAX_TEXTURE):
        raise AssetError(f"{w} x {h} pixels is outside 1-{MAX_TEXTURE:,}, so its pixels weren't unpacked")
    need = _png_bytes(w, h, channels * info["bit_depth"], info["interlaced"])
    if need > MAX_PIXEL_BYTES:
        raise AssetError(f"its pixels unpack to {need:,} bytes, over the {MAX_PIXEL_BYTES:,} this test reads")
    try:
        unpack = zlib.decompressobj()
        pixels = unpack.decompress(idat, need + 1)  # never more than the header promises, so a zip bomb stops here
    except zlib.error as exc:
        raise AssetError(f"the pixel data doesn't unpack: {exc}")
    if len(pixels) > need or unpack.unconsumed_tail:
        raise AssetError(f"the pixel data is bigger than the {need:,} bytes the header needs")
    if not unpack.eof:
        raise AssetError("the pixel data was cut off before its zlib checksum")
    if len(pixels) != need:
        raise AssetError(f"the pixel data is {len(pixels)} bytes, the header needs {need}")
    info.update(channels=channels, alpha=info["color_type"] in (4, 6) or "tRNS" in chunks,
                color_space="sRGB" if "sRGB" in chunks else "ICC profile" if "iCCP" in chunks
                else "gamma only" if "gAMA" in chunks else "not stated", format="PNG")
    return info


def jpeg_info(raw: bytes) -> dict:
    if not raw.startswith(b"\xff\xd8"):
        raise AssetError("not a JPEG (no start marker)")
    if not raw.rstrip(b"\x00").endswith(b"\xff\xd9"):
        raise AssetError("the JPEG has no end marker, so it was cut off")
    at = 2
    while at + 4 <= len(raw):
        if raw[at] != 0xFF:
            raise AssetError("the JPEG's segments are damaged")
        marker = raw[at + 1]
        (size,) = struct.unpack_from(">H", raw, at + 2)
        if marker in (0xC0, 0xC1, 0xC2):
            depth, h, w, comps = struct.unpack_from(">BHHB", raw, at + 4)
            return {"width": w, "height": h, "bit_depth": depth, "channels": comps, "alpha": False,
                    "color_space": "sRGB (JPEG)", "format": "JPEG", "progressive": marker == 0xC2}
        at += 2 + size
    raise AssetError("the JPEG has no frame header with its size")


def image_info(path: Path) -> dict:
    raw = Path(path).read_bytes()
    return png_info(raw) if raw.startswith(PNG_SIG) else jpeg_info(raw)


def _godot_import(path: Path) -> dict:
    """What Godot's .import file next to a texture says (compression mode, normal map, mipmaps)."""
    f = path.with_name(path.name + ".import")
    if not f.is_file():
        return {}
    text = f.read_text("utf-8", errors="replace")
    return {k: v for k, v in UNIT.findall(text)}


def texture_image(path: Path) -> Check:
    """Resolution, image integrity, color space, normal-map format, compression and memory."""
    expected = (f"a whole, undamaged image between 1 and {MAX_TEXTURE:,} pixels a side; normal maps are 8-bit RGB "
                "and not marked sRGB")
    try:
        info = image_info(path)
    except (AssetError, OSError, struct.error) as exc:
        return _unreadable(expected, exc)
    problems, limits = [], []
    w, h = info["width"], info["height"]
    if not (1 <= w <= MAX_TEXTURE and 1 <= h <= MAX_TEXTURE):
        problems.append(f"{w} x {h} pixels is outside 1-{MAX_TEXTURE:,}")
    pot = w & (w - 1) == 0 and h & (h - 1) == 0
    if not pot:
        limits.append(f"{w} x {h} isn't a power of two, so mipmaps and some compression are less efficient")
    imp = _godot_import(path)
    normal = bool(NORMAL_NAME.search(path.stem)) or imp.get("compress/normal_map") == "1"
    if normal:
        if info["channels"] < 3 or info["bit_depth"] < 8:
            problems.append(f"a normal map needs 8-bit RGB, this is {info['channels']} channels at "
                            f"{info['bit_depth']} bits")
        if info["color_space"] == "sRGB":
            limits.append("the normal map is marked sRGB; Godot must read it as linear data")
    elif info["color_space"] == "not stated" and info["format"] == "PNG":
        limits.append("the PNG doesn't say its color space (Godot assumes sRGB)")
    memory = int(w * h * max(info["channels"], 3 if info["channels"] == 1 else info["channels"])
                 * max(info["bit_depth"], 8) / 8 * 4 / 3)
    return _verdict(expected, problems, limits, f"{info['format']} {w} x {h}, {info['color_space']}",
                    width=w, height=h, channels=info["channels"], bit_depth=info["bit_depth"], alpha=info["alpha"],
                    color_space=info["color_space"], power_of_two=pot, normal_map=normal,
                    memory_bytes_uncompressed=memory, godot_compress_mode=imp.get("compress/mode"))


def artwork_kra(path: Path) -> Check:
    """A Krita document: its zip, its layer list, every paint layer's pixel file, the flattened picture Godot and
    other apps read, and its color profile."""
    expected = ("a Krita zip whose every paint layer has its pixels, with a flattened picture the same size as the "
                "document")
    problems, limits = [], []
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            bad = z.testzip()
            if bad:
                problems.append(f"{bad} inside the .kra is damaged")
            mime = z.read("mimetype").decode("ascii", "replace").strip() if "mimetype" in names else ""
            if mime != "application/x-krita":
                problems.append(f"the mimetype is {mime or 'missing'}, not application/x-krita")
            if "maindoc.xml" not in names:
                raise AssetError("there is no maindoc.xml inside")
            root = ElementTree.fromstring(z.read("maindoc.xml"))
            image = next((e for e in root.iter() if e.tag.split("}")[-1] == "IMAGE"), None)
            if image is None:
                raise AssetError("maindoc.xml has no IMAGE")
            doc = image.get("name", "")
            w, h = int(image.get("width", 0)), int(image.get("height", 0))
            layers = [e for e in image.iter() if e.tag.split("}")[-1] == "layer"]
            paint = [e for e in layers if e.get("nodetype") == "paintlayer"]
            for e in paint:
                f = f"{doc}/layers/{e.get('filename', '')}"
                if f not in names:
                    problems.append(f"layer {e.get('name')!r} has no pixels ({f} is missing)")
            if not layers:
                problems.append("the document has no layers")
            if "mergedimage.png" in names:
                merged = png_info(z.read("mergedimage.png"))
                if (merged["width"], merged["height"]) != (w, h):
                    problems.append(f"the flattened picture is {merged['width']} x {merged['height']}, the document "
                                    f"is {w} x {h}")
                alpha = merged["alpha"]
            else:
                problems.append("there is no flattened picture (mergedimage.png), so other apps see nothing")
                alpha = None
            profile = image.get("profile", "")
            if not profile:
                limits.append("the document doesn't name its color profile")
    except (AssetError, zipfile.BadZipFile, ElementTree.ParseError, KeyError, ValueError, OSError) as exc:
        return _unreadable(expected, exc)
    return _verdict(expected, problems, limits, f"{w} x {h}, {len(layers)} layers ({len(paint)} paint)",
                    width=w, height=h, layers=len(layers), paint_layers=len(paint), alpha=alpha,
                    color_space=image.get("colorspacename", ""), profile=profile)


# ---- materials ---------------------------------------------------------------------------------------------------------
def material_graph(path: Path) -> Check:
    """A Material Maker graph: every connection joins two nodes that exist through real ports, nothing feeds one
    input twice, and there is a material output node to export from."""
    expected = "every connection joins existing nodes, no input is fed twice, and there is one material output"
    try:
        doc = json.loads(Path(path).read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _unreadable(expected, exc)
    problems, limits = [], []
    nodes = doc.get("nodes", []) if isinstance(doc, dict) else []
    names = [n.get("name") for n in nodes if isinstance(n, dict)]
    if len(set(names)) != len(names):
        problems.append("two nodes share a name, so connections are ambiguous")
    known = set(names)
    fed: dict[tuple, int] = {}
    conns = doc.get("connections", []) if isinstance(doc, dict) else []
    for c in conns:
        for side in ("from", "to"):
            if c.get(side) not in known:
                problems.append(f"a connection {side} {c.get(side)!r} names a node that doesn't exist")
            if not isinstance(c.get(f"{side}_port"), int) or c[f"{side}_port"] < 0:
                problems.append(f"a connection {side} {c.get(side)!r} has a bad port {c.get(f'{side}_port')!r}")
        key = (c.get("to"), c.get("to_port"))
        fed[key] = fed.get(key, 0) + 1
    twice = [k for k, n in fed.items() if n > 1]
    if twice:
        problems.append(f"{len(twice)} inputs are fed by more than one connection (first {twice[0][0]} port "
                        f"{twice[0][1]})")
    outputs = [n for n in nodes if str(n.get("type", "")).startswith("material")]
    if not outputs:
        problems.append("there is no material output node, so nothing can be exported")
    elif len(outputs) > 1:
        limits.append(f"{len(outputs)} material output nodes; Material Maker exports the first")
    used = {c.get("from") for c in conns} | {c.get("to") for c in conns}
    unused = [n for n in names if n not in used and n not in {o.get("name") for o in outputs}]
    if unused:
        limits.append(f"{len(unused)} nodes aren't connected to anything")
    return _verdict(expected, problems, limits, f"{len(nodes)} nodes, {len(conns)} connections",
                    nodes=len(nodes), connections=len(conns), outputs=len(outputs), unconnected=len(unused))


def _res_path(ref: str, root: Path) -> Optional[Path]:
    if ref.startswith("res://"):
        return root / ref[len("res://"):]
    return None


def godot_references(path: Path, root: Path) -> Check:
    """A Godot scene or resource: every ext_resource (scripts, textures, sub-scenes, shaders) is a file that
    exists in the project; materials keep roughness and metallic in 0-1 and a normal map when they turn it on."""
    expected = "every res:// file a scene or resource uses exists, and material values are in range"
    try:
        text = Path(path).read_text("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _unreadable(expected, exc)
    problems, limits = [], []
    head = text.split("\n", 1)[0]
    if not head.startswith(("[gd_scene", "[gd_resource")):
        problems.append("the file doesn't start with a [gd_scene] or [gd_resource] header")
    refs = [dict(ATTR.findall(m.group(1))) for m in EXT_RESOURCE.finditer(text)]
    missing = []
    for r in refs:
        p = _res_path(r.get("path", ""), root)
        if p is not None and not p.exists():
            missing.append(f"{r.get('type', 'file')} {r['path']}")
        elif p is None and r.get("path") and not r.get("uid"):
            limits.append(f"{r['path']} isn't a res:// path, so it may not exist on another computer")
    if missing:
        problems.append("missing: " + ", ".join(missing[:6]))
    rtype = dict(ATTR.findall(head)).get("type", "")
    values = dict(UNIT.findall(text))
    if rtype in MATERIAL_TYPES:
        for key in ("roughness", "metallic"):
            if key in values and not 0 <= float(values[key]) <= 1:
                problems.append(f"{key} is {values[key]}, outside 0-1")
        if values.get("normal_enabled") == "true" and "normal_texture" not in text:
            problems.append("normal mapping is on but there is no normal_texture")
    ids = {r.get("id") for r in refs}
    used = set(re.findall(r'ExtResource\("([^"]+)"\)', text))
    if used - ids:
        problems.append(f"uses ExtResource ids that aren't declared: {', '.join(sorted(used - ids)[:5])}")
    return _verdict(expected, problems, limits, f"{len(refs)} files used, all present",
                    references=len(refs), missing=len(missing), resource_type=rtype or head[1:12])


# ---- discovery -------------------------------------------------------------------------------------------------------------
def discover(roots: list[Path], limit: int = MAX_ASSETS) -> list[tuple[Path, str, Path]]:
    """Every asset file under the roots, as (file, object type, root), skipping editor caches and hidden folders."""
    out, seen = [], set()
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        stack = [root]
        while stack and len(out) < limit:
            d = stack.pop()
            try:
                entries = sorted(d.iterdir())
            except OSError:
                continue
            for e in entries:
                if e.is_dir():
                    if e.name not in SKIP_DIRS and not e.name.startswith("."):
                        stack.append(e)
                elif e.suffix.lower() in KINDS and e.resolve() not in seen:
                    seen.add(e.resolve())
                    out.append((e, kind_of(e), root))
                    if len(out) >= limit:
                        break
    return out


def kind_of(path: Path) -> str:
    kind = KINDS[path.suffix.lower()]
    if path.suffix.lower() == ".tres":
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                head = f.readline()
        except OSError:
            return kind
        if dict(ATTR.findall(head)).get("type") in MATERIAL_TYPES:
            return "material"
    return kind


def project_root(path: Path, fallback: Path) -> Path:
    """The Godot project a file belongs to (the nearest folder up with project.godot), for res:// paths."""
    for p in [path.parent, *path.parents]:
        if (p / "project.godot").is_file():
            return p
        if p == fallback:
            break
    return fallback


TESTS: dict[str, Callable[[Path, Path], Check]] = {
    "mesh.geometry": lambda p, r: mesh_geometry(p),
    "mesh.export": lambda p, r: mesh_export(p),
    "mesh.animation": lambda p, r: mesh_animation(p),
    "texture.image": lambda p, r: texture_image(p),
    "artwork.layers": lambda p, r: artwork_kra(p),
    "material.graph": lambda p, r: (material_graph(p) if p.suffix == ".ptex"
                                    else godot_references(p, project_root(p, r))),
    "scene.references": lambda p, r: godot_references(p, project_root(p, r)),
}


def run_test(test_id: str, path: Path, root: Path) -> Check:
    if not Path(path).is_file():
        return Check("FAILED", "the asset file exists", f"{path} is gone", repair="")
    return TESTS[test_id](Path(path), Path(root))


def write_png(path: Path, width: int, height: int, pixel: Callable[[int, int], tuple[int, int, int, int]],
              srgb: bool = True) -> Path:
    """Writes an 8-bit RGBA PNG (used by the app tests to give Krita a known picture)."""
    rows = b"".join(b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(width)) for y in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    data = PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    if srgb:
        data += chunk(b"sRGB", b"\x00")
    data += chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(data)
    return Path(path)
