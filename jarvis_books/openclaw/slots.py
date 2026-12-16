"""Five game slots: each holds one game, and Zubzero Studio keeps improving every assigned game, one visit at a time,
for as long as Jarvis runs (only Justin cancelling the job or pausing a slot stops it).

A visit is one piece of work on one slot's game: the next task Justin or Zubzero queued for it, or else the next of
the five kinds of work (world, assets, gameplay, quality, builds) in turn. Jarvis runs the game's own test suite after
Zubzero's turn and gives it a few fix turns; a change is kept (committed locally, next development version) only when
every test passes, otherwise the game goes back to how it was before the visit and the task stays first in line with
the failure, so the next visit tries again (no limit, and the game is never left broken). The slots share the asset
repository: Zubzero reuses what fits and asks the asset factory for what's missing, and the factory fills one request
between visits. The stable version only moves when Justin says so (`promote`). Nothing is ever pushed to GitHub.

The laptop has 2 cores and no graphics card, so the five slots take turns: one visit, and one Godot test run across
all of Jarvis (takeover.run_game_tests holds a lock), at a time."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.openclaw.manager import OpenClawError
from jarvis_books.openclaw.takeover import (GameGit, RULES, game_name, godot_dir, tests_problems, tests_summary)
from jarvis_books.writer.pipeline import Cancelled

SLOTS = 5
SLOT_FIXES = 3  # fix turns in one visit before the visit's changes are undone (the task stays first in line)
IDLE_S = 60.0
RETRY_FIRST_S = 60.0
RETRY_MOST_S = 900.0
TELL_EVERY = 5  # a slot that keeps failing tells Justin every 5 failed visits
KEEP_BUILDS = 30
KEEP_HISTORY = 40
SAY_CHARS = 500
FIRST_VERSION = "0.1.0"
FOCUS = (
    ("world", "world expansion",
     "Build out the game's world: new or bigger rooms, corridors and areas connected to the ones already there, with "
     "their navigation, lighting and spawn points."),
    ("assets", "assets and looks",
     "Improve how the game looks: find the placeholder or plain models, pictures and materials, search the asset "
     "repository first (asset_repo_search), use what fits (asset_repo_use with game set to the game), and ask the "
     "asset factory for anything missing (asset_repo_request with a detailed description: shape, materials, colours, "
     "wear, size in metres)."),
    ("gameplay", "gameplay and systems",
     "Add or deepen one gameplay system the design documents ask for and the game doesn't have yet (enemies, weapons, "
     "missions, rewards, progression), with tests."),
    ("quality", "bugs and speed",
     "Find and fix bugs and slow spots: play the game with its automatic play-test, read errors and warnings, make it "
     "run smoothly on Justin's laptop (2 cores, no graphics card, GL Compatibility), and add tests for what you fix."),
    ("builds", "build and release readiness",
     "Get the game ready to ship: settings, menus, saving, the Windows export preset, version text and a short "
     "changelog in the game folder; check the asset licences listed in assets/library/library.json."),
)
VISIT = ("You are working on the game {name} in {game} (Godot 4.8, GDScript) in Jarvis's game slot {n}. Read its "
         "hand-off notes and design documents if it has them.\n\nThis visit: {task}\n\n" + RULES + "\n\nDo one real, "
         "finished piece of this now. Jarvis runs the game's whole test suite after your turn; your change is kept "
         "only if every test passes. End with a few sentences saying what you changed.")
FIX = ("Jarvis ran {name}'s whole test suite after your turn and it didn't pass ({summary}):\n{problems}\n\nFind the "
       "cause and fix it, in the code or in a test that is wrong, never by deleting or skipping a test.")
AGAIN = ("\n\nThe last visit tried this and the tests failed, so its changes were undone: {problems}\nFind the real "
         "cause and try a different way.")
REPAIR = "Repair the game: its tests fail even without new changes ({summary}). Make every test pass again."


class SlotError(Exception):
    pass


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "game"


def next_version(version: str) -> str:
    a, b, c = (int(x) for x in version.split("."))
    return f"{a}.{b}.{c + 1}"


def empty_slot(n: int) -> dict:
    return {"n": n, "game": "", "name": "", "paused": False, "queue": [], "focus": 0, "visits": 0, "turns": 0,
            "failed_visits": 0, "last_tests": None, "last_problems": "", "version": FIRST_VERSION, "builds": [],
            "stable": None, "history": [], "assigned": 0.0, "waiting_for": ""}


_SHARED: dict[str, "GameSlots"] = {}
_SHARED_LOCK = threading.Lock()


class GameSlots:
    """The five slots, their queues and history, saved atomically in `JarvisBooks\\game_slots\\slots.json`."""

    @classmethod
    def shared(cls, folder: Path) -> "GameSlots":
        """One GameSlots per folder in this Jarvis, so the chat, the War Room and the running job see one state."""
        key = str(Path(folder).resolve())
        with _SHARED_LOCK:
            if key not in _SHARED:
                _SHARED[key] = cls(Path(folder))
            return _SHARED[key]

    def __init__(self, folder: Path, clock: Callable[[], float] = time.time):
        self.folder = Path(folder)
        self.path = self.folder / "slots.json"
        self.clock = clock
        self._lock = threading.RLock()
        self.data = self._load()

    def _load(self) -> dict:
        data = {}
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError:
                self.path.replace(self.path.with_suffix(f".bad-{int(time.time())}.json"))
        slots = {s.get("n"): s for s in data.get("slots", []) if isinstance(s, dict)}
        data["slots"] = [{**empty_slot(n), **slots.get(n, {})} for n in range(1, SLOTS + 1)]
        data.setdefault("waiting", [])
        data.setdefault("released", [])
        data.setdefault("running", False)
        return data

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def _slot(self, n) -> dict:
        try:
            n = int(n)
        except (TypeError, ValueError):
            raise SlotError("slot is a number from 1 to 5") from None
        if not 1 <= n <= SLOTS:
            raise SlotError("slot is a number from 1 to 5")
        return self.data["slots"][n - 1]

    def _taken(self, n) -> dict:
        slot = self._slot(n)
        if not slot["game"]:
            raise SlotError(f"slot {slot['n']} has no game")
        return slot

    # ---- reading
    def get(self, n) -> dict:
        with self._lock:
            return copy.deepcopy(self._slot(n))

    def active(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(s) for s in self.data["slots"] if s["game"] and not s["paused"]]

    @property
    def running(self) -> bool:
        return bool(self.data.get("running"))

    def set_running(self, on: bool) -> None:
        with self._lock:
            self.data["running"] = bool(on)
            self._save()

    def status(self) -> dict:
        with self._lock:
            slots = []
            for s in self.data["slots"]:
                if not s["game"]:
                    slots.append({"slot": s["n"], "game": None})
                    continue
                slots.append({"slot": s["n"], "game": s["name"], "folder": s["game"], "paused": s["paused"],
                              "waiting_for": s["waiting_for"], "version": s["version"],
                              "stable": s["stable"]["version"] if s["stable"] else None, "visits": s["visits"],
                              "queued_tasks": [t["text"] for t in s["queue"]][:10],
                              "next_focus": FOCUS[s["focus"] % len(FOCUS)][1],
                              "last_tests": tests_summary(s["last_tests"]) if s["last_tests"] else "not run yet",
                              "failed_visits_in_a_row": s["failed_visits"],
                              "last": s["history"][-1] if s["history"] else None})
            return {"slots": slots, "waiting_games": [game_name(Path(g)) for g in self.data["waiting"]],
                    "running": self.running}

    def find(self, game: Path) -> Optional[int]:
        key = str(Path(game).resolve())
        with self._lock:
            return next((s["n"] for s in self.data["slots"] if s["game"] == key), None)

    # ---- changing
    def assign(self, game: Path, n: Optional[int] = None) -> dict:
        """Puts a game in slot n (or the first free one); with every slot full it waits in line for one."""
        project = godot_dir(Path(game))
        if project is None:
            raise SlotError(f"{game} isn't a Godot game folder (no project.godot)")
        key = str(project.resolve())
        with self._lock:
            already = self.find(project)
            if already:
                return {"slot": already, "game": game_name(project), "already": True}
            if n not in (None, "", 0):
                slot = self._slot(n)
                if slot["game"]:
                    raise SlotError(f"slot {slot['n']} already has {slot['name']}; release it first")
            else:
                slot = next((s for s in self.data["slots"] if not s["game"]), None)
                if slot is None:
                    if key not in self.data["waiting"]:
                        self.data["waiting"].append(key)
                        self._save()
                    return {"waiting": True, "game": game_name(project),
                            "place": self.data["waiting"].index(key) + 1}
            old = next((r for r in reversed(self.data["released"]) if r["game"] == key), None)
            fresh = empty_slot(slot["n"])
            if old:  # a game coming back keeps its versions, builds and history
                fresh.update({k: old[k] for k in ("version", "builds", "stable", "history", "visits", "turns")
                              if k in old})
            fresh.update(game=key, name=game_name(project), assigned=self.clock())
            self.data["slots"][slot["n"] - 1] = fresh
            if key in self.data["waiting"]:
                self.data["waiting"].remove(key)
            self._save()
            return {"slot": slot["n"], "game": fresh["name"]}

    def release(self, n) -> dict:
        """Empties the slot (its history is kept for when the game comes back); the next waiting game takes it."""
        with self._lock:
            slot = self._taken(n)
            kept = {k: copy.deepcopy(slot[k]) for k in ("game", "name", "version", "builds", "stable", "history",
                                                         "visits", "turns", "queue")}
            kept["released"] = self.clock()
            self.data["released"] = [r for r in self.data["released"] if r["game"] != slot["game"]][-19:] + [kept]
            self.data["slots"][slot["n"] - 1] = empty_slot(slot["n"])
            self._save()
            out = {"released": slot["name"], "slot": slot["n"]}
            while self.data["waiting"]:
                nxt = self.data["waiting"][0]
                try:
                    out["next"] = self.assign(Path(nxt), slot["n"])
                    break
                except SlotError:
                    self.data["waiting"].pop(0)
                    self._save()
            return out

    def pause(self, n, paused: bool = True) -> dict:
        with self._lock:
            slot = self._taken(n)
            slot["paused"] = bool(paused)
            self._save()
            return {"slot": slot["n"], "game": slot["name"], "paused": slot["paused"]}

    def add_task(self, n, text: str, first: bool = False) -> dict:
        text = (text or "").strip()
        if not text:
            raise SlotError("say what the slot should do")
        with self._lock:
            slot = self._taken(n)
            task = {"text": text[:2000], "added": self.clock()}
            slot["queue"].insert(0, task) if first else slot["queue"].append(task)
            self._save()
            return {"slot": slot["n"], "game": slot["name"], "queued": len(slot["queue"]),
                    "place": 1 if first else len(slot["queue"])}

    def promote(self, n, git: Callable[[Path], GameGit] = GameGit) -> dict:
        """Makes the latest development version that passed every test the stable one (a local git tag too)."""
        with self._lock:
            slot = self._taken(n)
            build = next((b for b in reversed(slot["builds"]) if b.get("ok")), None)
            if build is None:
                raise SlotError(f"{slot['name']} has no development version that passed its tests yet")
            tagged = git(Path(slot["game"])).tag(f"stable-{build['version']}", build["commit"])
            slot["stable"] = {"version": build["version"], "commit": build["commit"], "time": self.clock(),
                              "tagged": tagged}
            self._save()
            return {"slot": slot["n"], "game": slot["name"], "stable": build["version"], "tagged": tagged}

    def update(self, n: int, game: str, change: Callable[[dict], None]) -> bool:
        """Applies `change` to the slot if it still holds `game` (it may have been released meanwhile)."""
        with self._lock:
            slot = self._slot(n)
            if slot["game"] != game:
                return False
            change(slot)
            self._save()
            return True


class SlotRunner:
    """The never-ending job: visits every unpaused slot in turn and fills asset requests in between."""

    def __init__(self, slots: GameSlots, openclaw, tests: Callable[[Path], dict],
                 notify: Optional[Callable[[str], object]] = None, git: Callable[[Path], GameGit] = GameGit,
                 factory=None, busy: Callable[[Path], str] = lambda game: "", fixes: int = SLOT_FIXES,
                 idle_s: float = IDLE_S, retry_first_s: float = RETRY_FIRST_S, retry_most_s: float = RETRY_MOST_S,
                 clock: Callable[[], float] = time.time):
        self.slots, self.openclaw, self.tests, self.notify = slots, openclaw, tests, notify
        self.git, self.factory, self.busy, self.fixes = git, factory, busy, fixes
        self.idle_s, self.retry_first_s, self.retry_most_s, self.clock = idle_s, retry_first_s, retry_most_s, clock

    def run(self, progress: Callable, cancel: threading.Event, closing: Callable[[], bool] = lambda: False) -> dict:
        self.slots.set_running(True)
        visits = 0
        try:
            while True:
                self._check(cancel)
                worked = False
                for slot in self.slots.active():
                    self._check(cancel)
                    why = self.busy(Path(slot["game"]))
                    self.slots.update(slot["n"], slot["game"], lambda s: s.update(waiting_for=why))
                    if why:
                        continue
                    progress(0.5, f"slot {slot['n']}: {slot['name']} (visit {slot['visits'] + 1})")
                    self.visit(slot["n"], cancel)
                    visits += 1
                    worked = True
                    self._factory(progress, cancel)
                if not worked and not self._factory(progress, cancel):
                    progress(0.0, "waiting for a game in a slot" if not self.slots.active() else "slots are waiting")
                    if cancel.wait(self.idle_s):
                        self._check(cancel)
        except Cancelled:
            if not closing():  # Justin stopped it; Jarvis closing isn't that, so it starts again next time
                self.slots.set_running(False)
            raise

    def _check(self, cancel: threading.Event) -> None:
        if cancel.is_set():
            raise Cancelled("stopped")

    def _factory(self, progress: Callable, cancel: threading.Event) -> bool:
        if self.factory is None:
            return False
        self._check(cancel)
        if not self.factory.waiting():
            return False
        progress(0.5, "asset factory: filling a request")
        done = self.factory.tick()
        return bool(done) and not done.get("waiting")

    # ---- one visit
    def visit(self, n: int, cancel: threading.Event) -> dict:
        slot = self.slots.get(n)
        if not slot["game"] or slot["paused"]:  # released or paused since the round started
            return {"result": "skipped"}
        key, game = slot["game"], Path(slot["game"])
        git = self.git(game)
        git.init()
        git.commit(f"{STUDIO} slot {n}: work saved before a visit")
        base = git.head() if git.clean() else ""
        try:
            return self._work(n, key, game, slot, git, base, cancel)
        except Cancelled:
            if base:  # stopped mid-visit: untested changes never become the next visit's starting point
                git.undo_to(base)
            raise

    def _work(self, n: int, key: str, game: Path, slot: dict, git: GameGit, base: str,
              cancel: threading.Event) -> dict:
        queued = bool(slot["queue"])
        focus = FOCUS[slot["focus"] % len(FOCUS)]
        task = slot["queue"][0]["text"] if queued else focus[2]
        title = (task if queued else focus[1])[:100]
        prompt = VISIT.format(name=slot["name"], game=key, n=n, task=task)
        if queued and slot["last_problems"] and slot["history"] and slot["history"][-1].get("task") == title:
            prompt += AGAIN.format(problems=slot["last_problems"][:1500])
        session = f"slot-{n}-{slug(slot['name'])}"
        self.slots.update(n, key, lambda s: s.update(turns=s["turns"] + 1, visits=s["visits"] + 1))
        answer = self._ask(prompt, session, slot["name"], cancel)
        result = self._test(game, cancel)
        fixes = 0
        while not result["ok"] and fixes < self.fixes:
            fixes += 1
            self.slots.update(n, key, lambda s: s.update(turns=s["turns"] + 1))
            answer = self._ask(FIX.format(name=slot["name"], summary=tests_summary(result),
                                          problems=tests_problems(result)), session, slot["name"], cancel)
            result = self._test(game, cancel)
        last = {k: result.get(k) for k in ("ok", "passed", "failed", "skipped", "exit", "failures", "errors", "error")
                if k in result}
        if result["ok"]:
            commit = git.commit(f"{STUDIO} slot {n}: {title}")
            return self._kept(n, key, slot, title, queued, commit, last, answer)
        undone = git.undo_to(base) if base else False
        broken_before = False
        if undone:
            again = self._test(game, cancel)
            broken_before = not again["ok"]
            if broken_before:
                last = {k: again.get(k) for k in last}
        return self._failed(n, key, slot, title, queued, undone, broken_before, last, tests_problems(result))

    def _kept(self, n, key, slot, title, queued, commit, last, answer) -> dict:
        record = {"time": self.clock(), "task": title, "result": "kept", "commit": commit, "tests": tests_summary(last)}

        def change(s):
            if queued and s["queue"]:
                s["queue"].pop(0)
            if not queued:
                s["focus"] = (s["focus"] + 1) % len(FOCUS)
            if commit:
                s["version"] = next_version(s["version"])
                s["builds"] = (s["builds"] + [{"version": s["version"], "commit": commit, "ok": True,
                                               "tests": tests_summary(last), "time": self.clock(),
                                               "channel": "development", "change": title}])[-KEEP_BUILDS:]
                record["version"] = s["version"]
            s.update(last_tests=last, last_problems="", failed_visits=0)
            s["history"] = (s["history"] + [record])[-KEEP_HISTORY:]
        self.slots.update(n, key, change)
        if queued or commit:
            self._say(f"Slot {n} ({slot['name']}): {title} - kept ({tests_summary(last)}"
                      f"{', development version ' + record['version'] if 'version' in record else ''}).\n\n"
                      f"{(answer or '')[:SAY_CHARS]}")
        return record

    def _failed(self, n, key, slot, title, queued, undone, broken_before, last, problems) -> dict:
        record = {"time": self.clock(), "task": title, "result": "undone" if undone else "failed",
                  "tests": tests_summary(last)}
        failed = slot["failed_visits"] + 1

        def change(s):
            if broken_before or not undone:
                repair = REPAIR.format(summary=tests_summary(last))
                if not (s["queue"] and s["queue"][0]["text"].startswith("Repair the game")):
                    s["queue"].insert(0, {"text": repair, "added": self.clock()})
            elif not queued:
                s["focus"] = (s["focus"] + 1) % len(FOCUS)
            s.update(last_tests=last, last_problems=problems, failed_visits=failed)
            s["history"] = (s["history"] + [record])[-KEEP_HISTORY:]
        self.slots.update(n, key, change)
        if failed % TELL_EVERY == 0:
            self._say(f"Slot {n} ({slot['name']}): {failed} visits in a row couldn't make the tests pass "
                      f"(last: {title}; {tests_summary(last)}). {'Each was undone, so the game still works. ' if undone and not broken_before else ''}"
                      f"{STUDIO} keeps trying; pause the slot to stop it.")
        return record

    def _ask(self, prompt: str, session: str, name: str, cancel: threading.Event) -> str:
        wait, told = self.retry_first_s, False
        while True:
            self._check(cancel)
            try:
                return self.openclaw.ask(prompt, session) or ""
            except OpenClawError as exc:
                if not told:
                    self._say(f"Game slots: {STUDIO} couldn't answer for {name} ({exc}). It tries again by itself.")
                    told = True
                if cancel.wait(wait):
                    raise Cancelled("stopped")
                wait = min(wait * 2, self.retry_most_s)

    def _test(self, game: Path, cancel: threading.Event) -> dict:
        self._check(cancel)
        result = self.tests(game)
        if result.get("setup"):
            raise SlotError(f"Jarvis can't run the games' tests: {result.get('error')}")
        return result

    def _say(self, text: str) -> None:
        if self.notify is not None:
            try:
                self.notify(text)
            except Exception:  # noqa: BLE001 - a lost Telegram message never stops the slots
                pass
