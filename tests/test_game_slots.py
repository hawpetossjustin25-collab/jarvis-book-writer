"""The five game slots: assignments that persist, visits that keep a change only when every test passes (otherwise
undone and tried again), development and stable versions, the never-ending job, and starting it from Jarvis."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from jarvis_books.assistant.permissions import CHANGE, READ, SYSTEM, PermissionGate, level_of
from jarvis_books.proc import quiet_kwargs
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.insaneprime.workspace import StudioHub
from jarvis_books.jobs import JobManager
from jarvis_books.openclaw import takeover as tk
from jarvis_books.openclaw.manager import OpenClawError
from jarvis_books.openclaw.slots import (FOCUS, GameSlots, SlotError, SlotRunner, TELL_EVERY, next_version)
from jarvis_books.openclaw.takeover import TakeoverStore, new_state
from jarvis_books.writer.pipeline import Cancelled

needs_git = pytest.mark.skipif(not shutil.which("git"), reason="git isn't installed here")
PASS = {"ok": True, "passed": 77, "failed": 0, "skipped": 0, "exit": 0, "failures": [], "errors": []}
FAIL = {"ok": False, "passed": 76, "failed": 1, "skipped": 0, "exit": 1, "failures": ["FAIL test_hud.gd - wrong"],
        "errors": []}


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, **quiet_kwargs())


def make_game(parent: Path, name: str) -> Path:
    folder = parent / name
    folder.mkdir(parents=True)
    (folder / "project.godot").write_text("config_version=5\n")
    (folder / "main.gd").write_text("# start\n")
    if shutil.which("git"):
        for args in (["-C", str(folder), "init", "-q"], ["-C", str(folder), "add", "-A"],
                     ["-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "start"]):
            git(*args)
    return folder


@pytest.fixture
def games(tmp_path):
    return [make_game(tmp_path / "games", n) for n in ("Starship Outbreak", "Ball", "Racer", "Farm", "Maze", "Six")]


class Zubzero:
    """Answers each turn and edits the game like its tools would; `errors` turns fail first like a lost Ergo."""

    def __init__(self, errors=0):
        self.asked, self.errors = [], errors

    def unavailable(self):
        return None

    def ask(self, text, session):
        if self.errors:
            self.errors -= 1
            raise OpenClawError("Ergo didn't answer")
        self.asked.append((text, session))
        game = Path(text.split(" in ", 1)[1].split(" (Godot")[0]) if text.startswith("You are working") else None
        if game is not None:
            (game / "main.gd").write_text(f"# changed in turn {len(self.asked)}\n")
        return "Added the medical bay lights."


class Results:
    def __init__(self, *results):
        self.left, self.runs = list(results), 0

    def __call__(self, game):
        self.runs += 1
        return self.left.pop(0) if self.left else PASS


def runner(slots, zub, results, **kw):
    said = []
    r = SlotRunner(slots, zub, results, said.append, retry_first_s=0.01, retry_most_s=0.02, idle_s=0.01, **kw)
    return r, said


# ---- the slots ---------------------------------------------------------------------------------------------------
def test_five_slots_one_game_each_and_a_line_when_full(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    assert [s["slot"] for s in slots.status()["slots"]] == [1, 2, 3, 4, 5]
    assert slots.assign(games[0])["slot"] == 1
    assert slots.assign(games[1], 4)["slot"] == 4
    assert slots.assign(games[0])["already"]
    with pytest.raises(SlotError, match="already has Ball"):
        slots.assign(games[2], 4)
    for g in games[2:5]:
        slots.assign(g)
    assert slots.assign(games[5]) == {"waiting": True, "game": "Six", "place": 1}
    with pytest.raises(SlotError, match="from 1 to 5"):
        slots.pause(6)
    with pytest.raises(SlotError, match="no project.godot"):
        slots.assign(tmp_path)
    again = GameSlots(tmp_path / "slots")  # saved: a restart keeps every assignment
    assert [s["game"] for s in again.status()["slots"]] == ["Starship Outbreak", "Racer", "Farm", "Ball", "Maze"]
    assert again.status()["waiting_games"] == ["Six"]


def test_releasing_keeps_history_and_hands_the_slot_to_the_next_game(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    for g in games:
        slots.assign(g)
    slots.update(1, str(games[0].resolve()), lambda s: s.update(version="0.1.7", history=[{"task": "x"}]))
    out = slots.release(1)
    assert out["released"] == "Starship Outbreak" and out["next"]["game"] == "Six"
    slots.release(1)
    back = slots.assign(games[0])
    assert back["slot"] == 1 and slots.get(1)["version"] == "0.1.7" and slots.get(1)["history"] == [{"task": "x"}]


def test_pause_resume_and_queued_tasks(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    slots.add_task(1, "add a cargo bay")
    assert slots.add_task(1, "fix the door", first=True)["place"] == 1
    assert [t["text"] for t in slots.get(1)["queue"]] == ["fix the door", "add a cargo bay"]
    with pytest.raises(SlotError):
        slots.add_task(1, "  ")
    with pytest.raises(SlotError, match="no game"):
        slots.add_task(2, "x")
    slots.pause(1)
    assert slots.active() == []
    slots.pause(1, False)
    assert len(slots.active()) == 1


def test_a_damaged_slots_file_is_set_aside_not_crashed_on(tmp_path):
    (tmp_path / "slots").mkdir()
    (tmp_path / "slots" / "slots.json").write_text("{broken")
    assert len(GameSlots(tmp_path / "slots").status()["slots"]) == 5
    assert list((tmp_path / "slots").glob("slots.bad-*.json"))


# ---- a visit -----------------------------------------------------------------------------------------------------
@needs_git
def test_a_passing_visit_keeps_the_change_as_the_next_development_version(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    slots.add_task(1, "add lights to the medical bay")
    r, said = runner(slots, Zubzero(), Results(PASS))
    rec = r.visit(1, threading.Event())
    assert rec["result"] == "kept" and rec["version"] == "0.1.1"
    s = slots.get(1)
    assert s["queue"] == [] and s["builds"][-1]["channel"] == "development" and s["builds"][-1]["ok"]
    log = subprocess.run(["git", "-C", str(games[0]), "log", "--oneline", "-1"], capture_output=True, text=True)
    assert "slot 1: add lights to the medical bay" in log.stdout
    assert "Slot 1 (Starship Outbreak): add lights to the medical bay - kept (77 passed" in said[0]
    assert next_version("0.1.9") == "0.1.10"


@needs_git
def test_a_failing_visit_is_undone_and_the_task_stays_first_with_the_failure(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    slots.add_task(1, "add a boss")
    zub = Zubzero()
    r, said = runner(slots, zub, Results(FAIL, FAIL, FAIL, FAIL, PASS))
    rec = r.visit(1, threading.Event())
    assert rec["result"] == "undone" and len(zub.asked) == 4  # the turn and 3 fix turns
    assert (games[0] / "main.gd").read_text() == "# start\n"  # back to how it was
    s = slots.get(1)
    assert s["queue"][0]["text"] == "add a boss" and s["failed_visits"] == 1 and s["version"] == "0.1.0"
    assert "FAIL test_hud.gd" in s["last_problems"] and said == []
    r.tests = Results(PASS)
    assert r.visit(1, threading.Event())["result"] == "kept"
    assert "the tests failed, so its changes were undone" in zub.asked[-1][0]
    assert slots.get(1)["failed_visits"] == 0


@needs_git
def test_a_game_already_broken_gets_a_repair_task_and_justin_hears_about_repeated_failures(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    r, said = runner(slots, Zubzero(), Results(*[FAIL] * 100), fixes=0)
    for _ in range(TELL_EVERY):
        r.visit(1, threading.Event())
    s = slots.get(1)
    assert s["queue"][0]["text"].startswith("Repair the game") and len(s["queue"]) == 1
    assert len(said) == 1 and f"{TELL_EVERY} visits in a row" in said[0]


@needs_git
def test_with_nothing_queued_the_visits_take_the_five_kinds_of_work_in_turn(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    zub = Zubzero()
    r, _ = runner(slots, zub, Results())
    for _ in range(len(FOCUS) + 1):
        r.visit(1, threading.Event())
    texts = [t for t, _ in zub.asked]
    for (key, _, words), text in zip(FOCUS + (FOCUS[0],), texts):
        assert words in text
    assert "asset_repo_search" in texts[1] and zub.asked[0][1] == "slot-1-starship-outbreak"


@needs_git
def test_a_lost_ergo_is_retried_until_it_answers(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    r, said = runner(slots, Zubzero(errors=3), Results())
    assert r.visit(1, threading.Event())["result"] == "kept"
    assert sum("couldn't answer" in s for s in said) == 1


@needs_git
def test_promoting_makes_the_latest_passing_version_stable_with_a_local_tag(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    with pytest.raises(SlotError, match="no development version"):
        slots.promote(1)
    r, _ = runner(slots, Zubzero(), Results())
    r.visit(1, threading.Event())
    out = slots.promote(1)
    assert out["stable"] == "0.1.1" and out["tagged"]
    tags = subprocess.run(["git", "-C", str(games[0]), "tag"], capture_output=True, text=True).stdout
    assert "stable-0.1.1" in tags
    r.visit(1, threading.Event())
    assert slots.get(1)["stable"]["version"] == "0.1.1" and slots.get(1)["version"] == "0.1.2"  # never moves itself


# ---- the never-ending job ----------------------------------------------------------------------------------------
class Factory:
    def __init__(self):
        self.left, self.ticks = 2, 0

    def waiting(self):
        return self.left

    def tick(self):
        self.ticks += 1
        self.left -= 1
        return {"request": self.ticks}


@needs_git
def test_the_job_visits_every_slot_skips_busy_games_fills_asset_requests_and_stops_only_when_cancelled(tmp_path,
                                                                                                        games):
    slots = GameSlots(tmp_path / "slots")
    for g in games[:3]:
        slots.assign(g)
    slots.pause(3)
    cancel, factory, visited = threading.Event(), Factory(), []
    r, _ = runner(slots, Zubzero(), Results(), factory=factory,
                  busy=lambda g: "the takeover is finished" if g.name == "Ball" else "")
    real = r.visit

    def visit(n, c, g=None):
        visited.append(n)
        if len(visited) == 3:
            cancel.set()
        return real(n, c)
    r.visit = visit
    with pytest.raises(Cancelled):
        r.run(lambda f, m: None, cancel)
    assert visited == [1, 1, 1] and factory.ticks == 2
    assert slots.get(2)["waiting_for"] == "the takeover is finished"
    assert not slots.running  # Justin cancelled it


def test_jarvis_closing_keeps_the_slots_marked_running_for_next_start(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    cancel = threading.Event()
    cancel.set()
    r, _ = runner(slots, Zubzero(), Results())
    with pytest.raises(Cancelled):
        r.run(lambda f, m: None, cancel, closing=lambda: True)
    assert slots.running


def test_one_godot_test_run_at_a_time(monkeypatch, tmp_path):
    running, most = [0], [0]

    def fake(godot, game, timeout):
        running[0] += 1
        most[0] = max(most[0], running[0])
        time.sleep(0.05)
        running[0] -= 1
        return PASS
    monkeypatch.setattr(tk, "_run_game_tests", fake)
    threads = [threading.Thread(target=tk.run_game_tests, args=("godot", tmp_path)) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert most[0] == 1


# ---- from Jarvis ---------------------------------------------------------------------------------------------------
@pytest.fixture
def box(library, tmp_path, games, monkeypatch):
    hub = StudioHub(tmp_path / "home", default_parent=tmp_path / "games")
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.openclaw, tools.insaneprime = Zubzero(), hub
    tools.openclaw_notify = (sent := []).append
    tools.sent = sent
    monkeypatch.setattr(tk, "run_game_tests", lambda godot, g: PASS)
    yield tools
    job = tools._slot_job()
    if job:
        tools.jobs.cancel(job.id)
        end = time.time() + 10
        while tools.jobs.get(job.id).status not in ("done", "failed", "cancelled") and time.time() < end:
            time.sleep(0.02)


def wait_for(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    raise AssertionError("it didn't happen")


def test_permission_levels():
    assert level_of("game_slot_assign") == SYSTEM and level_of("game_slots_status") == READ
    assert level_of("asset_repo_search") == READ and level_of("asset_repo_use") == CHANGE


@needs_git
def test_putting_a_game_in_a_slot_needs_a_yes_then_zubzero_keeps_working_on_it(box, games):
    r = box.call("game_slot_assign", {"game": "Ball"})
    assert r["needs_approval"] and "keeps improving it by itself" in r["asking"] and "never pushed" in r["asking"]
    out = box.gate.answer(True, r["request_id"])["result"]
    assert out["slot"] == 1 and "Ball is in slot 1" in out["say"] and out["job"]["started"]
    job = box._slot_job()
    assert job.kind == "game_slots"
    wait_for(lambda: box.game_slots().get(1)["visits"] >= 2)
    status = box.call("game_slots_status")
    assert status["slots"][0]["game"] == "Ball" and status["job_running"] and status["running"]
    assert box._t_game_slot_assign("Racer")["job"]["already"]


@needs_git
def test_a_game_zubzero_is_still_taking_over_waits_for_the_takeover(box, games):
    TakeoverStore(box.insaneprime.home / "openclaw_takeovers").save(new_state(games[0], ["step 2"]))
    out = box._t_game_slot_assign("Starship Outbreak")
    assert "it starts once Zubzero Studio's takeover of Starship Outbreak is finished" in out["say"]
    wait_for(lambda: box.game_slots().get(1)["waiting_for"])
    assert box.game_slots().get(1)["visits"] == 0


@needs_git
def test_the_slots_carry_on_after_jarvis_restarts(box, games, library):
    box.game_slots().assign(games[1])
    box.game_slots().set_running(True)
    started = box.resume_game_slots()
    assert started["started"]
    wait_for(lambda: box.game_slots().get(1)["visits"] >= 1)
    assert box.resume_game_slots()["already"]  # never a second copy


def test_nothing_resumes_when_the_slots_were_stopped(box, games):
    box.game_slots().assign(games[1])
    assert box.resume_game_slots() is None


@needs_git
def test_the_slot_job_never_waits_behind_other_jobs(box, games):
    hold = threading.Event()
    box.jobs.submit("chapter", "a long chapter", lambda p, c: hold.wait(10))
    box.jobs.submit("openclaw_takeover", "a takeover", lambda p, c: hold.wait(10))
    try:
        box._t_game_slot_assign("Ball")
        wait_for(lambda: box.game_slots().get(1)["visits"] >= 1)
    finally:
        hold.set()


def test_asset_tools_from_jarvis(box, games, tmp_path):
    from test_asset_repo import glb
    added = box.call("asset_repo_add", {"path": str(glb(tmp_path / "crate.glb")), "name": "Cargo crate",
                                        "category": "Props", "license": "original"})
    assert added["needs_approval"]
    out = box.gate.answer(True, added["request_id"])["result"]
    assert out["added"] and out["check"]["state"] == "approved"
    found = box.call("asset_repo_search", {"text": "crate"})
    assert found["assets"][0]["id"] == out["asset_id"] and found["assets"][0]["releasable"]
    asked = box.call("asset_repo_request", {"description": "a red fuel barrel", "game": "Ball"})
    assert asked["needs_approval"]  # the factory will put it in the game later
    request = box.gate.answer(True, asked["request_id"])["result"]
    assert request["queued"] and "game_slot_assign" in request["say"]
    assert box._t_asset_repo_request("x", "No such game")["error"]
    status = box.call("asset_repo_status")
    assert status["assets"] == 1 and status["requests"][0]["description"] == "a red fuel barrel"


# ---- review fixes ----------------------------------------------------------------------------------------------------
def test_the_model_hub_still_uses_its_own_hub(box):
    from jarvis_books.assistant.nexus_tools import NexusTools
    assert type(box)._hub is NexusTools._hub


def test_an_unknown_game_name_never_picks_another_game(box, games):
    (games[0] / "HANDOFF.md").write_text("1. step\n")
    assert box._game_folder("Spaceship Zombies") is None
    assert box._t_game_slot_assign("Spaceship Zombies")["error"]
    assert box._game_folder("starship-outbreak") == games[0]


def test_the_chat_and_the_war_room_share_one_slots_state(box, library, tmp_path, games):
    other = ToolBox(library, writer=None, index=None, jobs=box.jobs, gate=box.gate)
    other.insaneprime = box.insaneprime
    assert other.game_slots() is box.game_slots()


@needs_git
def test_a_slot_released_during_a_round_is_skipped_not_run_in_the_current_folder(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    slots.release(1)
    zub = Zubzero()
    r, _ = runner(slots, zub, Results())
    assert r.visit(1, threading.Event()) == {"result": "skipped"} and zub.asked == []


@needs_git
def test_stopping_mid_visit_undoes_the_untested_changes(tmp_path, games):
    slots = GameSlots(tmp_path / "slots")
    slots.assign(games[0])
    cancel = threading.Event()
    r, _ = runner(slots, Zubzero(), lambda g: cancel.set() or FAIL)  # stopped while the tests run
    with pytest.raises(Cancelled):
        r.visit(1, cancel)
    assert (games[0] / "main.gd").read_text() == "# start\n"


@needs_git
def test_a_game_without_git_gets_its_own_repository_so_failures_can_be_undone(tmp_path):
    folder = tmp_path / "plain" / "New Game"
    folder.mkdir(parents=True)
    (folder / "project.godot").write_text("config_version=5\n")
    (folder / "main.gd").write_text("# start\n")
    slots = GameSlots(tmp_path / "slots")
    slots.assign(folder)
    r, _ = runner(slots, Zubzero(), Results(FAIL, FAIL), fixes=0)
    assert r.visit(1, threading.Event())["result"] == "undone"
    assert (folder / ".git").is_dir() and (folder / "main.gd").read_text() == "# start\n"
    r.tests = Results()
    assert r.visit(1, threading.Event())["version"] == "0.1.1"


def test_films_can_ask_the_asset_factory_with_their_project_folder(box, tmp_path):
    film = tmp_path / "AceBot Films" / "Night Shift"
    film.mkdir(parents=True)
    out = box._t_asset_repo_request("a hangar background at night", project=str(film), kind="image")
    assert out["queued"] and box.asset_repo().requests()[0]["game"] == str(film.resolve())
    assert box._delivery_folder(str(film.resolve())) == film.resolve()
    assert box._t_asset_repo_request("x", project="not/a/full/path")["error"]
