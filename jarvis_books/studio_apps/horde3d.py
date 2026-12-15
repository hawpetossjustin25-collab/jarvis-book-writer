"""The official Horde3D engine as an extra model checker (the same kit InsanePrime Game Studio uses, in
%LOCALAPPDATA%\\InsanePrimeStudio\\horde3d). A .glb is written out as COLLADA, converted by Horde3D's own ColladaConv,
then loaded and drawn by h3dcheck with the real engine (built by InsanePrime's horde3d/build_kit.py). The check passes
when Horde3D loads every file without errors, draws the model lit (not black, not empty) and gets the same size."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from jarvis_books.studio_apps.proc import run as run_app

ENV = ("JARVIS_HORDE3D", "INSANEPRIME_HORDE3D")
EXE = ".exe" if sys.platform == "win32" else ""
LIB = "h3dkit.dll" if sys.platform == "win32" else "h3dkit.so"
RUNNER = Path(__file__).with_name("horde3d_run.py")
SIZE_TOL = 0.01  # 1% of the model's largest side
MAX_GLB = 256 * 1024 * 1024
SUPPORTED_EXTENSIONS = ("KHR_mesh_quantization",)
# Required extensions that only change how surfaces look: the geometry is still checked, the look is reported unchecked.
LOOK_EXTENSIONS = ("KHR_materials_", "KHR_texture_", "EXT_texture_")
TRIANGLE_MODES = (4, 5, 6)  # triangles, strips, fans
MAX_ELEMENTS = 4_000_000  # per accessor; elements never overlap, so the file size bounds them too
COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
FORMATS = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}


class Horde3DError(Exception):
    pass


@dataclass
class Mesh:
    name: str
    positions: list = field(default_factory=list)  # [(x, y, z)] in world space, Y up
    normals: list = field(default_factory=list)
    uvs: list = field(default_factory=list)
    indices: list = field(default_factory=list)  # triangles
    color: tuple = (0.8, 0.8, 0.8, 1.0)
    unchecked: list = field(default_factory=list)  # material parts Horde3D doesn't draw here (texture, transparency)


def default_root(home: Optional[Path] = None) -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "InsanePrimeStudio" / "horde3d"
    return (Path(home) if home else Path.home()) / "tools" / "horde3d"


def find_horde3d(home: Optional[Path] = None) -> Optional[str]:
    """The kit folder (h3dcheck, ColladaConv and Content/), from the setting, then the install location."""
    for c in [os.environ.get(n) for n in ENV] + [str(default_root(home))]:
        if c and (Path(c) / f"h3dcheck{EXE}").is_file() and (Path(c) / f"ColladaConv{EXE}").is_file():
            return c
    return None


def python_exe() -> str:
    """This Python, as its console form on Windows (pythonw.exe has no output to read the report from)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        return str(exe.with_name("python.exe"))
    return str(exe)


def _x64_python() -> bool:
    """The kits are built for x64; an ARM64 or 32-bit Python can't load h3dkit, but Windows still runs x64 programs."""
    # This Python's own build and pointer size, not the CPU (an emulated x64 Python on ARM64 can load it).
    return struct.calcsize("P") == 8 and sysconfig.get_platform().endswith(("-amd64", "-x86_64"))


def program(kit: Path, name: str) -> list[str]:
    """The command that starts one of the kit's programs (h3dcheck or ColladaConv). A kit with h3dkit runs it inside
    Python: Windows Smart App Control blocks the unsigned programs but lets Python load the library."""
    if (kit / LIB).is_file() and _x64_python():
        return [python_exe(), str(RUNNER), str(kit), name]
    return [str(kit / f"{name}{EXE}")]


