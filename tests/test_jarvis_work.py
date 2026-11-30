"""Jarvis's own Tell Jarvis queue and two-pass plan gate, for all his work (books, upgrades, research, computer
jobs): the InsanePrime engine on a Desk, the jarvis_* tools, the gate in ToolBox.call, the Studio wiring and the
Tell Jarvis tab."""
from __future__ import annotations

import json

import pytest

from fakes import FakeGemini
from jarvis_books.assistant.permissions import READ, SAFE, PermissionGate, level_of
from jarvis_books.assistant.tools import TABS, ToolBox
from jarvis_books.assistant.work_tools import GATE_FREE, WORK_DECLARATIONS
from jarvis_books.insaneprime import work
from jarvis_books.insaneprime.workspace import InsanePrimeError

REVIEW = "## Missed\nnothing\n## Additions\nnone\n## Deferred\nnone\n## Final plan\n1. do it\n"


@pytest.fixture
def desk(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "AGENTS.md").write_text("# Brief\nRead this first.\n", encoding="utf-8")
    return work.Desk(tmp_path / "home", app)


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def box(library, desk, tmp_path):
    from jarvis_books.computer.files import Computer
    from jarvis_books.jobs import JobManager
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.computer = Computer(tmp_path / "work", home=tmp_path, platform="linux")
    tools.work_desk = desk
    return tools


def test_the_tools_are_declared_and_gated():
    want = {"jarvis_tell": SAFE, "jarvis_queue": READ, "jarvis_work": SAFE, "jarvis_checkpoint": SAFE,
            "jarvis_work_plan": SAFE, "jarvis_work_review": SAFE}
    assert {d["name"] for d in WORK_DECLARATIONS} == set(want) == GATE_FREE
    for name, level in want.items():
        assert level_of(name) == level
    assert "tell jarvis" in TABS


