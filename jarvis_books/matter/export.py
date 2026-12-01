"""Exports of a compiled structure: IFC 4.3 (IFC4X3_ADD2, STEP physical file) for building and infrastructure
tools, keeping each component's class, material, storey and stable id; and glTF 2.0 display meshes for Godot,
merged into one mesh per material. The display mesh is made from the authoritative parts and never read back."""
from __future__ import annotations

import base64
import json
import struct
import uuid
from datetime import datetime, timezone
from pathlib import Path

from jarvis_books.matter.construct import CLASSES, MATERIALS, Design
from jarvis_books.matter.geometry import box_mesh

IFC_SCHEMA = "IFC4X3_ADD2"
_NS = uuid.UUID("6f1d2f7e-4b7c-4f0c-9a51-8d3c2f0e7a10")
_B64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"
# class -> (IFC entity, predefined type)
IFC_CLASS = {
    "footing": ("IFCFOOTING", "PAD_FOOTING"), "ground slab": ("IFCSLAB", "BASESLAB"),
    "column": ("IFCCOLUMN", "COLUMN"), "beam": ("IFCBEAM", "BEAM"), "floor slab": ("IFCSLAB", "FLOOR"),
    "roof": ("IFCSLAB", "ROOF"), "wall": ("IFCWALL", "STANDARD"), "partition": ("IFCWALL", "PARTITIONING"),
    "door": ("IFCDOOR", "DOOR"), "window": ("IFCWINDOW", "WINDOW"), "stair": ("IFCSTAIR", "STRAIGHT_RUN_STAIR"),
    "abutment": ("IFCWALL", "USERDEFINED"), "pier": ("IFCCOLUMN", "PIERSTEM"), "bearing": ("IFCBEARING", "NOTDEFINED"),
    "girder": ("IFCBEAM", "GIRDER_SEGMENT"), "deck": ("IFCSLAB", "USERDEFINED"), "railing": ("IFCRAILING", "GUARDRAIL"),
}


def ifc_guid(key: str) -> str:
    """A 22-character IFC GlobalId that is the same every export for the same component."""
    n = uuid.uuid5(_NS, key).int
    out = []
    for _ in range(22):
        out.append(_B64[n % 64])
        n //= 64
    return "".join(reversed(out))


def _s(text: str) -> str:
    """An IFC string: apostrophes doubled, non-ASCII written as \\X2\\ escapes."""
    out = []
    for ch in str(text).replace("'", "''"):
        out.append(ch if 32 <= ord(ch) < 127 and ch != "\\" else f"\\X2\\{ord(ch):04X}\\X0\\")
    return "'" + "".join(out) + "'"


def _f(v: float) -> str:
    r = repr(float(round(v, 6)))
    return r if ("." in r or "e" in r or "E" in r) else r + "."