# ---- glTF binary ---------------------------------------------------------------------------------------------------
def _matrix(node: dict) -> list:
    if "matrix" in node:
        m = [float(v) for v in node["matrix"]]
        return [[m[c * 4 + r] for c in range(4)] for r in range(4)]  # glTF is column-major
    tx, ty, tz = node.get("translation", (0, 0, 0))
    qx, qy, qz, qw = node.get("rotation", (0, 0, 0, 1))
    sx, sy, sz = node.get("scale", (1, 1, 1))
    r = [[1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
         [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
         [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)]]
    return [[r[0][0] * sx, r[0][1] * sy, r[0][2] * sz, tx], [r[1][0] * sx, r[1][1] * sy, r[1][2] * sz, ty],
            [r[2][0] * sx, r[2][1] * sy, r[2][2] * sz, tz], [0, 0, 0, 1]]


def _mul(a: list, b: list) -> list:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _elements(gltf: dict, binary: bytes, index: int, view_i, offset, fmt: str, n: int, count: int) -> list:
    try:
        view = gltf["bufferViews"][view_i]
        start = view.get("byteOffset", 0) + int(offset)
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise Horde3DError(f"the model's accessor {index} is broken ({e})") from None
    size = struct.calcsize(fmt)
    stride = view.get("byteStride") or size * n
    if not isinstance(stride, int) or stride < size * n or count > MAX_ELEMENTS:
        raise Horde3DError(f"the model's accessor {index} has a bad stride or too many elements")
    span = stride * max(count - 1, 0) + size * n
    if count < 0 or start < 0 or start + span > len(binary) or int(offset) + span > view.get("byteLength", span):
        raise Horde3DError(f"the model's accessor {index} runs past the end of its data")
    return [struct.unpack_from(f"<{n}{fmt}", binary, start + i * stride) for i in range(count)]


def _accessor(gltf: dict, binary: bytes, index: int) -> list:
    """One accessor's elements, with glTF sparse overrides applied (no bufferView means all zeros before them)."""
    try:
        acc = gltf["accessors"][index]
        n, count = COMPONENTS[acc["type"]], int(acc["count"])
        fmt = FORMATS[acc["componentType"]]
        sparse = acc.get("sparse")
        if sparse:
            k, si, sv = int(sparse["count"]), sparse["indices"], sparse["values"]
            ifmt = FORMATS[si["componentType"]]
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise Horde3DError(f"the model's accessor {index} is broken ({e})") from None
    if count < 0 or count > MAX_ELEMENTS:
        raise Horde3DError(f"the model's accessor {index} has a bad stride or too many elements")
    if "bufferView" in acc:
        out = _elements(gltf, binary, index, acc["bufferView"], acc.get("byteOffset", 0), fmt, n, count)
    else:
        out = [(0,) * n] * count
    if sparse:
        if not 0 < k <= count or ifmt not in "BHI":
            raise Horde3DError(f"the model's accessor {index} has broken sparse data")
        ids = _elements(gltf, binary, index, si.get("bufferView"), si.get("byteOffset", 0), ifmt, 1, k)
        vals = _elements(gltf, binary, index, sv.get("bufferView"), sv.get("byteOffset", 0), fmt, n, k)
        for (i,), v in zip(ids, vals):
            if i >= count:
                raise Horde3DError(f"the model's accessor {index} has broken sparse data")
            out[i] = v
    if acc.get("normalized") and fmt != "f":
        size = struct.calcsize(fmt)
        top = float(2 ** (8 * size - (0 if fmt.isupper() else 1)) - 1)
        out = [tuple(max(v / top, -1.0) for v in t) for t in out]
    return out


def read_glb(path: str | Path) -> list[Mesh]:
    """Every triangle mesh in the default scene, with node transforms applied (Y up, metres)."""
    p = Path(path)
    data = p.read_bytes() if p.is_file() and p.stat().st_size <= MAX_GLB else b""
    if len(data) < 20 or data[:4] != b"glTF":
        raise Horde3DError(f"{p.name} isn't a .glb file (or is bigger than {MAX_GLB // 2**20} MB)")
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2 or length > len(data):
        raise Horde3DError(f"{p.name} isn't a complete glTF 2.0 file")
    gltf, binary, at = None, b"", 12
    while at + 8 <= length:
        size, kind = struct.unpack_from("<II", data, at)
        chunk = data[at + 8:at + 8 + size]
        if kind == 0x4E4F534A:
            gltf = json.loads(chunk.decode("utf-8"))
        elif kind == 0x004E4942:
            binary = chunk
        at += 8 + size
    if not isinstance(gltf, dict):
        raise Horde3DError(f"{p.name} has no glTF description")
    required = [str(e) for e in gltf.get("extensionsRequired", [])]
    looks = [e for e in required if e.startswith(LOOK_EXTENSIONS)]
    unsupported = [e for e in required if e not in SUPPORTED_EXTENSIONS and e not in looks]
    if unsupported:  # e.g. Draco or meshopt compression: the raw accessors don't hold the real vertices
        raise Horde3DError(f"{p.name} needs {', '.join(map(str, unsupported))}, which this check can't read "
                           "(export it from Blender without mesh compression)")
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes") or [{"nodes": list(range(len(nodes)))}]
    roots = scenes[gltf.get("scene", 0)].get("nodes", [])
    meshes: list[Mesh] = []

    ident = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    parents = {c: i for i, n in enumerate(nodes) for c in n.get("children", [])}
    worlds: dict[int, list] = {}

    def world_of(i: int, depth: int = 0) -> list:
        if depth > 64:
            raise Horde3DError("the model's node tree is too deep (a loop?)")
        if i not in worlds:
            up = world_of(parents[i], depth + 1) if i in parents else ident
            worlds[i] = _mul(up, _matrix(nodes[i]))
        return worlds[i]

    def visit(i: int, depth: int) -> None:
        if depth > 64:
            raise Horde3DError("the model's node tree is too deep (a loop?)")
        node = nodes[i]
        if "mesh" in node:
            skin = _skin(gltf, binary, node["skin"], world_of) if "skin" in node else None
            meshes.extend(_mesh(gltf, binary, node["mesh"], world_of(i), node.get("name") or f"node{i}", skin,
                                node.get("weights")))
        for c in node.get("children", []):
            visit(c, depth + 1)

    try:
        for r in roots:
            visit(r, 0)
    except (KeyError, IndexError, TypeError) as e:
        raise Horde3DError(f"the model's node tree is broken ({e})") from None
    if not meshes:
        raise Horde3DError(f"{p.name} has no triangle meshes")
    for m in meshes:
        m.unchecked += [e for e in looks if e not in m.unchecked]
    return meshes


def _skin(gltf: dict, binary: bytes, index: int, world_of) -> list:
    """Each joint's world matrix times its inverse bind matrix: a skinned mesh's bind pose (glTF ignores the mesh
    node's own transform, and quantized models put their dequantization in the inverse bind matrices)."""
    try:
        skin = gltf["skins"][index]
        joints = [int(j) for j in skin["joints"]]
        ibms = (_accessor(gltf, binary, skin["inverseBindMatrices"]) if "inverseBindMatrices" in skin
                else [tuple(float(r == c) for c in range(4) for r in range(4))] * len(joints))
        if len(ibms) < len(joints) or any(len(m) != 16 for m in ibms):
            raise Horde3DError(f"the model's skin {index} has too few inverse bind matrices")
        return [_mul(world_of(j), [[float(m[c * 4 + r]) for c in range(4)] for r in range(4)])
                for j, m in zip(joints, ibms)]
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise Horde3DError(f"the model's skin {index} is broken ({e})") from None


def _blend(skin: list, joints: tuple, weights: tuple) -> Optional[list]:
    total = sum(weights)
    if total <= 0:
        return None
    try:
        return [[sum(w * skin[int(j)][r][c] for j, w in zip(joints, weights) if w) / total for c in range(4)]
                for r in range(4)]
    except IndexError:
        raise Horde3DError("a skinned vertex uses a joint the skin doesn't have") from None


def _morphed(gltf: dict, binary: bytes, prim: dict, attr: str, base: list, weights: list, name: str) -> list:
    """`base` moved by the primitive's morph targets (shape keys) at their default weights, as viewers show it."""
    for target, w in zip(prim.get("targets", []), weights):
        if not w or attr not in target:
            continue
        delta = _accessor(gltf, binary, target[attr])
        if len(delta) < len(base):
            raise Horde3DError(f"mesh {name} has a shape key with fewer {attr.lower()}s than vertices")
        base = [tuple(b + w * d for b, d in zip(v, dv)) for v, dv in zip(base, delta)]
    return base


def _mesh(gltf: dict, binary: bytes, index: int, world: list, name: str, skin: Optional[list] = None,
          weights: Optional[list] = None) -> list[Mesh]:
    out = []
    mesh = gltf["meshes"][index]
    weights = [float(w) for w in (weights if weights is not None else mesh.get("weights", []))]
    for k, prim in enumerate(mesh.get("primitives", [])):
        mode = prim.get("mode", 4)
        if mode not in TRIANGLE_MODES or "POSITION" not in prim.get("attributes", {}):
            continue
        a = prim["attributes"]
        m = Mesh(name=f"{name}_{k}" if k else name)
        pos = _morphed(gltf, binary, prim, "POSITION", _accessor(gltf, binary, a["POSITION"]), weights, m.name)
        if skin and "JOINTS_0" in a and "WEIGHTS_0" in a:
            js, ws = [()] * len(pos), [()] * len(pos)
            n = 0
            while f"JOINTS_{n}" in a and f"WEIGHTS_{n}" in a:  # more than 4 influences come in sets of 4
                jn, wn = _accessor(gltf, binary, a[f"JOINTS_{n}"]), _accessor(gltf, binary, a[f"WEIGHTS_{n}"])
                if len(jn) < len(pos) or len(wn) < len(pos):
                    raise Horde3DError(f"mesh {m.name} has fewer joints or weights than vertices")
                js = [x + y for x, y in zip(js, jn)]
                ws = [x + y for x, y in zip(ws, wn)]
                n += 1
            mats = [_blend(skin, j, w) or world for j, w in zip(js, ws)]
        else:
            mats = [world] * len(pos)
        m.positions = [tuple(sum(t[r][c] * v[c] for c in range(3)) + t[r][3] for r in range(3))
                       for t, v in zip(mats, pos)]
        if "NORMAL" in a:
            nms = {id(t): _normal_matrix(t) for t in mats}
            normals = _morphed(gltf, binary, prim, "NORMAL", _accessor(gltf, binary, a["NORMAL"]), weights, m.name)
            for t, v in zip(mats, normals):
                nm = nms[id(t)]
                n = [sum(nm[r][c] * v[c] for c in range(3)) for r in range(3)]
                ln = math.sqrt(sum(x * x for x in n)) or 1.0
                m.normals.append(tuple(x / ln for x in n))
        if "TEXCOORD_0" in a:
            m.uvs = [(u, 1.0 - v) for u, v in _accessor(gltf, binary, a["TEXCOORD_0"])]  # COLLADA's V points up
        idx = [t[0] for t in _accessor(gltf, binary, prim["indices"])] if "indices" in prim else list(range(len(pos)))
        idx = _triangle_list(idx, mode)
        if len(idx) % 3 or any(i >= len(pos) for i in idx):
            raise Horde3DError(f"mesh {m.name} has broken triangles")
        mirrored = [_det3(t) < 0 for t in mats]  # a mirroring transform turns a triangle inside out
        idx = [i for t in range(0, len(idx), 3)
               for i in ((idx[t], idx[t + 2], idx[t + 1]) if _turned(pos, m.positions, mats, mirrored, idx[t:t + 3]) else idx[t:t + 3])]
        m.indices = idx
        if not m.normals:
            _flat_normals(m)
        mats = gltf.get("materials", [])
        if isinstance(prim.get("material"), int) and prim["material"] < len(mats):
            f = mats[prim["material"]].get("pbrMetallicRoughness", {}).get("baseColorFactor")
            if f and len(f) == 4:
                m.color = tuple(float(x) for x in f)
            mt = mats[prim["material"]]
            m.unchecked = [w for w, on in (("texture", "baseColorTexture" in mt.get("pbrMetallicRoughness", {})),
                                           ("transparency", mt.get("alphaMode", "OPAQUE") != "OPAQUE")) if on]
        out.append(m)
    return out


def _cross(a, b, c) -> tuple:
    u, v = [b[k] - a[k] for k in range(3)], [c[k] - a[k] for k in range(3)]
    return u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]


