"""Agent S inside Jarvis: the switch (typed or spoken), tasks behind the yes/no gate, the Windows code runner,
Jarvis's refusal list, stopping, and the real gui-agents package built with Jarvis's patches."""
from __future__ import annotations

import sys
import threading
import time

import pytest

from jarvis_books.agent_s import AgentSConfig, AgentSSession, WindowsController
from jarvis_books.agent_s.session import agent_platform
from jarvis_books.agent_s.windows import find_bash, fix_for_windows, windows_switch_code
from jarvis_books.assistant.agent_s_tools import RELAY_NOTE, wants_agent_s, wants_jarvis
from jarvis_books.assistant.chat import Assistant
from jarvis_books.assistant.permissions import READ, SAFE, SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager


class ScriptedAgent:
    """Stands in for AgentS3: returns the given actions one per step."""

    def __init__(self, actions):
        self.actions = list(actions)
        self.seen = []

    def predict(self, instruction, observation):
        self.seen.append((instruction, observation["screenshot"]))
        code = self.actions.pop(0) if self.actions else "DONE"
        return {"executor_plan": f"plan for {code[:20]}"}, [code]


def make_session(tmp_path, actions, key="sk-or-test", executed=None, platform=sys.platform):
    agent = ScriptedAgent(actions)
    executed = executed if executed is not None else []
    s = AgentSSession(tmp_path / "agent_s", lambda: AgentSConfig(api_key=key),
                      factory=lambda cfg, ctl, plat: agent, screenshot=lambda: b"png",
                      execute=executed.append, platform=platform, sleep=lambda s: None,
                      screen_size=lambda: (1366, 768))
    return s, agent, executed


@pytest.fixture
def box(library, tmp_path):
    gate = PermissionGate(library)
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=gate)
    tools.agent_s, agent, executed = make_session(tmp_path, ["import pyautogui; pyautogui.click(10, 20)", "DONE"])
    tools._agent, tools._executed = agent, executed
    return tools


@pytest.fixture
def chat(engine, library):
    return lambda box, lib: Assistant(engine, lib, box)


