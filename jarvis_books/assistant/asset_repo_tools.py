"""Jarvis's tools for the asset repository, the asset factory, the five game slots and the five AceBot Films film
slots (mixed into the ToolBox).
They don't start with openclaw_, so Zubzero sees them through the bridge too and can manage the slots and assets."""
from __future__ import annotations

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
ASSET_REPO_TOOLS = tuple(d["name"] for d in ASSET_REPO_DECLARATIONS)


class AssetRepoTools:
    """Mixed into ToolBox. Needs `self.insaneprime` (the StudioHub) and `self.openclaw` for the slots."""

    _asset_repo = None
    _game_slots = None
    _film_slots = None

    # ---- shared pieces
    def asset_repo(self):
        from jarvis_books.assetrepo import AssetRepository
        hub = self._studio_hub()
        if self._asset_repo is None:
            self._asset_repo = AssetRepository(hub.home)
        return self._asset_repo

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
        factory = AssetFactory(self.asset_repo(), kit, self._delivery_folder, notify=notify)
        return SlotRunner(self.game_slots(), self._openclaw(), lambda game: run_game_tests(hub.app_path("godot"), game),
                          notify, factory=factory, busy=self._slot_busy, films=self.film_slots())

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