def _turned(raw: list, moved: list, mats: list, mirrored: list, tri: list) -> bool:
    """Whether a triangle is inside out after its transforms. All corners mirrored (or none) decides it. A triangle
    whose joints disagree is turned when its moved face points away from its bind-pose face carried by its corners'
    transforms (geometry only, so authored normals can't flip it); a flat one goes with most of its corners."""
    n = sum(mirrored[i] for i in tri)
    face0 = _cross(*(raw[i] for i in tri))
    if n in (0, 3) or not any(face0):
        return n >= 2
    carried = [0.0, 0.0, 0.0]
    for i in tri:  # each corner's direction counts once, however much its joint stretches it
        nm = _normal_matrix(mats[i])
        d = [sum(nm[r][c] * face0[c] for c in range(3)) for r in range(3)]
        ln = math.sqrt(sum(x * x for x in d)) or 1.0
        carried = [carried[r] + d[r] / ln for r in range(3)]
    return sum(f * w for f, w in zip(_cross(*(moved[i] for i in tri)), carried)) < 0


def _triangle_list(idx: list, mode: int) -> list:
    """Triangle strips (mode 5) and fans (mode 6) as a plain list, in glTF's winding; degenerate joins are dropped."""
    if mode == 4:
        return idx
    if mode == 5:
        tris = [(idx[i], idx[i + 1 + i % 2], idx[i + 2 - i % 2]) for i in range(len(idx) - 2)]
    else:
        tris = [(idx[i + 1], idx[i + 2], idx[0]) for i in range(len(idx) - 2)]
    return [v for t in tris if len(set(t)) == 3 for v in t]


