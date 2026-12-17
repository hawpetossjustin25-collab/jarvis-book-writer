"""The app adapters of the Universal Super Test Suite (UQIE stage 4) and its cross-app transfer test.

Each adapter really runs its app in the background on a throwaway folder and checks what came out with the asset
tests (quality/assets.py): Blender builds, animates and exports a model; Godot compiles a script and saves and loads
a scene; Krita exports a known picture; Material Maker renders a graph. The pipeline test sends Blender's export
through Godot's importer and compares sizes, orientation, materials and animation length on both sides, because a
successful export doesn't mean a successful import. An app that isn't installed, or can't run on this computer, is
BLOCKED with the reason, never passed."""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.quality import assets as A
from jarvis_books.quality.checks import Check
from jarvis_books.studio_apps.blender import BlenderControl, BlenderError
from jarvis_books.studio_apps.godot import GodotControl, GodotError
from jarvis_books.studio_apps.horde3d import Horde3DControl, Horde3DError, find_horde3d
from jarvis_books.studio_apps.locate import find_app
from jarvis_books.studio_apps.paint import KritaControl, MaterialMakerControl, PaintError

APPS = ("blender", "godot", "krita", "material_maker", "horde3d")
LABELS = {"blender": "Blender", "godot": "Godot 4.8", "krita": "Krita", "material_maker": "Material Maker",
          "horde3d": "Horde3D"}
SIZE_TOL = 0.01  # 1% between Blender's export and Godot's import
# Only real start-up failures count as "no graphics here". Godot apps print their renderer ("Vulkan 1.3 - Forward+")
# on every run, so a word like "Vulkan" alone says nothing about why an export failed.
NO_GPU = re.compile(r"video card drivers? seems? not to support|required vulkan [^\n]*not found"
                    r"|(?:unable to|couldn't|could not|cannot|can't|failed to) (?:initiali[sz]e|create|open|connect"
                    r"|load)[^\n]{0,80}(?:vulkan|opengl|gles|display|video driver|rendering device|gpu|platform plugin)"
                    r"|no (?:usable )?display|display (?:server )?is not available|(?:x11|wayland)[^\n]{0,40}not available", re.I)
# A 2 x 4 x 1 m box (Blender, Z up) that slides 3 m along X over 1 second at 24 frames a second.
MODEL = {"size_blender": [2.0, 4.0, 1.0], "size_gltf": [2.0, 1.0, 4.0], "seconds": 1.0}
BLENDER_SCRIPT = """
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps = 24
scene.frame_start, scene.frame_end = 1, 25
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.active_object
o.name = 'UqieBox'
o.scale = (1.0, 2.0, 0.5)
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
m = bpy.data.materials.new('UqieMat')
m.use_nodes = True
m.node_tree.nodes['Principled BSDF'].inputs['Roughness'].default_value = 0.4
o.data.materials.append(m)
o.location = (0, 0, 0)
o.keyframe_insert('location', frame=1)
o.location = (3, 0, 0)
o.keyframe_insert('location', frame=25)
bpy.ops.export_scene.gltf(filepath=OUT, export_format='GLB', export_apply=True, export_yup=True,
                          export_animations=True)
done({'size': [round(v, 4) for v in o.dimensions], 'materials': len(o.data.materials)})
"""
GODOT_SMOKE = """
var s := GDScript.new()
s.source_code = "extends Node\\nfunc answer() -> int:\\n\\treturn 42\\n"
var compiled := s.reload()
var root := Node3D.new()
root.name = "UqieRoot"
var box := MeshInstance3D.new()
box.mesh = BoxMesh.new()
root.add_child(box)
box.owner = root
var packed := PackedScene.new()
var packed_ok := packed.pack(root)
var saved := ResourceSaver.save(packed, "user://uqie_smoke.tscn")
var back = load("user://uqie_smoke.tscn")
var children := -1
if back != null:
\tchildren = back.instantiate().get_child_count()
done({"compiled": compiled, "packed": packed_ok, "saved": saved, "children": children,
\t"version": Engine.get_version_info()["string"], "headless": DisplayServer.get_name() == "headless"})
"""
GODOT_IMPORT = """
var scene = load("res://uqie_box.glb")
if scene == null:
\tdone({"error": "Godot didn't import the model"})
\treturn
var root = scene.instantiate()
var meshes = root.find_children("*", "MeshInstance3D", true, false)
if meshes.is_empty():
\tdone({"error": "the imported scene has no mesh"})
\treturn
var mi = meshes[0]
var t := Transform3D()
var node = mi
while node != null:
	if node is Node3D:
		t = node.transform * t
	node = node.get_parent()
var size = (t * mi.get_aabb()).size
var painted := 0
for i in mi.mesh.get_surface_count():
	if mi.get_surface_override_material(i) != null or mi.mesh.surface_get_material(i) != null:
		painted += 1
var lengths := {}
for p in root.find_children("*", "AnimationPlayer", true, false):
\tfor n in p.get_animation_list():
\t\tlengths[n] = p.get_animation(n).length
done({"size": [size.x, size.y, size.z], "surfaces": mi.mesh.get_surface_count(), "materials": painted,
	"animations": lengths})
"""


