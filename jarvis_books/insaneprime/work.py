"""Tell Jarvis: the author's messages, tasks and suggestions for a game, Jarvis's work on them, and the two-pass
plan gate (InsanePrime spec section 7 and the CI/CD guide section 9).

Everything lives in the game's jarvis/ folder so it survives restarts: state.json (the queue and each item's
checkpoint, written atomically), events.jsonl (append-only history) and plans/<item>/ (request.md, plan.md,
review.md, status.json). The author's requests outrank Jarvis's own ideas, and a new one pauses the current work
at its last checkpoint; finishing it brings the paused work back to the top of the queue. Work that was going when
Jarvis closed comes back as "needs resume" and waits for the author instead of repeating anything by itself.

A task needs a plan before building: Jarvis saves plan.md after reading the project documents, rereads them for
review.md (what the plan missed, additions, what's deferred, the final plan), and only then may he propose
changes to the game's files for it.

The same queue and gate run for all of Jarvis on a Desk (his own folder, documents anywhere on the computer):
books, upgrades, research and computer jobs. Hints name the tools of whichever one it is."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from jarvis_books.insaneprime.workspace import GameProject, InsanePrimeError, _now, replace_file, safe_path

SCHEMA = 1
SESSION = uuid.uuid4().hex  # this run of Jarvis; active work from another run was interrupted by a restart
KINDS = ("message", "task", "suggestion", "jarvis_plan")
USER_KINDS = ("message", "task", "suggestion")
PLANNED_KINDS = ("task", "jarvis_plan")
PRIORITIES = {"normal": 0, "high": 1, "do_first": 2}
OPEN = ("queued", "active", "paused", "needs_user", "needs_resume")
CLOSED = ("completed", "failed", "cancelled")
PHASES = ("planning", "reviewing", "ready", "building", "blocked", "complete")
REVIEW_SECTIONS = ("missed", "additions", "deferred", "final plan")
DOC_SUFFIXES = (".md", ".txt", ".json", ".yml", ".yaml", ".cfg", ".godot", ".gd", ".tscn", ".py", ".cs", ".csproj")
MAX_DOC_BYTES = 5_000_000
MAX_TEXT = 100_000
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


@dataclass(frozen=True)
class Desk:
    """All of Jarvis's own work: the queue lives in root/jarvis, plans can name documents anywhere on the computer
    (relative paths start at docs_root, the app's own folder), and the hints name the jarvis_* tools."""
    root: Path
    docs_root: Path
    name: str = "Jarvis"
    tools: str = "jarvis"
    anywhere: bool = True


def _tool(project, action: str) -> str:
    return f"{getattr(project, 'tools', 'insaneprime')}_{action}"


def _lock(project: GameProject) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(project.root), threading.Lock())


def jarvis_path(root: Path, *parts: str) -> Path:
    """A file under the game's jarvis/ folder; a jarvis folder linked outside the game is refused."""
    return safe_path(root, "/".join(("jarvis",) + parts))