def to_ifc(d: Design, name: str, sid: str, path: Path) -> Path:
    lines: list[str] = []

    def add(text: str) -> str:
        lines.append(text)
        return f"#{len(lines)}"

    def point(x, y, z=None):
        return add(f"IFCCARTESIANPOINT(({_f(x)},{_f(y)}{'' if z is None else ',' + _f(z)}))")

    origin, zdir, xdir = point(0, 0, 0), add("IFCDIRECTION((0.,0.,1.))"), add("IFCDIRECTION((1.,0.,0.))")
    world = add(f"IFCAXIS2PLACEMENT3D({origin},{zdir},{xdir})")
    ctx = add(f"IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-05,{world},$)")
    body = add(f"IFCGEOMETRICREPRESENTATIONSUBCONTEXT('Body','Model',*,*,*,*,{ctx},$,.MODEL_VIEW.,$)")
    units = add("IFCUNITASSIGNMENT((" + ",".join([
        add("IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)"), add("IFCSIUNIT(*,.AREAUNIT.,$,.SQUARE_METRE.)"),
        add("IFCSIUNIT(*,.VOLUMEUNIT.,$,.CUBIC_METRE.)"), add("IFCSIUNIT(*,.PLANEANGLEUNIT.,$,.RADIAN.)"),
        add("IFCSIUNIT(*,.MASSUNIT.,.KILO.,.GRAM.)")]) + "))")
    project = add(f"IFCPROJECT('{ifc_guid(sid + '/project')}',$,{_s(name)},$,$,$,$,({ctx}),{units})")
    site_place = add(f"IFCLOCALPLACEMENT($,{world})")
    site = add(f"IFCSITE('{ifc_guid(sid + '/site')}',$,'Site',$,$,{site_place},$,$,.ELEMENT.,$,$,$,$,$)")
    fac_place = add(f"IFCLOCALPLACEMENT({site_place},{world})")
    if d.kind == "building":
        facility = add(f"IFCBUILDING('{ifc_guid(sid)}',$,{_s(name)},$,$,{fac_place},$,$,.ELEMENT.,$,$,$)")
    else:
        facility = add(f"IFCBRIDGE('{ifc_guid(sid)}',$,{_s(name)},$,$,{fac_place},$,$,.ELEMENT.,.GIRDER.)")
    add(f"IFCRELAGGREGATES('{ifc_guid(sid + '/agg0')}',$,$,$,{project},({site}))")
    add(f"IFCRELAGGREGATES('{ifc_guid(sid + '/agg1')}',$,$,$,{site},({facility}))")
    containers: dict[int, tuple[str, str]] = {}
    if d.kind == "building":
        levels = sorted({p.storey for p in d.parts})
        storeys = []
        for s in levels:
            z = min((p.box.lo[2] for p in d.parts if p.storey == s), default=0.0)
            pl = add(f"IFCLOCALPLACEMENT({fac_place},{add(f'IFCAXIS2PLACEMENT3D({point(0, 0, z)},$,$)')})")
            st = add(f"IFCBUILDINGSTOREY('{ifc_guid(f'{sid}/storey{s}')}',$,{_s(f'Storey {s}')},$,$,{pl},$,$,"
                     f".ELEMENT.,{_f(z)})")
            containers[s] = (st, pl)
            storeys.append(st)
        add(f"IFCRELAGGREGATES('{ifc_guid(sid + '/agg2')}',$,$,$,{facility},({','.join(storeys)}))")
    by_container: dict[str, list[str]] = {}
    by_material: dict[str, list[str]] = {}
    for p in d.parts:
        cont, cont_place = containers.get(p.storey, (facility, fac_place))
        z0 = 0.0
        if cont != facility:
            z0 = min(q.box.lo[2] for q in d.parts if q.storey == p.storey)
        sx, sy, sz = p.box.size
        loc = add(f"IFCAXIS2PLACEMENT3D({point(p.box.lo[0], p.box.lo[1], p.box.lo[2] - z0)},$,$)")
        place = add(f"IFCLOCALPLACEMENT({cont_place},{loc})")
        prof = add(f"IFCRECTANGLEPROFILEDEF(.AREA.,$,{add(f'IFCAXIS2PLACEMENT2D({point(sx / 2, sy / 2)},$)')},"
                   f"{_f(sx)},{_f(sy)})")
        solid = add(f"IFCEXTRUDEDAREASOLID({prof},{add(f'IFCAXIS2PLACEMENT3D({origin},$,$)')},{zdir},{_f(sz)})")
        rep = add(f"IFCSHAPEREPRESENTATION({body},'Body','SweptSolid',({solid}))")
        shape = add(f"IFCPRODUCTDEFINITIONSHAPE($,$,({rep}))")
        ent, pre = IFC_CLASS[p.cls]
        head = f"'{ifc_guid(sid + '/' + p.key)}',$,{_s(p.cls + ' ' + p.key)},{_s(CLASSES[p.cls][1])}," \
               f"{_s(p.cls) if pre == 'USERDEFINED' else '$'},{place},{shape},{_s(p.key)}"
        if ent == "IFCDOOR":
            el = add(f"{ent}({head},{_f(sz)},{_f(sx)},.{pre}.,.SINGLE_SWING_LEFT.,$)")
        elif ent == "IFCWINDOW":
            el = add(f"{ent}({head},{_f(sz)},{_f(sx)},.{pre}.,.SINGLE_PANEL.,$)")
        else:
            el = add(f"{ent}({head},.{pre}.)")
        by_container.setdefault(cont, []).append(el)
        by_material.setdefault(p.material, []).append(el)
    for k, (cont, els) in enumerate(sorted(by_container.items())):
        add(f"IFCRELCONTAINEDINSPATIALSTRUCTURE('{ifc_guid(f'{sid}/contains{k}')}',$,$,$,({','.join(els)}),{cont})")
    for m, els in sorted(by_material.items()):
        mat = add(f"IFCMATERIAL({_s(m)},$,$)")
        add(f"IFCRELASSOCIATESMATERIAL('{ifc_guid(f'{sid}/material/{m}')}',$,$,$,({','.join(els)}),{mat})")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    text = ["ISO-10303-21;", "HEADER;", "FILE_DESCRIPTION(('ViewDefinition [ReferenceView]'),'2;1');",
            f"FILE_NAME({_s(path.name)},'{stamp}',('Jarvis'),('Jarvis Book Writer'),'Matter Compiler','Jarvis','');",
            f"FILE_SCHEMA(('{IFC_SCHEMA}'));", "ENDSEC;", "DATA;"]
    text += [f"#{i}={line};" for i, line in enumerate(lines, 1)]
    text += ["ENDSEC;", "END-ISO-10303-21;", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(text), encoding="ascii")
    tmp.replace(path)
    return path


