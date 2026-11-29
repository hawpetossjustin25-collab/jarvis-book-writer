"""Jarvis's (and Agent S's) control of the Game Studio apps (Godot 4.8, Blender, Krita, Material Maker), the game's
art pipeline, and turning finished books into games. Mixed into the ToolBox; the work is in jarvis_books.studio_apps."""
from __future__ import annotations

from typing import Optional

from jarvis_books.studio_apps.api import CALLS, StudioApps

S = {"type": "STRING"}
I = {"type": "INTEGER"}
N = {"type": "NUMBER"}
B = {"type": "BOOLEAN"}
APP = {"type": "STRING", "description": "godot, blender, krita or material_maker"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


STUDIO_DECLARATIONS = [
    _decl("studio_status", "Which Game Studio apps are on this computer (Godot 4.8, Blender, Krita, Material Maker), "
          "where the game project is, and the guide topics for each app."),
    _decl("studio_guide", "Read the detailed guide for a Game Studio app (how it works and what each setting "
          "does) before changing things in it. topic is a section like nodes, project_settings, export_gltf, "
          "materials; leave it out for the overview and the topic list.", {"app": APP, "topic": S}, ["app"]),
    _decl("studio_open", "Open a Game Studio app's window (Godot opens the game project), optionally with a file.",
          {"app": APP, "file": S}, ["app"]),
    _decl("godot_run_code", "Run GDScript inside the game project in headless Godot 4.8. The code is the body of "
          "_init() in a SceneTree script (tabs for nested blocks); call done(value) to return a result.",
          {"code": S}, ["code"]),
    _decl("godot_write_script", "Write a GDScript file in the game (path like res://scripts/door.gd). Godot checks "
          "it, and the old file is put back if it doesn't parse.", {"path": S, "code": S}, ["path", "code"]),
    _decl("godot_check_script", "Check a GDScript file in the game for errors.", {"path": S}, ["path"]),
    _decl("godot_new_scene", "Make a Godot scene (.tscn): a root node and child nodes. nodes is a JSON list like "
          '[{"type": "MeshInstance3D", "name": "Box", "parent": "", "mesh": "BoxMesh", "props": {"position": '
          '[0, 1, 0]}}]; parent names an earlier node ("" = root). script attaches a .gd to the root.',
          {"path": S, "root_type": S, "root_name": S, "nodes": S, "script": S}, ["path", "root_type", "root_name"]),
    _decl("godot_get_setting", "Read a Godot project setting, like application/config/name or "
          "rendering/renderer/rendering_method.", {"key": S}, ["key"]),
    _decl("godot_set_setting", "Change a Godot project setting and save project.godot. value is JSON (a number, "
          "true/false, \"text\", or a list for vectors).", {"key": S, "value": S}, ["key", "value"]),
    _decl("godot_import", "Import new and changed files (models, textures, sounds) into the Godot project."),
    _decl("godot_run_tests", "Run the game's test suite in Godot 4.8 (filter runs only tests whose name has it).",
          {"filter": S}),
    _decl("godot_export", "Export the game with an export preset (like 'Windows Desktop') to a file.",
          {"preset": S, "out": S}, ["preset", "out"]),
    _decl("godot_list", "List the game's scenes, scripts, resources or models.", {"kind": S}),
    _decl("blender_run_code", "Run Python (bpy) inside Blender in the background, optionally on a .blend; "
          "call done(value) to return a result; save=true saves the .blend after.",
          {"code": S, "blend": S, "save": B}, ["code"]),
    _decl("blender_scene_info", "What's in a .blend: objects, sizes, materials, units.", {"blend": S}, ["blend"]),
    _decl("blender_add_object", "Add a shape to a .blend (made if missing) with a material and save it. kind: "
          "cube, sphere, cylinder, cone, plane, torus, monkey. location/scale are 'x,y,z' in metres; color is "
          "'r,g,b' from 0 to 1.", {"blend": S, "kind": S, "name": S, "location": S, "scale": S, "color": S,
                                   "roughness": N, "metallic": N}, ["blend", "kind", "name"]),
    _decl("blender_export", "Export a .blend as a .glb model the game can use.", {"blend": S, "out": S},
          ["blend", "out"]),
    _decl("krita_export", "Export a Krita painting (.kra) to PNG/JPG for the game's menus and HUD.",
          {"source": S, "out": S}, ["source", "out"]),
    _decl("material_maker_export", "Render a Material Maker material (.ptex) into Godot texture maps (albedo, "
          "ORM, normal, emission, height). size: 256 to 4096.", {"source": S, "out_dir": S, "name": S, "size": I},
          ["source", "out_dir"]),
    _decl("send_art_to_game", "Send all changed art from Blender, Material Maker, Krita and Inkscape into the game "
          "and check it in Godot (the 'Send Art to Imagination' button).", {"force": B, "size": I}),
    _decl("finished_books", "List the author's books that can be turned into games (from the Jarvis Books folder)."),
    _decl("book_to_game", "Turn a book into a real game: read it chapter by chapter, find its characters, places, "
          "items and events, design the game, and build the playable world. step: read, design, build or all.",
          {"book": S, "step": S, "max_chapters": I, "seed": I}, ["book"]),
    _decl("book_rights", "Record who owns a book's story: original, licensed, restricted or needs_review. Only "
          "original or licensed books may be released as games.", {"book": S, "status": S, "note": S},
          ["book", "status"]),
]
assert {d["name"] for d in STUDIO_DECLARATIONS} == set(CALLS)
STUDIO_WORDS = ("godot", "blender", "krita", "material maker", "game studio", "scene", "gdscript", "model", "mesh",
                "texture", "material", "3d", "art", "export", "game", "level", "book into a game", "book to a game")


class StudioAppTools:
    studio_apps = None  # StudioApps, set by the Studio (made on first use otherwise)

    def _studio(self) -> StudioApps:
        if self.studio_apps is None:
            self.studio_apps = StudioApps()
        return self.studio_apps

    def __getattr__(self, name: str):
        if name.startswith("_t_") and name[3:] in CALLS:
            return lambda **args: self._studio().call(name[3:], args)
        raise AttributeError(name)

    def describe_studio(self, name: str, args: dict) -> str:
        if name not in CALLS:
            return ""
        f = lambda k: str(args.get(k, ""))[:120]
        return {
            "studio_open": f"open {f('app')}",
            "godot_run_code": "run this GDScript in the game project: " + f("code"),
            "godot_write_script": f"write the game script {f('path')}",
            "godot_new_scene": f"make the Godot scene {f('path')} ({f('root_type')} '{f('root_name')}')",
            "godot_set_setting": f"change the game setting {f('key')} to {f('value')}",
            "godot_import": "import new and changed files into the game",
            "godot_export": f"export the game with '{f('preset')}' to {f('out')}",
            "blender_run_code": "run this Python inside Blender" + (f" on {f('blend')}" if args.get("blend") else "")
                                + ": " + f("code"),
            "blender_add_object": f"add a {f('kind')} named '{f('name')}' to {f('blend')}",
            "blender_export": f"export {f('blend')} as the model {f('out')}",
            "krita_export": f"export the Krita picture {f('source')} to {f('out')}",
            "material_maker_export": f"render the material {f('source')} into textures in {f('out_dir')}",
            "send_art_to_game": "send all changed art into the game and check it",
            "book_to_game": f"turn the book '{f('book')}' into a game ({f('step') or 'all'})",
            "book_rights": f"mark the rights of '{f('book')}' as {f('status')}",
        }.get(name, f"{name.replace('_', ' ')}")