def _det3(m: list) -> float:
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def _normal_matrix(m: list) -> list:
    """The inverse transpose of the 3 x 3 part (up to scale, which normalising removes), so a stretched model keeps
    normals at right angles to its faces."""
    cof = [[m[(r + 1) % 3][(c + 1) % 3] * m[(r + 2) % 3][(c + 2) % 3]
            - m[(r + 1) % 3][(c + 2) % 3] * m[(r + 2) % 3][(c + 1) % 3] for c in range(3)] for r in range(3)]
    sign = -1.0 if _det3(m) < 0 else 1.0
    return [[sign * cof[r][c] for c in range(3)] for r in range(3)]


def _flat_normals(m: Mesh) -> None:
    """glTF without normals means flat shading. ColladaConv also crashes on a mesh without normals (its getNormal
    reads the missing source before checking it), so every triangle gets its own corners and face normal."""
    pos, uv, out = [], [], []
    for t in range(0, len(m.indices), 3):
        a, b, c = (m.positions[i] for i in m.indices[t:t + 3])
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        ln = math.sqrt(sum(x * x for x in n)) or 1.0
        for i in m.indices[t:t + 3]:
            pos.append(m.positions[i])
            if m.uvs:
                uv.append(m.uvs[i])
            out.append(tuple(x / ln for x in n))
    m.positions, m.uvs, m.normals, m.indices = pos, uv, out, list(range(len(pos)))


