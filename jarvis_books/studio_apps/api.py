"""One control surface over Godot 4.8, Blender, Krita, Material Maker, the game's art pipeline and the book-to-game
pipeline. Jarvis's tools and Agent S (from a Python step) both go through `StudioApps.call`."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assets3d.kit import AssetError, AssetKit, record
from jarvis_books.gamedata import QUERY_ROWS, GameData, GameDataError, install_event_log, playtest
from jarvis_books.studio_apps.proc import run as run_app
from jarvis_books.studio_apps.blender import BlenderControl, BlenderError
from jarvis_books.studio_apps.godot import GodotControl, GodotError
from jarvis_books.studio_apps.horde3d import Horde3DControl, Horde3DError, check_folder, find_horde3d, install_kit
from jarvis_books.studio_apps.locate import APPS, LABELS, find_app, find_project, inventory
from jarvis_books.studio_apps.paint import KritaControl, MaterialMakerControl, PaintError

GUIDES = Path(__file__).with_name("guides")
APP_WORDS = {"godot": ("godot", "game engine", "scene", "gdscript", "game studio"),
             "blender": ("blender", "3d model", "model", "mesh", "glb"),
             "krita": ("krita", "paint", "drawing", "menu art", "hud", "icon", "badge"),
             "material_maker": ("material maker", "texture", "material", "ptex")}
BOOK_STEPS = ("read", "design", "build")
RIGHTS = ("original", "licensed", "restricted", "needs_review")
ERRORS = (GodotError, BlenderError, PaintError, Horde3DError, AssetError, GameDataError, ValueError)


class StudioError(Exception):
    pass


def guide_topics(app: str) -> list[str]:
    return re.findall(r"^## (\S+)", _guide_text(app), re.M)


def _guide_text(app: str) -> str:
    if app not in APPS:
        raise StudioError(f"app is one of {', '.join(APPS)}")
    return (GUIDES / f"{app}.md").read_text(encoding="utf-8")


def guide(app: str, topic: str = "") -> dict:
    """A section of an app's guide (its 'overview' without a topic), plus the list of topics."""
    text = _guide_text(app)
    topics = guide_topics(app)
    want = (topic or "overview").strip().lower().replace(" ", "_")
    pick = next((t for t in topics if t == want), None) or next((t for t in topics if want in t or t in want), None)
    if pick is None:
        return {"app": app, "error": f"no topic {topic!r}", "topics": topics}
    m = re.search(rf"^## {re.escape(pick)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return {"app": app, "topic": pick, "text": m.group(1).strip(), "topics": topics}


def apps_in(text: str) -> list[str]:
    low = f" {(text or '').lower()} "
    return [a for a, words in APP_WORDS.items() if any(w in low for w in words)]


def agent_s_context(task: str, limit: int = 3500) -> str:
    """What Agent S is told before a task that names a studio app: the API it can call instead of clicking."""
    apps = apps_in(task)
    books = bool(re.search(r"\bbooks?\b|\bnovel\b|\bstory\b", task or "", re.I))
    if not apps and not books:
        return ""
    calls = [n for n in CALLS if any(n.startswith(p) for p in [*(a.split("_")[0] for a in apps),
             *(("finished_books", "book_") if books else ())])] + ["studio_guide"]
    lines = ["Jarvis Studio API: for these apps, prefer it over clicking. In a Python code step run:",
             "from jarvis_books.studio_apps.api import StudioApps; print(StudioApps().call(NAME, {ARGS}))",
             "Calls: " + "; ".join(f"{n}({', '.join(CALLS[n][1])})" for n in dict.fromkeys(calls)),
             "Paths are relative to the game project; Godot paths start with res://. Add game=<an InsanePrime "
             "game's name or folder> to work on that game instead of GameStudioFoundation."]
    for a in apps:
        lines.append(f"{LABELS[a]}: " + guide(a)["text"].replace("\n", " "))
    return "\n".join(lines)[:limit]


class StudioApps:
    def __init__(self, home: Optional[Path] = None, python: str = sys.executable,
                 runner: Callable[..., subprocess.CompletedProcess] = run_app,
                 books_root: Optional[Path] = None, games: Optional[Callable[[str], Path]] = None,
                 chosen: Optional[Callable[[str], Optional[str]]] = None, kit: Optional[AssetKit] = None):
        self.home = Path(home) if home else None
        self.python = python
        self.runner = runner
        self.books_root = books_root
        self.games = games  # an InsanePrime game's name -> its Godot project folder (set by the Studio)
        self.chosen = chosen  # the program the author picked for an app in InsanePrime (set by the Studio)
        self.kit = kit  # the free picture and 3D model maker (JarvisBooks\\assets3d)
        self._game: Optional[Path] = None

    def app(self, name: str) -> Optional[str]:
        """The program the author chose in InsanePrime, else the one found on this computer."""
        picked = self.chosen(name) if self.chosen is not None else None
        return picked if picked and Path(picked).is_file() else find_app(name, self.home)

    # ---- where things are
    def game_dir(self, game: str) -> Path:
        """The Godot project of a game: a folder with project.godot, an InsanePrime workspace, or a game's name."""
        from jarvis_books.insaneprime.workspace import PROJECT_FILE, InsanePrimeError, open_workspace  # it imports us
        want = (game or "").strip()
        p = Path(want).expanduser()
        try:
            if (p / "project.godot").is_file():
                return p
            if (p / PROJECT_FILE).is_file():
                return open_workspace(p).game_dir
            if self.games is None:
                raise StudioError(f"no game folder {want!r} (it needs a project.godot)")
            found = Path(self.games(want))
        except InsanePrimeError as exc:
            raise StudioError(str(exc)) from None
        if not (found / "project.godot").is_file():
            raise StudioError(f"the game {want!r} has no Godot project (project.godot)")
        return found

    def for_game(self, game: str) -> "StudioApps":
        view = copy.copy(self)
        view._game = self.game_dir(game)
        return view

    def project(self) -> Path:
        if self._game is not None:
            return self._game
        p = find_project(self.home)
        if p is None:
            raise StudioError("the game project (GameStudioFoundation) wasn't found")
        return p

    def path(self, p: str) -> Path:
        """A file the author named: relative ones are inside the game project."""
        if not (p or "").strip():
            raise StudioError("a file path is needed")
        q = Path(p.replace("res://", "")) if p.startswith("res://") else Path(p).expanduser()
        return q if q.is_absolute() else self.project() / q

    def godot(self) -> GodotControl:
        return GodotControl(self.app("godot"), self._game or find_project(self.home))

    def blender(self) -> BlenderControl:
        return BlenderControl(self.app("blender"))

    def krita(self) -> KritaControl:
        return KritaControl(self.app("krita"))

    def material_maker(self) -> MaterialMakerControl:
        return MaterialMakerControl(self.app("material_maker"))

    # ---- general
    def status(self) -> dict:
        inv = inventory(self.home)
        for a, v in inv["apps"].items():
            v["path"] = self.app(a)
            v["ready"] = bool(v["path"])
            v["guide_topics"] = guide_topics(a)
        kit = find_horde3d(self.home)
        inv["checkers"] = {"horde3d": {"label": "Horde3D model checker", "path": kit, "ready": bool(kit)}}
        return inv

    def horde3d(self) -> Horde3DControl:
        return Horde3DControl(find_horde3d(self.home))

    def horde3d_check(self, model: str = "") -> dict:
        """Draws a .glb with the official Horde3D engine; without a model it draws its own test box. The converted
        files and the screenshot are kept in JarvisBooks\\horde3d_checks (one folder per model, replaced each run)."""
        from jarvis_books.paths import data_dir
        glb = self.path(model) if model else None
        if glb is not None and (not glb.is_file() or glb.suffix.lower() != ".glb"):
            raise StudioError(f"{glb.name} isn't a .glb file here (export it from Blender first)")
        work = data_dir() / "horde3d_checks" / check_folder(glb)
        shutil.rmtree(work, ignore_errors=True)
        ctl = self.horde3d()
        report = ctl.check_model(glb, work) if glb else ctl.self_test(work)
        report["model"] = str(glb) if glb else "Horde3D test box (2 x 4 x 1 m)"
        return report

    def open_app(self, app: str, file: str = "") -> dict:
        if app == "godot":
            return self.godot().open_editor()
        if app == "blender":
            exe = self.app("blender")
            if not exe:
                raise StudioError("Blender wasn't found on this computer")
            subprocess.Popen([exe] + ([str(self.path(file))] if file else []), close_fds=True)
            return {"ok": True, "opened": "Blender"}
        if app in ("krita", "material_maker"):
            ctl = self.krita() if app == "krita" else self.material_maker()
            return ctl.open(str(self.path(file)) if file else "")
        raise StudioError(f"app is one of {', '.join(APPS)}")

    # ---- the game's pipelines (GameStudioFoundation/tools)
    def _tool(self, folder: str, args: list[str], timeout: int, env: Optional[dict] = None) -> dict:
        cwd = self.project() / "tools" / folder
        if not cwd.is_dir():
            raise StudioError(f"the game's {folder} tools weren't found")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        try:
            proc = self.runner([self.python, "-m", *args], cwd=str(cwd), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})}, creationflags=flags)
        except subprocess.TimeoutExpired:
            raise StudioError(f"{args[0]} didn't finish within {timeout} seconds")
        out = proc.stdout or ""
        start = out.find("{") if out.find("{") != -1 else -1
        try:
            data = json.loads(out[start:]) if start != -1 else None
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict):
            return {"ok": False, "exit": proc.returncode, "error": (out + proc.stderr).strip()[-1500:]}
        data.setdefault("ok", proc.returncode == 0)
        return data

    def send_art_to_game(self, force: bool = False, size: int = 1024) -> dict:
        args = ["gsf_blender", "sync", "--size", str(int(size))] + (["--force"] if force else [])
        return self._tool("blender", args, 3600)

    # ---- pictures and 3D assets made on this computer (free, offline)
    def assets(self) -> AssetKit:
        if self.kit is None:
            from jarvis_books.paths import data_dir
            self.kit = AssetKit(data_dir())
        return self.kit

    def _made(self, p: Path) -> str:
        """res:// for a file inside the game project, else the full path."""
        try:
            return "res://" + Path(p).resolve().relative_to(self.project().resolve()).as_posix()
        except ValueError:
            return str(p)

    def _log(self, made: str, prompt: str, files: list[Path], tool: str, how: Optional[dict] = None) -> None:
        record(self.project(), made, prompt, [self._made(f) for f in files], tool, how)

    def image_make(self, prompt: str, path: str = "", kind: str = "picture", seed: int = -1, details: str = "",
                   style: str = "", detail: str = "") -> dict:
        out = self.path(path or f"art/ai/{slug(prompt)}_{kind}.png")
        result = self.assets().image(prompt, out, kind, int(seed), details, style, detail)
        maps = [Path(p) for p in result.get("maps", {}).values()]
        how = {k: result[k] for k in ("detail", "seed", "tries", "size", "dropped") if k in result}
        tool = "SDXS-512 (diffusers)" + (" + Real-ESRGAN x4" if result.get("upscaled") else "")
        self._log(kind, result["prompt"], [out, *maps], tool, how)
        if maps:
            result["maps"] = {k: self._made(Path(v)) for k, v in result["maps"].items()}
        return {**result, "picture": self._made(out)}

    def model_from_image(self, image: str, out: str = "", height: float = 2.0, detail: str = "") -> dict:
        src = self.path(image)
        dest = self.path(out or f"models/{slug(src.stem)}.glb")
        result = self.assets().model(src, dest, float(height), detail=detail)
        how = {k: result[k] for k in ("detail", "faces", "texture", "note") if k in result}
        self._log("3d model", f"from {self._made(src)}", [dest], "TripoSR", how)
        return {**result, "out": self._made(dest)}

    def asset_make(self, prompt: str, name: str = "", height: float = 2.0, details: str = "", style: str = "",
                   detail: str = "") -> dict:
        """A 3D model from an asset brief: an object picture (the best of the detail level's tries), then TripoSR,
        standing `height` metres tall."""
        stem = slug(name or prompt)
        picture = self.image_make(prompt, f"art/ai/{stem}.png", "object", -1, details, style, detail)
        model = self.model_from_image(f"art/ai/{stem}.png", f"models/{stem}.glb", height, detail)
        out = {"ok": True, "model": model["out"], "picture": picture["picture"], "faces": model.get("faces"),
               "size_m": model.get("size_m"), "prompt": picture["prompt"]}
        for key in ("texture", "note", "detail"):
            if key in model:
                out[key] = model[key]
        return out

    def terrain_make(self, prompt: str = "", out: str = "", size: float = 200.0, height: float = 20.0,
                     heightmap: str = "", texture: str = "", ground: str = "", style: str = "",
                     detail: str = "") -> dict:
        """Land as one textured mesh: a heightmap of the land's shape (`prompt`) and a seamless ground texture of
        what covers it (`ground`, else the prompt), each made unless given."""
        prompt, ground = (prompt or "").strip(), (ground or "").strip()
        if not heightmap and not prompt:
            raise StudioError("say what shape the land is (prompt), or give a heightmap")
        if not texture and not (ground or prompt):
            raise StudioError("say what covers the ground (ground or prompt), or give a texture")
        dest = self.path(out or "models/terrain.glb")
        stem = slug(Path(dest).stem)
        if not heightmap:
            heightmap = self.image_make(prompt, f"art/ai/{stem}_height.png", "heightmap", detail=detail)["picture"]
        if not texture:
            texture = self.image_make(ground or prompt, f"art/ai/{stem}_ground.png", "texture", style=style,
                                      detail=detail)["picture"]
        result = self.assets().terrain(self.path(heightmap), self.path(texture), dest, float(size), float(height),
                                       detail=detail)
        self._log("terrain", prompt or f"{heightmap} + {texture}", [dest], "Jarvis terrain builder",
                  {k: result[k] for k in ("detail", "faces", "normal_map") if k in result})
        return {**result, "out": self._made(dest), "heightmap": self._made(self.path(heightmap)),
                "texture": self._made(self.path(texture))}

    # ---- the game's data: play-tests and assets in DuckDB (Jarvis's notes; the game's files aren't changed)
    def gamedata(self) -> GameData:
        return GameData(self.project())

    def game_report(self, kind: str = "summary", event: str = "death", level: str = "", cell: float = 10.0) -> dict:
        return self.gamedata().report(kind, event or "death", level, float(cell))

    def game_playtest(self, seconds: int = 30) -> dict:
        return playtest(self.godot(), self.gamedata(), int(seconds))

    def _books_root(self) -> Path:
        if self.books_root:
            return Path(self.books_root)
        from jarvis_books.paths import mirror_dir
        return mirror_dir()

    def _worldcraft(self, args: list[str], timeout: int = 3600) -> dict:
        return self._tool("worldcraft", ["worldcraft", "--project", str(self.project()), *args], timeout)

    def finished_books(self) -> dict:
        out = self._worldcraft(["book", "list", "--root", str(self._books_root())], 120)
        books = out.get("books", [])
        return {"ok": "books" in out, "root": out.get("root"), "count": len(books),
                "books": [{k: b.get(k) for k in ("key", "title", "chapter_files", "manuscript")} for b in books],
                **({"error": out["error"]} if "error" in out else {})}

    def book_to_game(self, book: str, step: str = "all", max_chapters: int = 0, seed: int = 1) -> dict:
        """Reads the book into the game's knowledge graph, designs the game from it, and builds the playable
        world (characters, places, items, missions). step = read, design, build or all."""
        if not (book or "").strip():
            raise StudioError("name the book (its title or key)")
        steps = BOOK_STEPS if step in ("", "all") else (step,)
        if any(s not in BOOK_STEPS for s in steps):
            raise StudioError("step is read, design, build or all")
        base = ["book", "", "--root", str(self._books_root()), "--book", book]
        report: dict = {"book": book}
        for s in steps:
            args = list(base)
            args[1] = s
            if s == "read" and max_chapters:
                args += ["--max-chapters", str(int(max_chapters))]
            if s in ("design", "build"):
                args += ["--seed", str(int(seed))]
            r = self._worldcraft(args)
            report[s] = r
            if not r.get("ok") or "error" in r and s != "build":
                report["ok"] = False
                report["stopped_at"] = s
                return report
        report["ok"] = all(report[s].get("ok") for s in steps)
        return report

    def book_rights(self, book: str, status: str, note: str = "") -> dict:
        """Records who owns the book's story. Only 'original' or 'licensed' allow releasing a game from it."""
        if status not in RIGHTS:
            raise StudioError(f"status is one of {', '.join(RIGHTS)}")
        return self._worldcraft(["book", "rights", "--root", str(self._books_root()), "--book", book,
                                 "--status", status] + (["--note", note] if note else []), 120)

    # ---- one entry point for Agent S and the command line
    def call(self, name: str, args: Optional[dict] = None) -> dict:
        if name not in CALLS:
            return {"ok": False, "error": f"unknown call {name!r}; one of {', '.join(CALLS)}"}
        fn, params = CALLS[name]
        args = dict(args or {})
        unknown = sorted(set(args) - set(params) - ({"game"} if name in GAME_CALLS else set()))
        if unknown:
            return {"ok": False, "error": f"unknown argument(s) {', '.join(unknown)} for {name}"}
        game = str(args.pop("game", "") or "").strip()
        try:
            refuse_catastrophic(name, args)
            return fn(self.for_game(game) if game else self, **args)
        except (StudioError, *ERRORS) as exc:
            return {"ok": False, "error": str(exc)}