def _blocked(expected: str, why: str, **m) -> Check:
    return Check("BLOCKED", expected, why, m)


def _project(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="UQIE app test"\n',
                                          encoding="utf-8")
    return folder


class Adapters:
    """Runs the app tests. `chosen` gives the program the author picked for an app (InsanePrime's app paths), else
    the app is looked for under `home` (see studio_apps/locate.py)."""

    def __init__(self, home: Optional[Path] = None, workdir: Optional[Path] = None,
                 chosen: Callable[[str], Optional[str]] = lambda app: None):
        self.home = home
        self.workdir = workdir
        self.chosen = chosen

    def path(self, app: str) -> Optional[str]:
        picked = self.chosen(app)
        if picked and Path(picked).is_file():
            return str(picked)
        if app == "horde3d":
            return find_horde3d(self.home)
        return find_app(app, self.home)

    def installed(self) -> dict:
        return {a: self.path(a) for a in APPS}

    def _tmp(self) -> tempfile.TemporaryDirectory:
        if self.workdir:
            Path(self.workdir).mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(prefix="jarvis-uqie-", dir=self.workdir, ignore_cleanup_errors=True)

    def integration(self, app: str) -> Check:
        return getattr(self, f"_{app}")()

    # ---- Blender ----------------------------------------------------------------------------------------------------
    def _export_model(self, out: Path) -> tuple[Optional[dict], str]:
        exe = self.path("blender")
        if not exe:
            return None, "Blender isn't installed on this computer"
        try:
            r = BlenderControl(exe, timeout_s=600).run_python(f"OUT = {str(out)!r}\n" + BLENDER_SCRIPT)
        except BlenderError as exc:
            return None, str(exc)
        if not r["ok"] or not out.is_file():
            return None, f"Blender failed: {r['error'][-600:]}"
        return r["result"], ""

    def _blender(self) -> Check:
        expected = ("Blender builds a 2 x 4 x 1 m box with a material and a 1-second animation, and its .glb export "
                    "passes the model tests")
        with self._tmp() as tmp:
            out = Path(tmp) / "uqie_box.glb"
            made, why = self._export_model(out)
            if made is None:
                return _blocked(expected, why) if "isn't installed" in why else \
                    Check("FAILED", expected, why, logs=why, repair="")
            checks = {t: A.run_test(t, out, Path(tmp)) for t in ("mesh.geometry", "mesh.export", "mesh.animation")}
        geo = checks["mesh.geometry"].measurements
        problems = [f"{t}: {c.actual}" for t, c in checks.items() if c.state == "FAILED"]
        if [round(v, 3) for v in made["size"]] != MODEL["size_blender"]:
            problems.append(f"Blender says the box is {made['size']} m")
        if geo.get("size_m") and [round(v, 3) for v in geo["size_m"]] != MODEL["size_gltf"]:
            problems.append(f"the export is {geo['size_m']} m (Y up), expected {MODEL['size_gltf']}")
        lengths = checks["mesh.animation"].measurements.get("lengths_s", {})
        if not any(abs(v - MODEL["seconds"]) < 0.05 for v in lengths.values()):
            problems.append(f"the animation lengths are {lengths}, expected {MODEL['seconds']} s")
        return A._verdict(expected, problems, [], f"exported {geo.get('triangles')} triangles, "
                          f"{geo.get('size_m')} m, animation {lengths}", app=self.path("blender"),
                          size_m=geo.get("size_m"), animations=lengths)

    # ---- Godot -----------------------------------------------------------------------------------------------------
    def _godot(self) -> Check:
        expected = "Godot compiles a script and saves, reloads and instances a scene"
        exe = self.path("godot")
        if not exe:
            return _blocked(expected, "Godot 4.8 isn't installed on this computer")
        with self._tmp() as tmp:
            try:
                r = GodotControl(exe, _project(Path(tmp) / "project"), timeout_s=300).run_gdscript(GODOT_SMOKE)
            except GodotError as exc:
                return Check("FAILED", expected, str(exc), logs=str(exc), repair="")
        res = r["result"] or {}
        problems = [] if r["ok"] else [f"Godot failed: {'; '.join(r['errors']) or r['output'][-400:]}"]
        for key, want in (("compiled", 0), ("packed", 0), ("saved", 0), ("children", 1)):
            if res.get(key) != want:
                problems.append(f"{key} was {res.get(key)}, expected {want}")
        limits = ["rendering wasn't checked: Godot ran headless (no screen)"] if res.get("headless") else []
        return A._verdict(expected, problems, limits, f"Godot {res.get('version')}: script, scene save and load work",
                          app=exe, version=res.get("version"), headless=res.get("headless"))

    # ---- Krita -----------------------------------------------------------------------------------------------------
    def _krita(self) -> Check:
        expected = "Krita opens a known 64 x 32 picture and exports it whole, at the same size"
        exe = self.path("krita")
        if not exe:
            return _blocked(expected, "Krita isn't installed on this computer")
        with self._tmp() as tmp:
            src = A.write_png(Path(tmp) / "uqie_in.png", 64, 32, lambda x, y: (x * 4, y * 8, 128, 255))
            out = Path(tmp) / "uqie_out.png"
            try:
                r = KritaControl(exe).export(str(src), str(out))
            except PaintError as exc:
                return Check("FAILED", expected, str(exc), logs=str(exc), repair="")
            if not r["ok"]:
                why = r["error"] or "no file came out"
                if NO_GPU.search(why):
                    return _blocked(expected, f"Krita can't start without a screen here: {why[-300:]}")
                return Check("FAILED", expected, f"Krita didn't export: {why[-400:]}", logs=why, repair="")
            check = A.texture_image(out)
        m = check.measurements
        problems = [check.actual] if check.state == "FAILED" else []
        if (m.get("width"), m.get("height")) != (64, 32):
            problems.append(f"the export is {m.get('width')} x {m.get('height')}")
        return A._verdict(expected, problems, [], "exported 64 x 32, undamaged", app=exe)

    # ---- Material Maker ---------------------------------------------------------------------------------------------
    def _material_maker(self) -> Check:
        expected = "Material Maker renders an example graph and its albedo map passes the texture test"
        exe = self.path("material_maker")
        if not exe:
            return _blocked(expected, "Material Maker isn't installed on this computer")
        examples = sorted((Path(exe).parent / "examples").glob("*.ptex"))
        if not examples:
            return _blocked(expected, "Material Maker's examples folder isn't next to it, so there's no graph to render")
        graph = A.material_graph(examples[0])
        if graph.state == "FAILED":
            return Check("FAILED", expected, f"{examples[0].name}: {graph.actual}", repair="")
        with self._tmp() as tmp:
            try:
                r = MaterialMakerControl(exe).export(str(examples[0]), tmp, "uqie", 256)
            except PaintError as exc:
                return Check("FAILED", expected, str(exc), logs=str(exc), repair="")
            if not r["ok"]:
                why = r["error"]
                if NO_GPU.search(why):
                    return _blocked(expected, "Material Maker needs a graphics driver (Vulkan or OpenGL 3) that this "
                                    f"computer doesn't have: {why[-300:]}")
                return Check("FAILED", expected, f"Material Maker didn't render: {why[-400:]}", logs=why, repair="")
            albedo = next(f for f in r["files"] if f.endswith("_albedo.png"))
            check = A.texture_image(Path(albedo))
        problems = [check.actual] if check.state == "FAILED" else []
        return A._verdict(expected, problems, [], f"rendered {len(r['files'])} maps from {examples[0].name}", app=exe,
                          maps=len(r["files"]))

    # ---- Horde3D ----------------------------------------------------------------------------------------------------
    def _horde3d(self) -> Check:
        expected = ("Horde3D converts a 2 x 4 x 1 m box with ColladaConv, loads it without errors and draws it lit, at "
                    "the same size")
        kit = self.path("horde3d")
        if not kit:
            return _blocked(expected, "Horde3D isn't installed on this computer (the InsanePrime Horde3D kit, or set "
                            "JARVIS_HORDE3D to its folder)")
        with self._tmp() as tmp:
            try:
                r = Horde3DControl(kit, timeout_s=300).self_test(Path(tmp))
            except Horde3DError as exc:
                return Check("FAILED", expected, str(exc), logs=str(exc), repair="")
        if r.get("no_gpu"):
            return _blocked(expected, f"Horde3D can't draw without an OpenGL 2 screen here: {r.get('why')}", app=kit)
        problems = [] if r.get("ok") else [r.get("why") or "Horde3D's check failed"]
        problems += [f"Horde3D: {e}" for e in (r.get("errors") or [])[:4]]
        return A._verdict(expected, problems, [], f"drew {r.get('triangles')} triangles at {r.get('size')} m, "
                          f"{r.get('coverage', 0):.0%} of the picture, brightness {r.get('brightness', 0):.2f}",
                          app=kit, device=r.get("device"), size_m=r.get("size"), coverage=r.get("coverage"),
                          brightness=r.get("brightness"))

    # ---- the pipeline -----------------------------------------------------------------------------------------------
    def pipeline(self) -> Check:
        expected = ("Blender's export imports into Godot with the same size and orientation (within 1%, measured with "
                    "every node's rotation and scale), its material "
                    "and its 1-second animation")
        if not self.path("blender") or not self.path("godot"):
            missing = [LABELS[a] for a in ("blender", "godot") if not self.path(a)]
            verb = "aren't" if len(missing) > 1 else "isn't"
            return _blocked(expected, f"{' and '.join(missing)} {verb} installed on this computer")
        with self._tmp() as tmp:
            proj = _project(Path(tmp) / "project")
            out = proj / "uqie_box.glb"
            made, why = self._export_model(out)
            if made is None:
                return Check("FAILED", expected, f"export: {why}", logs=why, repair="")
            exported = A.mesh_geometry(out).measurements
            try:
                g = GodotControl(self.path("godot"), proj, timeout_s=600)
                imp = g.import_assets()
                r = g.run_gdscript(GODOT_IMPORT)
            except GodotError as exc:
                return Check("FAILED", expected, f"import: {exc}", logs=str(exc), repair="")
            shutil.rmtree(proj / ".godot", ignore_errors=True)
        res = r["result"] or {}
        if res.get("error") or not r["ok"]:
            why = res.get("error") or "; ".join(r["errors"]) or r["output"][-400:]
            return Check("FAILED", expected, f"Godot: {why}", logs=r["output"], repair="")
        problems = []
        got, want = res["size"], exported.get("size_m") or MODEL["size_gltf"]
        if any(abs(a - b) > SIZE_TOL * max(b, 1e-6) for a, b in zip(got, want)):
            problems.append(f"Godot sees {[round(v, 3) for v in got]} m, Blender exported {want} m")
        if res.get("surfaces", 0) < made.get("materials", 1):
            problems.append(f"Godot has {res.get('surfaces')} surfaces for {made.get('materials')} materials")
        if res.get("materials", 0) < made.get("materials", 1):
            problems.append(f"Godot has {res.get('materials', 0)} painted surfaces for {made.get('materials')} "
                            "materials, so a material was lost")
        lengths = res.get("animations", {})
        if not any(abs(v - MODEL["seconds"]) < 0.05 for v in lengths.values()):
            problems.append(f"Godot's animations are {lengths}, expected one of {MODEL['seconds']} s")
        if not imp["ok"]:
            problems.append(f"Godot's import step failed: {imp['errors'][:3]}")
        return A._verdict(expected, problems, [], f"Godot sees {[round(v, 3) for v in got]} m, animation {lengths}",
                          blender_size_m=want, godot_size_m=got, animations=lengths)
