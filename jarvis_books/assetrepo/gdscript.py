"""Reads GDScript (Godot 4) into its parts: class name, base class, signals, constants, enums, member variables,
inner classes and functions, and what each function needs (the other members it uses, input actions, node paths,
resources, autoloads and groups). The component engine uses it to lift a working piece of code out of a script with
everything it depends on, instead of copying loose lines, and to put pieces from different scripts together."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

CALLBACKS = ("_init", "_ready", "_enter_tree", "_exit_tree", "_process", "_physics_process", "_input",
             "_unhandled_input", "_unhandled_key_input", "_notification", "_draw", "_gui_input", "_integrate_forces")
_IDENT = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_STRING = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')
_FUNC = re.compile(r"^(?:static\s+)?func\s+([A-Za-z_]\w*)\s*\(")
_VAR = re.compile(r"^(?:@\w+(?:\([^)]*\))?\s+)*(?:static\s+)?var\s+([A-Za-z_]\w*)")
_CONST = re.compile(r"^const\s+([A-Za-z_]\w*)")
_SIGNAL = re.compile(r"^signal\s+([A-Za-z_]\w*)\s*(\(([^)]*)\))?")
_ENUM = re.compile(r"^enum\s+([A-Za-z_]\w*)?")
_CLASS = re.compile(r"^class\s+([A-Za-z_]\w*)")
_ACTION = re.compile(r"Input\.(?:is_action\w*|get_action_strength|get_axis|get_vector)\(([^)]*)\)")
_EVENT_ACTION = re.compile(r"\.is_action(?:_pressed|_released)?\(\s*\"([^\"]+)\"")
_NODE = re.compile(r"\$(\"[^\"]+\"|[A-Za-z_][\w/]*)|get_node(?:_or_null)?\(\s*\"([^\"]+)\"")
_RES = re.compile(r"(?:pre)?load\(\s*\"(res://[^\"]+)\"")
_GROUP = re.compile(r"(?:add_to_group|get_nodes_in_group|is_in_group|get_first_node_in_group|call_group)\(\s*\"([^\"]+)\"")
_EMIT = re.compile(r"\b([A-Za-z_]\w*)\.emit\(|emit_signal\(\s*\"([^\"]+)\"")
# Godot's own class tree for the bases scripts usually extend, so pieces written for related bases can share a script.
PARENT = {
    "Node": "Object", "Node3D": "Node", "Node2D": "CanvasItem", "CanvasItem": "Node", "Control": "CanvasItem",
    "CollisionObject3D": "Node3D", "PhysicsBody3D": "CollisionObject3D", "CharacterBody3D": "PhysicsBody3D",
    "RigidBody3D": "PhysicsBody3D", "StaticBody3D": "PhysicsBody3D", "AnimatableBody3D": "StaticBody3D",
    "Area3D": "CollisionObject3D", "VisualInstance3D": "Node3D", "GeometryInstance3D": "VisualInstance3D",
    "MeshInstance3D": "GeometryInstance3D", "Camera3D": "Node3D", "Light3D": "VisualInstance3D",
    "CollisionObject2D": "Node2D", "PhysicsBody2D": "CollisionObject2D", "CharacterBody2D": "PhysicsBody2D",
    "RigidBody2D": "PhysicsBody2D", "StaticBody2D": "PhysicsBody2D", "Area2D": "CollisionObject2D",
    "Container": "Control", "BoxContainer": "Container", "VBoxContainer": "BoxContainer",
    "HBoxContainer": "BoxContainer", "Label": "Control", "BaseButton": "Control", "Button": "BaseButton",
    "Panel": "Control", "PanelContainer": "Container", "CanvasLayer": "Node", "SceneTree": "MainLoop",
    "MainLoop": "Object", "Resource": "RefCounted", "RefCounted": "Object", "NavigationAgent3D": "Node",
    "AnimationPlayer": "AnimationMixer", "AnimationMixer": "Node", "Timer": "Node", "AudioStreamPlayer": "Node",
    "AudioStreamPlayer3D": "Node3D",
}
SECRET = re.compile(r"AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|github_pat_\w{30,}|sk-[A-Za-z0-9]{20,}|xox[abp]-[\w-]{10,}|"
                    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{30,}|"
                    r"(?i:(?:api[_-]?key|secret|token|password)\s*:?=\s*\"[^\"]{16,}\")")


class GDScriptError(Exception):
    pass


@dataclass
class Member:
    kind: str  # func, var, const, signal, enum, class
    name: str
    text: str  # the member's source, with the doc comments and annotations above it
    line: int
    args: str = ""
    uses: set = field(default_factory=set)  # identifiers it mentions (strings and comments left out)

    @property
    def body_lines(self) -> int:
        return sum(1 for ln in self.text.splitlines()[1:] if ln.strip() and not ln.strip().startswith("#"))


@dataclass
class Script:
    source: str
    extends: str = ""
    class_name: str = ""
    tool: bool = False
    members: list = field(default_factory=list)

    def get(self, name: str) -> Optional[Member]:
        return next((m for m in self.members if m.name == name), None)

    def names(self, kind: str = "") -> list[str]:
        return [m.name for m in self.members if not kind or m.kind == kind]

    def funcs(self) -> list[Member]:
        return [m for m in self.members if m.kind == "func"]


def _code(text: str) -> str:
    """The text without strings and comments, so identifiers in them don't count as uses."""
    out = []
    for ln in text.splitlines():
        ln = _STRING.sub('""', ln)
        out.append(ln.split("#", 1)[0])
    return "\n".join(out)


