"""Jarvis's InsanePrime tools: make and open game workspaces, open and run them in Godot 4.8, open their art in
Blender, Krita and Material Maker, shape the design by talking (reviewed changes), keep the game's task list, and
teach how game making and each tool works. Mixed into the ToolBox; the work is in jarvis_books.insaneprime."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from jarvis_books.insaneprime import drafts, plan
from jarvis_books.insaneprime.workspace import InsanePrimeError, StudioHub
from jarvis_books.studio_apps.locate import APPS

S = {"type": "STRING"}
GAME = {"type": "STRING", "description": "the game's name or folder; leave out for the most recent game"}
APP = {"type": "STRING", "description": "godot, blender, krita or material_maker"}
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
    _decl("insaneprime_lesson", "Teach how game making works or how to work Godot, Blender, Krita or Material Maker. "
          "topic is one of the lesson topics (leave out for the overview and the list); app picks that app's own "
          "detailed guide. Explain it in plain words, using the author's own game as the example.",
          {"topic": S, "app": APP}),
]
INSANEPRIME_WORDS = ("game", "games", "insaneprime", "insane prime", "godot", "blender", "krita", "material maker",
                     "level", "scene", "player", "character", "art", "model", "texture", "design", "brief", "learn",
                     "teach", "lesson", "how do", "how does", "how to", "explain", "tutorial")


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
