"""Agent S inside Jarvis (mixed into the ToolBox): switching who the author is talking to, and handing Agent S
tasks. Agent S has no voice of its own, so Jarvis's voice speaks for it."""
from __future__ import annotations

import re
from typing import Optional

from jarvis_books.studio_apps.api import agent_s_context

S = {"type": "STRING"}
ACTIVE_META = "assistant.active"
NAMES = {"agent_s": "Agent S", "jarvis": "Jarvis"}
RELAY_NOTE = ("From now on the author is talking to Agent S. Pass everything they say to agent_s_task word for "
              "word (agent_s_status for 'how is it going', agent_s_stop for 'stop'), and read Agent S's answers "
              "aloud starting with 'Agent S:'. When they ask for Jarvis again, call switch_assistant with "
              "to='jarvis'.")
BACK_NOTE = "The author is talking to Jarvis again. Answer as Jarvis, as usual."

_TO_AGENT_S = re.compile(r"\b(switch|change|swap|hand|put|go)\b.*\b(to|over to|me to)\b.*\bagent[\s\-]?s\b|"
                         r"\b(talk|speak)\s+to\s+agent[\s\-]?s\b|\bagent[\s\-]?s\s+(mode|please)\b", re.I)
_TO_JARVIS = re.compile(r"\b(switch|change|swap|go|come)\b.*\b(back\s+)?(to\s+)?jarvis\b|"
                        r"\b(talk|speak)\s+to\s+jarvis\b|\bjarvis\s+(mode|come back)\b", re.I)
_STATUS = re.compile(r"\b(how('?s| is) it going|status|what are you doing|progress|are you done)\b", re.I)
_STOP = re.compile(r"^\s*(stop|cancel|halt|abort)\b", re.I)


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


AGENT_S_DECLARATIONS = [
    _decl("switch_assistant", "Switch who the author talks to: 'agent_s' (Agent S, the computer-use agent that "
          "looks at the screen and clicks, types and runs terminal commands) or 'jarvis'. Use it when they say "
          "'switch to Agent S', 'talk to Agent S' or 'back to Jarvis'.", {"to": S}, ["to"]),
    _decl("agent_s_task", "Give Agent S a job to do on this computer (open apps, click, type, fill in forms, run "
          "terminal commands). It runs in the background after the author's yes.", {"task": S}, ["task"]),
    _decl("agent_s_status", "What Agent S is doing: its task, steps taken, and how it ended."),
    _decl("agent_s_stop", "Stop Agent S's current task."),
]
AGENT_S_WORDS = ("agent s", "agent-s", "switch", "computer", "screen", "click", "terminal")


def wants_agent_s(text: str) -> bool:
    return bool(_TO_AGENT_S.search(text or ""))


def wants_jarvis(text: str) -> bool:
    return bool(_TO_JARVIS.search(text or "")) and not wants_agent_s(text)


class AgentSTools:
    agent_s = None  # AgentSSession, set by the Studio
    _agent_s_job = None

    def active_assistant(self) -> str:
        try:
            v = self.library.get_meta(ACTIVE_META, "jarvis")
        except Exception:
            v = "jarvis"
        return v if v in NAMES else "jarvis"

    def _t_switch_assistant(self, to: str) -> dict:
        t = (to or "").lower().replace("-", " ").replace("_", " ").strip()
        who = "agent_s" if t in ("agent s", "agents", "agent", "s") or "agent" in t else "jarvis" if "jarvis" in t else ""
        if not who:
            return {"error": "say 'agent_s' or 'jarvis'"}
        self.library.set_meta(ACTIVE_META, who)
        if who == "jarvis":
            return {"active": "jarvis", "say": "Jarvis here again.", "note": BACK_NOTE}
        ready = self.agent_s.ready() if self.agent_s is not None else {"ok": False, "why": "Agent S isn't set up"}
        out = {"active": "agent_s", "say": "Agent S here. What should I do on your computer?", "note": RELAY_NOTE}
        if not ready["ok"]:
            out["warning"] = ready["why"]
        return out

    def _t_agent_s_task(self, task: str) -> dict:
        if self.agent_s is None:
            return {"error": "Agent S isn't set up in this Jarvis"}
        ready = self.agent_s.ready()
        if not ready["ok"]:
            return {"error": ready["why"]}
        job = self._agent_s_job
        if job is not None and job.status in ("queued", "running"):
            return {"error": "Agent S is still working on: " + self.agent_s.state.task}
        self._agent_s_job = self.jobs.submit("agent_s", f"Agent S: {task[:60]}",
                                             lambda progress, cancel: self._run_agent_s(task, progress, cancel))
        return {"started": True, "job_id": self._agent_s_job.id, "say": "Agent S is on it."}

    def _run_agent_s(self, task: str, progress, cancel) -> dict:
        result = self.agent_s.run(task, progress, cancel, agent_s_context(task))
        fixer = getattr(self, "self_fix", None)
        msg = result.get("message", "")
        if fixer is not None and result.get("status") == "failed":
            if msg.startswith("Jarvis stopped Agent S"):  # the catastrophic-command list: counted, never removed
                fixer.on_block("Agent S", msg, task, permanent=True)
            elif msg.startswith("Stopped after"):
                fixer.on_block("Agent S", msg, task)
            else:
                fixer.on_reply(task, f"I can't do that: {msg}", "Agent S")
        return result

    def _t_agent_s_status(self) -> dict:
        if self.agent_s is None:
            return {"error": "Agent S isn't set up in this Jarvis"}
        return self.agent_s.status()

    def _t_agent_s_stop(self) -> dict:
        job = self._agent_s_job
        if job is None or job.status not in ("queued", "running"):
            return {"stopped": False, "say": "Agent S isn't working on anything."}
        self.jobs.cancel(job.id)
        return {"stopped": True, "say": "Stopping Agent S."}

    def agent_s_reply(self, text: str, answered: Optional[dict], source: str) -> Optional[str]:
        """Chat while Agent S is active (and the switch phrases either way). None means Jarvis answers as usual."""
        if wants_agent_s(text) and self.active_assistant() != "agent_s":
            r = self._t_switch_assistant("agent_s")
            return r["say"] + (f" (Note: {r['warning']}.)" if r.get("warning") else "")
        if self.active_assistant() != "agent_s":
            return None
        if wants_jarvis(text):
            return self._t_switch_assistant("jarvis")["say"]
        if answered is not None:
            if answered.get("status") == "expired":
                return "Agent S: that question timed out, so I didn't start."
            if not answered.get("approved"):
                return "Agent S: okay, I won't do that."
            res = answered.get("result") or {}
            return "Agent S: " + (res.get("say") or res.get("error") or "Starting.")
        if _STOP.search(text):
            return "Agent S: " + self._t_agent_s_stop()["say"]
        if _STATUS.search(text):
            s = self._t_agent_s_status()
            if "error" in s:
                return "Agent S: " + s["error"]
            return f"Agent S: {s['status']} after {s['steps']} steps on '{s['task']}'. {s['message']}".strip()
        r = self.call("agent_s_task", {"task": text}, source=source)
        if r.get("needs_approval"):
            return f"Agent S wants to: {r['asking']}. Yes or no?"
        return "Agent S: " + (r.get("say") or r.get("error") or "Done.")