def _depth(line: str) -> int:
    line = _STRING.sub('""', line).split("#", 1)[0]
    return line.count("(") + line.count("[") + line.count("{") - line.count(")") - line.count("]") - line.count("}")


def parse(source: str) -> Script:
    """Splits a GDScript file into its top-level members. Raises GDScriptError on text that isn't GDScript."""
    if "\x00" in source:
        raise GDScriptError("this isn't a text script")
    script = Script(source=source)
    lines = source.replace("\r\n", "\n").split("\n")
    pending: list[str] = []  # doc comments and annotations waiting for the member below them
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        top = bool(raw) and not raw[0].isspace()
        if not s:
            pending = [] if pending and not pending[-1].lstrip().startswith("@") else pending
            i += 1
            continue
        if not top:
            raise GDScriptError(f"line {i + 1} is indented with nothing above it")
        if s.startswith("#"):
            pending.append(raw)
            i += 1
            continue
        if s == "@tool":
            script.tool = True
            i += 1
            continue
        if re.fullmatch(r"@\w+(\([^)]*\))?", s):  # an annotation on its own line (@rpc, @export_group...)
            pending.append(raw)
            i += 1
            continue
        if s.startswith("extends "):
            script.extends = s[len("extends "):].split("#")[0].strip()
            i += 1
            continue
        if s.startswith("class_name "):
            parts = s[len("class_name "):].split("#")[0].split()
            script.class_name = parts[0] if parts else ""
            if "extends" in parts:
                script.extends = parts[parts.index("extends") + 1]
            i += 1
            continue
        start = i
        block = [raw]
        depth = _depth(raw)
        i += 1
        block_member = bool(_FUNC.match(s) or _CLASS.match(s))
        while i < len(lines):
            nxt = lines[i]
            if depth > 0:
                block.append(nxt)
                depth += _depth(nxt)
                i += 1
                continue
            if block_member and (not nxt.strip() or nxt[0].isspace()):
                block.append(nxt)
                i += 1
                continue
            if not block_member and nxt.strip() and nxt[0].isspace() and block[-1].rstrip().endswith(("\\", ":")):
                block.append(nxt)  # an enum or a setter/getter block under a var
                i += 1
                continue
            if not block_member and nxt.strip() and nxt[0].isspace() and (_VAR.match(s) or _ENUM.match(s)):
                block.append(nxt)
                i += 1
                continue
            break
        while block and not block[-1].strip():
            block.pop()
        text = "\n".join(pending + block)
        body = "\n".join(block)
        member = _member(s, text, body, start + 1)
        if member is None:
            raise GDScriptError(f"line {start + 1} isn't a GDScript declaration: {s[:60]}")
        script.members.append(member)
        pending = []
    seen = set()
    for m in script.members:
        if (m.kind, m.name) in seen and m.kind != "enum":
            raise GDScriptError(f"{m.name} is declared twice")
        seen.add((m.kind, m.name))
    return script


def _member(first: str, text: str, body: str, line: int) -> Optional[Member]:
    code = _code(body)
    idents = set(_IDENT.findall(code))
    for pattern, kind in ((_FUNC, "func"), (_SIGNAL, "signal"), (_CONST, "const"), (_CLASS, "class")):
        m = pattern.match(first)
        if m:
            args = m.group(3) or "" if kind == "signal" else ""
            if kind == "func":
                args = first[first.index("(") + 1:first.rfind(")")] if ")" in first else ""
            return Member(kind, m.group(1), text, line, args, idents - {m.group(1)})
    m = _VAR.match(first)
    if m:
        return Member("var", m.group(1), text, line, "", idents - {m.group(1)})
    m = _ENUM.match(first)
    if m:
        name = m.group(1) or f"enum_{line}"
        values = set(re.findall(r"\b([A-Z][A-Z0-9_]*)\b", code))
        return Member("enum", name, text, line, ",".join(sorted(values)), idents - {name} - values)
    return None


