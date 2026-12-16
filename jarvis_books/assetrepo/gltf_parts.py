"""Splits a glTF 2.0 model (.glb or .gltf) into its parts: each mesh becomes a .glb of its own with only the
accessors, buffer data, materials, textures and pictures it uses. Where the mesh stood in the model (its world
transform) is reported, so an assembly can put it back, while the part itself sits at the origin for reuse."""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path

from jarvis_books.quality.assets import CHUNK_BIN, CHUNK_JSON, GLB_MAGIC, AssetError, Gltf


def _mat_mul(a: list, b: list) -> list:
    """4x4 column-major (glTF) matrices."""
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _local(node: dict) -> list:
    if "matrix" in node:
        return [float(v) for v in node["matrix"]]
    tx, ty, tz = node.get("translation", [0, 0, 0])
    x, y, z, w = node.get("rotation", [0, 0, 0, 1])
    sx, sy, sz = node.get("scale", [1, 1, 1])
    r = [1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w),
         2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w),
         2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)]
    return [r[0] * sx, r[1] * sx, r[2] * sx, 0, r[3] * sy, r[4] * sy, r[5] * sy, 0,
            r[6] * sz, r[7] * sz, r[8] * sz, 0, tx, ty, tz, 1]


def world_transforms(doc: dict) -> dict:
    """node index -> world matrix, walking the scene tree from every root."""
    nodes = doc.get("nodes", [])
    parent = {c: i for i, n in enumerate(nodes) for c in n.get("children", [])}
    out: dict = {}

    def world(i: int, seen: tuple = ()) -> list:
        if i in out:
            return out[i]
        if i in seen:
            raise AssetError("the model's node tree loops back on itself")
        m = _local(nodes[i])
        if i in parent:
            m = _mat_mul(world(parent[i], seen + (i,)), m)
        out[i] = m
        return m

    for i in range(len(nodes)):
        world(i)
    return out


def describe(path: Path) -> dict:
    """The model's parts: meshes (with primitive, vertex and triangle counts and materials), materials, textures,
    skins (rigs) and animations."""
    g = Gltf(path)
    doc = g.doc
    users: dict = {}
    for i, n in enumerate(doc.get("nodes", [])):
        if "mesh" in n:
            users.setdefault(n["mesh"], []).append(i)
    meshes = []
    for mi, mesh in enumerate(doc.get("meshes", [])):
        verts = tris = 0
        mats = set()
        for p in mesh.get("primitives", []):
            pos = p.get("attributes", {}).get("POSITION")
            if isinstance(pos, int) and pos < len(doc.get("accessors", [])):
                verts += doc["accessors"][pos].get("count", 0)
            idx = p.get("indices")
            n = doc["accessors"][idx].get("count", 0) if isinstance(idx, int) else verts
            if p.get("mode", 4) == 4:
                tris += n // 3
            if "material" in p:
                mats.add(p["material"])
        names = [doc["nodes"][u].get("name", "") for u in users.get(mi, [])]
        meshes.append({"index": mi, "name": next((n for n in names if n), "") or mesh.get("name") or f"mesh_{mi}",
                       "primitives": len(mesh.get("primitives", [])), "vertices": verts, "triangles": tris,
                       "materials": [doc.get("materials", [{}])[m].get("name", f"material_{m}")
                                     for m in sorted(mats) if m < len(doc.get("materials", []))],
                       "nodes": users.get(mi, []),
                       "skinned": any("skin" in doc["nodes"][u] for u in users.get(mi, []))})
    return {"meshes": meshes,
            "materials": [m.get("name", f"material_{i}") for i, m in enumerate(doc.get("materials", []))],
            "textures": len(doc.get("textures", [])), "images": len(doc.get("images", [])),
            "skins": len(doc.get("skins", [])),
            "animations": [a.get("name", f"animation_{i}") for i, a in enumerate(doc.get("animations", []))],
            "problems": g.problems}


