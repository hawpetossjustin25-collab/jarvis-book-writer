"""Jarvis's own Tell Jarvis queue and two-pass plan gate, for all his work (books, upgrades, research, computer
jobs): the same engine InsanePrime uses for a game (jarvis_books.insaneprime.work) on a Desk in Jarvis's own
folder. While a task is being worked on, nothing that needs the author's yes runs until its plan and second
review are saved; the ToolBox checks that in code (work_gate)."""
from __future__ import annotations

from typing import Optional

from jarvis_books.insaneprime import work
from jarvis_books.insaneprime.workspace import InsanePrimeError

S = {"type": "STRING"}
ITEM = {"type": "STRING", "description": "the work item's id from jarvis_queue; leave out for the one being worked on"}
LIST = {"type": "ARRAY", "items": {"type": "STRING"}}
# the queue's own tools never wait on the plan gate (they are how the plan gets saved)
GATE_FREE = frozenset({"jarvis_tell", "jarvis_queue", "jarvis_work", "jarvis_checkpoint", "jarvis_work_plan",
                       "jarvis_work_review"})


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


WORK_DECLARATIONS = [
    _decl("jarvis_tell", "Record work the author gives Jarvis, exactly as said: kind is message, task (a job with "
          "several steps: writing chapters, an app upgrade, a research project, a computer job) or suggestion; "
          "priority is normal, high or do_first. A new request pauses the current work at its checkpoint and goes "
          "first. Use it for every big job and whenever the author asks for more while other work is going.",
          {"kind": S, "text": S, "title": S, "priority": S}, ["kind", "text"]),
    _decl("jarvis_queue", "Jarvis's work queue: what he's working on, what's paused or needs resuming after a "
          "restart, what waits for the author, and what's next in order."),
    _decl("jarvis_work", "Move a work item: start (the next one when item is left out), pause, resume, complete "
          "(result says what was done), fail or cancel (result is the partial-work note).",
          {"action": S, "item": ITEM, "result": S}, ["action"]),
    _decl("jarvis_checkpoint", "Save where the current work is, after each step: goal, steps, next_step (index of the "
          "next unfinished step), done_step, files touched (full paths), a tool action run, a question for the "
          "author (pauses until answered), or a progress note.",
          {"item": ITEM, "goal": S, "steps": LIST, "next_step": {"type": "INTEGER"}, "done_step": S,
           "touched": LIST, "tool_action": S, "question": S, "note": S}),
    _decl("jarvis_work_plan", "Pass one for a task: after reading what it needs in full (the book's files, the "
          "author's guides and specs, the app's code), save the plan: what exists now, constraints, ordered "
          "steps, risks and how you'll check it worked. docs lists every document read (full paths, or paths in "
          "the app's folder like AGENTS.md).", {"item": ITEM, "plan": S, "docs": LIST}, ["plan"]),
    _decl("jarvis_work_review", "Pass two for a task: after rereading every document from the plan, save the review "
          "with the headings ## Missed, ## Additions, ## Deferred and ## Final plan. suggestions are optional ideas "
          "that don't serve this request (queued as Jarvis's own, below the author's); deferred lists what waits "
          "and why. Only after this can anything that needs the author's yes run for the task.",
          {"item": ITEM, "review": S, "docs": LIST, "suggestions": LIST, "deferred": LIST}, ["review"]),
]
# a task word, or the kind of big job that goes in the queue (several chapters, an upgrade, research, a scan)
WORK_WORDS = ("task", "tasks", "queue", "job", "jobs", "work on", "working on", "pause", "resume", "carry on",
              "continue", "plan", "review", "first", "after that", "when you're done", "when you are done",
              "next", "later", "upgrade", "project", "priority", "cancel", "chapters", "research", "audiobook",
              " build ", " scan ", "whole")


class WorkTools:
    work_desk: Optional[work.Desk] = None  # set by the Studio

    def _desk(self) -> work.Desk:
        if self.work_desk is None:
            raise InsanePrimeError("Jarvis's work queue isn't running")
        return self.work_desk

    def work_gate(self, name: str, mark: bool = False) -> Optional[str]:
        """Before a tool that needs the author's yes: refused while the active task has no plan and review.
        mark=True when it really runs (after any yes): the task moves to building, so its plan can't change."""
        if self.work_desk is None or name in GATE_FREE:
            return None
        try:
            work.require_build(self.work_desk, mark)
        except InsanePrimeError as exc:
            return f"{exc}. Use jarvis_work_plan and jarvis_work_review first, or pause the task with jarvis_work"
        return None

    def work_stamp(self) -> Optional[tuple]:
        return None if self.work_desk is None else work.build_stamp(self.work_desk)

    def _t_jarvis_tell(self, kind: str, text: str, title: str = "", priority: str = "normal") -> dict:
        return work.enqueue(self._desk(), kind, text, title, priority)

    def _t_jarvis_queue(self) -> dict:
        d = self._desk()
        return {**work.queue(d), "recent": work.events(d, 12)}

    def _t_jarvis_work(self, action: str, item: str = "", result: str = "") -> dict:
        d = self._desk()
        action = (action or "").strip().lower()
        if action in ("start", "resume"):
            return work.start(d, item)
        if action == "pause":
            return work.pause(d, item)
        if action in ("complete", "completed", "fail", "failed", "cancel", "cancelled"):
            outcome = {"complete": "completed", "fail": "failed", "cancel": "cancelled"}.get(action, action)
            return work.finish(d, item, outcome, result)
        raise InsanePrimeError("action is start, pause, resume, complete, fail or cancel")

    def _t_jarvis_checkpoint(self, item: str = "", goal: str = "", steps: Optional[list] = None,
                             next_step: Optional[int] = None, done_step: str = "", touched: Optional[list] = None,
                             tool_action: str = "", question: str = "", note: str = "") -> dict:
        return work.checkpoint(self._desk(), item, goal, steps, next_step, done_step, touched, tool_action,
                               question, note)

    def _t_jarvis_work_plan(self, plan: str, docs: Optional[list] = None, item: str = "") -> dict:
        return work.save_plan(self._desk(), item, plan, docs)

    def _t_jarvis_work_review(self, review: str, docs: Optional[list] = None, item: str = "",
                              suggestions: Optional[list] = None, deferred: Optional[list] = None) -> dict:
        return work.save_review(self._desk(), item, review, docs, suggestions, deferred)
