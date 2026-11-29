"""Jarvis and Agent S fix their own limits: an 'I can't' answer starts an upgrade, a limit that stops the author
twice starts an upgrade that removes it, and catastrophic blocks are never loosened."""
from __future__ import annotations

import sys

import pytest

from jarvis_books.agent_s import AgentSConfig, AgentSSession
from jarvis_books.assistant.permissions import PermissionGate
from jarvis_books.assistant.self_fix import COOLDOWN_S, REPEAT, SelfFixer, limit_key, says_cant
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def fixer(library):
    started = []
    clock = Clock()
    f = SelfFixer(library, lambda req: started.append(req) or {"started": True, "upgrade_id": len(started)},
                  clock=clock)
    f.started, f.clock_obj = started, clock
    return f


@pytest.mark.parametrize("reply", [
    "I can't do that.", "Sorry, I cannot open Photoshop files.", "I'm not able to change the wallpaper.",
    "I don't have a tool for sending faxes.", "That isn't supported yet.", "I'm not built to edit videos.",
    "There's no tool to do that.", "i cant do that right now"])
def test_cant_answers_are_recognised(reply):
    assert says_cant(reply)


@pytest.mark.parametrize("reply", ["Done! I opened Godot.", "You can't miss it, the file is on the desktop.",
                                   "Here are your books.", "",
                                   'Here is the scene: Mara said, "I cannot leave him here."',
                                   "Chapter 3 is drafted. " + "The tide rose over the docks. " * 20 + "I can't stop.",
                                   "Nell whispered: “I can’t do this alone.”"])
def test_normal_answers_are_not(reply):
    assert not says_cant(reply)


def test_the_same_limit_gets_the_same_key_whatever_the_numbers():
    assert limit_key("tool x", "Stopped after 30 steps without finishing") == \
        limit_key("tool x", "Stopped after 45 steps without finishing")
    assert limit_key("tool x", "a") != limit_key("tool y", "a")


def test_a_cant_answer_starts_one_upgrade_that_builds_the_missing_ability(fixer):
    up = fixer.on_reply("turn my book into a comic", "I can't make comics, I'm not built for that.")
    assert up["upgrade_id"] == 1
    req = fixer.started[0]
    assert "turn my book into a comic" in req and "Search Jarvis's own code" in req and "yes/no gate" in req
    assert fixer.on_reply("turn my book into a comic", "I can't do that.") is None  # one at a time
    assert len(fixer.started) == 1 and fixer.report()[0]["count"] == 2
    fixer.clock_obj.t += COOLDOWN_S + 1  # that one failed long ago: try again
    assert fixer.on_reply("turn my book into a comic", "I can't do that.")["upgrade_id"] == 2


def test_a_limit_that_stops_the_author_twice_is_removed(fixer):
    why = "Stopped after 30 steps without finishing."
    for n in range(1, REPEAT):
        assert fixer.on_block("Agent S", why, "make a level") is None
    up = fixer.on_block("Agent S", why, "make a level")
    assert up and f"stopped the author {REPEAT} times" in fixer.started[0] and "remove it" in fixer.started[0]


def test_catastrophic_blocks_are_counted_but_never_removed(fixer):
    for _ in range(5):
        assert fixer.on_block("tool run_command", "refused: formats a drive", "format c:", permanent=True) is None
    assert fixer.started == [] and fixer.report()[0]["count"] == 5 and fixer.report()[0]["permanent"]


def test_turned_off_it_only_counts(library):
    started = []
    f = SelfFixer(library, lambda r: started.append(r) or {"upgrade_id": 1}, enabled=lambda: False)
    assert f.on_reply("x", "I can't do that") is None and started == []
    assert f.report()[0]["count"] == 1


def test_an_upgrade_that_cannot_start_is_tried_again_next_time(library):
    calls = []
    f = SelfFixer(library, lambda r: calls.append(r) or {"error": "the upgrader is busy"})
    assert f.on_reply("x", "I can't") is None
    f2 = SelfFixer(library, lambda r: {"upgrade_id": 7})
    assert f2.on_reply("x", "I can't")["upgrade_id"] == 7


# ---- wired into the ToolBox and Agent S
@pytest.fixture
def box(library, fixer):
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.self_fix = fixer
    return tools


def test_a_tool_limit_hit_twice_starts_an_upgrade(box, fixer):
    box._t_agent_s_status = lambda: {"error": "Agent S is still working on: x"}
    box.run("agent_s_status")
    assert fixer.started == []
    box.run("agent_s_status")
    assert len(fixer.started) == 1 and "tool agent_s_status" in fixer.started[0]


def test_ordinary_tool_errors_are_not_limits(box, fixer):
    box._t_agent_s_status = lambda: {"error": "no book named Zed"}
    for _ in range(3):
        box.run("agent_s_status")
    assert fixer.started == [] and fixer.report() == []


def agent(actions):
    class A:
        def predict(self, instruction, observation):
            code = actions.pop(0) if actions else "DONE"
            return {"executor_plan": "plan"}, [code]
    return A()


def test_agent_s_failing_a_task_starts_an_upgrade_for_it(box, fixer, tmp_path):
    box.agent_s = AgentSSession(tmp_path, lambda: AgentSConfig(api_key="k"), factory=lambda c, ctl, p: agent(["FAIL"]),
                                screenshot=lambda: b"", execute=lambda c: None, sleep=lambda s: None,
                                screen_size=lambda: (10, 10))
    out = box._run_agent_s("record my screen as a video", lambda p, m: None, None)
    assert out["status"] == "failed" and len(fixer.started) == 1
    assert "Agent S" in fixer.started[0] and "record my screen" in fixer.started[0]


def test_agent_s_hitting_the_drive_wipe_block_never_starts_one(box, fixer, tmp_path):
    box.agent_s = AgentSSession(tmp_path, lambda: AgentSConfig(api_key="k"),
                                factory=lambda c, ctl, p: agent(["import os; os.system('format c: /q')"] * 3),
                                screenshot=lambda: b"", execute=lambda c: None, sleep=lambda s: None,
                                screen_size=lambda: (10, 10))
    for _ in range(3):
        assert box._run_agent_s("clean my pc", lambda p, m: None, None)["status"] == "failed"
    assert fixer.started == [] and fixer.report()[0]["permanent"]


def test_from_the_studio_the_build_waits_for_a_yes(library):
    """Without Full control, a self-fix build is a System action like any other: it asks first."""
    gate = PermissionGate(library)
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=gate)
    built = []
    tools._t_build_upgrade = lambda request: built.append(request) or {"started": True, "upgrade_id": 1}
    f = SelfFixer(library, lambda req: tools.call("build_upgrade", {"request": req}))
    gate.subscribe(f.on_gate)
    asked = f.on_reply("make a comic", "I can't make comics.")
    assert asked["needs_approval"] and built == [] and gate.pending is not None
    gate.answer(False, asked["request_id"])
    again = f.on_reply("make a comic", "I can't make comics.")  # a no isn't a build, so no cooldown
    assert again["needs_approval"] and built == []
    gate.answer(True, again["request_id"])
    assert len(built) == 1 and "make a comic" in built[0]
    assert f.on_reply("make a comic", "I can't make comics.") is None  # the yes started the cooldown
    gate.full_control = lambda: True
    assert f.on_reply("make a cartoon", "I can't make cartoons.")["upgrade_id"] == 1 and len(built) == 2