def slug(text: str) -> str:
    """A safe file name from words: 'Old stone house!' -> 'old_stone_house'."""
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:40].strip("_")
    return s or "asset"


CODE_CALLS = ("godot_run_code", "godot_write_script", "blender_run_code")


def refuse_catastrophic(name: str, args: dict) -> None:
    """Code run inside Godot or Blender has the author's own rights on the computer, so it gets the same refusal
    list as the terminal: wiping drives, deleting Windows and the like stay blocked even after a yes."""
    if name in CODE_CALLS:
        from jarvis_books.computer.terminal import assess
        blocked, _ = assess(str(args.get("code", "")))
        if blocked:
            raise StudioError(f"Jarvis won't run that code: it {blocked}")


def _vec(v, n: int, default) -> list[float]:
    if v in (None, ""):
        return list(default)
    vals = [float(x) for x in (re.split(r"[,\s]+", v.strip()) if isinstance(v, str) else v) if x != ""]
    if n == 4 and len(vals) == 3:  # a colour without alpha is opaque
        vals.append(1.0)
    if len(vals) != n:
        raise StudioError(f"expected {n} numbers, got {v!r}")
    return vals


def _nodes(v) -> list:
    if v in (None, ""):
        return []
    nodes = json.loads(v) if isinstance(v, str) else v
    if not isinstance(nodes, list) or not all(isinstance(n, dict) for n in nodes):
        raise StudioError("nodes must be a list of {type, name, parent, mesh, props}")
    return nodes


