"""InsanePrime game workspaces: create, open and remember them, and run each tool on them.

A workspace is a plain folder (see the InsanePrime spec, section 4): design/, assets/source and assets/export, a
Godot 4.8 project in game/, notes/tasks.json and notes/activity.jsonl, and insaneprime.project.json with paths
relative to the folder. Hub settings (recent games, chosen app paths) live in Jarvis's own data folder, never in
a game. Apps are started with argument lists, never through a shell, and only after the program and file exist."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.studio_apps.locate import APPS, LABELS, find_app

IMPORT_ERROR = re.compile(r"Error importing|Failed loading resource|Failed to import|Cannot open file|SCRIPT ERROR|Parse Error")
SCHEMA = 1
PROJECT_FILE = "insaneprime.project.json"
SETTINGS_FILE = "insaneprime.json"
TEMPLATE = Path(__file__).with_name("template")
FOLDERS = ("design/characters", "design/quests", "design/dialogue", "assets/source/blender", "assets/source/krita",
           "assets/source/material_maker", "assets/export/models", "assets/export/textures",
           "assets/export/materials", "game/assets", "notes", "docs", "jarvis")
REQUIRED = (PROJECT_FILE, "game/project.godot", "game/scenes/main.tscn", "design/brief.md", "notes/tasks.json")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _'&!.,-]{0,63}$")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
MAX_RECENT = 12
RUN_LOG_LINES = 400
# Which app opens which kind of source file.
EXTENSIONS = {"blender": (".blend",), "krita": (".kra", ".png", ".jpg", ".psd"), "material_maker": (".ptex",),
              "godot": (".tscn", ".gd", ".godot")}


class InsanePrimeError(ValueError):
    pass


def replace_file(tmp: Path, path: Path, tries: int = 20, wait: float = 0.05) -> None:
    """os.replace, retried briefly: Windows refuses it while another thread or the antivirus has the file open."""
    for attempt in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == tries - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(wait * (attempt + 1))


_settings_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME.match(name) or name.endswith((".", " ")) or name.split(".")[0].lower() in RESERVED:
        raise InsanePrimeError("a game name is 1-64 letters, numbers, spaces or - _ ' & ! . , and starts with a "
                               "letter or number")
    return name


def safe_path(root: Path, rel: str) -> Path:
    """A path inside the workspace. Absolute paths, drive letters and .. that leave it are refused."""
    text = (rel or "").strip().replace("\\", "/")
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise InsanePrimeError(f"{rel!r} must be a path inside the game folder")
    root = Path(root).resolve()
    target = (root / text).resolve()
    if target != root and root not in target.parents:
        raise InsanePrimeError(f"{rel!r} is outside the game folder")
    return target


def notes_path(root: Path, *parts: str) -> Path:
    """A file Jarvis keeps under notes/. A notes folder (or file) linked to somewhere outside the game is refused."""
    return safe_path(root, "/".join(("notes",) + parts))


@dataclass(frozen=True)
class GameProject:
    schema_version: int
    id: str
    name: str
    root: Path
    created_utc: str
    godot_project: str = "game/project.godot"
    target_godot: str = "4.8"

    @property
    def game_dir(self) -> Path:
        return safe_path(self.root, self.godot_project).parent

    def to_json(self) -> dict:
        return {"schemaVersion": self.schema_version, "id": self.id, "name": self.name,
                "createdUtc": self.created_utc,
                "engine": {"kind": "godot", "projectPath": self.godot_project, "targetVersion": self.target_godot}}

    def summary(self) -> dict:
        return {"name": self.name, "folder": str(self.root), "id": self.id, "godot_project": self.godot_project,
                "target_godot": self.target_godot, "created": self.created_utc}


def _fill(text: str, name: str, idea: str) -> str:
    return text.replace("__GAME_NAME__", name).replace("__GAME_IDEA__", idea or "Not written yet.")


def create_workspace(name: str, parent: Path, idea: str = "") -> GameProject:
    """Builds the workspace in a hidden sibling folder, checks it, then renames it into place, so a failure never
    leaves a half-made game under the real name. An existing folder with that name is never touched."""
    name = check_name(name)
    parent = Path(parent).expanduser()
    final = parent / name
    if final.exists() and (not final.is_dir() or any(final.iterdir())):
        raise InsanePrimeError(f"{final} already exists and isn't empty; pick another name or folder")
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InsanePrimeError(f"can't make {parent}: {exc}") from exc
    temp = parent / f".{name}.insaneprime-{uuid.uuid4().hex[:8]}"
    step = "copy the template"
    try:
        shutil.copytree(TEMPLATE, temp)
        step = "fill in the game's name"
        for f in temp.rglob("*"):
            if f.suffix in (".godot", ".md"):
                f.write_text(_fill(f.read_text(encoding="utf-8"), name, idea.strip()), encoding="utf-8", newline="\n")
        step = "make the folders"
        for folder in FOLDERS:
            (temp / folder).mkdir(parents=True, exist_ok=True)
        step = "write the project file"
        project = GameProject(SCHEMA, str(uuid.uuid4()), name, final, _now())
        (temp / PROJECT_FILE).write_text(json.dumps(project.to_json(), indent=2) + "\n", encoding="utf-8")
        (temp / "notes" / "tasks.json").write_text(json.dumps({"schemaVersion": SCHEMA, "tasks": []}, indent=2) + "\n",
                                                   encoding="utf-8")
        step = "check the workspace"
        missing = [r for r in REQUIRED if not (temp / r).is_file()]
        if missing:
            raise InsanePrimeError(f"missing {', '.join(missing)}")
        step = "move it into place"
        if final.exists():
            final.rmdir()  # empty (checked above)
        temp.rename(final)
    except (OSError, InsanePrimeError) as exc:
        raise InsanePrimeError(f"couldn't {step}: {exc}. The unfinished copy is {temp}") from exc
    log_activity(final, "create", True, f"made {name}")
    return project


def open_workspace(path: Path) -> GameProject:
    """Opens a workspace from its folder or its insaneprime.project.json."""
    path = Path(path).expanduser()
    file = path / PROJECT_FILE if path.is_dir() else path
    if file.name != PROJECT_FILE or not file.is_file():
        raise InsanePrimeError(f"{path} isn't an InsanePrime game (no {PROJECT_FILE})")
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InsanePrimeError(f"{file} can't be read ({exc}); restore it from OneDrive's version history") from exc
    version = data.get("schemaVersion") if isinstance(data, dict) else None
    if version != SCHEMA:
        raise InsanePrimeError(f"{file} is schema version {version!r}; this Jarvis reads version {SCHEMA}. "
                               "Update Jarvis, or restore an older copy of the file")
    engine = data.get("engine") or {}
    try:
        project = GameProject(SCHEMA, str(data["id"]), check_name(str(data["name"])), file.parent.resolve(),
                              str(data.get("createdUtc", "")), str(engine.get("projectPath", "game/project.godot")),
                              str(engine.get("targetVersion", "4.8")))
    except KeyError as exc:
        raise InsanePrimeError(f"{file} is missing {exc}") from exc
    if not safe_path(project.root, project.godot_project).is_file():
        raise InsanePrimeError(f"the Godot project {project.godot_project} is missing from {project.root}")
    return project


def log_activity(root: Path, action: str, ok: bool, detail: str = "", **extra) -> dict:
    entry = {"id": uuid.uuid4().hex[:12], "at": _now(), "action": action, "ok": bool(ok), "detail": detail[:500],
             **extra}
    file = notes_path(Path(root), "activity.jsonl")
    file.parent.mkdir(parents=True, exist_ok=True)
    with open(file, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def activity(root: Path, limit: int = 30) -> list[dict]:
    try:
        file = notes_path(Path(root), "activity.jsonl")
    except InsanePrimeError:
        return []
    if not file.is_file():
        return []
    out = []
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _start(cmd: list[str], cwd: Path, **kw) -> subprocess.Popen:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
    return subprocess.Popen(cmd, cwd=str(cwd), close_fds=True, creationflags=flags, **kw)


class StudioHub:
    """Recent games, chosen app paths, and the actions on a workspace. Settings are kept in `home`."""

    def __init__(self, home: Path, start: Callable[..., subprocess.Popen] = _start,
                 find: Callable[[str], Optional[str]] = find_app, default_parent: Optional[Path] = None,
                 fetch: Optional[Callable] = None, installed: Optional[Callable[[], Optional[str]]] = None):
        self.home = Path(home)
        self.fetch = fetch  # how update checks reach GitHub (None: the real web)
        self.installed = installed  # the installed commit (None: app\version.json or the git checkout)
        self.start = start
        self.find = find
        self.default_parent = default_parent
        self._lock = threading.Lock()
        self.runs: dict[str, dict] = {}  # project id -> the last game run (process, output lines)
        self.last_project: Optional[GameProject] = None

    # ---- settings
    def _settings_path(self) -> Path:
        return self.home / SETTINGS_FILE

    def settings(self) -> dict:
        try:
            data = json.loads(self._settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA:
            data = {}
        return {"schemaVersion": SCHEMA, "recent": [r for r in data.get("recent", []) if isinstance(r, str)],
                "tools": {a: p for a, p in (data.get("tools") or {}).items() if a in APPS and isinstance(p, str)},
                "projectsFolder": data.get("projectsFolder") if isinstance(data.get("projectsFolder"), str) else None}

    def _save(self, data: dict) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        with _settings_lock:
            tmp = self._settings_path().with_name(f"{SETTINGS_FILE}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            replace_file(tmp, self._settings_path())

    def projects_folder(self) -> Path:
        chosen = self.settings()["projectsFolder"]
        if chosen:
            return Path(chosen)
        if self.default_parent is not None:
            return self.default_parent
        from jarvis_books.paths import mirror_dir
        return mirror_dir().parent / "InsanePrime Games"  # OneDrive Documents when OneDrive is on

    def set_projects_folder(self, folder: str) -> dict:
        with self._lock:
            data = self.settings()
            data["projectsFolder"] = str(Path(folder).expanduser()) if folder else None
            self._save(data)
        return {"ok": True, "projects_folder": str(self.projects_folder())}

    def remember(self, project: GameProject) -> None:
        with self._lock:
            data = self.settings()
            key = str(project.root)
            data["recent"] = [key] + [r for r in data["recent"] if r != key][:MAX_RECENT - 1]
            self._save(data)
        self.last_project = project

    def recent(self) -> list[dict]:
        out = []
        for folder in self.settings()["recent"]:
            try:
                out.append(open_workspace(Path(folder)).summary())
            except InsanePrimeError as exc:
                out.append({"folder": folder, "missing": str(exc)})
        return out

    # ---- apps
    def app_path(self, app: str) -> Optional[str]:
        if app not in APPS:
            raise InsanePrimeError(f"app is one of {', '.join(APPS)}")
        chosen = self.settings()["tools"].get(app)
        if chosen and Path(chosen).is_file():
            return chosen
        return self.find(app)

    def set_app_path(self, app: str, path: str) -> dict:
        if app not in APPS:
            raise InsanePrimeError(f"app is one of {', '.join(APPS)}")
        if path and not Path(path).is_file():
            raise InsanePrimeError(f"{path} isn't a program file")
        with self._lock:
            data = self.settings()
            if path:
                data["tools"][app] = str(Path(path))
            else:
                data["tools"].pop(app, None)
            self._save(data)
        return self.tools()[app]

    def tools(self) -> dict:
        chosen = self.settings()["tools"]
        out = {}
        for a in APPS:
            path = self.app_path(a)
            out[a] = {"label": LABELS[a], "path": path, "ready": bool(path),
                      "chosen": a in chosen and Path(chosen[a]).is_file(),
                      "note": "" if path else ("Godot 4.8 is needed to open and run games" if a == "godot" else
                                               "optional: install it to make this kind of art")}
        return out

    def _need(self, app: str) -> str:
        exe = self.app_path(app)
        if not exe:
            raise InsanePrimeError(f"{LABELS[app]} isn't set up. Choose its program in the InsanePrime tab")
        return exe

    # ---- updates
    def installed_commit(self) -> Optional[str]:
        if self.installed is not None:
            return self.installed()
        from jarvis_books.lifecycle import app_root
        from jarvis_books.nexus.releases import read_running
        running = read_running(app_root())
        return running.commit if running else None

    def check_updates(self) -> dict:
        """The newest InsanePrime preview on GitHub against what's installed. Never downloads or installs it."""
        from jarvis_books.insaneprime import updates
        return updates.check(self.home, self.installed_commit(), **({"get": self.fetch} if self.fetch else {}))

    # ---- workspaces
    def create(self, name: str, idea: str = "", parent: str = "") -> GameProject:
        project = create_workspace(name, Path(parent).expanduser() if parent else self.projects_folder(), idea)
        self.remember(project)
        return project

    def open(self, path: str) -> GameProject:
        project = open_workspace(Path(path))
        self.remember(project)
        log_activity(project.root, "open", True, "opened in Jarvis")
        return project

    def find_project(self, name_or_path: str = "") -> GameProject:
        """A workspace by folder, or by name among the recent ones; the newest one when nothing is named."""
        want = (name_or_path or "").strip()
        if want and (Path(want).expanduser() / PROJECT_FILE).is_file():
            return open_workspace(Path(want))
        games = [g for g in self.recent() if "missing" not in g]
        if not games:
            raise InsanePrimeError("there are no InsanePrime games yet; make one first")
        if not want:
            return open_workspace(Path(games[0]["folder"]))
        low = want.lower()
        pick = next((g for g in games if g["name"].lower() == low), None) or \
            next((g for g in games if low in g["name"].lower()), None)
        if pick is None:
            raise InsanePrimeError(f"no game called {want!r}; the games are " + ", ".join(g["name"] for g in games))
        return open_workspace(Path(pick["folder"]))

    def status(self, project: GameProject) -> dict:
        def count(rel: str) -> int:
            d = project.root / rel
            return sum(1 for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0
        run = self.runs.get(project.id)
        return {**project.summary(),
                "files": {"design": count("design"), "source_art": count("assets/source"),
                          "exports": count("assets/export"), "game": count("game")},
                "running": bool(run and run["process"].poll() is None),
                "activity": activity(project.root, 8)}

    def open_godot(self, project: GameProject, scene: str = "") -> dict:
        """The Godot editor on the game; `scene` (a workspace path to a .tscn under game/) opens in it too."""
        exe = self._need("godot").replace("_console.exe", ".exe")
        args = [exe, "--editor", "--path", str(project.game_dir)]
        res = ""
        if scene:
            target = safe_path(project.root, scene)
            if target.suffix.lower() != ".tscn" or project.game_dir.resolve() not in target.parents:
                raise InsanePrimeError(f"Godot opens scenes (.tscn) inside game/ ({scene} isn't one)")
            res = "res://" + str(target.relative_to(project.game_dir.resolve())).replace("\\", "/")
            args.append(res)
        self.start(args, cwd=project.game_dir)
        log_activity(project.root, "open_godot", True, f"{exe} {res}".strip())
        return {"ok": True, "opened": "Godot editor", "project": project.name, **({"scene": res} if res else {})}

    def run_game(self, project: GameProject) -> dict:
        """Starts the game; its output is kept (last lines) and the finish is written to the activity log."""
        exe = self._need("godot")
        old = self.runs.get(project.id)
        if old and old["process"].poll() is None:
            return {"ok": True, "already_running": True, "project": project.name}
        proc = self.start([exe, "--path", str(project.game_dir)], cwd=project.game_dir, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        run = {"process": proc, "lines": [], "started": time.time()}
        self.runs[project.id] = run
        log_activity(project.root, "run_game", True, "started")
        threading.Thread(target=self._watch, args=(project, run), name="insaneprime-run", daemon=True).start()
        return {"ok": True, "started": True, "project": project.name}

    def _watch(self, project: GameProject, run: dict) -> None:
        proc = run["process"]
        for line in proc.stdout or ():
            run["lines"] = (run["lines"] + [line.rstrip()])[-RUN_LOG_LINES:]
        code = proc.wait()
        errors = [ln for ln in run["lines"] if "ERROR" in ln or "SCRIPT ERROR" in ln][-5:]
        log_activity(project.root, "game_closed", code == 0 and not errors,
                     f"exit {code}" + (": " + " | ".join(errors) if errors else ""))

    def run_output(self, project: GameProject, lines: int = 40) -> dict:
        run = self.runs.get(project.id)
        if not run:
            return {"running": False, "output": [], "note": "the game hasn't been run from Jarvis yet"}
        return {"running": run["process"].poll() is None, "exit": run["process"].poll(),
                "output": run["lines"][-lines:]}

    def check_game(self, project: GameProject, timeout: int = 300) -> dict:
        """Godot imports the project and loads the main scene headless: proof the game opens, without a window."""
        from jarvis_books.studio_apps.godot import GodotControl, GodotError
        ctl = GodotControl(self._need("godot"), project.game_dir, timeout_s=timeout)
        try:
            imported = ctl._run(["--import"])
            import_errors = [ln.strip() for ln in f"{imported.stdout}\n{imported.stderr}".splitlines()
                             if IMPORT_ERROR.search(ln)][:20]
            out = ctl.run_gdscript(
                "var path = ProjectSettings.get_setting(\"application/run/main_scene\")\n"
                "var packed = load(path)\n"
                "if packed == null:\n\tdone({\"ok\": false, \"error\": \"main scene didn't load\"})\n\treturn\n"
                "var root = packed.instantiate()\n"
                "var names = []\nfor n in root.find_children(\"*\", \"\", true, false):\n\tnames.append(n.name)\n"
                "done({\"ok\": true, \"scene\": path, \"root\": root.name, \"nodes\": names})\nroot.free()")
        except GodotError as exc:
            log_activity(project.root, "check_game", False, str(exc))
            raise InsanePrimeError(str(exc)) from exc
        result = out.get("result") if isinstance(out.get("result"), dict) else {}
        errors = import_errors + list(out.get("errors") or [])
        ok = bool(out.get("ok", True)) and bool(result.get("ok")) and not errors
        log_activity(project.root, "check_game", ok, f"{len(result.get('nodes', []))} nodes in "
                     f"{result.get('scene', '?')}" if ok else str(errors or result.get("error")))
        return {"ok": ok, **{k: v for k, v in result.items() if k != "ok"}, "errors": errors}

    def open_file(self, project: GameProject, rel: str, app: str = "") -> dict:
        """Opens a workspace file (or an app's source folder) in its app; the file itself is never changed here."""
        target = safe_path(project.root, rel)
        if not target.exists():
            raise InsanePrimeError(f"{rel} isn't in {project.name}")
        if not app:
            app = next((a for a, exts in EXTENSIONS.items() if target.suffix.lower() in exts), "")
        if not app:
            raise InsanePrimeError(f"say which app opens {rel}: one of {', '.join(APPS)}")
        if app == "godot":
            if target.suffix.lower() == ".tscn":
                return self.open_godot(project, rel)
            out = self.open_godot(project)
            return {**out, "file": rel, "note": f"Godot can't be told to open {target.suffix or 'this'} files from "
                                                 f"outside, so double-click {target.name} in its FileSystem dock"}
        exe = self._need(app)
        args = [exe] if target.is_dir() else [exe, str(target)]
        self.start(args, cwd=target if target.is_dir() else target.parent)
        log_activity(project.root, "open_file", True, f"{rel} in {LABELS[app]}")
        return {"ok": True, "opened": rel, "app": LABELS[app]}

    def open_app(self, project: GameProject, app: str) -> dict:
        """Starts an art app in its own source folder (assets/source/<app>)."""
        if app == "godot":
            return self.open_godot(project)
        if app not in APPS:
            raise InsanePrimeError(f"app is one of {', '.join(APPS)}")
        exe = self._need(app)
        folder = safe_path(project.root, f"assets/source/{app}")
        folder.mkdir(parents=True, exist_ok=True)
        self.start([exe], cwd=folder)
        log_activity(project.root, "open_app", True, LABELS[app])
        return {"ok": True, "opened": LABELS[app], "folder": str(folder)}