def wait_job(box, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        job = box.jobs.get(box._agent_s_job.id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("Agent S job never finished")


@pytest.mark.parametrize("text", ["switch to Agent S", "Jarvis, switch over to agent s please", "talk to Agent-S",
                                  "can you switch me to agent S", "put me through to Agent S"])
def test_switch_phrases_for_agent_s(text):
    assert wants_agent_s(text) and not wants_jarvis(text)


@pytest.mark.parametrize("text", ["switch back to Jarvis", "go back to jarvis", "talk to Jarvis", "jarvis come back"])
def test_switch_phrases_back_to_jarvis(text):
    assert wants_jarvis(text) and not wants_agent_s(text)


def test_ordinary_words_do_not_switch():
    for text in ("open my book", "Jarvis, what time is it?", "write chapter 3", "agents of the crown"):
        assert not wants_agent_s(text)


def test_permission_levels():
    assert level_of("agent_s_task") == SYSTEM
    assert level_of("switch_assistant") == SAFE and level_of("agent_s_stop") == SAFE
    assert level_of("agent_s_status") == READ


def test_typed_switch_hands_the_chat_to_agent_s_and_back(box, library, chat):
    a = chat(box, library)
    assert a.send("switch to Agent S").startswith("Agent S here")
    assert box.active_assistant() == "agent_s"
    assert a.send("switch back to Jarvis") == "Jarvis here again."
    assert box.active_assistant() == "jarvis"


def test_a_game_queue_note_for_jarvis_is_not_handed_to_agent_s(box, library, chat):
    a = chat(box, library)
    a.send("switch to Agent S")
    reply = a.send("(InsanePrime, game 'Zombie Mall': the author pressed Resume on work item ab12cd34.) carry on",
                   for_jarvis=True)
    assert not reply.startswith("Agent S") and box._agent_s_job is None
    assert box.active_assistant() == "agent_s"


def test_the_choice_survives_a_restart(box, library, tmp_path):
    box._t_switch_assistant("agent_s")
    again = ToolBox(library, writer=None, index=None, jobs=box.jobs, gate=box.gate)
    assert again.active_assistant() == "agent_s"


def test_a_task_waits_for_a_spoken_yes_then_runs(box, library, chat):
    a = chat(box, library)
    a.send("switch to agent s")
    reply = a.send("open Notepad and type hello")
    assert reply.startswith("Agent S wants to: let Agent S do this on your computer") and reply.endswith("Yes or no?")
    assert box._executed == []
    box.gate.pending.source = "voice"  # as if the yes is heard through the microphone
    assert a.send("yes").startswith("Agent S: Agent S is on it")
    job = wait_job(box)
    assert job.status == "done"
    assert box._executed == ["import pyautogui; pyautogui.click(10, 20)"]
    assert box._agent.seen[0] == ("open Notepad and type hello", b"png")
    st = a.send("how is it going?")
    assert st.startswith("Agent S: done after 2 steps on 'open Notepad and type hello'")


def test_a_no_means_nothing_runs(box, library, chat):
    a = chat(box, library)
    a.send("switch to agent s")
    a.send("delete my downloads folder")
    assert a.send("no") == "Agent S: okay, I won't do that."
    assert box._agent_s_job is None and box._executed == []


def test_full_control_runs_without_asking(box, library, chat):
    box.gate.full_control = lambda: True
    a = chat(box, library)
    a.send("switch to agent s")
    assert a.send("click the button").startswith("Agent S: Agent S is on it")
    assert wait_job(box).status == "done"


def test_one_task_at_a_time_and_stop(library, tmp_path, chat):
    gate = PermissionGate(library)
    gate.full_control = lambda: True
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=gate)
    started, release = threading.Event(), threading.Event()

    def slow(code):
        started.set()
        release.wait(5)
    box.agent_s, _, _ = make_session(tmp_path, ["import pyautogui"] * 50, executed=None)
    box.agent_s.execute = slow
    box._t_switch_assistant("agent_s")
    assert box._t_agent_s_task("long job")["started"]
    assert started.wait(5)
    assert "still working" in box._t_agent_s_task("another")["error"]
    a = chat(box, library)
    assert a.send("stop") == "Agent S: Stopping Agent S."
    release.set()
    assert wait_job(box).status in ("done", "cancelled")
    assert box.agent_s.state.status == "stopped"


def test_without_a_key_it_says_what_is_missing(box, library, tmp_path, chat):
    box.agent_s, _, _ = make_session(tmp_path, [], key="")
    a = chat(box, library)
    assert "OpenRouter key" in a.send("switch to agent s")
    box.gate.full_control = lambda: True
    assert "OpenRouter key" in a.send("open notepad")


def test_dangerous_actions_are_refused_even_after_a_yes(tmp_path):
    s, _, executed = make_session(tmp_path, ["import os; os.system('format c: /q')"])
    out = s.run("clean up")
    assert out["status"] == "failed" and "formats a drive" in out["message"] and executed == []


def test_done_fail_wait_and_step_limit(tmp_path):
    s, _, _ = make_session(tmp_path, ["WAIT", "FAIL"])
    assert s.run("x")["status"] == "failed"
    s, _, ex = make_session(tmp_path, ["import pyautogui"] * 100)
    s.config = lambda: AgentSConfig(api_key="k", max_steps=3)
    out = s.run("x")
    assert out["status"] == "failed" and "3 steps" in out["message"] and len(ex) == 3


def test_an_action_error_is_recorded_and_the_task_continues(tmp_path):
    def boom(code):
        raise RuntimeError("no screen")
    s, _, _ = make_session(tmp_path, ["import pyautogui; pyautogui.click(1, 1)", "DONE"])
    s.execute = boom
    out = s.run("x")
    assert out["status"] == "done" and "no screen" in s.state.steps[0]["error"]


def test_config_uses_the_openrouter_key_from_the_key_switcher():
    class Pool:
        def ready(self):
            return [{"provider": "groq", "key": "gsk"},
                    {"provider": "openrouter", "key": "sk-or-1", "base_url": "https://openrouter.ai/api/v1"}]
    c = AgentSConfig.from_pool(Pool(), {"agent_s_model": "openai/gpt-5-mini"})
    assert c.api_key == "sk-or-1" and c.model == "openai/gpt-5-mini"
    assert c.engine_params()["engine_type"] == "open_router"
    assert c.ground_params()["grounding_width"] == 1920
    assert AgentSConfig.from_pool(None).api_key == ""


def test_platform_names():
    assert agent_platform("win32") == "windows" and agent_platform("darwin") == "darwin"
    assert agent_platform("linux") == "linux"


def test_windows_runner_uses_powershell_without_git_bash(tmp_path):
    c = WindowsController(tmp_path, platform="win32", bash=None)
    argv = c.shell_argv("Get-ChildItem")
    assert argv[0] == "powershell.exe" and argv[-1] == "Get-ChildItem" and "-NoProfile" in argv
    g = WindowsController(tmp_path, platform="win32", bash=r"C:\Program Files\Git\bin\bash.exe")
    assert g.shell_argv("ls")[1:] == ["-lc", "ls"]


def test_find_bash_on_windows_and_here(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    found = find_bash("win32")
    assert found is None or found.endswith("bash.exe")
    if sys.platform != "win32":
        assert find_bash(sys.platform)


def test_runner_runs_real_shell_and_python_and_refuses_wipes(tmp_path):
    c = WindowsController(tmp_path / "work")
    r = c.run_python_script("print(6 * 7)")
    assert r["status"] == "ok" and r["output"].strip() == "42"
    r = c.run_bash_script("echo hello" if c.bash else "Write-Output hello")
    assert r["status"] == "ok" and "hello" in r["output"]
    assert c.run_python_script("raise SystemExit(3)")["returncode"] == 3
    bad = c.run_bash_script("diskpart")
    assert bad["status"] == "error" and "edits disk partitions" in bad["error"]
    assert [e["kind"] for e in c.log][-1] == "refused"


def test_runner_timeout(tmp_path, monkeypatch):
    import jarvis_books.agent_s.windows as w
    monkeypatch.setattr(w, "PYTHON_TIMEOUT_S", 1)
    r = WindowsController(tmp_path).run_python_script("import time; time.sleep(5)")
    assert r["status"] == "error" and "stopped after 1 seconds" in r["error"]


def test_windows_switch_does_not_show_the_desktop():
    code = windows_switch_code("Notepad")
    assert "'win', 'd'" not in code and "pyautogui.press('win')" in code and "'Notepad'" in code


def test_voice_session_relays_while_agent_s_is_active(box):
    r = box._t_switch_assistant("agent_s")
    assert r["note"] == RELAY_NOTE and "agent_s_task" in RELAY_NOTE
    names = {d["name"] for d in box.declarations()}
    assert {"switch_assistant", "agent_s_task", "agent_s_status", "agent_s_stop"} <= names


def test_real_gui_agents_package_builds_with_the_windows_fix(tmp_path):
    pytest.importorskip("gui_agents.s3.agents.agent_s")
    from gui_agents.s3.agents.agent_s import AgentS3
    ctl = WindowsController(tmp_path, platform="win32", bash=None)
    agent = AgentSSession._gui_agents(AgentSConfig(api_key="sk-or-test"), ctl, "windows")
    assert isinstance(agent, AgentS3) and agent.platform == "windows"
    aci = agent.grounding_agent
    assert aci.env.controller is ctl
    assert aci.switch_applications("Notepad") == windows_switch_code("Notepad")
    from gui_agents.s3.utils.common_utils import create_pyautogui_code
    assert create_pyautogui_code(aci, "agent.switch_applications('Notepad')", {"screenshot": b""}) == \
        windows_switch_code("Notepad")
    linux = AgentSSession._gui_agents(AgentSConfig(api_key="k"), ctl, "linux").grounding_agent
    fix_for_windows(linux)
    assert "switch_applications" not in vars(linux)


def test_agent_s_gets_the_real_screen_size(tmp_path):
    seen = {}
    s, _, _ = make_session(tmp_path, ["DONE"])
    inner = s.factory
    s.factory = lambda cfg, ctl, plat: (seen.update(w=cfg.screen_width, h=cfg.screen_height), inner(cfg, ctl, plat))[1]
    s.run("x")
    assert seen == {"w": 1366, "h": 768}


def test_a_stopped_task_runs_no_more_scripts(tmp_path):
    cancel = threading.Event()

    class CodeAgent(ScriptedAgent):
        def __init__(self, ctl):
            super().__init__(["DONE"])
            self.ctl = ctl

        def predict(self, instruction, observation):
            cancel.set()  # Stop pressed while the code agent is mid-way
            self.result = self.ctl.run_python_script("print(1)")
            return super().predict(instruction, observation)
    s, _, _ = make_session(tmp_path, [])
    agent = CodeAgent(s.controller)
    s.factory = lambda cfg, ctl, plat: agent
    assert s.run("x", cancel=cancel)["status"] == "stopped"
    assert agent.result["error"] == "the task was stopped"


def test_real_gui_agents_aci_uses_the_screen_size_not_the_grounding_size(tmp_path):
    pytest.importorskip("gui_agents.s3.agents.agent_s")
    cfg = AgentSConfig(api_key="k", screen_width=1366, screen_height=768)
    aci = AgentSSession._gui_agents(cfg, WindowsController(tmp_path, bash=None), "windows").grounding_agent
    assert (aci.width, aci.height) == (1366, 768)
    assert cfg.ground_params()["grounding_width"] == 1920
