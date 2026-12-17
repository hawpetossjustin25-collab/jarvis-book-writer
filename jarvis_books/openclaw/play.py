"""Playable builds: Justin plays the newest tested version of a game while Zubzero keeps building it.

A play copy is the game's last tested commit (a step, refinement or slot visit Zubzero saved after the whole test
suite passed, or anyone else's commit), exported from the game's own git into `JarvisBooks\\play\\<game>\\builds\\<commit>`
and imported by Godot ahead of time, so it starts at once and Zubzero's half-done edits never reach it. Jarvis adds one
autoload to the copy only (`zubzero_live.gd`): it watches `latest.json`, shows a banner when a newer tested build is
saved, and F5 or a right-stick click restarts the game on it. The desktop icon runs `python -m
jarvis_books.openclaw.play launch <game>`, which publishes the newest tested build and starts it.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.openclaw.takeover import game_name, godot_dir

log = logging.getLogger(__name__)

PLAY_DIR = "play"
LATEST = "latest.json"
READY = ".zubzero_ready"
PLAYING = ".zubzero_playing"  # a running copy touches it at every check, so pruning leaves that build alone
PLAYING_FRESH_S = 120
AUTOLOAD_NAME = "ZubzeroLive"
AUTOLOAD_FILE = "zubzero_live.gd"
KEEP_BUILDS = 3
IMPORT_TIMEOUT_S = 3600
LOG_COMMITS = 400
# Zubzero's commits that were saved without a passing test run (work kept when stopped, before a visit or a round)
UNTESTED = re.compile(r"\bwork (saved|before)\b", re.I)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

LIVE_SCRIPT = '''extends CanvasLayer
## Added by Jarvis to play copies only, never to the game's own files: when Zubzero saves a newer tested build of
## this game, a banner offers it, and F5 or a right-stick click (controller) restarts the game on it.

var check_every := 10.0
var _latest_path := ""
var _build := ""
var _next: Dictionary = {}
var _wait := 0.0
var _banner: Label


func _ready() -> void:
	layer = 128
	process_mode = Node.PROCESS_MODE_ALWAYS
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--zubzero-latest="):
			_latest_path = arg.substr(len("--zubzero-latest="))
		elif arg.begins_with("--zubzero-build="):
			_build = arg.substr(len("--zubzero-build="))
		elif arg.begins_with("--zubzero-check="):
			check_every = maxf(0.05, float(arg.substr(len("--zubzero-check="))))
	_banner = Label.new()
	_banner.visible = false
	_banner.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_banner.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_banner.set_anchors_and_offsets_preset(Control.PRESET_TOP_WIDE)
	_banner.offset_bottom = 48.0
	_banner.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var box := StyleBoxFlat.new()
	box.bg_color = Color(0.05, 0.12, 0.2, 0.85)
	box.content_margin_top = 10.0
	box.content_margin_bottom = 10.0
	_banner.add_theme_stylebox_override("normal", box)
	add_child(_banner)
	set_process(_latest_path != "")


func _process(delta: float) -> void:
	_wait -= delta
	if _wait > 0.0:
		return
	_wait = check_every
	_beat()
	check()


## Tells Jarvis this build is being played, so it isn't deleted while it runs.
func _beat() -> void:
	var f := FileAccess.open("res://.zubzero_playing", FileAccess.WRITE)
	if f:
		f.store_string(str(Time.get_unix_time_from_system()))


## Reads latest.json; true when it names a tested build newer than the one running.
func check() -> bool:
	if _latest_path == "" or not FileAccess.file_exists(_latest_path):
		return false
	var data = JSON.parse_string(FileAccess.get_file_as_string(_latest_path))
	if typeof(data) != TYPE_DICTIONARY:
		return false
	var commit := str(data.get("commit", ""))
	if commit == "" or commit == _build or typeof(data.get("run")) != TYPE_ARRAY or data["run"].is_empty():
		return false
	if commit != str(_next.get("commit", "")):
		_next = data
		_banner.text = "New build from Zubzero: %s. Press F5 or click the right stick to play it." % str(data.get("title", ""))
		_banner.visible = true
		print("ZUBZERO UPDATE READY ", commit)
	return true


func _input(event: InputEvent) -> void:
	if _next.is_empty():
		return
	var key: bool = event is InputEventKey and event.pressed and not event.echo and event.physical_keycode == KEY_F5
	var pad: bool = event is InputEventJoypadButton and event.pressed and event.button_index == JOY_BUTTON_RIGHT_STICK
	if key or pad:
		get_viewport().set_input_as_handled()
		switch_build()


## Starts the newer build and closes this one.
func switch_build() -> bool:
	var run: Array = _next.get("run", [])
	if run.is_empty():
		return false
	var args := PackedStringArray()
	for a in run.slice(1):
		args.append(str(a))
	if OS.create_process(str(run[0]), args) <= 0:
		_banner.text = "The new build didn't start; carry on playing this one."
		return false
	get_tree().quit()
	return true
'''


class PlayError(Exception):
    pass


def on_windows() -> bool:
    return sys.platform.startswith("win")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "game"


def _git(folder: Path, *args: str, binary: bool = False, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=not binary, timeout=timeout,
                          creationflags=NO_WINDOW)


def tested_commit(game: Path) -> Optional[dict]:
    """The newest commit of the game that passed its tests: Zubzero's saves after a passing suite, or anyone else's."""
    if shutil.which("git") is None:
        return None
    r = _git(game, "log", f"-n{LOG_COMMITS}", "--format=%H%x1f%ct%x1f%an%x1f%s", "--", ".")
    if r.returncode:
        return None
    for line in r.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 4:
            continue
        sha, when, author, subject = parts
        if author == STUDIO and UNTESTED.search(subject):
            continue
        return {"commit": sha, "time": int(when), "title": _title(subject)}
    return None


def _title(subject: str) -> str:
    """'Zubzero Studio: step 1 of 10 done - Step 2: supplies' -> 'Step 2: supplies'."""
    m = re.match(rf"^{re.escape(STUDIO)}[^:]*:\s*(?:step \d+ of \d+ done - )?(.*)$", subject)
    return (m.group(1) if m else subject).strip()[:120] or subject[:120]


def play_godot(godot: Optional[str]) -> Optional[str]:
    """The windowed Godot for playing: the console build's plain sibling on Windows, so no terminal opens."""
    if not godot:
        return None
    p = Path(godot)
    if p.name.lower().endswith("_console.exe"):
        plain = p.with_name(p.name[: -len("_console.exe")] + ".exe")
        if plain.is_file():
            return str(plain)
    return godot