def bounds(meshes: list[Mesh]) -> tuple[list, list]:
    pts = [v for m in meshes for v in m.positions]
    return [min(v[i] for v in pts) for i in range(3)], [max(v[i] for v in pts) for i in range(3)]


def _attr(text: str) -> str:
    return escape(text, {'"': "&quot;"})


# ---- COLLADA for Horde3D's converter --------------------------------------------------------------------------------
def write_dae(meshes: list[Mesh], path: Path) -> Path:
    def floats(rows):
        return " ".join(f"{x:.6g}" for r in rows for x in r)

    geo, fx, mat, nodes = [], [], [], []
    for i, m in enumerate(meshes):
        g = f"g{i}"
        inputs = [f'<input semantic="VERTEX" source="#{g}-v" offset="0"/>']
        sources = [f'<source id="{g}-p"><float_array id="{g}-pa" count="{len(m.positions) * 3}">{floats(m.positions)}'
                   f'</float_array><technique_common><accessor source="#{g}-pa" count="{len(m.positions)}" stride="3">'
                   '<param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>'
                   '</accessor></technique_common></source>']
        if len(m.normals) == len(m.positions):
            inputs.append(f'<input semantic="NORMAL" source="#{g}-n" offset="0"/>')
            sources.append(f'<source id="{g}-n"><float_array id="{g}-na" count="{len(m.normals) * 3}">'
                           f'{floats(m.normals)}</float_array><technique_common><accessor source="#{g}-na" '
                           f'count="{len(m.normals)}" stride="3"><param name="X" type="float"/><param name="Y" '
                           'type="float"/><param name="Z" type="float"/></accessor></technique_common></source>')
        if len(m.uvs) == len(m.positions):
            inputs.append(f'<input semantic="TEXCOORD" source="#{g}-t" offset="0" set="0"/>')
            sources.append(f'<source id="{g}-t"><float_array id="{g}-ta" count="{len(m.uvs) * 2}">{floats(m.uvs)}'
                           f'</float_array><technique_common><accessor source="#{g}-ta" count="{len(m.uvs)}" '
                           'stride="2"><param name="S" type="float"/><param name="T" type="float"/></accessor>'
                           '</technique_common></source>')
        geo.append(f'<geometry id="{g}" name="{_attr(m.name)}"><mesh>{"".join(sources)}<vertices id="{g}-v">'
                   f'<input semantic="POSITION" source="#{g}-p"/></vertices><triangles material="m{i}" '
                   f'count="{len(m.indices) // 3}">{"".join(inputs)}<p>{" ".join(map(str, m.indices))}</p>'
                   '</triangles></mesh></geometry>')
        c = " ".join(f"{x:.4g}" for x in m.color)
        fx.append(f'<effect id="e{i}"><profile_COMMON><technique sid="t"><phong><diffuse><color>{c}</color></diffuse>'
                  '</phong></technique></profile_COMMON></effect>')
        mat.append(f'<material id="m{i}" name="m{i}"><instance_effect url="#e{i}"/></material>')
        nodes.append(f'<node id="n{i}" name="{_attr(re.sub(r"[^A-Za-z0-9_]", "_", m.name))}"><instance_geometry '
                     f'url="#{g}"><bind_material><technique_common><instance_material symbol="m{i}" target="#m{i}"/>'
                     '</technique_common></bind_material></instance_geometry></node>')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('<?xml version="1.0" encoding="utf-8"?>\n<COLLADA xmlns="http://www.collada.org/2005/11/'
                    'COLLADASchema" version="1.4.1"><asset><unit name="meter" meter="1"/><up_axis>Y_UP</up_axis>'
                    f'</asset><library_effects>{"".join(fx)}</library_effects><library_materials>{"".join(mat)}'
                    f'</library_materials><library_geometries>{"".join(geo)}</library_geometries>'
                    f'<library_visual_scenes><visual_scene id="s">{"".join(nodes)}</visual_scene>'
                    '</library_visual_scenes><scene><instance_visual_scene url="#s"/></scene></COLLADA>\n',
                    encoding="utf-8")
    return path


