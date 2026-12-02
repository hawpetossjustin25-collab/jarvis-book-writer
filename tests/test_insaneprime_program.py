"""Jarvis controls the InsanePrime program (its own window) from Book Writer: finding it through control.json,
the key on every call, starting it when it isn't running, the tools behind the yes/no gate, long calls as jobs, and,
where the InsanePrime source is next to this checkout, a real InsanePrime control API."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jarvis_books.assistant.insaneprime_app_tools import INSANEPRIME_APP_DECLARATIONS, ROUTES
from jarvis_books.assistant.permissions import CHANGE, OUTSIDE, READ, SAFE, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.insaneprime.program import CONTROL_FILE, InsanePrimeProgram, ProgramError
from jarvis_books.jobs import JobManager


class FakeInsanePrime:
    """A stand-in for the program's control API that records what Jarvis sent."""

    def __init__(self, home: Path, token: str = "k3y"):
        self.home, self.token, self.calls = home, token, []
        self.release = threading.Event()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, data):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._send(200, {"app": "insaneprime", "ok": True})

            def do_POST(self):
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    return self._send(401, {"ok": False, "error": "wrong or missing key"})
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append((body["call"], body["args"]))
                if body["call"] == "fail":
                    return self._send(200, {"ok": False, "error": "no game called 'x'"})
                if body["args"].get("game") == "Broken":
                    return self._send(200, {"ok": False, "loaded": True, "issues": ["the player fell out of the world"],
                                            "errors": ["SCRIPT ERROR: Invalid call. Nonexistent function 'jump'"]})
                if body["args"].get("game") == "Slow":
                    fake.release.wait(10)
                self._send(200, {"ok": True, "call": body["call"], "args": body["args"]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def advertise(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / CONTROL_FILE).write_text(json.dumps({"port": self.server.server_address[1], "token": self.token,
                                                          "pid": os.getpid()}))

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake(tmp_path):
    f = FakeInsanePrime(tmp_path / "ip-home")
    yield f
    f.close()


def installed_app(tmp_path) -> Path:
    app = tmp_path / "app"
    (app / "insaneprime").mkdir(parents=True)
    (app / "insaneprime" / "__main__.py").write_text("")
    return app


def test_calls_carry_the_key_from_control_json(fake, tmp_path):
    fake.advertise()
    prog = InsanePrimeProgram(fake.home, installed_app(tmp_path))
    assert prog.running()
    assert prog.call("game", {"game": "Zombie Mall"})["args"] == {"game": "Zombie Mall"}
    assert fake.calls == [("game", {"game": "Zombie Mall"})]
    with pytest.raises(ProgramError, match="no game called"):
        prog.call("fail")
    fake.token = "new-key-after-a-restart"
    with pytest.raises(ProgramError, match="refused"):
        prog.call("games")


def test_a_stale_control_file_means_not_running(tmp_path):
    home = tmp_path / "ip-home"
    home.mkdir()
    (home / CONTROL_FILE).write_text(json.dumps({"port": 9, "token": "x"}))
    prog = InsanePrimeProgram(home, tmp_path / "nowhere")
    assert not prog.running()
    st = prog.status()
    assert not st["running"] and not st["installed"] and "isn't installed" in st["next"]
    with pytest.raises(ProgramError, match="isn't installed"):
        prog.call("games")
    with pytest.raises(ProgramError, match="isn't running"):
        prog.call("games", start=False)


def test_it_starts_the_installed_program_hidden_and_waits_for_it(fake, tmp_path):
    started = []
    app = installed_app(tmp_path)
    prog = InsanePrimeProgram(fake.home, app, python=sys.executable,
                              launch=lambda cmd, cwd: started.append((cmd, cwd)) or fake.advertise())
    assert prog.call("games")["ok"]
    cmd, cwd = started[0]
    assert cmd[1:] == ["-m", "insaneprime", "--background"] and cwd == app
    assert prog.start() == {"started": False, "running": True}


def test_a_program_that_never_answers_times_out(tmp_path):
    prog = InsanePrimeProgram(tmp_path / "ip-home", installed_app(tmp_path), launch=lambda cmd, cwd: None,
                              wait_s=0.5)
    with pytest.raises(ProgramError, match="didn't start"):
        prog.start()


def test_every_tool_is_declared_routed_and_gated():
    names = {d["name"] for d in INSANEPRIME_APP_DECLARATIONS}
    assert names == set(ROUTES) | {"insaneprime_app_status", "insaneprime_app_show"}
    assert all(hasattr(ToolBox, f"_t_{n}") for n in names)
    assert level_of("insaneprime_app_games") == READ and level_of("insaneprime_app_show") == SAFE
    assert level_of("insaneprime_app_apply_change") == CHANGE and level_of("insaneprime_app_new") == CHANGE
    assert level_of("insaneprime_app_playtest") == OUTSIDE and level_of("insaneprime_app_run") == OUTSIDE


@pytest.fixture
def box(library, fake, tmp_path):
    fake.advertise()
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.insaneprime_program = InsanePrimeProgram(fake.home, installed_app(tmp_path))
    return tools


def wait_job(box, job_id):
    for _ in range(300):
        job = box.jobs.get(job_id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job didn't finish")


def test_reading_needs_no_yes_and_changes_wait_for_one(box, fake):
    assert box.call("insaneprime_app_game", {"game": "Zombie Mall"})["call"] == "game"
    r = box.call("insaneprime_app_apply_change", {"game": "Zombie Mall", "draft": "abc123"})
    assert r["needs_approval"] and ("apply_change", {"game": "Zombie Mall", "draft": "abc123"}) not in fake.calls
    done = box.gate.answer(True, r["request_id"])["result"]
    assert done["call"] == "apply_change" and fake.calls[-1] == ("apply_change", {"game": "Zombie Mall",
                                                                                   "draft": "abc123"})


def test_a_no_leaves_insaneprime_alone(box, fake):
    r = box.call("insaneprime_app_run", {"game": "Zombie Mall"})
    assert r["needs_approval"]
    box.gate.answer(False, r["request_id"])
    assert not any(c == "run_game" for c, _ in fake.calls)


def test_a_playtest_runs_as_a_job_after_the_yes(box, fake):
    r = box.call("insaneprime_app_playtest", {"game": "Zombie Mall", "seconds": 5})
    started = box.gate.answer(True, r["request_id"])["result"]
    assert started["started"]
    job = wait_job(box, started["job_id"])
    assert job.status == "done", job.error
    assert fake.calls[-1] == ("playtest", {"game": "Zombie Mall", "seconds": 5})


def test_jarvis_gives_insaneprime_a_brain_only_key(library, tmp_path):
    from jarvis_books.nexus.api import TokenBook
    book = TokenBook(tmp_path)
    old = book.app_token("insaneprime", "game")
    token = book.app_token("insaneprime", "studio")
    assert token != old and book.role_of(token) == "studio"
    assert (tmp_path / "nexus_insaneprime.key").read_text().strip() == token
    assert book.app_token("insaneprime", "studio") == token


def test_the_studio_key_reaches_the_brain_and_nothing_else():
    from jarvis_books.nexus.api import NexusHub
    from jarvis_books.nexus.contracts import NexusRequest, success

    def telegram(request, role):
        raise AssertionError("telegram reached")
    hub = NexusHub({"brain": lambda request, role: success(request, "brain", [{"text": "hi"}], 0.0),
                    "telegram": telegram})
    assert hub.route(NexusRequest("jarvis", "brain", "generate", {"prompt": "x"}), "studio").ok
    r = hub.route(NexusRequest("jarvis", "telegram", "send", {"text": "x"}), "studio")
    assert not r.ok and r.error_code == "unauthorized"


def test_a_failing_playtest_report_comes_back_with_what_broke(box, fake):
    r = box.call("insaneprime_app_playtest", {"game": "Broken"})
    job = wait_job(box, box.gate.answer(True, r["request_id"])["result"]["job_id"])
    assert job.status == "done", job.error
    report = json.loads(job.result)
    assert report["ok"] is False and report["issues"] == ["the player fell out of the world"]
    assert report["errors"] == ["SCRIPT ERROR: Invalid call. Nonexistent function 'jump'"]


def test_cancelling_a_running_check_stops_the_job(box, fake):
    r = box.call("insaneprime_app_check", {"game": "Slow"})
    job_id = box.gate.answer(True, r["request_id"])["result"]["job_id"]
    for _ in range(250):
        if any(a.get("game") == "Slow" for _, a in fake.calls):
            break
        time.sleep(0.02)
    assert box.jobs.cancel(job_id)
    job = wait_job(box, job_id)
    assert job.status == "cancelled"
    fake.release.set()


def test_a_change_can_empty_a_file(box, fake):
    r = box.call("insaneprime_app_propose_change", {"game": "Zombie Mall", "file": "design/brief.md", "content": ""})
    box.gate.answer(True, r["request_id"]) if r.get("needs_approval") else None
    assert fake.calls[-1] == ("propose_change", {"game": "Zombie Mall", "file": "design/brief.md", "content": ""})


def test_naming_the_program_puts_its_tools_first():
    from jarvis_books.assistant.insaneprime_app_tools import INSANEPRIME_APP_DECLARATIONS
    from jarvis_books.assistant.tools import ToolBox
    box = ToolBox.__new__(ToolBox)
    box.war_session_id = None
    program = {d["name"] for d in INSANEPRIME_APP_DECLARATIONS}
    names = [d["name"] for d in ToolBox.select(box, "play-test my game in the insaneprime program")]
    assert set(names[:len(program)]) == program
    assert names[len(program)] == "job_status"
    asked = [d["name"] for d in ToolBox.select(box, "is the insaneprime program play-test done yet, show the result")]
    assert asked.index("job_status") <= len(program)


SOURCE = Path(os.environ.get("INSANEPRIME_SRC") or Path(__file__).resolve().parents[2] / "insaneprime")


@pytest.mark.skipif(not (SOURCE / "insaneprime" / "control.py").is_file(), reason="no InsanePrime checkout here")
def test_jarvis_drives_the_real_insaneprime_control_api(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SOURCE))
    for mod in [m for m in sys.modules if m == "insaneprime" or m.startswith("insaneprime.")]:
        monkeypatch.delitem(sys.modules, mod)
    from insaneprime.control import ControlServer, Controller
    from insaneprime.workspace import StudioHub
    hub = StudioHub(tmp_path / "home", find=lambda a: None, default_parent=tmp_path / "games",
                    start=lambda cmd, cwd, **kw: None)
    server = ControlServer(Controller(hub), tmp_path / "home", port=0)
    server.start()
    try:
        prog = InsanePrimeProgram(tmp_path / "home", installed_app(tmp_path))
        made = prog.call("new_game", {"name": "Moon Base", "idea": "Fix the base"})
        assert made["name"] == "Moon Base"
        change = prog.call("propose_change", {"game": "Moon Base", "file": "design/story.md",
                                              "content": "# Story\nAir is low.\n"})
        assert "+Air is low." in change["diff"]
        assert prog.call("apply_change", {"game": "Moon Base", "draft": change["draft"]})["ok"]
        assert "Air is low." in (Path(made["folder"]) / "design" / "story.md").read_text()
        with pytest.raises(ProgramError, match="isn't set up|Godot"):
            prog.call("playtest", {"game": "Moon Base", "seconds": 2})
    finally:
        server.stop()
