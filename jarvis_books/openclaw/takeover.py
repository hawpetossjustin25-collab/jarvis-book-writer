"""Zubzero Studio takes over a game someone else started (a hand-off) and works through the hand-off plan's steps in
order until every step is done and the game's own tests pass; then it refines the game for a set number of rounds.

A step only counts as done when Zubzero says so (its answer ends with STEP DONE) *and* Jarvis's own run of the game's
test suite passes, so its word alone is never enough. Failing tests go back to Zubzero with no round limit. Progress is
saved in Jarvis's folder after every turn, so a Jarvis restart, an install or a lost Ergo connection never loses it:
Jarvis starts the job again and it carries on at the same step. Only Justin cancelling it ends it early. Work is
committed in the game's own git repository on this computer and never pushed (Justin's rule; the bridge refuses
pushes anyway)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.openclaw.manager import OpenClawError
from jarvis_books.studio_apps.proc import Halted, cancelling
from jarvis_books.writer.pipeline import Cancelled

PLAN_FILE = "HANDOFF.md"
TEST_RUNNER = "tests/test_runner.tscn"
REFINE_ROUNDS = 10
REFINE_FIXES = 3  # fix turns a refinement gets before it is undone (only when git can undo it)
STILL_WORKING_EVERY = 5
RETRY_FIRST_S = 60.0
RETRY_MOST_S = 900.0
TEST_TIMEOUT_S = 3600
TEST_QUIET_S = 900  # a test run that prints nothing this long is stuck
SAY_CHARS = 700
GIT_NAME = "Zubzero Studio"
GIT_EMAIL = "zubzero-studio@localhost"
PHASES = ("steps", "refine", "finished", "cancelled")

_NEXT = re.compile(r"^#{2,}\s*next steps\b.*$", re.I | re.M)
_HEADING = re.compile(r"^#{1,}\s", re.M)
_ITEM = re.compile(r"^(\d+)[.)]\s+(.*\S)\s*$")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_DONE_STEP = re.compile(r"\((?:done|finished)\)", re.I)
_RESULT = re.compile(r"RESULT passed=(\d+) failed=(\d+) skipped=(\d+)")
_TAKEOVER = re.compile(r"\b(pick(?:s|ing)?\s+up|take(?:s|ing)?\s+over|continue|carry\s+on|resume|finish(?:ing)?|"
                       r"keep\s+(?:working|building|going))\b[^.?!]*\b(work|game|project|hand-?off)\b", re.I)


class TakeoverError(Exception):
    pass


# ---- the plan ------------------------------------------------------------------------------------------------------
def plan_steps(text: str) -> list[str]:
    """The numbered items under the plan's "Next steps" heading, each with its indented lines, minus any already marked
    (done). Unindented text after a step ends it, so notes below the list aren't read as part of the last step."""
    m = _NEXT.search(text or "")
    if not m:
        return []
    body = text[m.end():]
    end = _HEADING.search(body)
    body = body[:end.start()] if end else body
    steps: list[list[str]] = []
    current: Optional[list[str]] = None
    for line in body.splitlines():
        item = _ITEM.match(line)
        if item:
            current = [item.group(2)]
            steps.append(current)
        elif not line.strip():
            continue
        elif current is not None and line[:1] in (" ", "\t"):
            current.append(line.strip())
        else:
            current = None
    return [" ".join(s) for s in steps if not _DONE_STEP.search(s[0])]


def step_title(step: str) -> str:
    bold = _BOLD.search(step)
    title = bold.group(1) if bold else step
    title = title.strip().rstrip(":.")
    return title if len(title) <= 70 else title[:67].rstrip() + "..."


def wants_takeover(text: str, names: tuple[str, ...] = ()) -> bool:
    """True for "pick up the work", "take over the game", "keep working on Starship Outbreak" and the like."""
    text = text or ""
    if _TAKEOVER.search(text):
        return True
    low = text.lower().replace("-", " ")
    verbs = re.search(r"\b(pick\s+up|take\s+over|continue|carry\s+on|resume|finish|keep\s+(working|building|going))\b",
                      low)
    return bool(verbs) and any(n and n.lower().replace("-", " ") in low for n in names)