def desktop_folder() -> Path:
    """Justin's desktop is OneDrive\\Desktop; elsewhere the usual Desktop."""
    for base in (os.environ.get("OneDrive"), os.environ.get("OneDriveConsumer"), str(Path.home() / "OneDrive")):
        if base and (Path(base) / "Desktop").is_dir():
            return Path(base) / "Desktop"
    return Path.home() / "Desktop"


def _safe_extract(data: bytes, dest: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        root = dest.resolve()
        for m in tar.getmembers():
            target = (dest / m.name).resolve()
            if (root != target and root not in target.parents) or m.issym() or m.islnk() or m.isdev():
                raise PlayError(f"refused a file outside the game in the export: {m.name}")
        tar.extractall(dest)


def add_autoload(project_file: Path) -> None:
    """Adds the live-update autoload to a play copy's project.godot (only there)."""
    text = project_file.read_text(encoding="utf-8")
    line = f'{AUTOLOAD_NAME}="*res://{AUTOLOAD_FILE}"'
    if line in text:
        return
    if re.search(r"^\[autoload\]\s*$", text, re.M):
        text = re.sub(r"^\[autoload\]\s*$", "[autoload]\n\n" + line, text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n\n[autoload]\n\n" + line + "\n"
    project_file.write_text(text, encoding="utf-8")


class PlayBuilds:
    """Play copies of games under `home\\play`. `godot` is Godot 4.8 (any build; the windowed one is used to play)."""

    def __init__(self, home: Path, godot: Optional[str], run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                 start: Callable[..., object] = subprocess.Popen, clock: Callable[[], float] = time.time):
        self.root = Path(home) / PLAY_DIR
        self.godot, self.run, self.start, self.clock = godot, run, start, clock
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def folder(self, game: Path) -> Path:
        return self.root / slug(game_name(Path(game)))

    def latest_file(self, game: Path) -> Path:
        return self.folder(game) / LATEST

    def enabled(self, game: Path) -> bool:
        """True once Justin has a play icon for the game: only those get new builds as Zubzero saves them."""
        return self.folder(game).is_dir()

    def latest(self, game: Path) -> Optional[dict]:
        try:
            return json.loads(self.latest_file(game).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _lock(self, game: Path) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(str(self.folder(game)), threading.Lock())

    # ---- publishing
    def publish(self, game: Path) -> dict:
        """Makes (or reuses) the play copy of the newest tested commit and points latest.json at it."""
        game = Path(game)
        project = godot_dir(game)
        if project is None:
            raise PlayError(f"{game} isn't a Godot game (no project.godot)")
        if not self.godot:
            raise PlayError("Godot 4.8 isn't installed, so the game can't be played yet")
        found = tested_commit(project)
        if found is None:
            raise PlayError(f"{game_name(game)} has no saved, tested version in git yet")
        with self._lock(game):
            build = self.folder(game) / "builds" / found["commit"][:12]
            if not (build / READY).is_file():
                self._export(project, found["commit"], build)
            info = {**found, "game": str(game), "name": game_name(game), "build": str(build),
                    "published": self.clock(), "run": self.command(game, build, found["commit"])}
            latest = self.latest_file(game)
            tmp = latest.with_suffix(".tmp")
            tmp.write_text(json.dumps(info, indent=2), encoding="utf-8")
            os.replace(tmp, latest)
            self._prune(game, build)
        return info

    def command(self, game: Path, build: Path, commit: str) -> list[str]:
        return [play_godot(self.godot), "--path", str(build), "--",
                f"--zubzero-latest={self.latest_file(game)}", f"--zubzero-build={commit}"]

    def _export(self, project: Path, commit: str, build: Path) -> None:
        prefix = _git(project, "rev-parse", "--show-prefix").stdout.strip()
        tree = f"{commit}:{prefix.rstrip('/')}" if prefix else commit
        r = _git(project, "archive", "--format=tar", tree, binary=True, timeout=900)
        if r.returncode:
            raise PlayError(f"git couldn't export {commit[:8]}: {r.stderr.decode(errors='replace').strip()[:300]}")
        build.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=build.name + ".part-", dir=build.parent))  # its own: the icon may publish too
        try:
            _safe_extract(r.stdout, tmp)
            if not (tmp / "project.godot").is_file():
                raise PlayError(f"the saved version {commit[:8]} has no project.godot")
            cache = project / ".godot"
            if cache.is_dir():  # Godot's import cache: only files changed since get imported again
                try:
                    shutil.copytree(cache, tmp / ".godot", ignore=shutil.ignore_patterns("editor", "shader_cache"),
                                    dirs_exist_ok=True)
                except (shutil.Error, OSError) as exc:  # a file a test run holds open: Godot imports it again
                    log.info("part of the import cache wasn't copied: %s", str(exc)[:300])
            (tmp / AUTOLOAD_FILE).write_text(LIVE_SCRIPT, encoding="utf-8")
            add_autoload(tmp / "project.godot")
            imp = self.run([self.godot, "--headless", "--import", "--path", str(tmp)], capture_output=True, text=True,
                           timeout=IMPORT_TIMEOUT_S, creationflags=NO_WINDOW | BELOW_NORMAL)
            if imp.returncode:  # Godot 4.8's headless import can exit -6 after a good import, so this alone isn't failure
                log.warning("Godot's import of the play copy ended with %s: %s", imp.returncode,
                            (imp.stderr or imp.stdout or "")[-500:])
            (tmp / READY).write_text(commit, encoding="utf-8")
            if (build / READY).is_file():  # another publisher finished the same version first
                shutil.rmtree(tmp, ignore_errors=True)
                return
            shutil.rmtree(build, ignore_errors=True)
            try:
                os.replace(tmp, build)
            except OSError:
                if not (build / READY).is_file():
                    raise
                shutil.rmtree(tmp, ignore_errors=True)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def _prune(self, game: Path, keep: Path) -> None:
        builds = self.folder(game) / "builds"
        done = sorted((d for d in builds.iterdir() if d.is_dir() and (d / READY).is_file() and d != keep
                       and not self._playing(d)),
                      key=lambda d: d.stat().st_mtime, reverse=True)
        for old in done[KEEP_BUILDS - 1:]:
            shutil.rmtree(old, ignore_errors=True)  # one still being played can't be removed on Windows: next time
        for part in builds.glob("*.part-*"):  # left by a publisher that was stopped mid-import
            try:
                if part.is_dir() and self.clock() - part.stat().st_mtime > IMPORT_TIMEOUT_S * 2:
                    shutil.rmtree(part, ignore_errors=True)
            except OSError:
                pass

    def _playing(self, build: Path) -> bool:
        try:
            return self.clock() - (build / PLAYING).stat().st_mtime < PLAYING_FRESH_S
        except OSError:
            return False

    def saved(self, game: Path, commit: str = "") -> Optional[threading.Thread]:
        """Called after Zubzero saves a tested commit: publishes it in the background for games Justin plays."""
        if not self.enabled(game):
            return None

        def go():
            try:
                self.publish(game)
            except Exception as exc:  # noqa: BLE001 - the game being built matters more than its play copy
                log.warning("couldn't publish a play build of %s: %s", game, exc)

        t = threading.Thread(target=go, name="play-build", daemon=True)
        t.start()
        return t

    # ---- playing
    def launch(self, game: Path) -> dict:
        """Publishes the newest tested build (or keeps the last one when that fails) and starts it."""
        try:
            info = self.publish(game)
        except PlayError as exc:
            info = self.latest(game)
            if not info or not Path(info["build"], READY).is_file():
                raise
            log.warning("playing the last build of %s: %s", game, exc)
        self.start(info["run"], cwd=info["build"], close_fds=True, creationflags=DETACHED | NO_WINDOW)
        return info

    # ---- the desktop icon
    def shortcut(self, game: Path, desktop: Optional[Path] = None, python: Optional[str] = None) -> dict:
        """A desktop icon that plays the newest tested build. Windows only (a .lnk made by Windows' own shell)."""
        game = Path(game)
        name = game_name(game)
        if not on_windows():
            raise PlayError("desktop play icons are made on Windows")
        desktop = Path(desktop) if desktop else desktop_folder()
        link = desktop / f"{name}.lnk"
        py = Path(python or sys.executable)
        pyw = py.with_name("pythonw.exe") if py.with_name("pythonw.exe").is_file() else py
        app = Path(__file__).resolve().parents[2]
        icon = play_godot(self.godot) or str(pyw)
        self.folder(game).mkdir(parents=True, exist_ok=True)
        ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:JB_LNK); $s.TargetPath = $env:JB_PY; "
              "$s.Arguments = $env:JB_ARGS; $s.WorkingDirectory = $env:JB_APP; $s.IconLocation = $env:JB_ICON + ',0'; "
              "$s.Description = $env:JB_DESC; $s.Save()")
        env = {**os.environ, "JB_LNK": str(link), "JB_PY": str(pyw), "JB_APP": str(app), "JB_ICON": icon,
               "JB_ARGS": f'-m jarvis_books.openclaw.play launch "{game}"',
               "JB_DESC": f"Play {name}: the newest version {STUDIO} has tested"}
        r = self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                     timeout=120, env=env, creationflags=NO_WINDOW)
        if r.returncode or not link.is_file():
            raise PlayError(f"Windows didn't make the icon: {(r.stderr or r.stdout or '').strip()[:300]}")
        return {"icon": str(link), "game": str(game), "name": name}


def main(argv: Optional[list[str]] = None) -> int:
    """`python -m jarvis_books.openclaw.play launch|publish|icon <game folder or name>` (the desktop icon runs launch)."""
    from jarvis_books.insaneprime.workspace import StudioHub
    from jarvis_books.openclaw.takeover import find_game
    from jarvis_books.paths import data_dir

    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] not in ("launch", "publish", "icon"):
        print("usage: python -m jarvis_books.openclaw.play launch|publish|icon <game>", file=sys.stderr)
        return 2
    home = data_dir()
    logging.basicConfig(filename=str(home / "logs" / "play.log") if (home / "logs").is_dir() else None,
                        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    hub = StudioHub(home)
    builds = PlayBuilds(home, hub.app_path("godot"))
    try:
        game = find_game(hub.projects_folder(), " ".join(args[1:]))
        result = {"launch": builds.launch, "publish": builds.publish, "icon": builds.shortcut}[args[0]](game)
    except Exception as exc:  # noqa: BLE001 - said plainly, and logged for the icon (which has no window)
        log.error("play %s failed: %s", args[0], exc)
        print(f"couldn't {args[0]}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
