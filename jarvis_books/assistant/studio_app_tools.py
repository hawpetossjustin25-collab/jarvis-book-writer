"""Jarvis's (and Agent S's) control of the Game Studio apps (Godot 4.8, Blender, Krita, Material Maker), the game's
art pipeline, and turning finished books into games. Mixed into the ToolBox; the work is in jarvis_books.studio_apps."""
from __future__ import annotations

from typing import Optional

import json
import threading

from jarvis_books.studio_apps.proc import cancelling
from jarvis_books.writer.pipeline import Cancelled
from jarvis_books.assistant.permissions import READ, SAFE, level_of
from jarvis_books.studio_apps.api import CALLS, GAME_CALLS, StudioApps, StudioError, refuse_catastrophic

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


DETAIL_DOC = ("detail: normal, high or max (leave it out for Jarvis's asset_detail setting; high draws 3 tries and "
              "keeps the best, makes textures 2048 px with normal and roughness maps, and gives models 20,000 faces "
              "and a painted texture).")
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
          '[0, 1, 0]}}]; parent names an earlier node ("" = root). script attaches a .gd to the root. path '
          'defaults to res://scenes/<root_name>.tscn; an existing scene is only replaced with overwrite=true.',
          {"path": S, "root_type": S, "root_name": S, "nodes": S, "script": S, "overwrite": B},
          ["root_type", "root_name"]),
    _decl("godot_get_setting", "Read a Godot project setting, like application/config/name or "
          "rendering/renderer/rendering_method.", {"key": S}, ["key"]),
    _decl("godot_set_setting", "Change a Godot project setting and save project.godot. value is JSON (a number, "
          "true/false, \"text\", or a list for vectors).", {"key": S, "value": S}, ["key", "value"]),
    _decl("godot_import", "Import new and changed files (models, textures, sounds) into the Godot project."),
    _decl("godot_run_tests", "Run the game's test suite in Godot 4.8 (filter runs only tests whose name has it).",
          {"filter": S}),
    _decl("godot_export", "Export the game with an export preset ('Windows Desktop' or 'Linux' are added when "
          "missing) to a file, e.g. exports/windows/Game.exe. debug=true keeps the console.",
          {"preset": S, "out": S, "debug": B}, ["preset", "out"]),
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
    _decl("horde3d_check", "Check a .glb model with the official Horde3D engine (an extra check next to Godot): it "
          "converts and draws the model and says whether it loaded, was drawn lit (not black or missing) and has "
          "the right size, with a screenshot. Leave model out to draw Horde3D's own test box.", {"model": S}),
    _decl("horde3d_install", "Install the Horde3D model-checker kit from its zip after checking its SHA-256 (the "
          "old kit is kept if anything is wrong).", {"zip": S, "sha256": S}, ["zip", "sha256"]),
    _decl("assets_status", "Whether the free picture maker and 3D model maker (they run on this computer, no "
          "internet or tokens needed) are installed."),
    _decl("assets_install", "Install the free picture maker (SDXS) and the picture-to-3D maker (TripoSR) into "
          "Jarvis's folder: about 3.5 GB, downloaded once and checked."),
    _decl("image_make", "Make a picture on this computer for the game from an asset brief. prompt: the subject in "
          "a few words (\"mossy cobblestone road\"); details: its materials, small parts and colours, comma-"
          "separated, most important first (\"rounded grey stones, dark mortar, moss in the cracks\"); style: the "
          "game's look (\"stylized hand-painted\"). No \"high detail\" or \"4k\" words: they make speckle. kind: "
          "texture (seamless ground, wall, road or roof texture that tiles; at high detail 2048 px plus "
          "<name>_normal.png and <name>_rough.png maps), sky (panorama), heightmap (grayscale land shape: no "
          "colours), object (one thing on a white background, for model_from_image) or picture. path defaults to "
          "art/ai/<prompt>_<kind>.png. " + DETAIL_DOC + " About 1-2 minutes.",
          {"prompt": S, "path": S, "kind": S, "seed": I, "details": S, "style": S, "detail": S}, ["prompt"]),
    _decl("model_from_image", "Turn an object picture into a 3D model (.glb) with TripoSR, standing height metres "
          "tall. out defaults to models/<picture>.glb. " + DETAIL_DOC + " About 2-8 minutes.",
          {"image": S, "out": S, "height": N, "detail": S}, ["image"]),
    _decl("asset_make", "Make a 3D game asset from an asset brief in one step: a building, prop, vehicle, tree or "
          "character (object picture, then a 3D model). prompt: what it is (\"small medieval cottage\"); details: "
          "its shape, materials, small parts and colours, most important first (\"grey fieldstone walls, red clay "
          "tile roof, oak door with iron hinges, stone chimney\"); style: the game's look, the same for every "
          "asset. Saves art/ai/<name>.png and models/<name>.glb; height in metres (a house is about 6, a person "
          "1.8). " + DETAIL_DOC, {"prompt": S, "name": S, "height": N, "details": S, "style": S, "detail": S},
          ["prompt"]),
    _decl("terrain_make", "Make land as one textured 3D mesh (.glb): hills from a heightmap of prompt (the land's "
          "shape: \"rolling hills with a wide river valley\") and a seamless ground texture of ground (what covers "
          "it: \"short grass with dirt patches and small pebbles\"; give it, or the texture is made from prompt). "
          "heightmap/texture use existing pictures instead. size is the width in metres, height the tallest hill. "
          "A texture's normal map goes on the land too. " + DETAIL_DOC,
          {"prompt": S, "out": S, "size": N, "height": N, "heightmap": S, "texture": S, "ground": S, "style": S,
           "detail": S}),
    _decl("game_data_refresh", "Read the game's play-test event files and its assets into its game data (a DuckDB "
          "file in Jarvis's notes; the game's own files aren't changed). game_report and game_data_query do this "
          "by themselves."),
    _decl("game_report", "Numbers about the game from its play-tests and assets (DuckDB on this computer, no "
          "tokens). kind: summary; difficulty (per level: play-tests, deaths, wins, minutes, hardest first); "
          "heatmap (where an event happens, counted in cell-metre squares of the map, plus a PNG picture; event "
          "defaults to death, level to all); performance (frames per second per level from real play, slowest "
          "first); assets (biggest files, most faces, unused files, AI-made files).",
          {"kind": S, "event": S, "level": S, "cell": N}),
    _decl("game_data_query", "Ask the game data one read-only SQL SELECT (DuckDB). Tables: events(session, t, "
          "event, level, x, y, z, fps, ms, headless, data JSON, source), assets(path, kind, bytes, faces, used, "
          "ai_made, made, prompt, tool), sources(path, size, mtime, rows, bad). Returns at most limit rows (200).",
          {"sql": S, "limit": I}, ["sql"]),
    _decl("game_events_install", "Add Jarvis's play-test recorder to the game: the EventLog autoload "
          "(res://addons/zubzero/event_log.gd) that writes deaths, wins, pickups, the player's position and frames "
          "per second as JSON lines. New games already have it; the game's scripts call EventLog.event(\"death\") "
          "and so on."),
    _decl("game_playtest", "Play-test the game headless: run it for seconds of game time (60 frames a second, no "
          "window, no input) with its EventLog recording, then read what happened: events by kind, deaths and "
          "where, where the player ended, and script errors.", {"seconds": I}),
    _decl("finished_books", "List the author's books that can be turned into games (from the Jarvis Books folder)."),
    _decl("book_to_game", "Turn a book into a real game: read it chapter by chapter, find its characters, places, "
          "items and events, design the game, and build the playable world. step: read, design, build or all.",
          {"title": S, "step": S, "max_chapters": I, "seed": I}, ["title"]),
    _decl("book_rights", "Record who owns a book's story: original, licensed, restricted or needs_review. Only "
          "original or licensed books may be released as games.", {"title": S, "status": S, "note": S},
          ["title", "status"]),
]
assert {d["name"] for d in STUDIO_DECLARATIONS} == set(CALLS)
GAME = {"type": "STRING", "description": "Which game: an InsanePrime game's name or folder. Leave it out for the "
                                        "GameStudioFoundation project."}