def extract_mesh(path: Path, mesh_index: int, dest: Path) -> dict:
    """Writes mesh `mesh_index` of the model as its own .glb at `dest` and returns what it holds and where it stood.
    Rigs and animations aren't carried over (they belong to the whole model) and the result says so."""
    g = Gltf(path)
    doc = g.doc
    meshes = doc.get("meshes", [])
    if not 0 <= mesh_index < len(meshes):
        raise AssetError(f"the model has no mesh {mesh_index}")
    mesh = json.loads(json.dumps(meshes[mesh_index]))
    accessors, views, images = doc.get("accessors", []), doc.get("bufferViews", []), doc.get("images", [])
    acc_map, view_map, mat_map, tex_map, img_map, smp_map = {}, {}, {}, {}, {}, {}
    users = [i for i, n in enumerate(doc.get("nodes", [])) if n.get("mesh") == mesh_index]
    label = next((doc["nodes"][u].get("name") for u in users if doc["nodes"][u].get("name")), "") or \
        mesh.get("name") or f"mesh_{mesh_index}"
    new = {"asset": {"version": "2.0", "generator": "Jarvis component engine"}, "scene": 0,
           "scenes": [{"nodes": [0]}], "nodes": [{"name": label, "mesh": 0}],
           "meshes": [mesh], "accessors": [], "bufferViews": [], "buffers": []}
    blob = bytearray()

    def view(i: int) -> int:
        if i in view_map:
            return view_map[i]
        v = dict(views[i])
        data = g.buffers[v.get("buffer", 0)]
        if data is None:
            raise AssetError(f"buffer view {i}'s data couldn't be read")
        chunk = data[v.get("byteOffset", 0):v.get("byteOffset", 0) + v["byteLength"]]
        while len(blob) % 4:
            blob.append(0)
        v.update(buffer=0, byteOffset=len(blob))
        blob.extend(chunk)
        new["bufferViews"].append(v)
        view_map[i] = len(new["bufferViews"]) - 1
        return view_map[i]

    def accessor(i: int) -> int:
        if i in acc_map:
            return acc_map[i]
        a = dict(accessors[i])
        if "sparse" in a:
            raise AssetError(f"accessor {i} is sparse, which the part splitter doesn't copy yet")
        if "bufferView" in a:
            a["bufferView"] = view(a["bufferView"])
        new["accessors"].append(a)
        acc_map[i] = len(new["accessors"]) - 1
        return acc_map[i]

    def image(i: int) -> int:
        if i not in img_map:
            im = dict(images[i])
            if "bufferView" in im:
                im["bufferView"] = view(im["bufferView"])
            elif "uri" in im and not im["uri"].startswith("data:"):
                raise AssetError(f"picture {im['uri']} is a separate file; pack the model as one .glb first")
            new.setdefault("images", []).append(im)
            img_map[i] = len(new["images"]) - 1
        return img_map[i]

    def texture(i: int) -> int:
        if i not in tex_map:
            t = dict(doc["textures"][i])
            if "source" in t:
                t["source"] = image(t["source"])
            if "sampler" in t:
                s = t["sampler"]
                if s not in smp_map:
                    new.setdefault("samplers", []).append(doc["samplers"][s])
                    smp_map[s] = len(new["samplers"]) - 1
                t["sampler"] = smp_map[s]
            new.setdefault("textures", []).append(t)
            tex_map[i] = len(new["textures"]) - 1
        return tex_map[i]

    def fix_textures(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, dict) and "index" in v and k.lower().endswith("texture"):
                    v["index"] = texture(v["index"])
                fix_textures(v)
        elif isinstance(obj, list):
            for v in obj:
                fix_textures(v)

    def material(i: int) -> int:
        if i not in mat_map:
            m = json.loads(json.dumps(doc["materials"][i]))
            fix_textures(m)
            new.setdefault("materials", []).append(m)
            mat_map[i] = len(new["materials"]) - 1
        return mat_map[i]

    for p in mesh.get("primitives", []):
        p["attributes"] = {k: accessor(v) for k, v in p.get("attributes", {}).items()
                           if not k.startswith(("JOINTS_", "WEIGHTS_"))}  # the rig stays with the whole model
        if "indices" in p:
            p["indices"] = accessor(p["indices"])
        if "targets" in p:
            p["targets"] = [{k: accessor(v) for k, v in t.items()} for t in p["targets"]]
        if "material" in p:
            p["material"] = material(p["material"])
    used = list(doc.get("extensionsUsed", []))
    if used:
        new["extensionsUsed"] = used
    if doc.get("extensionsRequired"):
        new["extensionsRequired"] = list(doc["extensionsRequired"])
    while len(blob) % 4:
        blob.append(0)
    new["buffers"] = [{"byteLength": len(blob)}] if blob else []
    if not blob:
        new.pop("bufferViews")
    write_glb(dest, new, bytes(blob))
    worlds = world_transforms(doc) if users else {}
    transform = worlds.get(users[0]) if users else None
    skinned = any("skin" in doc["nodes"][u] for u in users)
    return {"file": str(dest), "mesh": mesh_index, "name": new["nodes"][0]["name"],
            "materials": len(new.get("materials", [])), "textures": len(new.get("textures", [])),
            "original_transform": [round(v, 6) for v in transform] if transform else None,
            "limits": (["the rig and its animations stay with the whole model"] if skinned or doc.get("animations")
                       else [])}


def write_glb(dest: Path, doc: dict, blob: bytes) -> None:
    body = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    body += b" " * (-len(body) % 4)
    chunks = struct.pack("<II", len(body), CHUNK_JSON) + body
    if blob:
        blob += b"\x00" * (-len(blob) % 4)
        chunks += struct.pack("<II", len(blob), CHUNK_BIN) + blob
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    Path(dest).write_bytes(struct.pack("<III", GLB_MAGIC, 2, 12 + len(chunks)) + chunks)


def identity(m) -> bool:
    return m is None or all(math.isclose(a, b, abs_tol=1e-6) for a, b in
                            zip(m, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]))