def box_glb(path: str | Path, size=(2.0, 4.0, 1.0), color=(0.8, 0.3, 0.1, 1.0)) -> Path:
    """A one-material box of a known size (metres, Y up), the model the self-test draws."""
    hx, hy, hz = (float(v) / 2 for v in size)
    pts = [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz),
           (-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]
    tris = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 3, 7, 6, 3, 6, 2, 1, 2, 6, 1, 6, 5, 0, 4, 7, 0, 7, 3]
    pb = b"".join(struct.pack("<3f", *v) for v in pts)
    ib = struct.pack(f"<{len(tris)}H", *tris)
    blob = pb + ib + b"\0" * (-len(ib) % 4)
    gltf = {"asset": {"version": "2.0", "generator": "Jarvis Book Writer"}, "scene": 0, "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0, "name": "Box"}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
            "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [float(c) for c in color]}}],
            "buffers": [{"byteLength": len(blob)}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(pb)},
                            {"buffer": 0, "byteOffset": len(pb), "byteLength": len(ib)}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3",
                           "min": [-hx, -hy, -hz], "max": [hx, hy, hz]},
                          {"bufferView": 1, "componentType": 5123, "count": len(tris), "type": "SCALAR"}]}
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(js) + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
                    + js + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return out


def check_folder(glb: Optional[Path]) -> str:
    """The folder name for one model's check: its name plus a hash of its full path, so two crate.glb files in
    different folders (or a model called selftest.glb) never replace each other's screenshot."""
    if glb is None:
        return "selftest"
    tag = hashlib.sha256(str(Path(glb).resolve()).encode("utf-8")).hexdigest()[:8]
    return f"{re.sub(r'[^A-Za-z0-9_-]', '_', Path(glb).stem)[:40]}-{tag}"