for _d in STUDIO_DECLARATIONS:
    if _d["name"] in GAME_CALLS:
        _d["parameters"]["properties"]["game"] = GAME
# quick reads answer at once; everything else (anything that starts Godot or Blender for long, or waits for a yes,
# whose yes may come from the window's button) runs as a background job so the window never waits for an app
QUICK = {n for n in CALLS if level_of(n) in (READ, SAFE)} - {"godot_run_tests", "game_playtest", "game_data_refresh"}
BOOK_TITLE = ("book_to_game", "book_rights")  # Worldcraft reads the book folder, not the open Jarvis book
STUDIO_WORDS = ("godot", "blender", "krita", "material maker", "game studio", "scene", "gdscript", "model", "mesh",
                "picture", "image", "terrain", "land", "city", "building", "asset", "sky",
                "texture", "material", "3d", "art", "export", "game", "level", "book into a game", "book to a game",
                "play-test", "playtest", "heatmap", "balance", "difficulty", "game data", "duckdb")


APP_LOCK = threading.Lock()


class StudioAppTools:
    studio_apps = None  # StudioApps, set by the Studio (made on first use otherwise)

    def _studio(self) -> StudioApps:
        if self.studio_apps is None:
            self.studio_apps = StudioApps()
        return self.studio_apps

    def __getattr__(self, name: str):
        if name.startswith("_t_") and name[3:] in CALLS:
            return lambda **args: self._studio_tool(name[3:], args)
        raise AttributeError(name)

    def _studio_tool(self, name: str, args: dict) -> dict:
        if name in BOOK_TITLE:
            args = {("book" if k == "title" else k): v for k, v in args.items()}
        jobs = getattr(self, "jobs", None)
        if name in QUICK or jobs is None:
            return self._studio().call(name, args)
        refuse_catastrophic(name, args)  # said now, not as a failed job
        job = jobs.submit("studio", self.describe_studio(name, args)[:100].capitalize(),
                          lambda progress, cancel: self._studio_job(name, args, progress, cancel))
        return {"started": True, "job_id": job.id, "next": "check job_status for the result"}

    def _studio_job(self, name: str, args: dict, progress, cancel: threading.Event) -> str:
        progress(0.02, "waiting for the app to be free")
        while not APP_LOCK.acquire(timeout=0.25):  # one app job at a time: two saves of one file would lose edits
            if cancel.is_set():
                raise Cancelled("stopped before it started")
        try:
            progress(0.05, self.describe_studio(name, args)[:100])
            with cancelling(cancel):
                result = self._studio().call(name, args)
        finally:
            APP_LOCK.release()
        if cancel.is_set():
            raise Cancelled("stopped")
        if result.get("ok") is False:
            raise RuntimeError(result.get("error") or json.dumps(result)[:1500])
        return json.dumps(result)[:4000]

    def pin_studio(self, name: str, args: dict) -> None:
        """Code with a catastrophic command is refused before the question, as in the terminal."""
        try:
            refuse_catastrophic(name, args)
        except StudioError as exc:
            raise ValueError(str(exc)) from None

    def describe_studio(self, name: str, args: dict) -> str:
        if name not in CALLS:
            return ""
        f = lambda k: str(args.get(k, ""))[:120]
        return {
            "studio_open": f"open {f('app')}",
            "godot_run_code": "run this GDScript in the game project: " + f("code"),
            "godot_write_script": f"write the game script {f('path')}",
            "godot_new_scene": ("replace" if args.get("overwrite") else "make") + " the Godot scene "
                               f"{f('path') or 'for ' + repr(f('root_name'))} ({f('root_type')} '{f('root_name')}')",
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
            "horde3d_check": f"check the model {f('model') or 'test box'} with Horde3D",
            "horde3d_install": f"install the Horde3D kit from {f('zip')}",
            "assets_install": "install the free picture and 3D model makers (about 3.5 GB)",
            "image_make": f"make a {f('kind') or 'picture'} picture of {f('prompt')}",
            "model_from_image": f"turn the picture {f('image')} into a 3D model",
            "asset_make": f"make a 3D model of {f('prompt')}",
            "terrain_make": f"make the land{(': ' + f('prompt')) if args.get('prompt') else ''}",
            "game_data_refresh": "read the game's play-tests and assets into its game data",
            "game_events_install": "add Jarvis's play-test recorder (EventLog) to the game",
            "game_playtest": f"play-test the game headless for {args.get('seconds') or 30} s of game time",
            "book_to_game": f"turn the book '{f('title')}' into a game ({f('step') or 'all'})",
            "book_rights": f"mark the rights of '{f('title')}' as {f('status')}",
        }.get(name, f"{name.replace('_', ' ')}") + (f" (game: {f('game')})" if args.get("game") else "")