def said_done(answer: str) -> bool:
    lines = [ln.strip().strip("*_`#> ").rstrip(".!") for ln in (answer or "").splitlines() if ln.strip()]
    return bool(lines) and lines[-1].upper() == "STEP DONE"


def godot_dir(folder: Path) -> Optional[Path]:
    for d in (folder, folder / "game"):
        if (d / "project.godot").is_file():
            return d
    return None


def plan_path(game: Path) -> Optional[Path]:
    for d in (game, game.parent):
        if (d / PLAN_FILE).is_file():
            return d / PLAN_FILE
    return None


def find_game(games_folder: Path, text: str = "") -> Path:
    """The Godot project to take over: a folder given outright, else a game in `games_folder` named in `text` (the
    longest name wins), else the game whose hand-off plan changed last."""
    raw = (text or "").strip().strip('"')
    if raw and len(raw) < 400:
        given = godot_dir(Path(raw).expanduser())
        if given is not None:
            return given
        if "/" in raw or "\\" in raw or Path(raw).expanduser().is_absolute():
            raise TakeoverError(f"{raw} isn't a Godot game folder (no project.godot there)")
    folders = sorted(d for d in games_folder.iterdir() if d.is_dir()) if games_folder.is_dir() else []
    games = [(d, godot_dir(d)) for d in folders]
    games = [(d, g) for d, g in games if g is not None]
    low = raw.lower().replace("-", " ").replace("_", " ")
    named = [(d, g) for d, g in games if d.name.lower().replace("-", " ").replace("_", " ") in low]
    if named:
        return max(named, key=lambda dg: len(dg[0].name))[1]
    planned = [(plan_path(g), g) for _, g in games]
    planned = [(p, g) for p, g in planned if p is not None]
    if not planned:
        raise TakeoverError(f"no game in {games_folder} has a {PLAN_FILE} to take over; say which game folder")
    return max(planned, key=lambda pg: pg[0].stat().st_mtime)[1]


# ---- checking the game ---------------------------------------------------------------------------------------------
# One Godot test run at a time across Jarvis (a takeover and the game slots share the 2-core laptop).
TEST_LOCK = threading.Lock()


def run_game_tests(godot: Optional[str], game: Path, timeout: int = TEST_TIMEOUT_S) -> dict:
    """Imports the game and runs its whole test suite headless in Godot. ok needs at least one test run, none failed,
    exit code 0 and no script errors. setup is set when it can't be checked at all (no Godot)."""
    with TEST_LOCK:
        return _run_game_tests(godot, game, timeout)


def _run_game_tests(godot: Optional[str], game: Path, timeout: int) -> dict:
    from jarvis_books.studio_apps.godot import GodotControl, GodotError

    if not godot:
        return {"ok": False, "setup": True, "error": "Godot 4.8 wasn't found on this computer"}
    if not (game / TEST_RUNNER).is_file():
        return {"ok": False, "error": f"the game has no test suite yet ({TEST_RUNNER} is missing); add one"}
    ctl = GodotControl(godot, game, timeout_s=timeout)
    try:
        ctl._run(["--import"], timeout, stop=GodotControl.crashed)
        proc = ctl._run(["--fixed-fps", "60", f"res://{TEST_RUNNER}", "--", "--test", "--gsf-test",
                         "--report=res://reports/test_report.json"], timeout,
                        stop=GodotControl.crashed, quiet_s=min(TEST_QUIET_S, timeout))
    except GodotError as exc:
        return {"ok": False, "error": str(exc)}
    except Halted as exc:
        return _halted(exc)
    out = (proc.stdout or "") + (proc.stderr or "")
    errors = GodotControl._errors(out)
    failures = _failures(out)
    m = _RESULT.search(out)
    if not m:
        return {"ok": False, "exit": proc.returncode, "errors": errors,
                "error": "the test runner printed no RESULT line", "output": out[-2000:]}
    passed, failed, skipped = map(int, m.groups())
    return {"ok": passed > 0 and failed == 0 and proc.returncode == 0 and not errors, "passed": passed,
            "failed": failed, "skipped": skipped, "exit": proc.returncode, "failures": failures, "errors": errors}


def _failures(out: str) -> list[str]:
    return [ln.strip() for ln in out.splitlines() if ln.startswith("FAIL ")][:30]


