"""Jarvis's InsanePrime tools: make and open game workspaces, open and run them in Godot 4.8, open their art in
Blender, Krita and Material Maker, shape the design by talking (reviewed changes), keep the game's task list, and
teach how game making and each tool works. Mixed into the ToolBox; the work is in jarvis_books.insaneprime."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from jarvis_books.insaneprime import drafts, plan, work
from jarvis_books.insaneprime.workspace import InsanePrimeError, StudioHub
from jarvis_books.studio_apps.locate import APPS

S = {"type": "STRING"}
GAME = {"type": "STRING", "description": "the game's name or folder; leave out for the most recent game"}
APP = {"type": "STRING", "description": "godot, blender, krita or material_maker"}
ITEM = {"type": "STRING", "description": "the work item's id from insaneprime_queue; leave out for the one being worked on"}
LIST = {"type": "ARRAY", "items": {"type": "STRING"}}
GUIDE = Path(__file__).resolve().parent.parent / "insaneprime" / "guides" / "game_making.md"


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


INSANEPRIME_DECLARATIONS = [
    _decl("insaneprime_new", "Make a new InsanePrime 3D game: a game folder with a design brief from the author's idea, art "
          "folders for Blender, Krita and Material Maker, a task list and a Godot 4.8 starter project (a player you "
          "walk with WASD on a floor). folder is where to put it; leave it out for the usual games folder.",
          {"name": S, "idea": S, "folder": S}, ["name"]),
    _decl("insaneprime_open", "Open an existing InsanePrime game folder and add it to the recent games.", {"folder": S},
          ["folder"]),
    _decl("insaneprime_list", "The recent InsanePrime games, and which apps (Godot 4.8, Blender, Krita, Material Maker) "
          "are set up."),
    _decl("insaneprime_status", "What's in an InsanePrime game: its files, open changes waiting for a yes, tasks, whether "
          "it's running, and recent activity.", {"game": GAME}),
    _decl("insaneprime_open_godot", "Open an InsanePrime game in the Godot 4.8 editor.", {"game": GAME}),
    _decl("insaneprime_run", "Run an InsanePrime game in Godot 4.8 (a game window opens). Its output is kept for insaneprime_output.",
          {"game": GAME}),
    _decl("insaneprime_output", "What the last run of an InsanePrime game printed, and whether it's still running.",
          {"game": GAME}),
    _decl("insaneprime_check", "Check an InsanePrime game without a window: Godot imports it and loads the main scene, and "
          "lists script errors.", {"game": GAME}),
    _decl("insaneprime_open_art", "Open an InsanePrime game's art: an app in the game's source folder for it, or a file "
          "(path inside the game, like assets/source/blender/hero.blend) in the right app.",
          {"game": GAME, "app": APP, "file": S}),
    _decl("insaneprime_propose_change", "Write a change to one of the game's text files (design/brief.md, design/story.md, "
          "design/characters/<name>.md, notes, game/scripts/*.gd). content is the whole new file. Nothing is saved: "
          "it returns a diff to show the author. Use this when the author describes what the game should be.",
          {"game": GAME, "file": S, "content": S, "summary": S}, ["file", "content"]),
    _decl("insaneprime_apply_change", "Save a proposed change after the author said yes to its diff. It's refused if the "
          "file changed since; the old file is backed up first.", {"game": GAME, "draft": S}, ["draft"]),
    _decl("insaneprime_reject_change", "Throw away a proposed change.", {"game": GAME, "draft": S}, ["draft"]),
    _decl("insaneprime_read", "Read one of the game's text files (design, notes, scripts, scenes).",
          {"game": GAME, "file": S}, ["file"]),
    _decl("insaneprime_add_task", "Add a step to the game's task list. stage is design, art, godot or test.",
          {"game": GAME, "title": S, "stage": S}, ["title"]),
    _decl("insaneprime_plan", "The next steps for an InsanePrime game, found from what's still a placeholder in its "
          "design, art and Godot project, in order (design, art, godot, test), each with the lesson that explains it.",
          {"game": GAME}),
    _decl("insaneprime_save_plan", "Add the game's next steps (from insaneprime_plan) to its task list.", {"game": GAME}),
    _decl("insaneprime_finish_task", "Mark a step in the game's task list as done.",
          {"game": GAME, "task": {"type": "INTEGER"}}, ["task"]),
    _decl("insaneprime_tell", "Record what the author tells Jarvis about a game, exactly as said: kind is message, task "
          "(work to do) or suggestion; priority is normal, high or do_first. A new request pauses the current work at "
          "its checkpoint and goes first. Use this whenever the author asks for game work while other work is going.",
          {"game": GAME, "kind": S, "text": S, "title": S, "priority": S}, ["kind", "text"]),
    _decl("insaneprime_queue", "The game's Tell Jarvis queue: what Jarvis is working on, what's paused or needs resuming "
          "after a restart, what waits for the author, and what's next in order.", {"game": GAME}),
    _decl("insaneprime_work", "Move a work item: start (the next one when item is left out), pause, resume, complete "
          "(result says what was saved or confirmed), fail or cancel (result is the partial-work note).",
          {"game": GAME, "action": S, "item": ITEM, "result": S}, ["action"]),
    _decl("insaneprime_checkpoint", "Save where the current work is, after each step: goal, steps, next_step (index of "
          "the next unfinished step), done_step, files touched (paths inside the game), a tool action run, a question "
          "for the author (pauses until answered), or a progress note.",
          {"game": GAME, "item": ITEM, "goal": S, "steps": LIST, "next_step": {"type": "INTEGER"}, "done_step": S,
           "touched": LIST, "tool_action": S, "question": S, "note": S}),
    _decl("insaneprime_work_plan", "Pass one for a task: after reading the game's documents and the InsanePrime specs in "
          "full, save the plan (existing behaviour, constraints, ordered changes, risks, acceptance checks). docs lists "
          "every document read (paths in the game, or full paths to spec files).",
          {"game": GAME, "item": ITEM, "plan": S, "docs": LIST}, ["plan"]),
    _decl("insaneprime_work_review", "Pass two for a task: after rereading every document from the plan, save the review "
          "with the headings ## Missed, ## Additions, ## Deferred and ## Final plan. suggestions are optional ideas that "
          "don't serve this request (queued as Jarvis's own, below the author's); deferred lists what waits and why. "
          "Only after this may Jarvis change the game's files for the task.",
          {"game": GAME, "item": ITEM, "review": S, "docs": LIST, "suggestions": LIST, "deferred": LIST},
          ["review"]),
    _decl("insaneprime_check_updates", "Check GitHub for the newest InsanePrime preview build of Jarvis: the installed "
          "version, the newest preview, whether it's newer, and its release page. It never installs anything."),
    _decl("insaneprime_play_icon", "Let Justin play a game while it's still being built: puts a desktop icon for it on "
          "his OneDrive Desktop that plays the newest version whose whole test suite passed (never half-done work). "
          "From then on every tested version Zubzero saves (a finished step, a kept refinement or slot visit) becomes a "
          "new play build, and the running game shows a banner: F5 or a right-stick click switches to it. Use it for "
          "any game Justin wants to play now.", {"game": GAME}),
    _decl("insaneprime_play_status", "The play builds of a game: the version the desktop icon plays, when it was "
          "saved, and whether a newer tested version is waiting.", {"game": GAME}),
    _decl("insaneprime_lesson", "Teach how game making works or how to work Godot, Blender, Krita or Material Maker. "
          "topic is one of the lesson topics (leave out for the overview and the list); app picks that app's own "
          "detailed guide. Explain it in plain words, using the author's own game as the example.",
          {"topic": S, "app": APP}),
]
INSANEPRIME_WORDS = ("game", "games", "insaneprime", "insane prime", "godot", "blender", "krita", "material maker",
                     "level", "scene", "player", "character", "art", "model", "texture", "design", "brief", "learn",
                     "teach", "lesson", "how do", "how does", "how to", "explain", "tutorial", "task", "queue",
                     "suggestion", "pause", "resume", "plan", "review", "update", "updates", "release", "preview")


def lesson_topics() -> list[str]:
    return re.findall(r"^## (\S+)", GUIDE.read_text(encoding="utf-8"), re.M)


def lesson(topic: str = "") -> dict:
    text = GUIDE.read_text(encoding="utf-8")
    topics = lesson_topics()
    want = (topic or "overview").strip().lower().replace(" ", "_")
    pick = next((t for t in topics if t == want), None) or next((t for t in topics if want in t or t in want), None)
    if pick is None:
        return {"error": f"no lesson on {topic!r}", "topics": topics}
    m = re.search(rf"^## {re.escape(pick)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return {"topic": pick, "text": m.group(1).strip(), "topics": topics}


class InsanePrimeTools:
    insaneprime: Optional[StudioHub] = None  # set by the Studio

    def _ip_hub(self) -> StudioHub:
        if self.insaneprime is None:
            raise InsanePrimeError("InsanePrime isn't running")
        return self.insaneprime

    def _ip_game(self, game: str = ""):
        return self._ip_hub().find_project(game)

    def _t_insaneprime_new(self, name: str, idea: str = "", folder: str = "") -> dict:
        p = self._ip_hub().create(name, idea, folder)
        return {**p.summary(), "next": "the brief has the idea; insaneprime_run plays the starter game, game_propose_change "
                                       "shapes the design"}

    def _t_insaneprime_open(self, folder: str) -> dict:
        return self._ip_hub().open(folder).summary()

    def _t_insaneprime_list(self) -> dict:
        hub = self._ip_hub()
        return {"games": hub.recent(), "apps": hub.tools(), "games_folder": str(hub.projects_folder())}

    def _t_insaneprime_status(self, game: str = "") -> dict:
        p = self._ip_game(game)
        return {**self._ip_hub().status(p), "waiting_changes": drafts.pending(p), "tasks": drafts.tasks(p)}

    def _t_insaneprime_open_godot(self, game: str = "") -> dict:
        return self._ip_hub().open_godot(self._ip_game(game))

    # ---- playing a game while it's built
    def _play_copies(self):
        from jarvis_books.openclaw.play import PlayBuilds
        hub = self._ip_hub()
        builds = getattr(self, "_play_builds", None)
        if builds is None or builds.root.parent != hub.home:
            builds = self._play_builds = PlayBuilds(hub.home, hub.app_path("godot"))
        builds.godot = hub.app_path("godot") or builds.godot
        return builds

    def _play_game(self, game: str = "") -> Path:
        from jarvis_books.openclaw.takeover import find_game
        return find_game(self._ip_hub().projects_folder(), game or "")

    def _play_saved(self, game: Path, commit: str = "") -> None:
        """Zubzero saved a tested commit: a game Justin plays gets it as a new play build."""
        if self.insaneprime is not None:
            self._play_copies().saved(game, commit)

    def _t_insaneprime_play_icon(self, game: str = "") -> dict:
        from jarvis_books.openclaw.play import PlayError, tested_commit
        from jarvis_books.openclaw.takeover import TakeoverError, godot_dir
        try:
            folder = self._play_game(game)
            builds = self._play_copies()
            if not builds.godot:
                return {"error": "Godot 4.8 isn't installed, so the game can't be played yet"}
            found = tested_commit(godot_dir(folder) or folder)
            if found is None:
                return {"error": f"{folder.name} has no saved, tested version in git yet"}
            icon = builds.shortcut(folder)
        except (PlayError, TakeoverError, OSError) as exc:
            return {"error": str(exc)}
        builds.saved(folder, found["commit"])
        return {**icon, "version": found["title"], "commit": found["commit"][:8],
                "say": f"The {icon['name']} icon is on the desktop. It plays the newest tested version "
                       f"({found['title']}); the first start can take a few minutes while Godot gets it ready. Each "
                       "time a newer tested version is saved, the game shows a banner: press F5 or click the right "
                       "stick to switch to it."}

    def _t_insaneprime_play_status(self, game: str = "") -> dict:
        from jarvis_books.openclaw.play import tested_commit
        from jarvis_books.openclaw.takeover import TakeoverError, godot_dir
        try:
            folder = self._play_game(game)
        except TakeoverError as exc:
            return {"error": str(exc)}
        builds = self._play_copies()
        latest, newest = builds.latest(folder), tested_commit(godot_dir(folder) or folder)
        return {"game": str(folder), "icon": builds.enabled(folder), "playing": latest and
                {k: latest.get(k) for k in ("commit", "title", "time", "build")},
                "newest_tested": newest, "waiting": bool(newest and (not latest or latest["commit"] != newest["commit"]))}

    def _t_insaneprime_run(self, game: str = "") -> dict:
        return self._ip_hub().run_game(self._ip_game(game))

    def _t_insaneprime_output(self, game: str = "") -> dict:
        return self._ip_hub().run_output(self._ip_game(game))

    def _t_insaneprime_check(self, game: str = "") -> dict:
        return self._ip_hub().check_game(self._ip_game(game))

    def _t_insaneprime_open_art(self, game: str = "", app: str = "", file: str = "") -> dict:
        p = self._ip_game(game)
        if file:
            return self._ip_hub().open_file(p, file, app)
        if app not in APPS:
            raise InsanePrimeError(f"say which app: {', '.join(APPS)}, or a file")
        return self._ip_hub().open_app(p, app)

    def _t_insaneprime_propose_change(self, file: str, content: str, game: str = "", summary: str = "") -> dict:
        return drafts.propose(self._ip_game(game), file, content, summary)

    def _t_insaneprime_apply_change(self, draft: str, game: str = "") -> dict:
        return drafts.apply(self._ip_game(game), draft)

    def _t_insaneprime_reject_change(self, draft: str, game: str = "") -> dict:
        return drafts.reject(self._ip_game(game), draft)

    def _t_insaneprime_read(self, file: str, game: str = "") -> dict:
        from jarvis_books.insaneprime.workspace import safe_path
        p = self._ip_game(game)
        f = safe_path(p.root, file)
        if not f.is_file() or f.suffix.lower() not in drafts.TEXT:
            raise InsanePrimeError(f"{file} isn't a text file in {p.name}")
        text = f.read_text(encoding="utf-8", errors="replace")
        return {"file": file, "text": text[:20000], "cut": len(text) > 20000}

    def _t_insaneprime_add_task(self, title: str, game: str = "", stage: str = "") -> dict:
        return drafts.add_task(self._ip_game(game), title, stage)

    def _t_insaneprime_plan(self, game: str = "") -> dict:
        return plan.plan(self._ip_game(game))

    def _t_insaneprime_save_plan(self, game: str = "") -> dict:
        return plan.save_plan(self._ip_game(game))

    def _t_insaneprime_finish_task(self, task: int, game: str = "") -> dict:
        return drafts.finish_task(self._ip_game(game), task)

    def _t_insaneprime_tell(self, kind: str, text: str, game: str = "", title: str = "", priority: str = "normal") -> dict:
        return work.enqueue(self._ip_game(game), kind, text, title, priority)

    def _t_insaneprime_queue(self, game: str = "") -> dict:
        p = self._ip_game(game)
        return {**work.queue(p), "recent": work.events(p, 12)}

    def _t_insaneprime_work(self, action: str, game: str = "", item: str = "", result: str = "") -> dict:
        p = self._ip_game(game)
        action = (action or "").strip().lower()
        if action in ("start", "resume"):
            return work.start(p, item)
        if action == "pause":
            return work.pause(p, item)
        if action in ("complete", "completed", "fail", "failed", "cancel", "cancelled"):
            outcome = {"complete": "completed", "fail": "failed", "cancel": "cancelled"}.get(action, action)
            return work.finish(p, item, outcome, result)
        raise InsanePrimeError("action is start, pause, resume, complete, fail or cancel")

    def _t_insaneprime_checkpoint(self, game: str = "", item: str = "", goal: str = "", steps: Optional[list] = None,
                                  next_step: Optional[int] = None, done_step: str = "", touched: Optional[list] = None,
                                  tool_action: str = "", question: str = "", note: str = "") -> dict:
        return work.checkpoint(self._ip_game(game), item, goal, steps, next_step, done_step, touched, tool_action,
                               question, note)

    def _t_insaneprime_work_plan(self, plan: str, docs: Optional[list] = None, game: str = "", item: str = "") -> dict:
        return work.save_plan(self._ip_game(game), item, plan, docs)

    def _t_insaneprime_work_review(self, review: str, docs: Optional[list] = None, game: str = "", item: str = "",
                                   suggestions: Optional[list] = None, deferred: Optional[list] = None) -> dict:
        return work.save_review(self._ip_game(game), item, review, docs, suggestions, deferred)

    def _t_insaneprime_check_updates(self) -> dict:
        return self._ip_hub().check_updates()

    def _t_insaneprime_lesson(self, topic: str = "", app: str = "") -> dict:
        if app:
            from jarvis_books.studio_apps.api import guide
            return guide(app, topic)
        out = lesson(topic)
        try:
            out["your_game"] = self._ip_game("").summary()
        except InsanePrimeError:
            pass
        return out

    def describe_insaneprime(self, name: str, args: dict) -> str:
        f = lambda k: str(args.get(k) or "")[:120]
        which = f" ({f('game')})" if args.get("game") else ""
        return {
            "insaneprime_new": f"make a new game folder '{f('name')}'" + (f" in {f('folder')}" if args.get("folder") else ""),
            "insaneprime_open": f"open the game folder {f('folder')}",
            "insaneprime_open_godot": f"open your game{which} in the Godot editor",
            "insaneprime_run": f"run your game{which} in Godot",
            "insaneprime_check": f"check your game{which} with Godot (no window)",
            "insaneprime_open_art": f"open {f('file') or f('app')} for your game{which}",
            "insaneprime_apply_change": f"save change {f('draft')} to your game{which}",
            "insaneprime_reject_change": f"throw away change {f('draft')}",
            "insaneprime_add_task": f"add '{f('title')}' to your game's tasks",
            "insaneprime_save_plan": f"add the next steps to your game's task list{which}",
            "insaneprime_finish_task": f"mark task {f('task')} of your game as done",
        }.get(name, "")
