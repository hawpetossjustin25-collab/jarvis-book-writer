"""Godot 4.8 control for Jarvis and Agent S: runs GDScript in the real project headless, builds scenes and
scripts that are checked by Godot's own parser, changes project settings, imports, runs the game's test suite and
exports. Everything returns plain dicts; results come back from Godot through a JARVIS_RESULT: line."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Optional

from jarvis_books.studio_apps.proc import Halted, run as run_app

MARK = "JARVIS_RESULT:"
SCRATCH = ".jarvis"
NODE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]{0,63}$")
CLASS_NAME = re.compile(r"^[A-Z][A-Za-z0-9]{1,63}$")
RES_PATH = re.compile(r"^res://[A-Za-z0-9_./ -]+$")
PRESETS = {"Windows Desktop": "Windows Desktop", "Linux": "Linux"}
CRASH_MARKS = ("Program crashed with signal", "CrashHandlerException: Program crashed")


class GodotError(Exception):
    pass


def _snake(name: str) -> str:
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name or "")
    return re.sub(r"[^a-z0-9_]+", "_", s.lower()).strip("_") or "scene"


def _res(path: str, *exts: str) -> str:
    p = (path or "").strip().replace("\\", "/")
    if not p.startswith("res://"):
        p = "res://" + p.lstrip("/")
    if not RES_PATH.match(p) or ".." in p:
        raise GodotError(f"not a project path: {path!r}")
    if exts and not p.endswith(exts):
        raise GodotError(f"{path!r} must end with {' or '.join(exts)}")
    return p


def _gd(value) -> str:
    """A Python value as GDScript source (via JSON, which GDScript parses the same way)."""
    return "JSON.parse_string(" + json.dumps(json.dumps(value)) + ")"


class GodotControl:
    def __init__(self, exe: Optional[str], project: Optional[Path], timeout_s: int = 600):
        self.exe = exe
        self.project = Path(project) if project else None
        self.timeout_s = timeout_s

    def _need(self) -> None:
        if not self.exe:
            raise GodotError("Godot 4.8 wasn't found on this computer")
        if not self.project or not (self.project / "project.godot").is_file():
            raise GodotError("the game project (project.godot) wasn't found")

    def _run(self, args: list[str], timeout: Optional[int] = None, **watch) -> subprocess.CompletedProcess:
        """`watch` (stop, quiet_s) goes to proc.run, which raises proc.Halted when it stops Godot early."""
        self._need()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        try:
            return run_app([self.exe, "--headless", "--path", str(self.project), *args], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=timeout or self.timeout_s,
                                  creationflags=flags, **watch)
        except subprocess.TimeoutExpired:
            raise GodotError(f"Godot didn't finish within {timeout or self.timeout_s} seconds")

    @staticmethod
    def crashed(text: str) -> Optional[str]:
        """A reason when Godot printed its crash handler's report. On Windows a crashed Godot can hang instead of
        exiting, so a run that is watched with this is stopped in seconds instead of at its timeout."""
        return "Godot crashed" if any(m in text for m in CRASH_MARKS) else None

    @staticmethod
    def _errors(text: str) -> list[str]:
        return [ln.strip() for ln in text.splitlines() if "SCRIPT ERROR" in ln or "Parse Error" in ln][:20]

    def run_gdscript(self, body: str, timeout: Optional[int] = None) -> dict:
        """Runs `body` as the inside of func _init() in a SceneTree script. The body may call
        `done(value)` to return a JSON value."""
        lines = "\n".join("\t" + ln if ln.strip() else "" for ln in (body or "").splitlines()) or "\tpass"
        src = ("extends SceneTree\n\nfunc done(value) -> void:\n\tprint(\"" + MARK + "\", JSON.stringify(value))\n\n"
               "func _body() -> void:\n" + lines + "\n\n"  # an early return in the body still reaches quit()
               "func _init() -> void:\n\t_body()\n\tquit(0)\n")
        self._need()
        scratch = self.project / SCRATCH
        scratch.mkdir(exist_ok=True)
        (scratch / ".gdignore").touch()
        path = scratch / f"run_{uuid.uuid4().hex[:8]}.gd"
        path.write_text(src, encoding="utf-8")
        try:
            proc = self._run(["--script", str(path)], timeout)
        finally:
            path.unlink(missing_ok=True)
        out = proc.stdout + proc.stderr
        results = [json.loads(ln.split(MARK, 1)[1]) for ln in proc.stdout.splitlines() if MARK in ln]
        errors = self._errors(out)
        return {"ok": proc.returncode == 0 and not errors, "exit": proc.returncode, "result": results[-1] if results else None,
                "errors": errors, "output": out[-3000:]}

    def check_script(self, path: str) -> dict:
        p = _res(path, ".gd")
        proc = self._run(["--check-only", "--script", p], 120)
        errors = self._errors(proc.stdout + proc.stderr)
        return {"ok": proc.returncode == 0 and not errors, "errors": errors}

    def write_script(self, path: str, code: str) -> dict:
        """Saves a GDScript file and has Godot parse it; a script that doesn't parse is put back as it was."""
        p = _res(path, ".gd")
        self._need()
        f = self.project / p[len("res://"):]
        old = f.read_text(encoding="utf-8") if f.is_file() else None
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(code if code.endswith("\n") else code + "\n", encoding="utf-8")
        def put_back() -> None:
            if old is None:
                f.unlink(missing_ok=True)
            else:
                f.write_text(old, encoding="utf-8")
        try:
            check = self.check_script(p)
        except BaseException:
            put_back()
            raise
        if not check["ok"]:
            put_back()
            return {"ok": False, "path": p, "errors": check["errors"], "kept_old": old is not None}
        return {"ok": True, "path": p}

    def new_scene(self, path: str, root_type: str, root_name: str, nodes: Optional[list] = None,
                  script: str = "", overwrite: bool = False) -> dict:
        """A .tscn with a root node and child nodes: [{"type": "MeshInstance3D", "name": "Box", "parent": "",
        "props": {"position": [0, 1, 0]}, "mesh": "BoxMesh"}]. Vectors are lists; colours are [r, g, b, a]."""
        p = _res(path or f"res://scenes/{_snake(root_name)}.tscn", ".tscn")
        self._need()
        if (self.project / p[len("res://"):]).exists() and not overwrite:
            raise GodotError(f"{p} already exists; say to overwrite it, or pick another path")
        specs = [{"type": root_type, "name": root_name, "parent": None, "props": {}}] + list(nodes or [])
        for s in specs:
            if not CLASS_NAME.match(str(s.get("type", ""))) or not NODE_NAME.match(str(s.get("name", ""))):
                raise GodotError(f"bad node {s!r}: type must be a Godot class and name plain text")
            if s.get("mesh") and not CLASS_NAME.match(str(s["mesh"])):
                raise GodotError(f"bad mesh {s['mesh']!r}")
        if script:
            _res(script, ".gd")
        self._need()
        (self.project / p[len("res://"):]).parent.mkdir(parents=True, exist_ok=True)
        body = f"""var specs = {_gd(specs)}
var made := {{}}
var root: Node = null
for s in specs:
	if not ClassDB.class_exists(s.type) or not ClassDB.is_parent_class(s.type, "Node"):
		done({{"ok": false, "error": "not a node type: " + s.type}})
		return
	var n: Node = ClassDB.instantiate(s.type)
	n.name = s.name
	if s.has("mesh") and s.mesh and n is MeshInstance3D:
		n.mesh = ClassDB.instantiate(s.mesh)
	for k in s.get("props", {{}}):
		var v = s.props[k]
		var cur = n.get(k)
		if typeof(cur) == TYPE_VECTOR3 and v is Array:
			v = Vector3(v[0], v[1], v[2])
		elif typeof(cur) == TYPE_VECTOR2 and v is Array:
			v = Vector2(v[0], v[1])
		elif typeof(cur) == TYPE_COLOR and v is Array:
			v = Color(v[0], v[1], v[2], v[3] if v.size() > 3 else 1.0)
		n.set(k, v)
	if root == null:
		root = n
	else:
		var parent: Node = made.get(String(s.get("parent", "")), root)
		parent.add_child(n)
		n.owner = root
	made[String(s.name)] = n
if {json.dumps(bool(script))}:
	root.set_script(load({json.dumps(script and _res(script, ".gd"))}))
var ps := PackedScene.new()
var err := ps.pack(root)
if err == OK:
	err = ResourceSaver.save(ps, {json.dumps(p)})
done({{"ok": err == OK, "error": error_string(err), "nodes": made.size()}})
root.free()"""
        r = self.run_gdscript(body)
        res = r["result"] or {}
        return {"ok": bool(res.get("ok")) and r["ok"], "path": p, "nodes": res.get("nodes", 0),
                "error": res.get("error") if not res.get("ok") else "", "errors": r["errors"]}

    def get_setting(self, key: str) -> dict:
        r = self.run_gdscript(f"done({{'has': ProjectSettings.has_setting({json.dumps(key)}), "
                              f"'value': var_to_str(ProjectSettings.get_setting({json.dumps(key)}, null))}})")
        return {"key": key, **(r["result"] or {"has": False, "value": None}), "errors": r["errors"]}

    def set_setting(self, key: str, value) -> dict:
        if not re.match(r"^[a-z0-9_]+(/[a-z0-9_.]+)+$", key or ""):
            raise GodotError(f"not a project setting name: {key!r}")
        r = self.run_gdscript(f"ProjectSettings.set_setting({json.dumps(key)}, {_gd(value)})\n"
                              "var err := ProjectSettings.save()\n"
                              f"done({{'ok': err == OK, 'value': var_to_str(ProjectSettings.get_setting({json.dumps(key)}))}})")
        res = r["result"] or {}
        return {"ok": bool(res.get("ok")), "key": key, "value": res.get("value"), "errors": r["errors"]}

    def import_assets(self) -> dict:
        proc = self._run(["--import"], 1800)
        return {"ok": proc.returncode == 0, "exit": proc.returncode, "errors": self._errors(proc.stdout + proc.stderr)}

    def run_tests(self, filter: str = "") -> dict:
        args = ["res://tests/test_runner.tscn", "--", "--gsf-test"] + ([f"--filter={filter}"] if filter else [])
        proc = self._run(args, 3600)
        out = proc.stdout + proc.stderr
        m = re.search(r"RESULT passed=(\d+) failed=(\d+) skipped=(\d+)", out)
        fails = [ln.strip() for ln in out.splitlines() if ln.startswith("FAIL ")][:30]
        if not m:
            return {"ok": False, "exit": proc.returncode, "error": "the test runner printed no RESULT line",
                    "output": out[-2000:]}
        passed, failed, skipped = map(int, m.groups())
        return {"ok": failed == 0 and proc.returncode == 0, "passed": passed, "failed": failed, "skipped": skipped,
                "failures": fails}

    def presets(self) -> list[str]:
        self._need()
        cfg = self.project / "export_presets.cfg"
        text = cfg.read_text(encoding="utf-8", errors="replace") if cfg.is_file() else ""
        return re.findall(r'^\[preset\.\d+\]\s*\nname="([^"]*)"', text, re.M)

    def add_preset(self, preset: str) -> bool:
        """Adds one of the standard desktop presets (Windows Desktop, Linux) when the project has no preset by that
        name. Godot fills in every option left out with its default. True when it was added."""
        if preset in self.presets():
            return False
        platform = PRESETS.get(preset)
        if platform is None:
            raise GodotError(f"there's no export preset {preset!r}; the standard ones are {', '.join(PRESETS)}")
        cfg = self.project / "export_presets.cfg"
        text = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
        n = len(re.findall(r"^\[preset\.\d+\]", text, re.M))
        block = (f'[preset.{n}]\n\nname="{preset}"\nplatform="{platform}"\nrunnable=true\n'
                 f'export_filter="all_resources"\ninclude_filter=""\nexclude_filter="{SCRATCH}/*"\n'
                 f'export_path=""\n\n[preset.{n}.options]\n\nbinary_format/embed_pck=true\n')
        cfg.write_text((text.rstrip() + "\n\n" if text.strip() else "") + block, encoding="utf-8")
        return True

    def export(self, preset: str, out: str, debug: bool = False) -> dict:
        added = self.add_preset(preset)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        proc = self._run(["--export-debug" if debug else "--export-release", preset, out], 3600)
        text = proc.stdout + proc.stderr
        ok = proc.returncode == 0 and Path(out).exists()
        result = {"ok": ok, "exit": proc.returncode, "file": out, "preset_added": added, "output": text[-2000:]}
        if not ok and re.search(r"export templates?.*(not found|missing)|No export template", text, re.I):
            result["error"] = "Godot's export templates for this exact version aren't installed"
        return result

    def list_files(self, kind: str = "scenes") -> dict:
        self._need()
        ext = {"scenes": "*.tscn", "scripts": "*.gd", "resources": "*.tres", "models": "*.glb"}.get(kind)
        if not ext:
            raise GodotError("kind is scenes, scripts, resources or models")
        files = sorted("res://" + p.relative_to(self.project).as_posix() for p in self.project.rglob(ext)
                       if not any(part.startswith(".") for part in p.relative_to(self.project).parts))
        return {"kind": kind, "count": len(files), "files": files[:500]}

    def open_editor(self) -> dict:
        self._need()
        exe = self.exe.replace("_console.exe", ".exe")
        subprocess.Popen([exe, "--editor", "--path", str(self.project)], close_fds=True)
        return {"ok": True, "opened": "Godot editor"}