def _halted(exc: Halted) -> dict:
    """Godot crashed or went quiet: the failures so far, the test it was on and the end of its output."""
    from jarvis_books.studio_apps.godot import GodotControl

    out = (exc.stdout or "") + (exc.stderr or "")
    started = [ln.strip()[4:] for ln in out.splitlines() if ln.startswith("RUN ")]
    error = exc.reason + (f" during {started[-1]}" if started else " during the tests")
    script = out.rfind("GDScript backtrace")  # the crash's own, not an earlier script error's
    tail = out[script:script + 1500] if script >= 0 else out[-1500:]
    return {"ok": False, "error": error, "failures": _failures(out), "errors": GodotControl._errors(out),
            "output": tail}


def tests_summary(r: dict) -> str:
    if "passed" in r:
        s = f"{r['passed']} passed, {r['failed']} failed, {r.get('skipped', 0)} skipped"
        if r.get("errors"):
            s += f", {len(r['errors'])} script errors"
        if r.get("exit"):
            s += f", exit code {r['exit']}"
        return s
    return r.get("error") or "the tests didn't run"


def tests_problems(r: dict) -> str:
    lines = list(r.get("failures") or []) + list(r.get("errors") or [])
    if not lines or "passed" not in r and r.get("error"):  # the error and its output first, before the 3000 cut
        lines = [r.get("error") or tests_summary(r)] + ([r["output"][-1500:]] if r.get("output") else []) + lines
    return "\n".join(str(x) for x in lines)[:3000]


# ---- git on this computer only -------------------------------------------------------------------------------------
def _too_wide(root: Path, folder: Path) -> bool:
    """A repository at the home folder or above it isn't the game's (a home-folder repository would otherwise collect
    every game's commits): the game gets its own instead."""
    try:
        home = Path.home().resolve()
        return root.resolve() != folder.resolve() and root.resolve() in (home, *home.parents)
    except (OSError, RuntimeError):
        return False


def _neighbours(parent: Path, folder: Path) -> bool:
    """Other Godot projects beside `folder` in `parent`: a repository there would roll them back with this game."""
    mine = folder.resolve()
    return any(d.resolve() != mine and (d / "project.godot").is_file() for d in parent.iterdir() if d.is_dir())