def _value(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v
    return v


CALLS: dict[str, tuple[Callable, tuple[str, ...]]] = {
    "studio_status": (lambda s: s.status(), ()),
    "studio_guide": (lambda s, app, topic="": guide(app, topic), ("app", "topic")),
    "studio_open": (lambda s, app, file="": s.open_app(app, file), ("app", "file")),
    "godot_run_code": (lambda s, code: s.godot().run_gdscript(code), ("code",)),
    "godot_write_script": (lambda s, path, code: s.godot().write_script(path, code), ("path", "code")),
    "godot_check_script": (lambda s, path: s.godot().check_script(path), ("path",)),
    "godot_new_scene": (lambda s, root_type, root_name, path="", nodes="", script="", overwrite=False:
                        s.godot().new_scene(path, root_type, root_name, _nodes(nodes), script, bool(overwrite)),
                        ("path", "root_type", "root_name", "nodes", "script", "overwrite")),
    "godot_get_setting": (lambda s, key: s.godot().get_setting(key), ("key",)),
    "godot_set_setting": (lambda s, key, value: s.godot().set_setting(key, _value(value)), ("key", "value")),
    "godot_import": (lambda s: s.godot().import_assets(), ()),
    "godot_run_tests": (lambda s, filter="": s.godot().run_tests(filter), ("filter",)),
    "godot_export": (lambda s, preset, out, debug=False: s.godot().export(preset, str(s.path(out)), bool(debug)),
                     ("preset", "out", "debug")),
    "godot_list": (lambda s, kind="scenes": s.godot().list_files(kind), ("kind",)),
    "blender_run_code": (lambda s, code, blend="", save=False:
                         s.blender().run_python(code, str(s.path(blend)) if blend else None, bool(save)),
                         ("code", "blend", "save")),
    "blender_scene_info": (lambda s, blend: s.blender().scene_info(str(s.path(blend))), ("blend",)),
    "blender_add_object": (lambda s, blend, kind, name, location="", scale="", color="", roughness=0.6, metallic=0.0:
                           s.blender().add_object(str(s.path(blend)), kind, name, _vec(location, 3, (0, 0, 0)),
                                                  _vec(scale, 3, (1, 1, 1)), _vec(color, 4, (0.8, 0.8, 0.8, 1)),
                                                  float(roughness), float(metallic)),
                           ("blend", "kind", "name", "location", "scale", "color", "roughness", "metallic")),
    "blender_export": (lambda s, blend, out: s.blender().export_glb(str(s.path(blend)), str(s.path(out))),
                       ("blend", "out")),
    "krita_export": (lambda s, source, out: s.krita().export(str(s.path(source)), str(s.path(out))), ("source", "out")),
    "material_maker_export": (lambda s, source, out_dir, name="", size=1024:
                              s.material_maker().export(str(s.path(source)), str(s.path(out_dir)), name, int(size)),
                              ("source", "out_dir", "name", "size")),
    "send_art_to_game": (lambda s, force=False, size=1024: s.send_art_to_game(bool(force), int(size)),
                         ("force", "size")),
    "horde3d_check": (lambda s, model="": s.horde3d_check(model), ("model",)),
    "horde3d_install": (lambda s, zip, sha256: install_kit(zip, sha256), ("zip", "sha256")),
    "assets_status": (lambda s: s.assets().status(), ()),
    "assets_install": (lambda s: s.assets().install(), ()),
    "image_make": (lambda s, prompt, path="", kind="picture", seed=-1, details="", style="", detail="":
                   s.image_make(prompt, path, kind, seed, details, style, detail),
                   ("prompt", "path", "kind", "seed", "details", "style", "detail")),
    "model_from_image": (lambda s, image, out="", height=2.0, detail="": s.model_from_image(image, out, height, detail),
                         ("image", "out", "height", "detail")),
    "asset_make": (lambda s, prompt, name="", height=2.0, details="", style="", detail="":
                   s.asset_make(prompt, name, height, details, style, detail),
                   ("prompt", "name", "height", "details", "style", "detail")),
    "terrain_make": (lambda s, prompt="", out="", size=200.0, height=20.0, heightmap="", texture="", ground="",
                     style="", detail="": s.terrain_make(prompt, out, size, height, heightmap, texture, ground, style,
                                                         detail),
                     ("prompt", "out", "size", "height", "heightmap", "texture", "ground", "style", "detail")),
    "game_data_refresh": (lambda s: s.gamedata().refresh(), ()),
    "game_report": (lambda s, kind="summary", event="death", level="", cell=10.0: s.game_report(kind, event, level,
                                                                                               cell),
                    ("kind", "event", "level", "cell")),
    "game_data_query": (lambda s, sql, limit=QUERY_ROWS: s.gamedata().query(sql, int(limit)), ("sql", "limit")),
    "game_events_install": (lambda s: install_event_log(s.project()), ()),
    "game_playtest": (lambda s, seconds=30: s.game_playtest(seconds), ("seconds",)),
    "finished_books": (lambda s: s.finished_books(), ()),
    "book_to_game": (lambda s, book, step="all", max_chapters=0, seed=1: s.book_to_game(book, step, max_chapters, seed),
                     ("book", "step", "max_chapters", "seed")),
    "book_rights": (lambda s, book, status, note="": s.book_rights(book, status, note), ("book", "status", "note")),
}
# calls that work on one game's files: they take an optional game (an InsanePrime game's name or folder)
GAME_CALLS = frozenset(n for n in CALLS if n.startswith(("godot_", "blender_"))) | {
    "studio_open", "krita_export", "material_maker_export", "image_make", "model_from_image", "asset_make",
    "terrain_make", "game_data_refresh", "game_report", "game_data_query", "game_events_install", "game_playtest"}