def needs(script: Script, members: Optional[list[Member]] = None) -> dict:
    """What a set of members (all by default) needs from outside itself: input actions, node paths, resources,
    autoloads, groups and the signals it emits."""
    members = script.members if members is None else members
    text = "\n".join(m.text for m in members)
    actions = set(_EVENT_ACTION.findall(text))
    for call in _ACTION.findall(text):
        actions.update(re.findall(r"\"([^\"]+)\"", call))
    nodes = set()
    for a, b in _NODE.findall(text):
        path = (a or b).strip('"')
        (nodes.add(path) if not path.startswith("/root/") else None)
    autoloads = set(re.findall(r"/root/([A-Za-z_]\w*)", text))
    return {"input_actions": sorted(actions), "node_paths": sorted(nodes), "resources": sorted(set(_RES.findall(text))),
            "autoloads": sorted(autoloads), "groups": sorted(set(_GROUP.findall(text))),
            "emits": sorted({a or b for a, b in _EMIT.findall(text)})}


def closure(script: Script, seeds: list[str]) -> list[Member]:
    """The seed members plus every member of the script they use, directly or through each other."""
    by_name = {m.name: m for m in script.members}
    enum_values = {v: m.name for m in script.members if m.kind == "enum" for v in m.args.split(",") if v}
    want, todo = set(), [s for s in seeds if s in by_name]
    while todo:
        name = todo.pop()
        if name in want:
            continue
        want.add(name)
        for used in by_name[name].uses:
            target = used if used in by_name else enum_values.get(used)
            if target and target not in want:
                todo.append(target)
    return [m for m in script.members if m.name in want]


def render(extends: str, members: list[Member], header: str = "", class_name: str = "") -> str:
    out = [f"# {ln}" if ln else "#" for ln in header.splitlines()] if header else []
    if class_name:
        out.append(f"class_name {class_name}")
    out.append(f"extends {extends or 'Node'}")
    for m in members:
        out.append("")
        if m.kind in ("func", "class"):
            out.append("")
        out.append(m.text.rstrip())
    return "\n".join(out) + "\n"


def chain(base: str) -> list[str]:
    """A Godot class and its parents, most derived first (just the class when Godot's tree here doesn't know it)."""
    out = [base]
    while out[-1] in PARENT:
        out.append(PARENT[out[-1]])
    return out


def common_base(bases: list[str]) -> Optional[str]:
    """The base one script can extend to hold code written for all of `bases`: the most derived of them when they
    sit on one line of Godot's class tree, otherwise None."""
    bases = [b or "Node" for b in bases]
    best = bases[0]
    for b in bases[1:]:
        if b in chain(best):
            continue
        if best in chain(b):
            best = b
            continue
        return None
    return best


def secrets_in(text: str) -> list[str]:
    return [m.group(0)[:6] + "..." for m in SECRET.finditer(text or "")]


def rename(member: Member, old_to_new: dict) -> Member:
    """A copy of the member with identifiers renamed (strings and comments are left alone)."""
    if not old_to_new:
        return member
    pattern = re.compile(r"(?<![\w.])(" + "|".join(re.escape(k) for k in old_to_new) + r")\b")

    def fix(line: str) -> str:
        parts, at = [], 0
        code_end = len(line)
        for m in _STRING.finditer(line):
            parts.append(pattern.sub(lambda x: old_to_new[x.group(1)], line[at:m.start()]))
            parts.append(m.group(0))
            at = m.end()
        rest = line[at:code_end]
        if "#" in rest:
            code, comment = rest.split("#", 1)
            parts.append(pattern.sub(lambda x: old_to_new[x.group(1)], code) + "#" + comment)
        else:
            parts.append(pattern.sub(lambda x: old_to_new[x.group(1)], rest))
        return "".join(parts)

    text = "\n".join(fix(ln) for ln in member.text.splitlines())
    name = old_to_new.get(member.name, member.name)
    return Member(member.kind, name, text, member.line, member.args,
                  {old_to_new.get(u, u) for u in member.uses})