def to_gltf(d: Design, name: str, sid: str, path: Path) -> Path:
    """glTF 2.0 (Y up, meters) with the buffer embedded: one merged mesh per material, the part keys it holds
    listed in the node's extras."""
    blob = bytearray()
    views, accessors, meshes, nodes, materials = [], [], [], [], []

    def view(data: bytes, target: int) -> int:
        while len(blob) % 4:
            blob.append(0)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), "target": target})
        blob.extend(data)
        return len(views) - 1

    for m in sorted({p.material for p in d.parts}):
        parts = [p for p in d.parts if p.material == m]
        pos, nor, idx = [], [], []
        for p in parts:
            a, b, c = box_mesh(p.box)
            base = len(pos)
            pos += [(x, z, -y) for x, y, z in a]  # z up -> glTF's y up
            nor += [(x, z, -y) for x, y, z in b]
            idx += [base + i for i in c]
        pv = view(struct.pack(f"<{len(pos) * 3}f", *[v for t in pos for v in t]), 34962)
        nv = view(struct.pack(f"<{len(nor) * 3}f", *[v for t in nor for v in t]), 34962)
        iv = view(struct.pack(f"<{len(idx)}I", *idx), 34963)
        accessors.append({"bufferView": pv, "componentType": 5126, "count": len(pos), "type": "VEC3",
                          "min": [min(t[k] for t in pos) for k in range(3)],
                          "max": [max(t[k] for t in pos) for k in range(3)]})
        accessors.append({"bufferView": nv, "componentType": 5126, "count": len(nor), "type": "VEC3"})
        accessors.append({"bufferView": iv, "componentType": 5125, "count": len(idx), "type": "SCALAR"})
        r, g, b = MATERIALS[m][1]
        materials.append({"name": m, "pbrMetallicRoughness": {"baseColorFactor": [r, g, b, 1.0],
                                                              "metallicFactor": 0.6 if m in ("steel", "aluminium")
                                                              else 0.0, "roughnessFactor": 0.8}})
        meshes.append({"name": m, "primitives": [{"attributes": {"POSITION": len(accessors) - 3,
                                                                 "NORMAL": len(accessors) - 2},
                                                  "indices": len(accessors) - 1, "material": len(materials) - 1}]})
        nodes.append({"name": f"{name} {m}", "mesh": len(meshes) - 1, "extras": {"parts": [p.key for p in parts]}})
    doc = {"asset": {"version": "2.0", "generator": "Jarvis Matter Compiler"},
           "scene": 0, "scenes": [{"name": name, "nodes": [len(nodes)]}],
           "nodes": nodes + [{"name": name, "children": list(range(len(nodes))), "extras": {"id": sid}}],
           "meshes": meshes, "materials": materials, "accessors": accessors, "bufferViews": views,
           "buffers": [{"byteLength": len(blob),
                        "uri": "data:application/octet-stream;base64," + base64.b64encode(bytes(blob)).decode()}]}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    tmp.replace(path)
    return path