def _write(path: Path, text: str) -> None:
    """Write a temporary file, flush it to disk, then replace: a crash leaves the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    replace_file(tmp, path)


def _event(project: GameProject, event: str, item: str = "", **detail) -> dict:
    entry = {"at": _now(), "event": event, "item": item, **detail}
    file = jarvis_path(project.root, "events.jsonl")
    file.parent.mkdir(parents=True, exist_ok=True)
    with open(file, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def events(project: GameProject, limit: int = 40) -> list[dict]:
    file = jarvis_path(project.root, "events.jsonl")
    if not file.is_file():
        return []
    out = []
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _load(project: GameProject) -> dict:
    file = jarvis_path(project.root, "state.json")
    if not file.is_file():
        return {"schemaVersion": SCHEMA, "sequence": 0, "items": []}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InsanePrimeError(f"{file} can't be read ({exc}); restore it from OneDrive's version history, or "
                               "rename it to start an empty queue (jarvis/events.jsonl keeps the history)") from exc
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA or not isinstance(data.get("items"), list):
        raise InsanePrimeError(f"{file} is schema version {data.get('schemaVersion') if isinstance(data, dict) else None!r}; "
                               f"this Jarvis reads version {SCHEMA}. Update Jarvis, or restore an older copy")
    changed = False
    for it in data["items"]:
        if it["status"] == "active" and it.get("session") != SESSION:
            it["status"] = "needs_resume"
            it["updated"] = _now()
            changed = True
            _event(project, "needs_resume", it["id"], title=it["title"],
                   detail="Jarvis closed while working on this; it waits for the author to resume it")
    if changed:
        _save(project, data)
    return data


def _save(project: GameProject, data: dict) -> None:
    _write(jarvis_path(project.root, "state.json"), json.dumps(data, indent=2) + "\n")


def _rank(it: dict) -> tuple:
    """The author's requests first, then by priority; a request that paused work goes before it; then by order."""
    return (0 if it["kind"] in USER_KINDS else 1, -it["priority"], 0 if it.get("jumped") else 1, it["sequence"])


def _find(data: dict, item_id: str) -> dict:
    it = next((i for i in data["items"] if i["id"] == str(item_id or "").strip()), None)
    if it is None:
        raise InsanePrimeError(f"no work item {item_id!r}; the queue lists them")
    return it


def _active(data: dict) -> Optional[dict]:
    return next((i for i in data["items"] if i["status"] == "active"), None)


def _public(it: dict) -> dict:
    out = {k: it.get(k) for k in ("id", "kind", "title", "status", "priority_label", "created", "updated",
                                  "needs_plan", "phase", "result")}
    out["text"] = it["text"]
    if it.get("checkpoint"):
        out["checkpoint"] = it["checkpoint"]
    return out


def _clean(text: str, what: str, limit: int = MAX_TEXT) -> str:
    text = (text or "").strip()
    if not text:
        raise InsanePrimeError(f"{what} is empty")
    if len(text) > limit:
        raise InsanePrimeError(f"{what} is too long ({len(text)} characters, the most is {limit})")
    return text


def enqueue(project: GameProject, kind: str, text: str, title: str = "", priority: str = "normal") -> dict:
    """Record a request exactly as given. An author's request pauses work of the same or lower priority."""
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise InsanePrimeError(f"kind is one of {', '.join(KINDS)}")
    label = (priority or "normal").strip().lower().replace(" ", "_")
    if label not in PRIORITIES:
        raise InsanePrimeError(f"priority is one of {', '.join(PRIORITIES)}")
    text = _clean(text, "the request")
    with _lock(project):
        data = _load(project)
        data["sequence"] += 1
        now = _now()
        it = {"id": uuid.uuid4().hex[:8], "kind": kind, "title": (title or text.splitlines()[0]).strip()[:80],
              "text": text, "priority": PRIORITIES[label], "priority_label": label, "sequence": data["sequence"],
              "status": "queued", "created": now, "updated": now, "needs_plan": kind in PLANNED_KINDS,
              "phase": "planning" if kind in PLANNED_KINDS else None, "checkpoint": None, "result": None}
        data["items"].append(it)
        paused = None
        current = _active(data)
        if current and kind in USER_KINDS and (current["kind"] not in USER_KINDS or it["priority"] >= current["priority"]):
            current["status"] = "paused"
            current["updated"] = now
            paused = current["id"]
            it["jumped"] = True
        _save(project, data)
    _event(project, "queued", it["id"], kind=kind, priority=label, title=it["title"])
    if paused:
        _event(project, "paused", paused, detail=f"paused at its last checkpoint for {it['id']}: {it['title']}")
    out = {"item": _public(it), "paused": paused, "position": queue(project)["order"].index(it["id"]) + 1}
    if paused:
        out["next"] = (f"say the current work ({paused}) is paused at its checkpoint; start {it['id']} first, and "
                       f"resume {paused} when it's done")
    return out


