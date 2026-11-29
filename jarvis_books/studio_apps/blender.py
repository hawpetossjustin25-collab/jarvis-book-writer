"""Blender control for Jarvis and Agent S: runs Python inside Blender in the background (no window), reads a
.blend's contents, adds objects with materials, and exports glTF (.glb) into the game."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

from jarvis_books.studio_apps.proc import run as run_app

MARK = "JARVIS_RESULT:"
PRIMITIVES = {"cube": "primitive_cube_add", "sphere": "primitive_uv_sphere_add", "cylinder": "primitive_cylinder_add",
              "cone": "primitive_cone_add", "plane": "primitive_plane_add", "torus": "primitive_torus_add",
              "monkey": "primitive_monkey_add"}
NAME = re.compile(r"^[A-Za-z0-9_ .-]{1,63}$")

PRELUDE = f"""import bpy, json, sys
def done(value):
    print({MARK!r} + json.dumps(value), flush=True)
"""


class BlenderError(Exception):
    pass


class BlenderControl:
    def __init__(self, exe: Optional[str], timeout_s: int = 900):
        self.exe = exe
        self.timeout_s = timeout_s

    def run_python(self, code: str, blend: Optional[str] = None, save: bool = False,
                   timeout: Optional[int] = None) -> dict:
        """Runs `code` in Blender (bpy loaded; call done(value) to return JSON). With blend, the file is opened
        first; save=True saves it afterwards (a new path is created if it doesn't exist yet)."""
        if not self.exe:
            raise BlenderError("Blender wasn't found on this computer")
        tail = ""
        args = [self.exe, "-b", "--factory-startup"]
        if blend:
            b = Path(blend)
            if b.suffix != ".blend":
                raise BlenderError("the file must be a .blend")
            if b.is_file():
                args.append(str(b))
            if save:
                b.parent.mkdir(parents=True, exist_ok=True)
                tail = f"\nbpy.ops.wm.save_as_mainfile(filepath={str(b)!r})\n"
        script = PRELUDE + "try:\n" + "\n".join("    " + ln for ln in (code or "pass").splitlines()) + \
            "\nexcept Exception as exc:\n    done({'error': type(exc).__name__ + ': ' + str(exc)})\n    sys.exit(3)\n" + tail
        args += ["--python-exit-code", "4", "--python-expr", script]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        try:
            proc = run_app(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout or self.timeout_s, creationflags=flags)
        except subprocess.TimeoutExpired:
            raise BlenderError(f"Blender didn't finish within {timeout or self.timeout_s} seconds")
        results = [json.loads(ln.split(MARK, 1)[1]) for ln in proc.stdout.splitlines() if MARK in ln]
        result = results[-1] if results else None
        err = result.get("error") if isinstance(result, dict) else None
        return {"ok": proc.returncode == 0 and not err, "exit": proc.returncode, "result": result,
                "error": err or ("" if proc.returncode == 0 else (proc.stderr or proc.stdout)[-1500:])}

    def scene_info(self, blend: str) -> dict:
        if not Path(blend).is_file():
            raise BlenderError(f"no such .blend: {blend}")
        return self.run_python(
            "done({'objects': [{'name': o.name, 'type': o.type, 'location': [round(v, 4) for v in o.location],"
            " 'dimensions': [round(v, 4) for v in o.dimensions],"
            " 'materials': [s.material.name for s in o.material_slots if s.material]} for o in bpy.data.objects],"
            " 'unit_system': bpy.context.scene.unit_settings.system, 'frame_end': bpy.context.scene.frame_end})",
            blend=blend)

    def add_object(self, blend: str, kind: str, name: str, location=(0, 0, 0), scale=(1, 1, 1),
                   color=(0.8, 0.8, 0.8, 1.0), roughness: float = 0.6, metallic: float = 0.0) -> dict:
        """Adds a primitive with a Principled BSDF material to the .blend (made if missing) and saves it."""
        if kind not in PRIMITIVES:
            raise BlenderError(f"kind is one of {', '.join(PRIMITIVES)}")
        if not NAME.match(name or ""):
            raise BlenderError("the name must be plain text")
        loc, sc = [float(v) for v in location], [float(v) for v in scale]
        col = [float(v) for v in color] + [1.0] * (4 - len(color))
        new = not Path(blend).is_file()
        code = (("bpy.ops.wm.read_factory_settings(use_empty=True)\nbpy.context.scene.unit_settings.system = 'METRIC'\n"
                 if new else "") +
                f"bpy.ops.mesh.{PRIMITIVES[kind]}(location={loc!r})\n"
                "o = bpy.context.active_object\n"
                f"o.name = {name!r}\no.scale = {sc!r}\n"
                f"m = bpy.data.materials.new({name + '_mat'!r})\nm.use_nodes = True\n"
                "p = m.node_tree.nodes.get('Principled BSDF')\n"
                f"p.inputs['Base Color'].default_value = {col[:4]!r}\n"
                f"p.inputs['Roughness'].default_value = {float(roughness)!r}\n"
                f"p.inputs['Metallic'].default_value = {float(metallic)!r}\n"
                "o.data.materials.append(m)\n"
                "done({'name': o.name, 'objects': len(bpy.data.objects)})")
        return self.run_python(code, blend=blend, save=True)

    def export_glb(self, blend: str, out: str) -> dict:
        """glTF binary, Y-up, modifiers applied: what Godot imports best."""
        if not Path(blend).is_file():
            raise BlenderError(f"no such .blend: {blend}")
        if not out.endswith(".glb"):
            raise BlenderError("the export must end with .glb")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        r = self.run_python(f"bpy.ops.export_scene.gltf(filepath={out!r}, export_format='GLB', export_apply=True, "
                            "export_yup=True)\ndone({'exported': " + repr(out) + "})", blend=blend)
        r["ok"] = r["ok"] and Path(out).is_file()
        return r
