"""Jarvis's tools for Hermes Agent (mixed into the ToolBox): how it's doing, handing it a job, and setting it up.
The bridge never offers these to Hermes itself (jarvis_books/hermes/bridge.py hides hermes_*)."""
from __future__ import annotations

from typing import Optional

from jarvis_books.errors import NotFound

S = {"type": "STRING"}
SETUP_ACTIONS = ("install", "start", "stop", "restart", "configure")


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


HERMES_DECLARATIONS = [
    _decl("hermes_status", "Hermes Agent at a glance: installed or not, its version, whether it's running, that it "
          "thinks only with Ergo 1.0, the Jarvis bridge that gives it Jarvis's tools, whether it has full control, "
          "and its last problem."),
    _decl("hermes_task", "Hand a job to Hermes Agent (Nous Research's agent, running on Ergo 1.0 with full control "
          "of Jarvis's tools through the bridge). Good for long multi-step jobs. It runs in the background; Hermes's "
          "answer comes back in the job's result and on Telegram.", {"task": S}, ["task"]),
    _decl("hermes_setup", "Set up Hermes Agent: install (Hermes's official Windows installer), start, stop, restart, "
          "or configure (rewrite its Ergo-only, no-fallback setup and the Jarvis bridge).",
          {"action": {"type": "STRING", "enum": list(SETUP_ACTIONS)}}, ["action"]),
]
HERMES_TOOLS = tuple(d["name"] for d in HERMES_DECLARATIONS)
HERMES_WORDS = ("hermes", "nous research", "hand it to", "hand off", "big job")


class HermesTools:
    """Mixed into ToolBox; `self.hermes` (a HermesManager) and `self.hermes_notify` are set by the Studio."""

    hermes = None
    hermes_notify = None  # sends a [Hermes] message on Telegram; False when Telegram is off

    def _hermes(self):
        if self.hermes is None:
            raise NotFound("Hermes Agent isn't part of this Jarvis")
        return self.hermes

    def _t_hermes_status(self) -> dict:
        return self._hermes().status()

    def _t_hermes_task(self, task: str) -> dict:
        hermes = self._hermes()
        task = task.strip()
        if not task:
            return {"error": "say what Hermes should do"}
        why = hermes.unavailable()
        if why:
            return {"error": why}
        job = self.jobs.submit("hermes", f"Hermes: {task[:60]}", lambda progress, cancel: self._run_hermes(task, progress))
        return {"started": True, "job_id": job.id, "say": "Hermes is on it. His answer will be in the job and on Telegram."}

    def _run_hermes(self, task: str, progress) -> dict:
        progress(0.1, "Hermes is working")
        answer = self._hermes().ask(task, "tasks")
        notify = self.hermes_notify
        sent = bool(notify and notify(f"Done: {task[:80]}\n\n{answer}"))
        return {"answer": answer, "sent_on_telegram": sent}

    def _t_hermes_setup(self, action: str) -> dict:
        hermes = self._hermes()
        if action not in SETUP_ACTIONS:
            return {"error": f"action must be one of: {', '.join(SETUP_ACTIONS)}"}
        if action == "stop":
            hermes.stop()
            return {"stopped": True}
        if action == "configure":
            return {"configured": str(hermes.configure()), "model": "Ergo 1.0 only, no fallback"}
        if action == "install":
            job = self.jobs.submit("hermes", "Installing Hermes Agent", lambda progress, cancel: hermes.install(progress))
            return {"started": True, "job_id": job.id, "say": "Installing Hermes. It takes a few minutes."}

        def start(progress, cancel):
            if action == "restart":
                hermes.stop()
            progress(0.2, "Starting Hermes")
            return hermes.start()
        job = self.jobs.submit("hermes", f"{action.title()} Hermes Agent", start)
        return {"started": True, "job_id": job.id, "say": f"Hermes is {'restarting' if action == 'restart' else 'starting'}."}