def queue(project: GameProject) -> dict:
    with _lock(project):
        data = _load(project)
    items = [i for i in data["items"] if i["status"] in OPEN]
    waiting = sorted((i for i in items if i["status"] in ("queued", "paused")), key=_rank)
    active = _active(data)
    return {"active": _public(active) if active else None,
            "needs_resume": [_public(i) for i in items if i["status"] == "needs_resume"],
            "needs_user": [_public(i) for i in items if i["status"] == "needs_user"],
            "waiting": [_public(i) for i in waiting], "order": [i["id"] for i in waiting],
            "done": [_public(i) for i in data["items"] if i["status"] in CLOSED][-10:]}


def _transition(project: GameProject, item_id: str, change) -> dict:
    with _lock(project):
        data = _load(project)
        it = _find(data, item_id) if item_id else None
        it = change(data, it)
        it["updated"] = _now()
        _save(project, data)
    return it


def start(project: GameProject, item_id: str = "") -> dict:
    """Start (or resume) an item: the one named, else the first in the queue. One item is worked on at a time."""
    def go(data, it):
        current = _active(data)
        if it is None:
            waiting = sorted((i for i in data["items"] if i["status"] in ("queued", "paused")), key=_rank)
            if not waiting:
                raise InsanePrimeError("nothing is waiting in the queue")
            it = waiting[0]
        if current is not None and current is not it:
            raise InsanePrimeError(f"Jarvis is working on {current['id']} ({current['title']}); pause or finish it first")
        if it["status"] not in ("queued", "paused", "needs_resume", "needs_user", "active"):
            raise InsanePrimeError(f"{it['id']} is {it['status']}")
        it["status"] = "active"
        it["session"] = SESSION
        if it.get("checkpoint"):
            it["checkpoint"]["question"] = None  # starting it again is the author's answer
        return it
    it = _transition(project, item_id, go)
    resumed = bool(it.get("checkpoint"))
    _event(project, "resumed" if resumed else "started", it["id"], title=it["title"])
    out = {"item": _public(it)}
    if it["needs_plan"] and it["phase"] in ("planning", "reviewing"):
        plan, review = _tool(project, "work_plan"), _tool(project, "work_review")
        out["next"] = (f"read the documents this needs in full, then {plan}; reread them and {review} before "
                       "changing anything" if it["phase"] == "planning" else
                       f"reread the documents and save {review} before changing anything")
    elif resumed:
        cp = it["checkpoint"]
        out["next"] = f"continue from step {cp.get('next_step', 0) + 1}: don't redo the completed steps"
    return out


def pause(project: GameProject, item_id: str = "") -> dict:
    def go(data, it):
        it = it or _active(data)
        if it is None or it["status"] != "active":
            raise InsanePrimeError("nothing is being worked on")
        it["status"] = "paused"
        return it
    it = _transition(project, item_id, go)
    _event(project, "paused", it["id"], detail="paused by request at its last checkpoint")
    return {"item": _public(it)}