# ---- the checker ----------------------------------------------------------------------------------------------------
class Horde3DControl:
    def __init__(self, root: Optional[str], timeout_s: int = 300):
        self.root = Path(root).resolve() if root else None
        self.timeout_s = timeout_s

    def _kit(self) -> Path:
        if not self.root or not (self.root / f"h3dcheck{EXE}").is_file():
            raise Horde3DError("Horde3D wasn't found (install the Horde3D kit or set JARVIS_HORDE3D)")
        return self.root

    def check_model(self, glb: str | Path, work: str | Path) -> dict:
        """Converts and draws one .glb with Horde3D; `work` is a scratch folder for the converted files."""
        kit, work = self._kit(), Path(work)
        meshes = read_glb(glb)
        lo, hi = bounds(meshes)
        expected = [hi[i] - lo[i] for i in range(3)]
        name = re.sub(r"[^A-Za-z0-9_]", "_", Path(glb).stem)[:40] or "model"
        dae = write_dae(meshes, work / "models" / name / f"{name}.dae")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        conv = run_app([*program(kit, "ColladaConv"), str(dae.relative_to(work)), "-base", str(work), "-dest",
                        str(work)], cwd=str(work), capture_output=True, text=True, timeout=self.timeout_s,
                       creationflags=flags)
        scene = f"models/{name}/{name}.scene.xml"
        if not (work / scene).is_file():
            raise Horde3DError(f"Horde3D's ColladaConv didn't convert the model: {_tail(conv.stdout + conv.stderr)}")
        shot = work / f"{name}.tga"
        env = dict(os.environ)
        if sys.platform.startswith("linux"):
            env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [str(kit), env.get("LD_LIBRARY_PATH")]))
        r = run_app([*program(kit, "h3dcheck"), "--content", f"{kit / 'Content'}|{work}", "--scene", scene,
                     "--out", str(shot)], cwd=str(work), capture_output=True, text=True, timeout=self.timeout_s,
                    env=env, creationflags=flags)
        report = _last_json(r.stdout)
        if report is None:
            raise Horde3DError(f"h3dcheck stopped without a report (exit {r.returncode}): "
                               f"{_tail(r.stdout + r.stderr)}")
        got = report.get("size") or [0, 0, 0]
        tol = max(expected) * SIZE_TOL + 1e-4
        size_ok = all(abs(got[i] - expected[i]) <= tol for i in range(3))
        report.update(expected_size=[round(x, 4) for x in expected], size_ok=size_ok, meshes=len(meshes),
                      triangles=sum(len(m.indices) // 3 for m in meshes), exit=r.returncode,
                      no_gpu=r.returncode == 2)
        unchecked = sorted({w for m in meshes for w in m.unchecked})
        if unchecked:
            report.setdefault("warnings", []).append(f"Horde3D draws the model in its plain colours: its "
                                                     f"{' and '.join(unchecked)} aren't checked here (Godot checks "
                                                     "them)")
        report["ok"] = bool(report.get("ok")) and size_ok
        if report.get("ok") is False and not size_ok and report.get("why") == "loaded and drew":
            report["why"] = f"Horde3D's size {got} differs from the model's {report['expected_size']}"
        return report

    def self_test(self, work: str | Path) -> dict:
        """Draws a 2 x 4 x 1 m box: proves ColladaConv, the engine and the screen all work on this computer."""
        work = Path(work)
        return self.check_model(box_glb(work / "selftest_box.glb"), work / "convert")


def _last_json(text: str) -> Optional[dict]:
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                return None
    return None


def _tail(text: str, n: int = 400) -> str:
    return " ".join((text or "").split())[-n:] or "no output"


# ---- installing the kit ---------------------------------------------------------------------------------------------
def install_kit(zip_path: str | Path, sha256: str, dest: Optional[Path] = None) -> dict:
    """Puts a kit zip (from horde3d/build_kit.py) in place after checking its SHA-256. The new kit is unpacked
    next to the old one and swapped in only when it has both programs and its Content folder; a failed swap puts the old kit back."""
    z, dest = Path(zip_path), Path(dest) if dest else default_root()
    digest = hashlib.sha256(z.read_bytes()).hexdigest() if z.is_file() else ""
    if not re.fullmatch(r"[0-9a-f]{64}", (sha256 or "").strip().lower()):
        raise Horde3DError("the kit's SHA-256 is needed (64 hex characters)")
    if digest != sha256.strip().lower():
        raise Horde3DError(f"{z.name} doesn't match its SHA-256 (damaged or not the kit)")
    new, old = dest.with_name(dest.name + ".new"), dest.with_name(dest.name + ".old")
    shutil.rmtree(new, ignore_errors=True)
    with zipfile.ZipFile(z) as f:
        for info in f.infolist():
            target = (new / info.filename).resolve()
            if not target.is_relative_to(new.resolve()):
                raise Horde3DError(f"the kit has a file outside its folder: {info.filename}")
        f.extractall(new)
    if not all((new / f"{n}{EXE}").is_file() for n in ("h3dcheck", "ColladaConv")):
        shutil.rmtree(new, ignore_errors=True)
        raise Horde3DError("the kit has no h3dcheck or ColladaConv for this computer")
    if not (new / "Content").is_dir():
        shutil.rmtree(new, ignore_errors=True)
        raise Horde3DError("the kit has no Content folder (Horde3D's shaders and pipelines)")
    try:
        kit = json.loads((new / "kit.json").read_text()) if (new / "kit.json").is_file() else {}
        if not isinstance(kit, dict):
            raise ValueError("not an object")
    except (ValueError, UnicodeDecodeError) as e:
        shutil.rmtree(new, ignore_errors=True)
        raise Horde3DError(f"the kit's kit.json is broken ({e})") from None
    if not sys.platform == "win32":
        for n in ("h3dcheck", "ColladaConv"):
            (new / n).chmod(0o755)
    shutil.rmtree(old, ignore_errors=True)
    if dest.exists():
        dest.rename(old)
    try:
        new.rename(dest)
    except OSError:
        if old.exists():
            old.rename(dest)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return {"ok": True, "kit": str(dest), "horde3d": kit.get("horde3d"), "commit": kit.get("commit")}