def test_a_book_job_goes_through_plan_review_and_checkpoints(box, desk, tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("Chapter ideas\n", encoding="utf-8")
    t = box.call("jarvis_tell", {"kind": "task", "text": "Write chapters 4 to 6 of Midnight Rings",
                                 "priority": "high"})
    assert t["item"]["priority_label"] == "high" and t["item"]["needs_plan"]
    started = box.call("jarvis_work", {"action": "start"})
    assert started["item"]["phase"] == "planning"
    assert "jarvis_work_plan" in started["next"] and "insaneprime" not in started["next"]
    plan = box.call("jarvis_work_plan", {"plan": "1. read notes\n2. write", "docs": ["AGENTS.md", str(notes)]})
    assert "jarvis_work_review" in plan["next"]
    folder = desk.root / "jarvis" / "plans" / t["item"]["id"]
    state = json.loads((desk.root / "jarvis" / "state.json").read_text(encoding="utf-8"))
    read = next(i for i in state["items"] if i["id"] == t["item"]["id"])["plan_docs"]
    assert [d["path"] for d in read] == ["AGENTS.md", str(notes.resolve())] and (folder / "plan.md").is_file()
    assert box.call("jarvis_work_review", {"review": REVIEW, "docs": ["AGENTS.md", str(notes)]})["phase"] == "ready"
    cp = box.call("jarvis_checkpoint", {"steps": ["ch4", "ch5", "ch6"], "next_step": 1, "done_step": "ch4",
                                        "touched": [str(tmp_path / "book" / "ch4.md")], "tool_action": "write_chapter"})
    assert cp["item"]["checkpoint"]["touched"] == [str(tmp_path / "book" / "ch4.md")]
    q = box.call("jarvis_queue", {})
    assert q["active"]["id"] == t["item"]["id"] and q["recent"]
    done = box.call("jarvis_work", {"action": "complete", "result": "chapters 4-6 written"})
    assert done["item"]["status"] == "completed"
    assert "error" in box.call("jarvis_work", {"action": "explode"})


def test_nothing_that_needs_a_yes_runs_before_the_plan_and_review(box, tmp_path):
    target = tmp_path / "out.txt"
    asked = box.call("write_file", {"path": str(target), "content": "hi"})
    assert asked.get("needs_approval")  # no task going: the normal yes/no gate
    box.call("jarvis_tell", {"kind": "task", "text": "Upgrade Jarvis so he can make tables of contents"})
    box.call("jarvis_work", {"action": "start"})
    blocked = box.call("write_file", {"path": str(target), "content": "hi"})
    assert "plan" in blocked["error"] and "jarvis_work_plan" in blocked["error"]
    assert "error" in box.call("build_upgrade", {"request": "tables of contents"})
    assert "error" not in box.call("list_folder", {"path": str(tmp_path)})  # reading is never held up
    box.call("jarvis_work_plan", {"plan": "1. upgrade", "docs": ["AGENTS.md"]})
    assert "second-pass review" in box.call("write_file", {"path": str(target), "content": "hi"})["error"]
    box.call("jarvis_work_review", {"review": REVIEW, "docs": ["AGENTS.md"]})
    again = box.call("write_file", {"path": str(target), "content": "hi"})
    assert again.get("needs_approval") and not target.exists()  # the plan gate never skips the author's yes
    box.gate.answer(True, box.gate.pending.id)
    assert target.read_text() == "hi" and box.call("jarvis_queue", {})["active"]["phase"] == "building"


def test_a_paused_or_finished_task_lets_the_normal_gate_through(box, tmp_path):
    box.call("jarvis_tell", {"kind": "task", "text": "Research solar generators for a week"})
    box.call("jarvis_work", {"action": "start"})
    assert "error" in box.call("write_file", {"path": str(tmp_path / "a.txt"), "content": "x"})
    box.call("jarvis_work", {"action": "pause"})
    assert box.call("write_file", {"path": str(tmp_path / "a.txt"), "content": "x"}).get("needs_approval")
    assert box.work_gate("write_file") is None
    box.work_desk = None
    assert box.work_gate("write_file") is None and "error" in box.call("jarvis_queue", {})


def test_a_message_goes_ahead_of_jarvis_work_and_pauses_it(box, desk):
    own = work.enqueue(desk, "jarvis_plan", "Tidy the research notes")["item"]
    work.start(desk)
    told = box.call("jarvis_tell", {"kind": "message", "text": "Read me chapter 2 now", "priority": "do_first"})
    assert told["paused"] == own["id"]
    q = box.call("jarvis_queue", {})
    assert [i["id"] for i in q["waiting"]][:2] == [told["item"]["id"], own["id"]]


def test_work_going_when_jarvis_closed_needs_resume_after_a_restart(desk, monkeypatch):
    it = work.enqueue(desk, "task", "Run the nationwide deal scan and save the best ten")["item"]
    work.start(desk)
    monkeypatch.setattr(work, "SESSION", "a-new-run")  # Jarvis started again
    q = work.queue(desk)
    assert q["active"] is None and [i["id"] for i in q["needs_resume"]] == [it["id"]]
    assert work.start(desk, it["id"])["item"]["status"] == "active"


def test_documents_must_exist_and_stay_inside_the_app_when_relative(desk, tmp_path):
    work.enqueue(desk, "task", "Fix the reminder bug")
    work.start(desk)
    with pytest.raises(InsanePrimeError):
        work.save_plan(desk, "", "plan", ["missing.md"])
    with pytest.raises(InsanePrimeError):
        work.save_plan(desk, "", "plan", ["../secret.txt"])
    with pytest.raises(InsanePrimeError, match="documents read"):
        work.save_plan(desk, "", "plan", [])
    work.save_plan(desk, "", "plan", ["AGENTS.md"])
    with pytest.raises(InsanePrimeError, match="## Missed"):
        work.save_review(desk, "", "looks fine", ["AGENTS.md"])


def test_the_studio_shares_one_queue_with_every_channel(tmp_path):
    from conftest import hardware
    from jarvis_books.studio import Studio
    from jarvis_books.upgrade import app_root
    s = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
               engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    try:
        assert s.tools.work_desk is s.war_tools.work_desk is s.work_desk
        assert s.work_desk.root == s.home and s.work_desk.docs_root == app_root()
        names = {d["name"] for d in s.tools.select("add a task: after that, write chapter 3")}
        assert "jarvis_tell" in names
    finally:
        s.close()


def test_the_tell_jarvis_panel(qapp, desk):
    from jarvis_books.ui.tell_panel import TellPanel
    panel = TellPanel(lambda: desk, lambda d: "Jarvis's work queue", "Tell Jarvis")
    notes = []
    panel.told.connect(notes.append)
    assert panel.refresh()["active"] is None and not panel.pause_btn.isEnabled()
    panel.priority.setCurrentIndex(panel.priority.findData("do_first"))
    panel.tell_text.setPlainText("Make the audiobook for Midnight Rings")
    assert panel.tell("task")
    assert "jarvis_queue" in notes[-1] and "Make the audiobook" in notes[-1] and panel.queue_list.count() == 1
    work.start(desk)
    panel.refresh()
    assert "Make the audiobook" in panel.working.text() and panel.pause_btn.isEnabled()
    assert panel.pause_work() and panel.resume_btn.isEnabled()
    assert panel.resume_work() and "Resume" in notes[-1]
    assert work.queue(desk)["active"] is not None
    work.pause(desk)
    panel.refresh()
    panel.queue_list.setCurrentRow(0)
    panel.ask = lambda title, text: True
    assert panel.cancel_work() and work.queue(desk)["waiting"] == []
    assert not panel.tell("message", "   ")


def test_a_declined_action_leaves_the_reviewed_plan_open_to_change(box, tmp_path):
    box.call("jarvis_tell", {"kind": "task", "text": "Clean up my Downloads folder"})
    box.call("jarvis_work", {"action": "start"})
    box.call("jarvis_work_plan", {"plan": "1. delete old installers", "docs": ["AGENTS.md"]})
    box.call("jarvis_work_review", {"review": REVIEW, "docs": ["AGENTS.md"]})
    assert box.call("write_file", {"path": str(tmp_path / "x.txt"), "content": "x"}).get("needs_approval")
    assert box.call("jarvis_queue", {})["active"]["phase"] == "ready"  # nothing ran yet
    box.gate.answer(False, box.gate.pending.id)
    assert box.call("jarvis_work_plan", {"plan": "1. only move them", "docs": ["AGENTS.md"]})["phase"] == "reviewing"
    box.call("jarvis_work_review", {"review": REVIEW, "docs": ["AGENTS.md"]})
    box.call("write_file", {"path": str(tmp_path / "x.txt"), "content": "x"})
    box.gate.answer(True, box.gate.pending.id)
    assert (tmp_path / "x.txt").read_text() == "x"
    assert box.call("jarvis_queue", {})["active"]["phase"] == "building"


def test_an_approved_action_is_refused_if_a_new_task_started_while_it_waited(box, tmp_path):
    asked = box.call("write_file", {"path": str(tmp_path / "y.txt"), "content": "y"})
    assert asked.get("needs_approval")
    box.call("jarvis_tell", {"kind": "task", "text": "Upgrade the reminders"})
    box.call("jarvis_work", {"action": "start"})
    outcome = box.gate.answer(True, box.gate.pending.id)
    assert "plan" in outcome["result"]["error"] and not (tmp_path / "y.txt").exists()


def test_a_queue_note_never_answers_an_open_yes_no_question(box, library, tmp_path):
    from jarvis_books.assistant.chat import Assistant
    from tests.test_permissions import FakeEngine
    box.call("write_file", {"path": str(tmp_path / "z.txt"), "content": "z"})
    pending = box.gate.pending
    assert pending is not None
    Assistant(FakeEngine(), library, box).send("(Jarvis's work queue: the author pressed Resume on 'yes do it'.)",
                                           for_jarvis=True)
    assert box.gate.pending is pending and not (tmp_path / "z.txt").exists()


def test_big_jobs_offer_the_queue_tools_to_small_models(box):
    for ask in ("Write chapters 4 to 6 of Midnight Rings", "research solar generators for me",
                "make the audiobook for my book"):
        assert "jarvis_tell" in {d["name"] for d in box.select(ask)}, ask


def _reviewed(box, text):
    item = box.call("jarvis_tell", {"kind": "task", "text": text, "priority": "do_first"})["item"]["id"]
    box.call("jarvis_work", {"action": "start", "item": item})
    box.call("jarvis_work_plan", {"plan": "1. " + text, "docs": ["AGENTS.md"]})
    box.call("jarvis_work_review", {"review": REVIEW, "docs": ["AGENTS.md"]})


def test_an_action_asked_under_one_plan_never_runs_under_another(box, tmp_path):
    _reviewed(box, "Sort the photos")
    box.call("write_file", {"path": str(tmp_path / "a.txt"), "content": "a"})
    waiting = box.gate.pending
    box.call("jarvis_work_plan", {"plan": "1. sort them by year instead", "docs": ["AGENTS.md"]})
    box.call("jarvis_work_review", {"review": REVIEW, "docs": ["AGENTS.md"]})  # same task, a replacement plan
    out = box.gate.answer(True, waiting.id)
    assert "changed while this waited" in out["result"]["error"] and not (tmp_path / "a.txt").exists()
    assert box.call("jarvis_queue", {})["active"]["phase"] == "ready"


def test_an_action_for_one_task_never_locks_another_tasks_plan(box, tmp_path):
    _reviewed(box, "Sort the photos")
    box.call("write_file", {"path": str(tmp_path / "b.txt"), "content": "b"})
    waiting = box.gate.pending
    box.call("jarvis_work", {"action": "pause"})
    _reviewed(box, "Back up the books")
    out = box.gate.answer(True, waiting.id)
    assert "changed while this waited" in out["result"]["error"] and not (tmp_path / "b.txt").exists()
    q = box.call("jarvis_queue", {})
    assert q["active"]["title"].startswith("Back up") and q["active"]["phase"] == "ready"
