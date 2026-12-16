"""Reads Godot 4 text scenes (.tscn) into resources, nodes and connections, lifts one branch of nodes out as its own
scene with exactly the resources it uses (positions kept), and writes new scenes that place other scenes as parts.
The component engine uses it to find the reusable pieces in a level (a door, a console, a lit floor) and to build new
assemblies from them."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

_HEADER = re.compile(r"^\[(gd_scene|gd_resource|ext_resource|sub_resource|node|connection|editable)\b(.*)\]\s*$")
_ATTR = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\[[^\]]*\]|[^\s\]]+)')
_EXT = re.compile(r'ExtResource\(\s*"([^"]+)"\s*\)')
_SUB = re.compile(r'SubResource\(\s*"([^"]+)"\s*\)')
BODIES = ("StaticBody3D", "RigidBody3D", "CharacterBody3D", "AnimatableBody3D", "Area3D", "VehicleBody3D",
          "StaticBody2D", "RigidBody2D", "CharacterBody2D", "Area2D")
MESHES = ("MeshInstance3D", "MultiMeshInstance3D", "CSGBox3D", "CSGCylinder3D", "CSGSphere3D", "CSGMesh3D",
          "CSGCombiner3D", "Sprite3D", "Sprite2D")
LIGHTS = ("OmniLight3D", "SpotLight3D", "DirectionalLight3D", "PointLight2D")
UI = ("Control", "Button", "Label", "Panel", "PanelContainer", "VBoxContainer", "HBoxContainer", "MarginContainer",
      "GridContainer", "TextureRect", "ProgressBar", "CanvasLayer", "HSlider", "CheckButton", "OptionButton")


class SceneError(Exception):
    pass


@dataclass
class Section:
    tag: str
    attrs: dict
    body: list = field(default_factory=list)  # property lines, as written

    @property
    def text(self) -> str:
        return "\n".join(self.body)

    def attr(self, key: str, default: str = "") -> str:
        v = self.attrs.get(key)
        return v[1:-1] if isinstance(v, str) and v.startswith('"') else (v if v is not None else default)


@dataclass
class Node:
    section: Section
    name: str
    type: str
    parent: Optional[str]  # None for the root, "." for its children, "A/B" deeper
    path: str  # "." for the root, "A", "A/B" ...

    @property
    def instance(self) -> str:
        m = _EXT.search(self.section.attrs.get("instance", ""))
        return m.group(1) if m else ""


@dataclass
class Scene:
    header: Section
    ext: dict  # id -> Section
    sub: dict  # id -> Section
    nodes: list
    connections: list
    editable: list

    def node(self, path: str) -> Node:
        found = next((n for n in self.nodes if n.path == path), None)
        if found is None:
            raise SceneError(f"the scene has no node {path}")
        return found

    def children(self, path: str) -> list[Node]:
        return [n for n in self.nodes if n.parent is not None and _parent_path(n) == path]

    def branch(self, path: str) -> list[Node]:
        if path == ".":
            return list(self.nodes)
        return [n for n in self.nodes if n.path == path or n.path.startswith(path + "/")]


def _parent_path(n: Node) -> str:
    return "." if n.parent in (".", "") else n.parent


def _attrs(text: str) -> dict:
    return {k: v for k, v in _ATTR.findall(text)}


def parse(text: str) -> Scene:
    if "\x00" in text:
        raise SceneError("this isn't a text scene (.scn files are binary)")
    sections: list[Section] = []
    for ln in text.replace("\r\n", "\n").split("\n"):
        m = _HEADER.match(ln)
        if m:
            sections.append(Section(m.group(1), _attrs(m.group(2))))
        elif sections:
            sections[-1].body.append(ln)
        elif ln.strip():
            raise SceneError("the file doesn't start with a [gd_scene] header")
    if not sections or sections[0].tag not in ("gd_scene", "gd_resource"):
        raise SceneError("the file doesn't start with a [gd_scene] header")
    for s in sections:
        while s.body and not s.body[-1].strip():
            s.body.pop()
    scene = Scene(sections[0], {}, {}, [], [], [])
    for s in sections[1:]:
        if s.tag == "ext_resource":
            scene.ext[s.attr("id")] = s
        elif s.tag == "sub_resource":
            scene.sub[s.attr("id")] = s
        elif s.tag == "node":
            parent = s.attrs.get("parent")
            parent = parent[1:-1] if parent is not None else None
            name = s.attr("name")
            path = "." if parent is None else (name if parent in (".", "") else f"{parent}/{name}")
            scene.nodes.append(Node(s, name, s.attr("type"), parent, path))
        elif s.tag == "connection":
            scene.connections.append(s)
        else:
            scene.editable.append(s)
    if not scene.nodes or scene.nodes[0].parent is not None:
        raise SceneError("the scene has no root node")
    return scene


def _refs(text: str) -> tuple[set, set]:
    return set(_EXT.findall(text)), set(_SUB.findall(text))


def used_resources(scene: Scene, nodes: list[Node]) -> tuple[list[str], list[str]]:
    """The external and internal resource ids the nodes use, following sub-resources that use others."""
    ext, sub = set(), set()
    for n in nodes:
        e, s = _refs(n.section.text + " " + " ".join(f"{k}={v}" for k, v in n.section.attrs.items()))
        ext |= e
        sub |= s
    todo = list(sub)
    while todo:
        sid = todo.pop()
        sec = scene.sub.get(sid)
        if sec is None:
            raise SceneError(f"SubResource {sid} is used but not defined")
        e, s = _refs(sec.text)
        ext |= e
        for x in s - sub:
            sub.add(x)
            todo.append(x)
    missing = [e for e in ext if e not in scene.ext]
    if missing:
        raise SceneError(f"ExtResource {missing[0]} is used but not defined")
    order_sub = [k for k in scene.sub if k in sub]  # file order keeps sub-resources defined before their users
    return [k for k in scene.ext if k in ext], order_sub


def ext_paths(scene: Scene, ids: Optional[list[str]] = None) -> dict:
    """id -> res:// path of the external resources (all, or the ids given)."""
    return {k: s.attr("path") for k, s in scene.ext.items() if ids is None or k in ids}


