"""Jarvis controls the InsanePrime program (its own window, github.com/hawpetossjustin25-collab/insaneprime) from
Book Writer, by chat or voice: open its window, make and open games, run, check and play-test them, propose design
changes, save or throw away changes, and queue tasks. Every call goes through Jarvis's yes/no gate with the level in
permissions.TOOL_LEVELS. The InsanePrime tab in Jarvis is separate (insaneprime_* tools)."""
from __future__ import annotations

import json
import threading
from typing import Optional

from jarvis_books.insaneprime.program import InsanePrimeProgram, ProgramError

S = {"type": "STRING"}
I = {"type": "INTEGER"}
GAME = {"type": "STRING", "description": "the game's name or folder in the InsanePrime program; leave out for the newest"}
DRAFT = {"type": "STRING", "description": "the change's id from insaneprime_app_changes"}
APP = {"type": "STRING", "description": "blender, krita or material_maker"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


P = "the InsanePrime program (its own window, not the tab)"
# tool -> (the program's call, renamed arguments)
ROUTES: dict[str, tuple[str, dict]] = {
    "insaneprime_app_games": ("games", {}), "insaneprime_app_game": ("game", {}),
    "insaneprime_app_plan": ("plan", {}), "insaneprime_app_changes": ("changes", {}),
    "insaneprime_app_change": ("change", {}), "insaneprime_app_queue": ("queue", {}),
    "insaneprime_app_playtests": ("playtests", {}), "insaneprime_app_output": ("run_output", {}),
    "insaneprime_app_new": ("new_game", {}), "insaneprime_app_tell": ("tell", {}),
    "insaneprime_app_propose_change": ("propose_change", {}), "insaneprime_app_apply_change": ("apply_change", {}),
    "insaneprime_app_reject_change": ("reject_change", {}), "insaneprime_app_save_plan": ("save_plan", {}),
    "insaneprime_app_open_godot": ("open_godot", {}), "insaneprime_app_open_art": ("open_app", {}),
    "insaneprime_app_run": ("run_game", {}), "insaneprime_app_check": ("check_game", {}),
    "insaneprime_app_playtest": ("playtest", {}),
}
KEEP_EMPTY = {"content"}  # an empty file is a real change; other empty args mean "not given"
LONG = {"insaneprime_app_playtest", "insaneprime_app_check"}  # background jobs, so chat keeps going

INSANEPRIME_APP_DECLARATIONS = [
    _decl("insaneprime_app_status", f"Whether {P} is installed and running, its games, its apps and whether it can "
          "reach Jarvis."),
    _decl("insaneprime_app_show", f"Open {P} on screen (starting it if needed), optionally on one game.",
          {"game": GAME}),
    _decl("insaneprime_app_games", f"The games in {P}."),
    _decl("insaneprime_app_game", f"One game in {P}: its files, waiting changes, tasks, queue and last play-test.",
          {"game": GAME}),
    _decl("insaneprime_app_plan", f"The next steps for a game in {P} (design, art, Godot, test).", {"game": GAME}),
    _decl("insaneprime_app_changes", f"The changes waiting for the author's review in {P}.", {"game": GAME}),
    _decl("insaneprime_app_change", f"Show one waiting change in {P} as a diff.", {"game": GAME, "draft": DRAFT},
          ["draft"]),
    _decl("insaneprime_app_queue", f"The Tell Jarvis queue of a game in {P}.", {"game": GAME}),
    _decl("insaneprime_app_playtests", f"The latest play-test reports of a game in {P}: errors, whether the player "
          "moves, frame times and what changed since the run before.", {"game": GAME, "limit": I}),
    _decl("insaneprime_app_output", f"The output of the game {P} last ran.", {"game": GAME, "lines": I}),
    _decl("insaneprime_app_new", f"Make a new 3D game in {P} (design brief from the idea, art folders, a Godot 4.8 "
          "starter project) and show it there.", {"name": S, "idea": S, "folder": S}, ["name"]),
    _decl("insaneprime_app_tell", f"Add a message, task or suggestion to a game's Tell Jarvis queue in {P}. "
          "kind is message, task or suggestion; priority is normal, high or do_first.",
          {"game": GAME, "kind": S, "text": S, "title": S, "priority": S}, ["text"]),
    _decl("insaneprime_app_propose_change", f"Propose a whole new text for a file in a game in {P} (like "
          "design/story.md). It waits there as a diff until the author saves it.",
          {"game": GAME, "file": S, "content": S, "summary": S}, ["file", "content"]),
    _decl("insaneprime_app_apply_change", f"Save a waiting change in {P} (the author said yes to it).",
          {"game": GAME, "draft": DRAFT}, ["draft"]),
    _decl("insaneprime_app_reject_change", f"Throw away a waiting change in {P}.", {"game": GAME, "draft": DRAFT},
          ["draft"]),
    _decl("insaneprime_app_save_plan", f"Save the next-steps plan of a game in {P} to its task list.", {"game": GAME}),
    _decl("insaneprime_app_open_godot", f"Open a game from {P} in the Godot 4.8 editor, optionally on a scene.",
          {"game": GAME, "scene": S}),
    _decl("insaneprime_app_open_art", f"Open a game's art from {P} in Blender, Krita or Material Maker.",
          {"game": GAME, "app": APP}, ["app"]),
    _decl("insaneprime_app_run", f"Play a game from {P} in a Godot window.", {"game": GAME}),
    _decl("insaneprime_app_check", f"Check a game in {P}: Godot imports it and loads its main scene, and every "
          "import or script error is reported.", {"game": GAME}),
    _decl("insaneprime_app_playtest", f"Play-test a game in {P}: Godot plays it by itself without a window "
          "(walks the player, jumps) and saves a report of errors, a stuck or falling player and frame times, "
          "compared with the last report. seconds is 2-120 (default 10).", {"game": GAME, "seconds": I}),
]
assert {d["name"] for d in INSANEPRIME_APP_DECLARATIONS} == set(ROUTES) | {"insaneprime_app_status",
                                                                         "insaneprime_app_show"}
# naming the program itself: its tools go first so a small local model doesn't drop them for the tab's
PROGRAM_WORDS = ("insaneprime program", "insaneprime app", "insaneprime window", "game studio program",
                 "play-test", "playtest", "play test")
INSANEPRIME_APP_WORDS = ("insaneprime program", "insaneprime app", "insaneprime window", "insane prime",
                         "insaneprime", "game studio", "play-test", "playtest", "play test")


class InsanePrimeAppTools:
    insaneprime_program: Optional[InsanePrimeProgram] = None  # set by the Studio; made on first use otherwise

    def _ip_program(self) -> InsanePrimeProgram:
        if self.insaneprime_program is None:
            self.insaneprime_program = InsanePrimeProgram()
        return self.insaneprime_program

    def _ip_call(self, call: str, args: dict) -> dict:
        try:
            return self._ip_program().call(call, args)
        except ProgramError as exc:
            return {"ok": False, "error": str(exc)}

    def _ip_route(self, tool: str, args: dict) -> dict:
        call, rename = ROUTES[tool]
        args = {rename.get(k, k): v for k, v in args.items() if v is not None and (v != "" or k in KEEP_EMPTY)}
        jobs = getattr(self, "jobs", None)
        if tool not in LONG or jobs is None:
            return self._ip_call(call, args)
        job = jobs.submit("studio", f"InsanePrime {call.replace('_', ' ')} {args.get('game', '')}".strip()[:100],
                          lambda progress, cancel: self._ip_job(call, args, progress, cancel))
        return {"started": True, "job_id": job.id, "next": "check job_status for the result"}

    def _ip_job(self, call: str, args: dict, progress, cancel: threading.Event) -> str:
        from jarvis_books.writer.pipeline import Cancelled
        progress(0.05, f"InsanePrime: {call.replace('_', ' ')}")
        box: dict = {}
        worker = threading.Thread(target=lambda: box.update(result=self._ip_call(call, args)), daemon=True,
                                  name=f"insaneprime-{call}")
        worker.start()
        while worker.is_alive():
            if cancel.wait(0.25):
                raise Cancelled("stopped waiting; InsanePrime finishes the run it already started")
        result = box.get("result") or {"ok": False, "error": "InsanePrime gave no answer"}
        if result.get("error"):
            raise RuntimeError(result["error"])
        return json.dumps(result, default=str)[:4000]

    def _t_insaneprime_app_status(self) -> dict:
        try:
            return self._ip_program().status()
        except ProgramError as exc:
            return {"ok": False, "error": str(exc)}

    def _t_insaneprime_app_show(self, game: str = "") -> dict:
        prog = self._ip_program()
        try:
            if not prog.running():
                prog.start(show=not game)
            return prog.call("show", {"game": game} if game else {})
        except ProgramError as exc:
            return {"ok": False, "error": str(exc)}


def _route_tool(tool: str):
    def handler(self, **args) -> dict:
        return self._ip_route(tool, args)
    handler.__name__ = f"_t_{tool}"
    return handler


for _tool in ROUTES:  # real methods: ToolBox's other mixins already answer __getattr__
    setattr(InsanePrimeAppTools, f"_t_{_tool}", _route_tool(_tool))