class GameGit:
    """Commits in the game's own repository; never pushes, fetches or touches remotes."""

    def __init__(self, folder: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        self.folder = Path(folder)
        self._run = run
        root = self.folder
        while not (root / ".git").exists() and root.parent != root:
            root = root.parent
        self.root = root if (root / ".git").exists() and not _too_wide(root, self.folder) else None
        plan = plan_path(self.folder)  # a hand-off plan beside the Godot folder rolls back with the game
        own = plan.parent if plan and self.root and plan.parent.resolve().is_relative_to(root.resolve()) else self.folder
        rel = own.resolve().relative_to(root.resolve()).as_posix() if self.root else "."
        self.scope = rel if rel not in ("", ".") else "."  # only the game's own files, even in a shared checkout

    @property
    def available(self) -> bool:
        return self.root is not None and shutil.which("git") is not None

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        return self._run(["git", "-C", str(self.root), "-c", f"user.name={GIT_NAME}", "-c", f"user.email={GIT_EMAIL}",
                          *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                         creationflags=flags)

    def head(self) -> str:
        if not self.available:
            return ""
        r = self._git("rev-parse", "HEAD")
        return r.stdout.strip() if r.returncode == 0 else ""

    def commit(self, message: str) -> str:
        """Commits everything changed; the new commit, or "" when nothing changed or git isn't there."""
        if not self.available:
            return ""
        self._git("add", "-A", "--", self.scope)
        if self._git("diff", "--cached", "--quiet", "--", self.scope).returncode == 0:
            return ""
        r = self._git("commit", "-q", "--no-verify", "-m", message, "--", self.scope)
        return self.head() if r.returncode == 0 else ""

    def clean(self) -> bool:
        """True when nothing in the game is left uncommitted (so going back to HEAD loses nothing)."""
        if not self.available:
            return False
        r = self._git("status", "--porcelain", "--", self.scope)
        return r.returncode == 0 and not r.stdout.strip()

    def init(self) -> bool:
        """Makes the game folder its own local repository when it isn't in one, so its changes can be undone."""
        if self.available:
            return True
        if shutil.which("git") is None:
            return False
        plan = plan_path(self.folder)  # the hand-off plan beside the Godot folder rolls back with the game
        shared = plan is None or _too_wide(plan.parent, self.folder) or _neighbours(plan.parent, self.folder)
        own = self.folder if shared else plan.parent
        if self._run(["git", "init", "-q", str(own)], capture_output=True, text=True, timeout=120).returncode:
            return False
        self.root, self.scope = own, "."
        return True

    def tag(self, name: str, commit: str) -> bool:
        """A local tag (never pushed), moved if it already exists."""
        if not self.available or not commit:
            return False
        return self._git("tag", "-f", name, commit).returncode == 0

    def undo_to(self, commit: str) -> bool:
        """Throws away everything changed since `commit` (only ever a commit this job made or started from)."""
        if not self.available or not commit:
            return False
        if self._git("restore", f"--source={commit}", "--staged", "--worktree", "--", self.scope).returncode:
            return False  # e.g. a commit from another repository: cleaning would delete the game's untracked files
        return self._git("clean", "-q", "-fd", "--", self.scope).returncode == 0


# ---- saved progress ------------------------------------------------------------------------------------------------
class TakeoverStore:
    """One JSON file per game in Jarvis's folder, written atomically after every turn."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._lock = threading.Lock()

    def _file(self, game: Path) -> Path:
        slug = re.sub(r"[^a-z0-9]+", "-", str(Path(game).resolve()).lower()).strip("-")[-90:] or "game"
        return self.folder / f"{slug}.json"

    def load(self, game: Path) -> Optional[dict]:
        f = self._file(game)
        try:
            return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
        except (OSError, ValueError):
            return None

    def save(self, state: dict) -> None:
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            state["updated"] = time.time()
            f = self._file(Path(state["game"]))
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
            tmp.replace(f)

    def unfinished(self) -> list[dict]:
        out = []
        for f in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            try:
                state = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if state.get("phase") in ("steps", "refine") and Path(state.get("game", "")).is_dir():
                out.append(state)
        return out


def new_state(game: Path, steps: list[str], refine_rounds: int = REFINE_ROUNDS) -> dict:
    return {"game": str(Path(game).resolve()), "name": game_name(game), "phase": "steps" if steps else "refine",
            "steps": [{"text": s, "title": step_title(s), "done": False, "turns": 0} for s in steps],
            "refine_rounds": max(0, int(refine_rounds)), "refined": 0, "undone": 0, "turns": 0,
            "last_tests": None, "last_problems": "", "round_base": "", "round_fixes": 0, "round_started": False,
            "started": time.time(), "updated": time.time()}


def game_name(game: Path) -> str:
    game = Path(game)
    return (game.parent.name if game.name == "game" else game.name) or "the game"


# ---- what Zubzero is told ------------------------------------------------------------------------------------------
RULES = ("Justin's rules: real, finished, production-quality code with real tests that prove it works (no "
         "placeholders, stubs or skipped tests); keep every existing test passing; original names, story and art only "
         "(nothing copied from Star Trek, Call of Duty or any other game); save everything in the game folder; never "
         "push to GitHub; every game plays with Justin's Xbox controller (an Xbox-licensed REMATCH Advanced, standard Xbox "
         "layout): every action has a controller button or stick next to its key, every menu works with the "
         "controller alone, and tests cover the controller inputs. Menus, HUDs and settings: reuse finished ones from "
         "Jarvis's Menu & Interface Studio (menu_finished, menu_install) or make them there (menu_create, menu_check), "
         "so every finished menu is kept for later games. Before writing a system, scene or story from scratch, look in "
         "Jarvis's component catalog (component_search, component_plan) for tested parts from earlier games to reuse "
         "or combine (component_combine, component_use); never copy a part whose licence isn't releasable into a "
         "game for sale. Assets: you (thinking with Ergo) write a detailed "
         "description of each asset (what it is, shape, materials, colours, wear, scale in metres), then make it with Jarvis's free tools image_make, "
         "asset_make, model_from_image and terrain_make with game set to {game}, put it in the game, and check every "
         "model with horde3d_check and the game's tests.")
WORK = ("You are taking over the game {name} in {game} (Godot 4.8, GDScript). Read {plan} first: it says what already "
        "works, how to run the tests and the steps in order, and points to the design documents. Read those too.\n\n"
        "Do step {n} of {total} now:\n{step}\n\n" + RULES + "\n\nThis step can take many turns: do as much as you can "
        "now and Jarvis will ask you to continue; after each turn Jarvis runs the game's whole test suite itself. When "
        "the whole step is finished and every test passes, update {plan} (mark the step \"(done)\" and say what you "
        "built and where), then end your answer with the line STEP DONE. Never write STEP DONE before that.")
CONTINUE = ("Keep going with step {n} of {total} of {name}: {title}. Jarvis ran the tests after your last turn: "
            "{summary}. Carry on where you stopped. End your answer with the line STEP DONE only when the whole step "
            "is finished, {plan} is updated and every test passes.")
FIX = ("Jarvis ran {name}'s whole test suite after your last turn and it didn't pass ({summary}):\n{problems}\n\n"
       "Find the cause and fix it, in the code or in a test that is wrong, never by deleting or skipping a test. Run "
       "the tests again, then carry on with {task}.")
SAME = ("\nThis is the same failure as last time, so the last fix didn't work: find the real cause and try something "
        "different.")
REFINE = ("Every step of {name}'s plan is done and its tests pass. Refinement round {r} of {total}: play the game "
          "with its automatic play-test, review the code, the art and the design documents, and pick the one "
          "improvement that makes the game best for players (feel, difficulty balance, speed on Justin's laptop with "
          "no graphics card, clearer HUD, bugs, more detailed original art, missing polish). Make it with tests, keep "
          "every test passing, and add a line about it to {plan}. " + RULES + "\nSay in a few sentences what you "
          "changed and why.")


class GameTakeover:
    """Runs one game's takeover as a Jarvis job: `run(game, progress, cancel)`."""

    def __init__(self, openclaw, store: TakeoverStore, tests: Callable[[Path], dict],
                 notify: Optional[Callable[[str], object]] = None, git: Callable[[Path], GameGit] = GameGit,
                 refine_fixes: int = REFINE_FIXES, retry_first_s: float = RETRY_FIRST_S,
                 retry_most_s: float = RETRY_MOST_S):
        self.openclaw = openclaw
        self.store = store
        self.tests = tests
        self.notify = notify
        self.git = git
        self.refine_fixes = refine_fixes
        self.retry_first_s = retry_first_s
        self.retry_most_s = retry_most_s

    # ---- starting
    def prepare(self, game: Path, refine_rounds: int = REFINE_ROUNDS) -> dict:
        """The saved progress for `game` when it is unfinished, else a fresh start from its plan."""
        game = Path(game).resolve()
        state = self.store.load(game)
        if state and state.get("phase") in ("steps", "refine"):
            return state
        plan = plan_path(game)
        if plan is None:
            raise TakeoverError(f"{game} has no {PLAN_FILE} saying what to do next")
        steps = plan_steps(plan.read_text(encoding="utf-8", errors="replace"))
        state = new_state(game, steps, refine_rounds)
        self.store.save(state)
        return state

    # ---- the job
    def run(self, game: Path, progress: Callable, cancel: threading.Event,
            closing: Callable[[], bool] = lambda: False) -> dict:
        state = self.prepare(game)
        game = Path(state["game"])
        plan = plan_path(game)
        git = self.git(game)
        if not git.available and git.init():  # a new repository of the game's own: older checkpoints aren't in it
            state["round_base"] = ""
            self.store.save(state)
        try:
            with cancelling(cancel):
                while state["phase"] in ("steps", "refine"):
                    self._steps(state, game, plan, progress, cancel)
                    self._refine(state, game, plan, progress, cancel)
                    if state["phase"] == "refine":
                        break
        except Cancelled:
            if not closing():  # Jarvis closing isn't Justin stopping it: it carries on at the next start
                state["phase"] = "cancelled"
                self.store.save(state)
                self.git(game).commit(f"{STUDIO}: work saved when the takeover was stopped")
            raise
        state["phase"] = "finished"
        self.store.save(state)
        done = len(state["steps"])
        msg = (f"{STUDIO} finished '{state['name']}': all {done} steps are done, {state['refined']} refinement rounds "
               f"({state['undone']} undone because they broke tests). Tests: {tests_summary(state['last_tests'] or {})}.")
        self._say(msg)
        return {"ok": True, "game": str(game), "steps": done, "refined": state["refined"], "undone": state["undone"],
                "turns": state["turns"], "tests": state["last_tests"], "say": msg}

    def _steps(self, state: dict, game: Path, plan: Optional[Path], progress: Callable,
               cancel: threading.Event) -> None:
        while state["phase"] == "steps":
            self._new_steps(state, plan)
            total = len(state["steps"])
            todo = [i for i, s in enumerate(state["steps"]) if not s["done"]]
            if not todo:
                state["phase"] = "refine"
                self.store.save(state)
                self._say(f"{STUDIO} finished every step of '{state['name']}' and all its tests pass "
                          f"({tests_summary(state['last_tests'] or {})}). Refining it now.")
                return
            i = todo[0]
            step = state["steps"][i]
            n = i + 1
            step["turns"] += 1
            state["turns"] += 1
            self.store.save(state)  # a restart mid-turn carries on with "keep going", not a fresh start
            progress(i / max(total, 1), f"step {n}/{total}: {step['title']} (turn {step['turns']})")
            fmt = dict(name=state["name"], game=str(game), plan=plan.name if plan else PLAN_FILE, n=n, total=total,
                       step=step["text"], title=step["title"], summary=tests_summary(state["last_tests"] or {}))
            prompt = self._fix_prompt(state, fmt, f"step {n} ({step['title']})") or \
                (WORK if step["turns"] == 1 else CONTINUE).format(**fmt)
            answer = self._ask(prompt, state, cancel)
            result = self._test(state, game, cancel)
            if result["ok"] and said_done(answer):
                step["done"] = True
                commit = self.git(game).commit(f"{STUDIO}: step {n} of {total} done - {step['title']}")
                self.store.save(state)
                self._say(f"{STUDIO} finished step {n} of {total} of '{state['name']}': {step['title']} "
                          f"({tests_summary(result)}{', saved as ' + commit[:8] if commit else ''}).\n\n"
                          f"{answer[:SAY_CHARS]}")
                continue
            self.store.save(state)
            if step["turns"] % STILL_WORKING_EVERY == 0:
                self._say(f"'{state['name']}' step {n} of {total} ({step['title']}): turn {step['turns']}, tests "
                          f"{tests_summary(result)}. {STUDIO} keeps going until it's done; cancel the job to stop it.")

    def _refine(self, state: dict, game: Path, plan: Optional[Path], progress: Callable,
                cancel: threading.Event) -> None:
        git = self.git(game)
        while state["phase"] == "refine" and state["refined"] < state["refine_rounds"]:
            if not state["round_started"] and self._new_steps(state, plan):
                state["phase"] = "steps"  # steps added to the plan come before more refining
                self.store.save(state)
                return
            r, total = state["refined"] + 1, state["refine_rounds"]
            progress(state["refined"] / max(total, 1), f"refining round {r}/{total}")
            fmt = dict(name=state["name"], game=str(game), plan=plan.name if plan else PLAN_FILE, r=r, total=total,
                       summary=tests_summary(state["last_tests"] or {}))
            if not state["round_started"]:
                git.commit(f"{STUDIO}: work before refinement round {r}")
                base = git.head() if git.clean() else ""  # not saved: never undo back past it
                state.update(round_base=base, round_fixes=0, round_started=True, last_problems="")
                state["turns"] += 1
                self.store.save(state)
                answer = self._ask(REFINE.format(**fmt), state, cancel)
                result = self._test(state, game, cancel)
            else:  # carrying on after a restart: the interrupted turn is asked again
                state["turns"] += 1
                self.store.save(state)
                prompt = self._fix_prompt(state, fmt, f"refinement round {r}") or REFINE.format(**fmt)
                answer = self._ask(prompt, state, cancel)
                result = self._test(state, game, cancel)
            kept = True
            while not result["ok"]:
                if git.available and state["round_base"] and state["round_fixes"] >= self.refine_fixes:
                    git.undo_to(state["round_base"])
                    state["undone"] += 1
                    kept = False
                    result = self._test(state, game, cancel)
                    if not result["ok"]:  # the game failed before this round too: fix it, never leave it broken
                        state["round_base"] = ""
                        continue
                    break
                state["round_fixes"] += 1
                state["turns"] += 1
                self.store.save(state)
                answer = self._ask(self._fix_prompt(state, fmt, f"refinement round {r}"), state, cancel)
                result = self._test(state, game, cancel)
            commit = git.commit(f"{STUDIO}: refinement round {r} of {total}") if kept else ""
            state["refined"] += 1
            state.update(round_started=False, round_base="", round_fixes=0)
            self.store.save(state)
            if kept:
                self._say(f"'{state['name']}' refinement {r} of {total} kept ({tests_summary(result)}"
                          f"{', saved as ' + commit[:8] if commit else ''}).\n\n{answer[:SAY_CHARS]}")
            else:
                self._say(f"'{state['name']}' refinement {r} of {total} broke tests {self.refine_fixes} fixes in a "
                          "row, so it was undone and the game is back to where it was.")

    # ---- helpers
    def _new_steps(self, state: dict, plan: Optional[Path]) -> int:
        """Steps Justin adds to the plan while the takeover runs join the end of the list (matched by title, so a step
        Zubzero reworded or marked done isn't added twice)."""
        if plan is None or not plan.is_file():
            return 0
        try:
            steps = plan_steps(plan.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return 0
        known = {s["title"].lower() for s in state["steps"]}
        added = [s for s in steps if step_title(s).lower() not in known]
        for text in added:
            state["steps"].append({"text": text, "title": step_title(text), "done": False, "turns": 0})
            known.add(step_title(text).lower())
        if added:
            self.store.save(state)
            self._say(f"{STUDIO} found {len(added)} new step{'s' if len(added) > 1 else ''} in '{state['name']}''s "
                      f"plan and added {'them' if len(added) > 1 else 'it'} to the end: "
                      + "; ".join(step_title(t) for t in added) + ".")
        return len(added)

    def _fix_prompt(self, state: dict, fmt: dict, task: str) -> str:
        last = state.get("last_tests")
        if not last or last.get("ok"):
            return ""
        problems = tests_problems(last)
        prompt = FIX.format(name=fmt["name"], summary=tests_summary(last), problems=problems, task=task)
        if problems == state.get("last_problems"):
            prompt += SAME
        state["last_problems"] = problems
        return prompt

    def _ask(self, prompt: str, state: dict, cancel: threading.Event) -> str:
        """One Zubzero turn. Ergo or the gateway being down is waited out (doubling to 15 minutes), never the end."""
        wait, told = self.retry_first_s, False
        session = "takeover-" + re.sub(r"[^a-z0-9]+", "-", state["name"].lower()).strip("-")
        while True:
            if cancel.is_set():
                raise Cancelled("stopped")
            try:
                return self.openclaw.ask(prompt, session) or ""
            except OpenClawError as exc:
                if not told:
                    self._say(f"'{state['name']}': {STUDIO} couldn't answer ({exc}). It tries again by itself until "
                              "it can; cancel the job to stop it.")
                    told = True
                if cancel.wait(wait):
                    raise Cancelled("stopped")
                wait = min(wait * 2, self.retry_most_s)

    def _test(self, state: dict, game: Path, cancel: threading.Event) -> dict:
        if cancel.is_set():
            raise Cancelled("stopped")
        result = self.tests(game)
        if result.get("setup"):
            raise TakeoverError(f"Jarvis can't run {state['name']}'s tests: {result.get('error')}. The work so far is "
                                "saved; start the takeover again once that's fixed.")
        state["last_tests"] = {k: result.get(k) for k in ("ok", "passed", "failed", "skipped", "exit", "failures",
                                                          "errors", "error", "output") if k in result}
        return result

    def _say(self, text: str) -> None:
        if self.notify is not None:
            try:
                self.notify(text)
            except Exception:  # noqa: BLE001 - a lost Telegram message never stops the game
                pass
