"""Jarvis's tools for OpenClaw (mixed into the ToolBox): how it's doing, handing it a job, and setting it up.
The bridge never offers these to OpenClaw itself (jarvis_books/openclaw/bridge.py hides openclaw_*)."""
from __future__ import annotations

from typing import Optional

from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.errors import NotFound

S = {"type": "STRING"}
SETUP_ACTIONS = ("install", "start", "stop", "restart", "configure")


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


OPENCLAW_DECLARATIONS = [
    _decl("openclaw_status", "OpenClaw at a glance: installed or not, its version, whether it's running, that it "
          "thinks only with Ergo 1.0, the Jarvis bridge that gives it Jarvis's tools, whether it has full control, "
          "and its last problem."),
    _decl("openclaw_task", "Hand a job to OpenClaw (the OpenClaw agent, running on Ergo 1.0 with full control "
          "of Jarvis's tools through the bridge). Good for long multi-step jobs. It runs in the background; OpenClaw's "
          "answer comes back in the job's result and on Telegram.", {"task": S}, ["task"]),
    _decl("openclaw_make_game", "Have OpenClaw make a whole new game from an idea, in stages (design, Blender "
          "models, colours and pictures, Godot scenes and scripts), in a new InsanePrime game folder. Jarvis then "
          "opens it in headless Godot and has OpenClaw fix it until it opens. Each stage is reported on Telegram. "
          "name is optional (made from the idea).", {"idea": S, "name": S}, ["idea"]),
    _decl("openclaw_setup", "Set up OpenClaw: install (OpenClaw's official Windows installer), start, stop, restart, "
          "or configure (rewrite its Ergo-only, no-fallback setup and the Jarvis bridge).",
          {"action": {"type": "STRING", "enum": list(SETUP_ACTIONS)}}, ["action"]),
]
OPENCLAW_TOOLS = tuple(d["name"] for d in OPENCLAW_DECLARATIONS)
GAME_JOB = f"{STUDIO} makes the game "
OPENCLAW_WORDS = ("openclaw", "open claw", "zubzero", "zub zero", "subzero", "hand it to", "hand off", "big job", "make a game", "new game")


class OpenClawTools:
    """Mixed into ToolBox; `self.openclaw` (a OpenClawManager) and `self.openclaw_notify` are set by the Studio."""

    openclaw = None
    openclaw_notify = None  # sends a [OpenClaw] message on Telegram; False when Telegram is off

    def _openclaw(self):
        if self.openclaw is None:
            raise NotFound(f"{STUDIO} isn't part of this Jarvis")
        return self.openclaw

    def _t_openclaw_status(self) -> dict:
        return self._openclaw().status()

    def _t_openclaw_task(self, task: str) -> dict:
        openclaw = self._openclaw()
        task = task.strip()
        if not task:
            return {"error": "say what OpenClaw should do"}
        why = openclaw.unavailable()
        if why:
            return {"error": why}
        job = self.jobs.submit("openclaw", f"{STUDIO}: {task[:60]}", lambda progress, cancel: self._run_openclaw(task, progress))
        return {"started": True, "job_id": job.id, "say": f"{STUDIO} is on it. Its answer will be in the job and on Telegram."}

    def _run_openclaw(self, task: str, progress) -> dict:
        progress(0.1, f"{STUDIO} is working")
        answer = self._openclaw().ask(task, "tasks")
        notify = self.openclaw_notify
        sent = bool(notify and notify(f"Done: {task[:80]}\n\n{answer}"))
        return {"answer": answer, "sent_on_telegram": sent}

    def _t_openclaw_make_game(self, idea: str, name: str = "") -> dict:
        from jarvis_books.insaneprime.workspace import InsanePrimeError, check_name
        from jarvis_books.openclaw.games import GameBuild, game_name
        openclaw, hub = self._openclaw(), getattr(self, "insaneprime", None)
        idea = (idea or "").strip()
        if not idea:
            return {"error": "say what the game should be"}
        if hub is None:
            return {"error": "InsanePrime isn't part of this Jarvis"}
        why = openclaw.unavailable()
        if why:
            return {"error": why}
        folder = hub.projects_folder()
        taken = lambda n: (folder / n).exists()
        try:
            name = check_name(name) if (name or "").strip() else game_name(idea, taken)
        except InsanePrimeError as exc:
            return {"error": str(exc)}
        if taken(name):
            return {"error": f"there's already a game folder called {name!r}; pick another name"}
        busy = [j for j in self.jobs.active() if j.title.startswith(GAME_JOB)]
        if busy:  # each build holds a job worker for hours, and its Godot and Blender jobs need the other one
            return {"error": f"{STUDIO} is still making another game ({busy[0].title[len(GAME_JOB):]}); "
                             "one game at a time"}
        studio = self._studio()
        build = GameBuild(openclaw, hub, self.openclaw_notify or None, assets=studio.assets(), studio=studio)
        job = self.jobs.submit("openclaw", f"{GAME_JOB}{name}",
                               lambda progress, cancel: build.run(idea, name, progress, cancel))
        return {"started": True, "job_id": job.id, "game": name, "folder": str(folder / name),
                "say": f"{STUDIO} is making the game '{name}'. You'll hear after each stage."}

    def _t_openclaw_setup(self, action: str) -> dict:
        openclaw = self._openclaw()
        if action not in SETUP_ACTIONS:
            return {"error": f"action must be one of: {', '.join(SETUP_ACTIONS)}"}
        if action == "stop":
            openclaw.stop()
            return {"stopped": True}
        if action == "configure":
            return {"configured": str(openclaw.configure()), "model": "Ergo 1.0 only, no fallback"}
        if action == "install":
            job = self.jobs.submit("openclaw", f"Installing {STUDIO}", lambda progress, cancel: openclaw.install(progress))
            return {"started": True, "job_id": job.id, "say": f"Installing {STUDIO}. It takes a few minutes."}

        def start(progress, cancel):
            if action == "restart":
                openclaw.stop()
            progress(0.2, "Starting OpenClaw")
            return openclaw.start()
        job = self.jobs.submit("openclaw", f"{action.title()} {STUDIO}", start)
        return {"started": True, "job_id": job.id, "say": f"{STUDIO} is {'restarting' if action == 'restart' else 'starting'}."}
