"""Jarvis's tools for the asset repository, the asset factory, the five game slots and the five AceBot Films film
slots (mixed into the ToolBox).
They don't start with openclaw_, so Zubzero sees them through the bridge too and can manage the slots and assets."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from jarvis_books.openclaw import NAME as STUDIO

S = {"type": "STRING"}
I = {"type": "INTEGER"}
B = {"type": "BOOLEAN"}
SLOT_ACTIONS = ("pause", "resume", "release")
SLOT_JOB = f"{STUDIO} works on the game slots"
SLOT_KIND = "game_slots"
ASSET_WORDS = ("asset", "assets", "model", "models", "texture", "picture", "repository", "library", "factory", "3d")
FILM_WORDS = ("film", "films", "movie", "movies", "series", "tv", "show", "episode", "acebot", "render", "slot",
              "slots", "shot", "shots", "storyboard")
FILMS_FOLDER = "AceBot Films"
MENU_WORDS = ("menu", "menus", "hud", "settings", "interface", "ui", "pause", "main menu", "start screen", "button",
              "buttons", "theme", "loading screen", "inventory")
COMPONENT_WORDS = ("component", "components", "part", "parts", "reuse", "reusable", "combine", "recombine",
                   "extract", "take apart", "mechanic", "mechanics", "module", "adapter", "variation", "catalog",
                   "rebuild", "hybrid", "compatible", "provenance")
SLOT_WORDS = ("slot", "slots", "five games", "5 games", "keep working", "keep improving", "continuous", "zubzero",
              "subzero", "stable", "version")


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


ASSET_REPO_DECLARATIONS = [
    _decl("asset_repo_search", "Search Zubzero Games' asset repository (every game's models, pictures, sounds and "
          "scenes, kept once). text: words to look for; kind: 3d, image, audio, scene, shader, material or doc; "
          "releasable_only: only assets whose licence lets them ship in a game Justin sells.",
          {"text": S, "kind": S, "category": S, "releasable_only": B}),
    _decl("asset_repo_info", "Everything about one repository asset: licence, versions, checks, which games use it "
          "and what was made from it.", {"asset_id": S}, ["asset_id"]),
    _decl("asset_repo_add", "Put a file into the asset repository as a new asset (copied, never moved). license: "
          "original (made here), cc0, cc-by or public-domain; anything else or nothing is marked "
          "license_review_required and can't ship. The exact same file already there comes back as that asset.",
          {"path": S, "name": S, "category": S, "description": S, "tags": S, "license": S, "source_url": S,
           "generator": S, "prompt": S, "parent": S}, ["path", "name"]),
    _decl("asset_repo_version", "Save a changed file as an asset's next version (every earlier version is kept). "
          "major: a new design rather than an improvement.", {"asset_id": S, "path": S, "note": S, "major": B},
          ["asset_id", "path"]),
    _decl("asset_repo_use", "Copy a repository asset into a game (assets/library/<id>/ in its Godot project), or into "
          "another project's folder such as an AceBot Films film (project: the folder), and record it. release: only "
          "allow assets that may ship.", {"asset_id": S, "game": S, "project": S, "release": B}, ["asset_id"]),
    _decl("asset_repo_request", "Ask the asset factory for an asset a game needs. It reuses an approved repository "
          "asset that fits, otherwise makes one with the free picture and 3D makers, checks it and puts it in the "
          "game. kind: 3d, image, texture or sky. Write a detailed description (shape, materials, colours, wear, size "
          "in metres). Films (AceBot Films) use it too: project is the film's folder, kind image for storyboard frames, "
          "backgrounds and characters, 3d for sets, props and characters.",
          {"game": S, "project": S, "description": S, "kind": S, "category": S}, ["description"]),
    _decl("asset_repo_status", "The asset repository at a glance: how many assets of each kind, how many need a "
          "licence check or failed their check, and the asset factory's requests."),
    _decl("game_slots_status", "The five game slots: which game is in each, paused or working, its development and "
          "stable versions, its queued tasks, its last test result and what it did last; games waiting for a slot."),
    _decl("game_slot_assign", f"Put a game in one of the five game slots (slot 1-5, or the first free one; with all "
          f"full it waits for one). From then on {STUDIO} keeps improving it by itself, visit after visit, for as "
          "long as Jarvis runs: queued tasks first, otherwise world, assets, gameplay, bugs and speed, and release "
          "readiness in turn. A change is kept only when every test passes, otherwise it's undone and tried again. "
          "Never pushed to GitHub. game: the game's name or folder.", {"game": S, "slot": I}, ["game"]),
    _decl("game_slot_control", "Pause, resume or release (empty, keeping its history) a game slot.",
          {"slot": I, "action": {"type": "STRING", "enum": list(SLOT_ACTIONS)}}, ["slot", "action"]),
    _decl("game_slot_task", "Queue a task for a game slot (first: put it at the front).",
          {"slot": I, "task": S, "first": B}, ["slot", "task"]),
    _decl("game_slot_promote", "Make a slot's latest development version that passed every test its stable version "
          "(a local git tag). The stable version never changes by itself.", {"slot": I}, ["slot"]),
    _decl("film_slot_new", f"Start a new AceBot Films movie or TV series and put it in one of the five film slots "
          f"(slot 1-5, or the first free one; with all full it waits for one). It's a Godot 4.8 project in "
          f"Documents\\{FILMS_FOLDER} (one scene per shot, rendered to video by Godot's movie recorder). From then "
          f"on {STUDIO} keeps working on it by itself: queued tasks first, otherwise story and script, characters, "
          "sets and storyboards (from the asset repository and factory), shots and animation, rendering, and the "
          "edit in turn, keeping only changes that pass its tests. form: movie or series; idea: what it's about.",
          {"title": S, "form": {"type": "STRING", "enum": ["movie", "series"]}, "idea": S, "slot": I}, ["title"]),
    _decl("film_slots_status", "The five film slots (AceBot Films): which movie or series is in each, paused or "
          "working, its version, queued tasks, last test result and what it did last; films waiting for a slot."),
    _decl("film_slot_control", "Pause, resume or release (empty, keeping its history) a film slot.",
          {"slot": I, "action": {"type": "STRING", "enum": list(SLOT_ACTIONS)}}, ["slot", "action"]),
    _decl("film_slot_task", "Queue a task for a film slot (first: put it at the front), e.g. 'write episode 2'.",
          {"slot": I, "task": S, "first": B}, ["slot", "task"]),
    _decl("film_render", "Render an AceBot Films movie or series to video: every shot in its film.json becomes an "
          ".avi in renders/ with Godot's movie recorder (no graphics card needed), then FFmpeg joins them into "
          "renders/<title>.mp4. shot: render only that shot (its scene name). film: the film's name or folder.",
          {"film": S, "shot": S}, ["film"]),
]
MENU_SPEC = ("the menu as JSON: name, type (start, main, pause, settings, loading, hud, inventory, character, "
             "multiplayer, map, mission, weapon, perk, upgrade, save_load, credits, dialog, developer or custom), title, "
             "layout (vertical, horizontal, grid), align (center, left, right), buttons [{text, action: start_game, "
             "open_menu (target: the other menu's name), main_menu, resume, close, restart, reset_settings, quit or "
             "signal, target}], back (what the controller's B does: resume, close, open_menu or main_menu, with "
             "back_target), settings (preset names such as audio.master_volume, graphics.fullscreen, graphics.vsync, "
             "graphics.max_fps, graphics.camera_shake, controls.look_sensitivity, controls.invert_y, "
             "accessibility.reduce_motion, interface.subtitles, or full definitions {setting_id: category.name, "
             "display_name, type: bool, int, float, choice, text or color, default, minimum, maximum, step, choices, "
             "description, runtime_binding: audio_bus:<bus>, window:fullscreen|vsync|max_fps or "
             "group:<group>.<property>}), background (a repository picture's asset ID), theme_overrides")
MENU_DECLARATIONS = [
    _decl("menu_create", "Menu & Interface Studio: make a new game menu, HUD or settings screen and keep it in the "
          "asset repository (an ID, versions, licence and where it's used). It's built from real Godot buttons, "
          "sliders and tabs that fit any screen, and works with the Xbox controller alone. spec: " + MENU_SPEC +
          ". description: what it's for.", {"spec": S, "description": S, "tags": S}, ["spec"]),
    _decl("menu_revise", "Save a changed menu as its next version in the repository (earlier versions stay). spec: "
          "the whole changed menu JSON (menu_show gives the current one).", {"asset_id": S, "spec": S, "note": S,
                                                                             "major": B}, ["asset_id", "spec"]),
    _decl("menu_show", "A repository menu's full description (its menu JSON), to reuse or change it.",
          {"asset_id": S}, ["asset_id"]),
    _decl("menu_finished", "Finished menus in the repository (their real Godot check passed), to pick from and "
          "rebuild in a new game with menu_install. text: words to look for; menu_type: main, pause, settings, hud, "
          "...", {"text": S, "menu_type": S}),
    _decl("menu_install", "Rebuild a repository menu in a game: real Godot controls in ui/zubzero_menus, fitted to "
          "the game (title, its theme, Start opening its first scene), its settings saved per player by the "
          "GameSettings autoload. theme: JSON {name, colors {background, panel, text, accent as #rrggbb}, font_size, "
          "corner_radius, panel_opacity} that every menu in the game shares; make_main: open the game with this menu. "
          "Run menu_check after.", {"asset_id": S, "game": S, "title": S, "theme": S, "make_main": B},
          ["asset_id", "game"]),
    _decl("menu_check", "Open an installed menu in real Godot and check it: something has focus, the controller's "
          "D-pad moves between controls, buttons match, every setting saves and loads back. Passing marks that menu "
          "version finished in the repository. Also lists the game's installed menus when menu is empty.",
          {"game": S, "menu": S}, ["game"]),
    _decl("menu_concept", "Ask the asset factory for a menu picture (background, concept art, panel or icon) with "
          "the free picture maker. It's kept in the asset repository and put in the game; use its asset ID as a "
          "menu's background. Write a detailed description (scene, mood, colours, where the menu panel goes).",
          {"description": S, "game": S, "project": S}, ["description"]),
]
COMPONENT_DECLARATIONS = [
    _decl("component_scan", "Universal Creative Component Engine: take a game, a project folder or a repository asset "
          "apart into reusable parts (scene pieces with their collision and scripts, single meshes inside a 3D model, "
          "GDScript modules and the mechanics inside them, menu buttons, settings panels and themes, story blocks). "
          "Originals are never changed. The first batch runs now and the rest waits in the background line. "
          "license: the licence of what's scanned ('original' for Justin's own games; empty means unknown, which keeps "
          "the parts out of release builds).", {"game": S, "folder": S, "asset_id": S, "license": S}),
    _decl("component_search", "Search the component catalog for reusable parts. category: code, mechanic, adapter, "
          "scene, mesh, image, menu, narrative or assembly; needs: a dependency it must have (an input action, node, "
          "autoload...); approved_only: only parts that passed their real Godot check.",
          {"text": S, "category": S, "needs": S, "approved_only": B}),
    _decl("component_show", "A component's whole manifest: what it is, its files, what it needs, where it came from "
          "(source, licence, the parts it was built from), its versions, checks and every game that uses it.",
          {"component_id": S}, ["component_id"]),
    _decl("component_compatible", "Can these parts be combined? Says compatible, compatible after an adapter or "
          "change, or not compatible, with the reasons (engine, base class, missing dependencies, clashing names, "
          "licence). ids: comma-separated component IDs; purpose: code, scene, menu or story; release: for a build "
          "that will be sold.", {"ids": S, "purpose": S, "release": B}, ["ids"]),
    _decl("component_plan", "Plan how to make something from existing parts: which tested parts fit the request, "
          "what each brings and what's still missing (to make from scratch).", {"request": S, "kind": S},
          ["request"]),
    _decl("component_check", "Check a part in real Godot in a throw-away project (code compiles and runs a few frames; "
          "scenes open). Passing approves it for reuse; failing says why.", {"component_id": S}, ["component_id"]),
    _decl("component_combine", "Build something new from parts, saved as a new component only after it passes its "
          "checks (the parts stay unchanged). kind: code (one GDScript feature from code parts, adapters made where "
          "they don't match), scene (parts JSON list [{component_id, position [x,y,z], rotation_y, scale, name}]), "
          "menu (through the Menu & Interface Studio, with title and menu_type) or story (a new mission written with "
          "Ergo 1.0 from story parts; request says what to write). ids: comma-separated component IDs.",
          {"kind": S, "ids": S, "name": S, "parts": S, "title": S, "menu_type": S, "request": S}, ["kind", "name"]),
    _decl("component_variation", "Make a variant of a code part with different starting values. changes: JSON "
          "{variable or constant: new value}. Saved as a new part that remembers what it varies; the original stays.",
          {"component_id": S, "changes": S, "name": S}, ["component_id", "changes"]),
    _decl("component_use", "Put an approved part into a game (res://components/<id>/, its own copies of what it needs; "
          "the game's own classes and autoloads are used where it already has them) and record the use. release: "
          "for a build that will be sold (only releasable licences).", {"component_id": S, "game": S, "release": B},
          ["component_id", "game"]),
    _decl("component_license", "Set a part's licence after checking where it came from (e.g. original, CC0-1.0, "
          "MIT). Unknown licences keep it out of release builds.", {"component_id": S, "license": S},
          ["component_id", "license"]),
    _decl("component_jobs", "The component engine's background line (scans and checks waiting, done or failed) and "
          "the catalog's totals.", {"status": S}),
]
ASSET_REPO_DECLARATIONS += MENU_DECLARATIONS + COMPONENT_DECLARATIONS
ASSET_REPO_TOOLS = tuple(d["name"] for d in ASSET_REPO_DECLARATIONS)


class AssetRepoTools:
    """Mixed into ToolBox. Needs `self.insaneprime` (the StudioHub) and `self.openclaw` for the slots."""

    _asset_repo = None
    _menu_studio = None
    _components = None
    _game_slots = None
    _film_slots = None

    # ---- shared pieces
    def asset_repo(self):
        from jarvis_books.assetrepo import AssetRepository
        hub = self._studio_hub()
        if self._asset_repo is None:
            self._asset_repo = AssetRepository(hub.home)
        return self._asset_repo

    def menu_studio(self):
        from jarvis_books.assetrepo.menus import MenuStudio
        if self._menu_studio is None:
            self._menu_studio = MenuStudio(self.asset_repo())
        return self._menu_studio

    def components(self):
        from jarvis_books.assetrepo.components import ComponentEngine
        if self._components is None:
            self._components = ComponentEngine(self.asset_repo(), self.menu_studio())
        return self._components

    def _godot_path(self) -> Optional[str]:
        try:
            path = self._studio_hub().app_path("godot")
        except Exception:  # noqa: BLE001 - no Godot found: the checks say so
            return None
        return str(path) if path else None

    def game_slots(self):
        from jarvis_books.openclaw.slots import GameSlots
        hub = self._studio_hub()
        if self._game_slots is None:
            self._game_slots = GameSlots.shared(hub.home / "game_slots")
        return self._game_slots

    def film_slots(self):
        from jarvis_books.openclaw.slots import GameSlots
        hub = self._studio_hub()
        if self._film_slots is None:
            self._film_slots = GameSlots.shared(hub.home / "film_slots", kind="film")
        return self._film_slots

    def films_folder(self) -> Path:
        """Documents\\AceBot Films, next to the InsanePrime Games folder."""
        return self._studio_hub().projects_folder().parent / FILMS_FOLDER

    def _film_folder(self, film: str) -> Optional[Path]:
        """The film named (a folder in AceBot Films) or given as a full path; None when nothing matches."""
        from jarvis_books.films import FILM_FILE
        raw = (film or "").strip().strip('"')
        if not raw:
            return None
        given = Path(raw).expanduser()
        candidates = [given] if given.is_absolute() else [self.films_folder() / raw]
        if not given.is_absolute() and self.films_folder().is_dir():
            said = raw.lower().replace("-", " ").replace("_", " ")
            candidates += [d for d in sorted(self.films_folder().iterdir())
                           if d.is_dir() and d.name.lower().replace("-", " ").replace("_", " ") == said]
        return next((c.resolve() for c in candidates if (c / FILM_FILE).is_file()), None)

    def _studio_hub(self):
        from jarvis_books.errors import NotFound
        hub = getattr(self, "insaneprime", None)
        if hub is None:
            raise NotFound("InsanePrime isn't part of this Jarvis")
        return hub

    def _game_folder(self, game: str) -> Optional[Path]:
        """The game named or given as a folder; None when nothing matches (never some other game)."""
        from jarvis_books.openclaw.takeover import TakeoverError, find_game, game_name, godot_dir
        raw = (game or "").strip().strip('"')
        if not raw:
            return None
        try:
            folder = find_game(self._studio_hub().projects_folder(), raw)
        except TakeoverError:
            return None
        said = raw.lower().replace("-", " ").replace("_", " ")
        if godot_dir(Path(raw).expanduser()) is None and \
                game_name(folder).lower().replace("-", " ").replace("_", " ") not in said:
            return None
        return folder

    def _need_game(self, game: str) -> Path:
        from jarvis_books.assetrepo import AssetRepoError
        folder = self._game_folder(game)
        if folder is None:
            raise AssetRepoError(f"there's no game called or at {game!r}")
        return folder

    def _target(self, game: str = "", project: str = "") -> Optional[Path]:
        """Where assets go: a game, or another project's folder (an AceBot Films film) given as a full path."""
        from jarvis_books.assetrepo import AssetRepoError
        if (project or "").strip():
            folder = Path(project.strip().strip('"')).expanduser()
            if not (folder.is_absolute() and folder.is_dir()):
                raise AssetRepoError(f"{project} isn't a folder on this computer (give the project's full path)")
            return folder.resolve()
        return self._need_game(game) if (game or "").strip() else None

    def _need_film(self, film: str) -> Path:
        from jarvis_books.films import FilmError
        folder = self._film_folder(film)
        if folder is None:
            raise FilmError(f"there's no film called or at {film!r} in {self.films_folder()}")
        return folder

    def _delivery_folder(self, name: str) -> Optional[Path]:
        """The asset factory's way back from a request to its folder: a game, or a project folder."""
        folder = self._game_folder(name)
        if folder is None and name and Path(name).is_absolute() and Path(name).is_dir():
            return Path(name)
        return folder

    def _repo_call(self, fn, *args, **kw) -> dict:
        from jarvis_books.assetrepo import AssetRepoError
        from jarvis_books.films import FilmError
        from jarvis_books.openclaw.slots import SlotError
        try:
            return fn(*args, **kw)
        except (AssetRepoError, SlotError, FilmError, OSError, ValueError) as exc:
            return {"error": str(exc)}

    # ---- asset repository
    def _t_asset_repo_search(self, text: str = "", kind: str = "", category: str = "",
                             releasable_only: bool = False) -> dict:
        found = self.asset_repo().search(text, kind, category, bool(releasable_only))
        keep = ("id", "name", "kind", "category", "version", "license", "validation", "releasable", "tags", "file")
        return {"assets": [{k: a.get(k) for k in keep} for a in found], "count": len(found)}

    def _t_asset_repo_info(self, asset_id: str) -> dict:
        return self._repo_call(self.asset_repo().info, asset_id.strip())

    def _t_asset_repo_add(self, path: str, name: str, category: str = "", description: str = "", tags: str = "",
                          license: str = "", source_url: str = "", generator: str = "", prompt: str = "",
                          parent: str = "") -> dict:
        from jarvis_books.assetrepo.factory import check_file
        repo = self.asset_repo()

        def add():
            out = repo.add(Path(path).expanduser(), name, category, description, tags, license, source_url,
                           creator="Jarvis", generator=generator, prompt=prompt, parent=parent)
            if out.get("added"):
                out["check"] = repo.validate(out["asset_id"], check_file)
            return out
        return self._repo_call(add)

    def _t_asset_repo_version(self, asset_id: str, path: str, note: str = "", major: bool = False) -> dict:
        from jarvis_books.assetrepo.factory import check_file
        repo = self.asset_repo()

        def version():
            out = repo.add_version(asset_id.strip(), Path(path).expanduser(), note, bool(major))
            if out.get("versioned"):
                out["check"] = repo.validate(out["asset_id"], check_file)
            return out
        return self._repo_call(version)

    def _t_asset_repo_use(self, asset_id: str, game: str = "", project: str = "", release: bool = False) -> dict:
        def use():
            target = self._target(game, project)
            if target is None:
                return {"error": "say which game or project folder it goes in"}
            return self.asset_repo().use(asset_id.strip(), target, bool(release), requester="Jarvis")
        return self._repo_call(use)

    def _t_asset_repo_request(self, description: str, game: str = "", project: str = "", kind: str = "3d",
                              category: str = "") -> dict:
        def request():
            folder = self._target(game, project)
            out = self.asset_repo().request(str(folder) if folder else "", description, kind or "3d", category,
                                            requester=STUDIO)
            out["say"] = ("The asset factory has it in line. It fills one request between game-slot visits while the "
                          "slots are running" + ("" if self.game_slots().running else
                                                 "; put a game in a slot (game_slot_assign) to start it") + ".")
            return out
        return self._repo_call(request)

    def _t_asset_repo_status(self) -> dict:
        repo = self.asset_repo()
        keep = ("id", "game", "description", "kind", "status", "asset_id", "error", "tries")
        return {**repo.count(), "requests": [{k: r.get(k) for k in keep} for r in repo.requests(limit=15)],
                "folder": str(repo.root)}

    # ---- Menu & Interface Studio
    @staticmethod
    def _json(text, what: str):
        from jarvis_books.assetrepo.menus import MenuError
        if isinstance(text, dict):
            return text
        try:
            value = json.loads(text or "")
        except ValueError as exc:
            raise MenuError(f"{what} isn't valid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise MenuError(f"{what} must be a JSON object")
        return value

    def _t_menu_create(self, spec: str, description: str = "", tags: str = "") -> dict:
        def create():
            out = self.menu_studio().create(self._json(spec, "spec"), description,
                                            [t.strip() for t in (tags or "").split(",") if t.strip()])
            out.pop("asset", None)
            return out
        return self._repo_call(create)

    def _t_menu_revise(self, asset_id: str, spec: str, note: str = "", major: bool = False) -> dict:
        def revise():
            out = self.menu_studio().revise(asset_id.strip(), self._json(spec, "spec"), note, bool(major))
            out.pop("asset", None)
            return out
        return self._repo_call(revise)

    def _t_menu_show(self, asset_id: str) -> dict:
        return self._repo_call(lambda: {"asset_id": asset_id.strip(), "menu": self.menu_studio().read(asset_id.strip())})

    def _t_menu_finished(self, text: str = "", menu_type: str = "") -> dict:
        found = self.menu_studio().finished(text, (menu_type or "").strip().lower())
        return {"menus": found, "count": len(found)}

    def _t_menu_install(self, asset_id: str, game: str, title: str = "", theme: str = "",
                        make_main: bool = False) -> dict:
        def install():
            folder = self._need_game(game)
            look = self._json(theme, "theme") if (theme or "").strip() else None
            return self.menu_studio().install(asset_id.strip(), folder, title, look, bool(make_main),
                                              requester=STUDIO)
        return self._repo_call(install)

    def _t_menu_check(self, game: str, menu: str = "") -> dict:
        def check():
            from jarvis_books.openclaw.takeover import TEST_LOCK
            folder = self._need_game(game)
            if not (menu or "").strip():
                return {"menus": self.menu_studio().installed(folder)}
            with TEST_LOCK:  # one heavy Godot run at a time on the 2-core laptop
                return self.menu_studio().check(self._studio_hub().app_path("godot"), folder, menu.strip())
        return self._repo_call(check)

    def _t_menu_concept(self, description: str, game: str = "", project: str = "") -> dict:
        return self._t_asset_repo_request(f"game menu art: {description}", game, project, "image", "menu_concept")

    # ---- Universal Creative Component Engine
    def _component_call(self, fn, *args, **kw) -> dict:
        from jarvis_books.assetrepo.components import ComponentError
        from jarvis_books.assetrepo.menus import MenuError
        try:
            return self._repo_call(fn, *args, **kw)
        except (ComponentError, MenuError) as exc:
            return {"error": str(exc)}

    @staticmethod
    def _ids(text) -> list[str]:
        items = text if isinstance(text, list) else str(text or "").replace(";", ",").split(",")
        return [i.strip() for i in items if str(i).strip()]

    def _t_component_scan(self, game: str = "", folder: str = "", asset_id: str = "", license: str = "") -> dict:
        from jarvis_books.assetrepo.components import ComponentError

        def scan():
            engine = self.components()
            if asset_id.strip():
                return engine.scan_asset(asset_id.strip())
            target = self._game_folder(game) if game.strip() else None
            if target is None and folder.strip():
                target = Path(folder.strip().strip('"')).expanduser()
            if target is None or not target.is_dir():
                raise ComponentError(f"there's no game or folder {game or folder!r} to scan")
            out = engine.scan_project(target, license.strip())
            if out.get("left"):
                engine.enqueue("scan_project", str(target), {"license": license.strip()})
                out["say"] = (f"Took apart {out['files']} files; the other {out['left']} wait in the background line "
                              "(the asset factory works through it between slot visits).")
            return out
        return self._component_call(scan)

    def _t_component_search(self, text: str = "", category: str = "", needs: str = "",
                            approved_only: bool = False) -> dict:
        def search():
            found = self.components().search(text, category.strip(), needs=needs.strip())
            if approved_only:
                found = [c for c in found if c["reuse"] == "approved"]
            return {"components": found, "count": len(found)}
        return self._component_call(search)

    def _t_component_show(self, component_id: str) -> dict:
        return self._component_call(self.components().manifest, component_id.strip())

    def _t_component_compatible(self, ids: str, purpose: str = "", release: bool = False) -> dict:
        return self._component_call(self.components().compatibility, self._ids(ids), purpose.strip(), bool(release))

    def _t_component_plan(self, request: str, kind: str = "") -> dict:
        return self._component_call(self.components().plan, request, kind.strip())

    def _t_component_check(self, component_id: str) -> dict:
        return self._component_call(self.components().check, component_id.strip(), self._godot_path())

    def _t_component_combine(self, kind: str, name: str, ids: str = "", parts: str = "", title: str = "",
                             menu_type: str = "", request: str = "") -> dict:
        from jarvis_books.assetrepo.components import ComponentError

        def combine():
            engine, what = self.components(), (kind or "").strip().lower()
            if what == "code":
                return engine.compose_code(self._ids(ids), name, self._godot_path())
            if what == "scene":
                try:
                    placed = json.loads(parts) if parts.strip() else [{"component_id": i} for i in self._ids(ids)]
                except ValueError as exc:
                    raise ComponentError(f"parts isn't valid JSON: {exc}") from exc
                if not isinstance(placed, list) or not all(isinstance(p, dict) and p.get("component_id")
                                                           for p in placed):
                    raise ComponentError("parts must be a JSON list of {component_id, position, rotation_y, scale}")
                return engine.compose_scene(placed, name, self._godot_path())
            if what == "menu":
                return engine.compose_menu(self._ids(ids), name, title or name, menu_type.strip() or "custom")
            if what == "story":
                return engine.compose_story(self._ids(ids), request or name, self._story_writer(), name)
            raise ComponentError("kind must be code, scene, menu or story")
        return self._component_call(combine)

    def _story_writer(self):
        """Ergo 1.0 writes stories from parts (Justin's pick), and nothing stands in for it."""
        from jarvis_books.assetrepo.components import ComponentError
        from jarvis_books.llm.errors import LLMError
        from jarvis_books.llm.models import LLMRequest
        ergo = getattr(self, "ergo", None)
        if ergo is None or not getattr(ergo, "available", False):
            raise ComponentError("writing a story from parts needs Ergo 1.0, and no Ergo key is saved")

        def write(system: str, prompt: str, schema: dict) -> dict:
            try:
                answer = ergo.generate(LLMRequest(role="component_story", system=system, instruction=prompt,
                                                  json_schema=schema, purpose="component story",
                                                  allow_fallback=False))
            except LLMError as exc:
                raise ComponentError(f"Ergo 1.0 didn't write it: {exc}") from exc
            if isinstance(answer.data, dict):
                return answer.data
            try:
                return json.loads(answer.text)
            except ValueError:
                return {}
        return write

    def _t_component_variation(self, component_id: str, changes: str, name: str = "") -> dict:
        from jarvis_books.assetrepo.components import ComponentError

        def vary():
            try:
                values = json.loads(changes) if isinstance(changes, str) else changes
            except ValueError as exc:
                raise ComponentError(f"changes isn't valid JSON: {exc}") from exc
            if not isinstance(values, dict) or not values:
                raise ComponentError("changes must be a JSON object of {variable: new value}")
            return self.components().variation(component_id.strip(), values, name, self._godot_path())
        return self._component_call(vary)

    def _t_component_use(self, component_id: str, game: str, release: bool = False) -> dict:
        from jarvis_books.assetrepo.components import ComponentError

        def use():
            folder = self._game_folder(game)
            if folder is None:
                raise ComponentError(f"there's no game {game!r}")
            return self.components().use(component_id.strip(), folder, bool(release), requester="Jarvis")
        return self._component_call(use)

    def _t_component_license(self, component_id: str, license: str) -> dict:
        return self._component_call(self.components().set_license, component_id.strip(), license.strip())

    def _t_component_jobs(self, status: str = "") -> dict:
        def jobs():
            engine = self.components()
            keep = ("id", "kind", "target", "status", "tries", "error", "updated")
            return {**engine.count(), "jobs": [{k: j.get(k) for k in keep} for j in engine.jobs(status.strip(), 20)]}
        return self._component_call(jobs)

    # ---- game slots
    def _t_game_slots_status(self) -> dict:
        out = self.game_slots().status()
        out["job_running"] = bool(self._slot_job())
        return out

    def _t_game_slot_assign(self, game: str, slot: Optional[int] = None) -> dict:
        def assign():
            folder = self._need_game_slot(game)
            out = self.game_slots().assign(folder, slot or None)
            started = self.start_game_slots()
            if out.get("waiting"):
                out["say"] = f"Every slot is full, so {out['game']} is number {out['place']} in line for the next one."
            else:
                why = self._slot_busy(folder)
                out["say"] = (f"{out['game']} is in slot {out['slot']}. {STUDIO} keeps improving it by itself, "
                              "keeping only changes that pass every test" +
                              (f"; it starts once {why}" if why else "") + ".")
            out["job"] = started
            return out
        return self._repo_call(assign)

    def _need_game_slot(self, game: str) -> Path:
        from jarvis_books.openclaw.slots import SlotError
        folder = self._game_folder(game)
        if folder is None:
            raise SlotError(f"there's no game called or at {game!r}")
        return folder

    def _t_game_slot_control(self, slot: int, action: str) -> dict:
        slots = self.game_slots()
        if action not in SLOT_ACTIONS:
            return {"error": f"action must be one of: {', '.join(SLOT_ACTIONS)}"}
        if action == "release":
            return self._repo_call(slots.release, slot)
        out = self._repo_call(slots.pause, slot, action == "pause")
        if action == "resume" and "error" not in out:
            out["job"] = self.start_game_slots()
        return out

    def _t_game_slot_task(self, slot: int, task: str, first: bool = False) -> dict:
        return self._repo_call(self.game_slots().add_task, slot, task, bool(first))

    def _t_game_slot_promote(self, slot: int) -> dict:
        return self._repo_call(self.game_slots().promote, slot)

    # ---- film slots (AceBot Films)
    def _t_film_slot_new(self, title: str, form: str = "movie", idea: str = "", slot: Optional[int] = None) -> dict:
        def new():
            from jarvis_books.films import create_film
            from jarvis_books.openclaw.slots import SlotError
            slots = self.film_slots()
            if slot and slots._slot(slot)["game"]:  # check before the folder exists, so a retry can use the title
                raise SlotError(f"film slot {slot} already has {slots._slot(slot)['name']}; release it first")
            folder = create_film(self.films_folder(), title, form, idea)
            out = slots.assign(folder, slot or None)
            out.update(folder=str(folder), job=self.start_game_slots())
            if out.get("waiting"):
                out["say"] = (f"{out['game']} is made, and every film slot is full, so it's number {out['place']} in "
                              "line for the next one.")
            else:
                out["say"] = (f"{out['game']} is in film slot {out['slot']}. {STUDIO} keeps working on it by itself, "
                              "keeping only changes that pass its tests.")
            return out
        return self._repo_call(new)

    def _t_film_slots_status(self) -> dict:
        out = self.film_slots().status()
        out["job_running"] = bool(self._slot_job())
        out["folder"] = str(self.films_folder())
        return out

    def _t_film_slot_control(self, slot: int, action: str) -> dict:
        slots = self.film_slots()
        if action not in SLOT_ACTIONS:
            return {"error": f"action must be one of: {', '.join(SLOT_ACTIONS)}"}
        if action == "release":
            return self._repo_call(slots.release, slot)
        out = self._repo_call(slots.pause, slot, action == "pause")
        if action == "resume" and "error" not in out:
            out["job"] = self.start_game_slots()
        return out

    def _t_film_slot_task(self, slot: int, task: str, first: bool = False) -> dict:
        return self._repo_call(self.film_slots().add_task, slot, task, bool(first))

    def _t_film_render(self, film: str, shot: str = "") -> dict:
        def render():
            from jarvis_books.audio.export import ffmpeg_path
            from jarvis_books.films import render_film
            from jarvis_books.openclaw.takeover import TEST_LOCK
            folder = self._need_film(film)
            with TEST_LOCK:  # one heavy Godot run at a time on the 2-core laptop
                return render_film(self._studio_hub().app_path("godot"), ffmpeg_path(), folder, (shot or "").strip())
        return self._repo_call(render)

    # ---- the never-ending slot job
    def _slot_job(self):
        return next((j for j in self.jobs.active() if j.kind == SLOT_KIND), None)

    def _slot_busy(self, game: Path) -> str:
        """Why a slot must wait before touching its game: a takeover of the same game is still going."""
        from jarvis_books.openclaw.takeover import TakeoverStore
        state = TakeoverStore(self._studio_hub().home / "openclaw_takeovers").load(Path(game))
        if state and state.get("phase") in ("steps", "refine"):
            return f"{STUDIO}'s takeover of {state.get('name')} is finished"
        return ""

    def _slot_runner(self):
        from jarvis_books.assetrepo.factory import AssetFactory
        from jarvis_books.openclaw.slots import SlotRunner
        from jarvis_books.openclaw.takeover import run_game_tests
        hub = self._studio_hub()
        notify = self.openclaw_notify or None
        kit = self._studio().assets()
        factory = AssetFactory(self.asset_repo(), kit, self._delivery_folder, notify=notify,
                               components=self.components(), godot=self._godot_path)
        return SlotRunner(self.game_slots(), self._openclaw(), lambda game: run_game_tests(hub.app_path("godot"), game),
                          notify, factory=factory, busy=self._slot_busy, films=self.film_slots(),
                          saved=self._play_saved)

    def start_game_slots(self) -> dict:
        """Starts the slot job unless it's already going (or there's no Zubzero to do the work)."""
        running = self._slot_job()
        if running:
            return {"job_id": running.id, "already": True}
        openclaw = getattr(self, "openclaw", None)
        if openclaw is None:
            return {"error": f"{STUDIO} isn't part of this Jarvis"}
        why = openclaw.unavailable()
        if why:
            return {"error": why}
        runner, jobs = self._slot_runner(), self.jobs
        job = jobs.submit(SLOT_KIND, SLOT_JOB, lambda progress, cancel: runner.run(progress, cancel,
                                                                                    lambda: jobs.closing))
        return {"job_id": job.id, "started": True}

    def resume_game_slots(self) -> Optional[dict]:
        """At start-up: carries on the slots if they were running when Jarvis closed (Justin already said yes)."""
        if getattr(self, "openclaw", None) is None or getattr(self, "insaneprime", None) is None:
            return None
        if not any(g.running and g.active() for g in (self.game_slots(), self.film_slots())):
            return None
        return self.start_game_slots()