def checkpoint(project: GameProject, item_id: str = "", goal: str = "", steps: Optional[list] = None,
               next_step: Optional[int] = None, done_step: str = "", touched: Optional[list] = None,
               tool_action: str = "", question: str = "", note: str = "") -> dict:
    """Save where the work is: its goal, steps, the next step, what's done, files touched and tools run. A question
    for the author puts the item in needs_user."""
    def go(data, it):
        it = it or _active(data)
        if it is None:
            raise InsanePrimeError("nothing is being worked on; start an item first")
        if it["status"] not in ("active", "needs_user"):
            raise InsanePrimeError(f"{it['id']} is {it['status']}; start or resume it first")
        cp = dict(it.get("checkpoint") or {"goal": "", "steps": [], "next_step": 0, "completed": [], "touched": [],
                                           "tool_actions": [], "question": None})
        if goal:
            cp["goal"] = goal.strip()[:2000]
        if steps is not None:
            cp["steps"] = [str(s).strip()[:500] for s in steps if str(s).strip()][:100]
        if done_step:
            cp["completed"] = (cp["completed"] + [done_step.strip()[:500]])[-200:]
        if next_step is not None:
            if next_step < 0 or (cp["steps"] and next_step > len(cp["steps"])):
                raise InsanePrimeError(f"next_step is 0 to {len(cp['steps'])}")
            cp["next_step"] = int(next_step)
        for rel in touched or ():
            rel = (str(Path(str(rel)).expanduser()) if getattr(project, "anywhere", False) else
                   str(safe_path(project.root, str(rel)).relative_to(project.root.resolve())).replace("\\", "/"))
            if rel not in cp["touched"]:
                cp["touched"].append(rel)
        if tool_action:
            cp["tool_actions"] = (cp["tool_actions"] + [tool_action.strip()[:300]])[-50:]
        if question.strip():  # waits for the author; only starting it again (their answer) makes it active
            cp["question"] = question.strip()[:2000]
            it["status"] = "needs_user"
        cp["saved"] = _now()
        it["checkpoint"] = cp
        return it
    it = _transition(project, item_id, go)
    if it["needs_plan"]:
        _status(project, it, active_step=it["checkpoint"]["next_step"])
    _event(project, "question" if it["status"] == "needs_user" else "checkpoint", it["id"],
           detail=(question or note or done_step)[:500])
    return {"item": _public(it)}


def finish(project: GameProject, item_id: str, outcome: str, result: str) -> dict:
    """Close an item: completed (its result is saved or confirmed), failed or cancelled (with a partial-work note).
    Returns what to work on next; a paused item comes back first."""
    outcome = (outcome or "").strip().lower()
    if outcome not in CLOSED:
        raise InsanePrimeError(f"outcome is one of {', '.join(CLOSED)}")
    result = _clean(result, "the result" if outcome == "completed" else "the note", 5000)

    def go(data, it):
        it = it or _active(data)
        if it is None:
            raise InsanePrimeError("say which item")
        if it["status"] in CLOSED:
            raise InsanePrimeError(f"{it['id']} was already {it['status']}")
        if outcome == "completed" and it["status"] not in ("active", "needs_user"):
            raise InsanePrimeError(f"{it['id']} is {it['status']}; only work in progress can be completed")
        if outcome == "completed" and it["needs_plan"] and it["phase"] not in ("ready", "building"):
            raise InsanePrimeError(f"{it['id']} has no saved plan and second review yet, so it can't be complete")
        it["status"] = outcome
        it["result"] = result
        if it["needs_plan"]:
            it["phase"] = "complete" if outcome == "completed" else "blocked"
        return it
    it = _transition(project, item_id, go)
    if it["needs_plan"]:
        _status(project, it, outcome=outcome)
    _event(project, outcome, it["id"], detail=result[:500])
    q = queue(project)
    nxt = q["waiting"][0] if q["waiting"] else None
    return {"item": _public(it), "next_item": nxt,
            "next": (f"resume {nxt['id']} ({nxt['title']}) from its checkpoint" if nxt and nxt["status"] == "paused"
                     else f"start {nxt['id']} ({nxt['title']})" if nxt else "the queue is empty")}


# ---- the two-pass plan gate
def _plan_dir(project: GameProject, it: dict) -> Path:
    return jarvis_path(project.root, "plans", it["id"])


def _status(project: GameProject, it: dict, **extra) -> dict:
    file = _plan_dir(project, it) / "status.json"
    try:
        old = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
    except ValueError:
        old = {}
    cp = it.get("checkpoint") or {}
    status = {**old, "schemaVersion": SCHEMA, "workItemId": it["id"], "phase": it["phase"],
              "activeStep": extra.pop("active_step", old.get("activeStep", 0)),
              "completedSteps": cp.get("completed", old.get("completedSteps", [])),
              "deferred": old.get("deferred", []), "links": old.get("links", {}),
              "lastReportUtc": _now(), **extra}
    _write(file, json.dumps(status, indent=2) + "\n")
    return status