def _section_text(s: Section, attrs: Optional[dict] = None) -> str:
    a = s.attrs if attrs is None else attrs
    head = f"[{s.tag}" + "".join(f" {k}={v}" for k, v in a.items()) + "]"
    return "\n".join([head] + s.body)


def extract(scene: Scene, path: str) -> str:
    """The branch at `path` as a scene of its own: the node becomes the root (keeping its transform, so the piece
    remembers where it stood), children keep their places, and only the resources the branch uses come along."""
    root = scene.node(path)
    nodes = scene.branch(path)
    ext, sub = used_resources(scene, nodes)
    out = [f"[gd_scene load_steps={len(ext) + len(sub) + 1} format=3]", ""]
    for k in ext:
        attrs = {a: v for a, v in scene.ext[k].attrs.items() if a != "uid"}
        out += [_section_text(scene.ext[k], attrs), ""]
    for k in sub:
        out += [_section_text(scene.sub[k]), ""]
    for n in nodes:
        attrs = dict(n.section.attrs)
        if n is root:
            attrs.pop("parent", None)
            attrs.pop("index", None)
        else:
            rel = n.parent if root.path == "." else _relative(n.parent, root.path)
            attrs["parent"] = f'"{rel}"'
        out += [_section_text(n.section, attrs), ""]
    for c in scene.connections:
        frm, to = c.attr("from"), c.attr("to")
        rf, rt = _inside(frm, root.path), _inside(to, root.path)
        if rf is not None and rt is not None:
            attrs = dict(c.attrs)
            attrs["from"], attrs["to"] = f'"{rf}"', f'"{rt}"'
            out += [_section_text(c, attrs), ""]
    return "\n".join(out).rstrip() + "\n"


def _relative(parent: str, root_path: str) -> str:
    if parent == root_path:
        return "."
    return parent[len(root_path) + 1:]


def _inside(node_path: str, root_path: str) -> Optional[str]:
    if root_path == ".":
        return node_path
    if node_path == root_path:
        return "."
    if node_path.startswith(root_path + "/"):
        return node_path[len(root_path) + 1:]
    return None


def kind_of_branch(scene: Scene, path: str) -> str:
    """What a branch is, from the node types in it: body (something solid), mesh, light, ui, animation, audio,
    environment or group."""
    types = [n.type for n in scene.branch(path)]
    root = scene.node(path)
    if root.type in UI or any(t in UI for t in types[:1]):
        return "ui"
    if root.type in BODIES or any(t in BODIES for t in types):
        return "body"
    if root.type == "WorldEnvironment":
        return "environment"
    if root.type in LIGHTS:
        return "light"
    if any(t in MESHES for t in types) or root.instance:
        return "mesh"
    if any(t in ("AnimationPlayer", "AnimationTree") for t in types):
        return "animation"
    if any(t.startswith("AudioStreamPlayer") for t in types):
        return "audio"
    return "group"


def candidates(scene: Scene, max_depth: int = 3) -> list[str]:
    """Branches worth keeping as parts: every direct child of the root that holds something (a mesh, a body, a
    light, an instanced scene, a script, ui) and, deeper down, solid bodies and nodes that group two or more
    children."""
    out = []
    for n in scene.nodes[1:]:
        depth = n.path.count("/") + 1
        if depth > max_depth:
            continue
        branch = scene.branch(n.path)
        kids = scene.children(n.path)
        rich = any(b.type in MESHES + BODIES + LIGHTS + UI or b.instance or "script" in b.section.attrs or
                   any(line.startswith("script =") for line in b.section.body) for b in branch) or \
            n.type == "WorldEnvironment"
        if not rich:
            continue
        if depth == 1 or n.type in BODIES or len(kids) >= 2:
            out.append(n.path)
    return out


def assembly(name: str, parts: list[dict], root_type: str = "Node3D") -> str:
    """A new scene that places other scenes: parts are {res_path, name, position: [x, y, z], rotation_y (degrees),
    scale}."""
    import math
    out = [f"[gd_scene load_steps={len(parts) + 1} format=3]", ""]
    for i, p in enumerate(parts, 1):
        out += [f'[ext_resource type="PackedScene" path="{p["res_path"]}" id="{i}_part"]', ""]
    out += [f'[node name="{_safe(name)}" type="{root_type}"]', ""]
    taken = set()
    for i, p in enumerate(parts, 1):
        nm = _safe(p.get("name") or f"Part{i}")
        while nm in taken:
            nm += "_2"
        taken.add(nm)
        x, y, z = (list(p.get("position") or [0, 0, 0]) + [0, 0, 0])[:3]
        s = float(p.get("scale") or 1.0)
        a = math.radians(float(p.get("rotation_y") or 0.0))
        c, sn = math.cos(a) * s, math.sin(a) * s
        basis = [c, 0, sn, 0, s, 0, -sn, 0, c]  # Godot writes the basis column by column
        nums = ", ".join(_num(v) for v in basis + [float(x), float(y), float(z)])
        out += [f'[node name="{nm}" parent="." instance=ExtResource("{i}_part")]', f"transform = Transform3D({nums})", ""]
    return "\n".join(out).rstrip() + "\n"


def _num(v: float) -> str:
    v = round(float(v), 6)
    return str(int(v)) if v == int(v) else repr(v)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_ -]", "", name or "").strip().replace(" ", "_")[:60] or "Part"