def plan_status(project: GameProject, item_id: str) -> dict:
    with _lock(project):
        it = _find(_load(project), item_id)
    folder = _plan_dir(project, it)
    out = {"item": it["id"], "phase": it["phase"], "needs_plan": it["needs_plan"],
           "files": sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []}
    if (folder / "status.json").is_file():
        out["status"] = json.loads((folder / "status.json").read_text(encoding="utf-8"))
    return out


def _doc(project: GameProject, path: str) -> dict:
    """A project document: a path inside the game, or a document file elsewhere on this computer."""
    text = (path or "").strip()
    p = Path(text).expanduser()
    base = Path(getattr(project, "docs_root", project.root)).resolve()
    f = p if p.is_absolute() else safe_path(base, text)
    f = f.resolve()
    if not f.is_file():
        raise InsanePrimeError(f"there's no document {path!r}")
    if f.suffix.lower() not in DOC_SUFFIXES:
        raise InsanePrimeError(f"{path} isn't a document ({', '.join(DOC_SUFFIXES)})")
    data = f.read_bytes()
    if len(data) > MAX_DOC_BYTES:
        raise InsanePrimeError(f"{path} is too big to count as a document")
    shown = str(f.relative_to(base)).replace("\\", "/") if base in f.parents else str(f)
    return {"path": shown, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def _docs(project: GameProject, docs: Optional[list]) -> list[dict]:
    if not docs:
        raise InsanePrimeError("list the documents read in full (the design files, guides and specs it needs)")
    out, seen = [], set()
    for d in docs:
        info = _doc(project, str(d))
        if info["path"] not in seen:
            seen.add(info["path"])
            out.append(info)
    return out


def _table(docs: list[dict]) -> str:
    return "\n".join(f"| {d['path']} | {d['bytes']} | {d['sha256'][:16]} |" for d in docs)


def save_plan(project: GameProject, item_id: str, plan_text: str, docs: list) -> dict:
    """Pass one: the request, the documents read in full and the ordered plan. A new plan needs a new review."""
    plan_text = _clean(plan_text, "the plan")
    read = _docs(project, docs)

    def go(data, it):
        it = it or _active(data)
        if it is None:
            raise InsanePrimeError("start the task first")
        if not it["needs_plan"]:
            raise InsanePrimeError(f"{it['id']} is a {it['kind']}; only tasks need a plan")
        if it["status"] in CLOSED:
            raise InsanePrimeError(f"{it['id']} was already {it['status']}")
        if it["status"] != "active":
            raise InsanePrimeError(f"{it['id']} is {it['status']}; start it first")
        if it["phase"] not in ("planning", "reviewing", "ready", "blocked"):
            raise InsanePrimeError(f"{it['id']} is already {it['phase']}; finish or cancel it and ask again")
        it["phase"] = "reviewing"
        it["plan_docs"] = read
        return it
    it = _transition(project, item_id, go)
    folder = _plan_dir(project, it)
    if not (folder / "request.md").is_file():
        _write(folder / "request.md", f"# {it['title']}\n\n- Kind: {it['kind']}\n- Priority: {it['priority_label']}\n"
                                      f"- Received (UTC): {it['created']}\n\n## Request\n\n{it['text']}\n")
    if (folder / "review.md").is_file():  # the earlier review was of an earlier plan
        (folder / "review.md").replace(folder / f"review.superseded-{_now().replace(':', '')}.md")
    _write(folder / "plan.md", f"# Plan for {it['title']}\n\nSaved (UTC): {_now()}\n\n## Documents read\n\n"
                               f"| Document | Bytes | SHA-256 |\n|---|---|---|\n{_table(read)}\n\n{plan_text}\n")
    _status(project, it)
    _event(project, "planned", it["id"], docs=[d["path"] for d in read])
    return {"item": it["id"], "phase": "reviewing", "plan": f"jarvis/plans/{it['id']}/plan.md",
            "next": "tell the author the plan in a few lines; then reread every document and save "
                    f"{_tool(project, 'work_review')} before building"}


def save_review(project: GameProject, item_id: str, review_text: str, docs: list,
                suggestions: Optional[list] = None, deferred: Optional[list] = None) -> dict:
    """Pass two: the documents reread, what the plan missed, additions, what's deferred and the final plan.
    Optional ideas that don't serve this request go to the queue as Jarvis's own suggestions."""
    review_text = _clean(review_text, "the review")
    low = review_text.lower()
    missing = [s for s in REVIEW_SECTIONS if not re.search(rf"^#+\s*{s}", low, re.M)]
    if missing:
        raise InsanePrimeError("the review needs these headings: " + ", ".join(f"## {s.title()}" for s in missing))
    reread = _docs(project, docs)

    def go(data, it):
        it = it or _active(data)
        if it is None:
            raise InsanePrimeError("start the task first")
        if it["status"] != "active":
            raise InsanePrimeError(f"{it['id']} is {it['status']}; start it first")
        if it["phase"] != "reviewing" or not it.get("plan_docs"):
            raise InsanePrimeError(f"{it['id']} needs its first-pass plan saved first ({_tool(project, 'work_plan')})")
        have = {d["path"] for d in reread}
        skipped = [d["path"] for d in it["plan_docs"] if d["path"] not in have]
        if skipped:
            raise InsanePrimeError("reread these documents for the review too: " + ", ".join(skipped))
        it["phase"] = "ready"
        it["review_round"] = it.get("review_round", 0) + 1
        return it
    it = _transition(project, item_id, go)
    before = {d["path"]: d["sha256"] for d in it["plan_docs"]}
    changed = [d["path"] for d in reread if d["path"] in before and before[d["path"]] != d["sha256"]]
    folder = _plan_dir(project, it)
    _write(folder / "review.md", f"# Second-pass review for {it['title']}\n\nSaved (UTC): {_now()}\n\n"
                                 f"## Documents reread\n\n| Document | Bytes | SHA-256 |\n|---|---|---|\n{_table(reread)}\n\n"
                                 + (f"Changed since the plan: {', '.join(changed)}\n\n" if changed else "")
                                 + f"{review_text}\n")
    queued = [enqueue(project, "jarvis_plan", str(s), priority="normal")["item"]["id"]
              for s in (suggestions or []) if str(s).strip()]
    _status(project, it, deferred=[str(d).strip()[:300] for d in (deferred or []) if str(d).strip()] + queued)
    _event(project, "reviewed", it["id"], changed_docs=changed, suggestions=queued)
    return {"item": it["id"], "phase": "ready", "review": f"jarvis/plans/{it['id']}/review.md",
            "docs_changed_since_plan": changed, "queued_suggestions": queued,
            "next": "tell the author what the review added; building may start now"}


def build_stamp(project: GameProject) -> Optional[tuple]:
    """Which reviewed plan a change would be made under: (item id, review round) of the active task, else None."""
    with _lock(project):
        it = _active(_load(project))
    return (it["id"], it.get("review_round", 0)) if it and it["needs_plan"] else None


def require_build(project: GameProject, mark: bool = True) -> Optional[str]:
    """Called before Jarvis changes a game file. The active task must have its plan and review saved; the first
    change moves it to building (mark=False only checks, for a change still waiting on the author's yes).
    Returns the active item's id, or None when no task is being worked on."""
    with _lock(project):
        data = _load(project)
        it = _active(data)
        if it is None or not it["needs_plan"]:
            return it["id"] if it else None
        if it["phase"] in ("planning", "reviewing"):
            raise InsanePrimeError(f"Jarvis is working on {it['id']} ({it['title']}) and hasn't saved its "
                                   + ("plan" if it["phase"] == "planning" else "second-pass review")
                                   + " yet; save it before changing any file")
        first = mark and it["phase"] == "ready"
        if first:
            it["phase"] = "building"
            it["updated"] = _now()
            _save(project, data)
    if first:
        _status(project, it)
        _event(project, "building", it["id"])
    return it["id"]
