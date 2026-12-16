"""Zubzero Studio takes over a started game: reading the hand-off plan, test-gated steps with unlimited fixing,
saved progress that carries on after a restart, refinement rounds that are undone when they keep breaking tests, the
real Godot test run, and starting it from Jarvis's tools, the laptop chat and Telegram."""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from jarvis_books.assistant.chat import Assistant
from jarvis_books.assistant.permissions import SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.insaneprime.workspace import StudioHub
from jarvis_books.jobs import JobManager
from jarvis_books.openclaw import takeover as tk
from jarvis_books.openclaw.games import is_new_game
from jarvis_books.openclaw.manager import OpenClawError
from jarvis_books.openclaw.takeover import (GameGit, GameTakeover, TakeoverError, TakeoverStore, find_game,
                                            plan_steps, run_game_tests, said_done, step_title, wants_takeover)
from jarvis_books.studio_apps import godot as godot_mod, proc
from jarvis_books.studio_apps.locate import find_app
from jarvis_books.telegram_relay import TelegramRelay
from jarvis_books.writer.pipeline import Cancelled
from test_telegram import msg, paired

GODOT = find_app("godot")
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")
needs_git = pytest.mark.skipif(not shutil.which("git"), reason="git isn't installed here")

HANDOFF = """# Starship Outbreak: build state and hand-off

Read this first.

## Step 1 (done): one playable deck

Proof: 72 tests pass.

## Next steps, in order

Each step ends with tests and an automatic play-test, like step 1.

1. **Step 2: supplies and progression** (`documentation/design/03.md`): ammo pickups and drops,
   medical kits and the regeneration bed.
2. **Step 3: co-op**: ENet networking with the server in charge.
3. **Step 4: the whole ship** (done): already built.
4. **Art** (any time after step 1): Zubzero's free makers replace the plain shapes.

Design documents from Justin are in `documentation/design/`.
"""
PASS = {"ok": True, "passed": 77, "failed": 0, "skipped": 0, "exit": 0, "failures": [], "errors": []}


def failing(name="test_ammo.gd::test_pickup", n=1):
    return {"ok": False, "passed": 76, "failed": n, "skipped": 0, "exit": 1, "failures": [f"FAIL {name} - wrong"],
            "errors": []}


class Turns:
    """Zubzero as the takeover sees it: answers by turn, and can change the game's files like its tools would."""

    def __init__(self, answers=None, errors=0, game=None):
        self.asked, self.answers, self.errors, self.game = [], answers or {}, errors, game

    def unavailable(self):
        return None

    def ask(self, text, channel):
        if self.errors:
            self.errors -= 1
            raise OpenClawError("Ergo didn't answer")
        self.asked.append((text, channel))
        n = len(self.asked)
        if n > 60:  # a test whose script never finishes fails instead of hanging
            raise AssertionError("the takeover never finished")
        if self.game is not None:
            (self.game / f"turn{n}.gd").write_text(f"# turn {n}\n")
        answer = self.answers.get(n, "worked on it")
        return answer(text) if callable(answer) else answer


class Results:
    """The game's test results in order; once they run out every run passes."""

    def __init__(self, *results):
        self.left, self.runs = list(results), 0

    def __call__(self, game):
        self.runs += 1
        return self.left.pop(0) if self.left else PASS


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "games" / "Starship Outbreak"
    folder.mkdir(parents=True)
    (folder / "project.godot").write_text("config_version=5\n")
    (folder / "HANDOFF.md").write_text(HANDOFF)
    if shutil.which("git"):
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "start"]):
            subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)
    return folder


def make(tmp_path, openclaw, results, **kw):
    said = []
    t = GameTakeover(openclaw, TakeoverStore(tmp_path / "home" / "takeovers"), results, said.append,
                     retry_first_s=0.01, retry_most_s=0.02, **kw)
    return t, said


def refining(game, rounds):
    """A takeover whose plan steps are all done, so it only refines."""
    state = tk.new_state(game, plan_steps(HANDOFF), refine_rounds=rounds)
    for step in state["steps"]:
        step["done"] = True
    state["phase"] = "refine"
    return state


def run(t, game, cancel=None, closing=lambda: False):
    progress = []
    out = t.run(game, lambda f, m: progress.append(m), cancel or threading.Event(), closing)
    return out, progress


# ---- the plan --------------------------------------------------------------------------------------------------------
def test_the_plan_is_the_numbered_next_steps_without_the_done_ones_or_the_notes_below():
    steps = plan_steps(HANDOFF)
    assert len(steps) == 3
    assert steps[0].startswith("**Step 2: supplies and progression**") and "regeneration bed." in steps[0]
    assert steps[1] == "**Step 3: co-op**: ENet networking with the server in charge."
    assert "Design documents" not in steps[2]
    assert [step_title(s) for s in steps] == ["Step 2: supplies and progression", "Step 3: co-op", "Art"]
    assert plan_steps("# no plan here\n1. not a step") == []


def test_the_real_starship_outbreak_handoff_reads_as_five_steps():
    real = Path(__file__).resolve().parents[2] / "starship-outbreak" / "HANDOFF.md"
    if not real.is_file():
        pytest.skip("the Starship Outbreak checkout isn't next to this one")
    titles = [step_title(s) for s in plan_steps(real.read_text(encoding="utf-8"))]
    assert titles[:4] == ["Step 2: supplies and progression", "Step 3: co-op", "Step 4: the whole ship",
                          "Step 5: story and polish"] and titles[4] == "Art"


@pytest.mark.parametrize("text", ["have subzero pick up the work an make sure it dose npot stop",
                                  "take over the game", "continue the Starship Outbreak project",
                                  "finish the game from the handoff", "keep working on the game"])
def test_asking_to_take_over(text):
    assert wants_takeover(text) and not is_new_game(text)


def test_naming_a_game_counts_as_taking_it_over():
    assert wants_takeover("keep going on Starship Outbreak", ("Starship Outbreak",))
    assert not wants_takeover("keep going on Starship Outbreak")


@pytest.mark.parametrize("text", ["make me a racing game", "make the game's jump higher", "how is it going?",
                                  "what game should I make?"])
def test_other_requests_are_not_a_takeover(text):
    assert not wants_takeover(text)


@pytest.mark.parametrize("answer, done", [("Built it all.\nSTEP DONE", True), ("**STEP DONE**", True),
                                          ("step done.", True), ("I'll write STEP DONE when finished.", False),
                                          ("STEP DONE\nbut one more thing", False), ("", False)])
def test_only_a_last_line_of_step_done_counts(answer, done):
    assert said_done(answer) is done


def test_finding_the_game(tmp_path, game):
    games = game.parent
    other = games / "Ball Game" / "game"
    other.mkdir(parents=True)
    (other / "project.godot").write_text("")
    assert find_game(games, "pick up the work on starship-outbreak") == game
    assert find_game(games, str(other.parent)) == other
    assert find_game(games, "have subzero pick up the work") == game  # the only one with a hand-off plan
    (game / "HANDOFF.md").unlink()
    with pytest.raises(TakeoverError, match="HANDOFF.md"):
        find_game(games, "pick up the work")


# ---- working through the steps ---------------------------------------------------------------------------------------
@needs_git
def test_a_step_is_done_only_when_zubzero_says_so_and_the_tests_pass(tmp_path, game):
    oc = Turns({2: "STEP DONE", 3: "nearly\nSTEP DONE", 5: "STEP DONE", 6: "STEP DONE"}, game=game)
    results = Results(PASS, PASS, failing(), failing())
    t, said = make(tmp_path, oc, results)
    t.store.save(tk.new_state(game, plan_steps(HANDOFF), refine_rounds=0))
    out, progress = run(t, game)
    prompts = [p for p, _ in oc.asked]
    assert prompts[0].startswith("You are taking over the game Starship Outbreak") and "Do step 1 of 3" in prompts[0]
    assert "image_make" in prompts[0] and "horde3d_check" in prompts[0] and "never push to GitHub" in prompts[0]
    assert prompts[1].startswith("Keep going with step 1 of 3")
    # turn 2 said STEP DONE with passing tests -> step 1 done; turn 3 said it but the tests failed -> fix, not done
    assert "FAIL test_ammo.gd::test_pickup" in prompts[3] and "never by deleting or skipping a test" in prompts[3]
    assert prompts[4].startswith("Jarvis ran") and "same failure as last time" in prompts[4]
    assert out["ok"] and out["steps"] == 3 and out["turns"] == 6
    assert {c for _, c in oc.asked} == {"takeover-starship-outbreak"}
    assert any("finished step 1 of 3 of 'Starship Outbreak': Step 2: supplies and progression" in s for s in said)
    assert any("finished every step" in s for s in said) and "Zubzero Studio finished 'Starship Outbreak'" in said[-1]
    log = subprocess.run(["git", "-C", str(game), "log", "--format=%s"], capture_output=True, text=True).stdout
    assert "step 1 of 3 done - Step 2: supplies and progression" in log and "step 3 of 3 done - Art" in log
    assert subprocess.run(["git", "-C", str(game), "remote"], capture_output=True, text=True).stdout == ""
    assert step_progress(progress)[0] == "step 1/3: Step 2: supplies and progression (turn 1)"


def step_progress(progress):
    return [p for p in progress if p.startswith("step")]


def test_it_keeps_fixing_with_no_round_limit_and_says_every_5_turns(tmp_path, game):
    oc = Turns({1: "STEP DONE", 15: "STEP DONE", 16: "STEP DONE", 17: "STEP DONE"})
    results = Results(*[failing(f"t{i}") for i in range(14)])
    t, said = make(tmp_path, oc, results)
    t.store.save(tk.new_state(game, plan_steps(HANDOFF), refine_rounds=0))
    out, _ = run(t, game)
    assert out["ok"] and out["turns"] == 17
    assert sum("keeps going until it's done" in s for s in said) == 2  # turns 5 and 10 (15 finished it)


def test_a_lost_ergo_connection_is_waited_out_and_told_once(tmp_path, game):
    oc = Turns({1: "STEP DONE", 2: "STEP DONE", 3: "STEP DONE"}, errors=3)
    t, said = make(tmp_path, oc, Results())
    t.store.save(tk.new_state(game, plan_steps(HANDOFF), refine_rounds=0))
    out, _ = run(t, game)
    assert out["ok"] and len(oc.asked) == 3
    assert sum("couldn't answer (Ergo didn't answer)" in s for s in said) == 1


def test_jarvis_closing_keeps_the_progress_and_the_next_start_carries_on_at_the_same_step(tmp_path, game):
    cancel, closing = threading.Event(), {"now": False}

    def second(text):
        closing["now"] = True
        cancel.set()
        return "half of step 2"
    oc = Turns({1: "STEP DONE", 2: second})
    t, _ = make(tmp_path, oc, Results())
    t.store.save(tk.new_state(game, plan_steps(HANDOFF), refine_rounds=0))
    with pytest.raises(Cancelled):
        run(t, game, cancel, lambda: closing["now"])
    saved = t.store.load(game)
    assert saved["phase"] == "steps" and [s["done"] for s in saved["steps"]] == [True, False, False]
    assert t.store.unfinished()[0]["game"] == saved["game"]
    oc2 = Turns({1: "STEP DONE", 2: "STEP DONE"})
    t2, _ = make(tmp_path, oc2, Results())
    out, progress = run(t2, game)
    assert out["ok"] and len(oc2.asked) == 2
    assert oc2.asked[0][0].startswith("Keep going with step 2 of 3")
    assert step_progress(progress)[0] == "step 2/3: Step 3: co-op (turn 2)"
    assert t2.store.unfinished() == []


def test_cancelling_it_stops_for_good_and_a_new_takeover_starts_from_the_plan(tmp_path, game):
    cancel = threading.Event()
    oc = Turns({1: lambda text: cancel.set() or "STEP DONE"})
    t, _ = make(tmp_path, oc, Results())
    t.prepare(game, 0)
    with pytest.raises(Cancelled):
        run(t, game, cancel)
    assert t.store.load(game)["phase"] == "cancelled" and t.store.unfinished() == []
    assert t.prepare(game)["steps"][0]["turns"] == 0  # fresh from HANDOFF.md


def test_without_godot_it_stops_and_keeps_the_progress(tmp_path, game):
    t, _ = make(tmp_path, Turns(), lambda g: {"ok": False, "setup": True, "error": "Godot 4.8 wasn't found"})
    t.prepare(game, 0)
    with pytest.raises(TakeoverError, match="Godot 4.8 wasn't found"):
        run(t, game)
    assert t.store.load(game)["phase"] == "steps"


def test_a_game_without_a_handoff_plan_is_refused(tmp_path, game):
    (game / "HANDOFF.md").unlink()
    t, _ = make(tmp_path, Turns(), Results())
    with pytest.raises(TakeoverError, match="no HANDOFF.md"):
        t.prepare(game)


# ---- refining --------------------------------------------------------------------------------------------------------
@needs_git
def test_refinements_are_kept_when_tests_pass_and_undone_when_they_keep_breaking(tmp_path, game):
    def refine_answer(text):
        if "Refinement round 2" in text:
            (game / "project.godot").write_text("broken by round 2\n")
        return "made the HUD clearer"
    oc = Turns({n: refine_answer for n in range(1, 10)}, game=game)
    # round 1: passes; round 2: fails, 2 fixes fail, then undone (the game passes again); round 3: passes
    results = Results(PASS, failing("r2"), failing("r2"), failing("r2"), PASS, PASS)
    t, said = make(tmp_path, oc, results, refine_fixes=2)
    state = refining(game, 3)
    t.store.save(state)
    out, progress = run(t, game)
    assert out["refined"] == 3 and out["undone"] == 1
    assert (game / "project.godot").read_text() == "config_version=5\n"
    refine_prompts = [p for p, _ in oc.asked if "Refinement round" in p]
    assert [p.split("Refinement round ")[1][:6] for p in refine_prompts] == ["1 of 3", "2 of 3", "3 of 3"]
    assert "speed on Justin's laptop" in refine_prompts[0] and "asset_make" in refine_prompts[0]
    assert any("refinement 2 of 3 broke tests 2 fixes in a row, so it was undone" in s for s in said)
    assert sum("kept" in s for s in said) == 2
    log = subprocess.run(["git", "-C", str(game), "log", "--format=%s"], capture_output=True, text=True).stdout
    assert "refinement round 1 of 3" in log and "refinement round 3 of 3" in log
    assert "refinement round 2 of 3\n" not in log


def test_without_git_a_broken_refinement_is_fixed_until_it_passes(tmp_path, game, monkeypatch):
    monkeypatch.setattr(tk.shutil, "which", lambda name: None)
    oc = Turns()
    t, said = make(tmp_path, oc, Results(*[failing("r1")] * 6), refine_fixes=2)
    t.store.save(refining(game, 1))
    out, _ = run(t, game)
    assert out["refined"] == 1 and out["undone"] == 0 and len(oc.asked) == 7


# ---- git stays on this computer --------------------------------------------------------------------------------------
@needs_git
def test_git_commits_locally_and_undoes_only_to_a_given_commit(game):
    git = GameGit(game)
    base = git.head()
    assert git.commit("nothing changed") == ""
    (game / "new.gd").write_text("x")
    first = git.commit("added")
    assert first and first != base
    (game / "scratch.gd").write_text("y")
    assert git.undo_to(first) and not (game / "scratch.gd").exists() and (game / "new.gd").exists()
    assert GameGit(game / "missing").available is False or GameGit(game).root == game


def test_saved_progress_survives_a_bad_file(tmp_path):
    store = TakeoverStore(tmp_path / "t")
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "junk.json").write_text("{not json")
    assert store.unfinished() == [] and store.load(tmp_path / "nowhere") is None


# ---- the real Godot test run -----------------------------------------------------------------------------------------
RUNNER = """extends Node
func _ready() -> void:
	print("PASS test_a.gd::test_one (1 ms)")
	%s
	get_tree().quit(%d)
"""


def godot_game(folder: Path, body: str, code: int) -> Path:
    (folder / "tests").mkdir(parents=True)
    (folder / "project.godot").write_text('config_version=5\n[application]\nconfig/name="T"\n'
                                          '[rendering]\nrenderer/rendering_method="gl_compatibility"\n')
    (folder / "tests" / "runner.gd").write_text(RUNNER % (body, code))
    (folder / "tests" / "test_runner.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n[ext_resource type="Script" path="res://tests/runner.gd" id="1"]\n'
        '[node name="Runner" type="Node"]\nscript = ExtResource("1")\n')
    return folder


@needs_godot
def test_real_godot_suite_passes(tmp_path):
    r = run_game_tests(GODOT, godot_game(tmp_path / "ok", 'print("RESULT passed=1 failed=0 skipped=0")', 0), 300)
    assert r["ok"] and (r["passed"], r["failed"]) == (1, 0), r


@needs_godot
def test_real_godot_suite_failures_come_back(tmp_path):
    body = 'print("FAIL test_b.gd::test_two (2 ms) - expected 3")\n\tprint("RESULT passed=1 failed=1 skipped=0")'
    r = run_game_tests(GODOT, godot_game(tmp_path / "bad", body, 1), 300)
    assert not r["ok"] and r["failed"] == 1 and r["failures"] == ["FAIL test_b.gd::test_two (2 ms) - expected 3"]
    assert "1 failed" in tk.tests_summary(r) and "expected 3" in tk.tests_problems(r)


@needs_godot
def test_real_godot_suite_without_a_result_line_fails(tmp_path):
    r = run_game_tests(GODOT, godot_game(tmp_path / "none", "pass", 0), 300)
    assert not r["ok"] and r["error"] == "the test runner printed no RESULT line"


@needs_godot
def test_real_godot_crash_comes_back_with_the_test_it_was_on(tmp_path):
    body = 'print("FAIL test_b.gd::test_two (2 ms) - expected 3")\n\tprint("RUN test_c.gd::test_bed")\n\tOS.crash("boom")'
    r = run_game_tests(GODOT, godot_game(tmp_path / "crash", body, 0), 300)
    assert not r["ok"] and r["error"] == "Godot crashed during test_c.gd::test_bed", r
    assert r["failures"] == ["FAIL test_b.gd::test_two (2 ms) - expected 3"]
    problems = tk.tests_problems(r)
    assert problems.startswith("Godot crashed during test_c.gd::test_bed") and "expected 3" in problems


def test_hung_crash_and_silent_runs_are_stopped_early(tmp_path, monkeypatch):
    """A crashed Godot that hangs (as on Windows) is stopped seconds after its crash report, not at the timeout."""
    monkeypatch.setattr(proc, "STOP_GRACE_S", 0.5)
    game = tmp_path / "g"
    (game / "tests").mkdir(parents=True)
    (game / "project.godot").write_text("")
    (game / "tests" / "test_runner.tscn").write_text("")
    hang = "import sys,time\nif '--import' in sys.argv: sys.exit(0)\n%s\ntime.sleep(120)\n"
    crash = "print('RUN a.gd::test_x', flush=True)\nprint('CrashHandlerException: Program crashed', flush=True)"
    fake = tmp_path / "fake.py"
    real_run = proc.run
    monkeypatch.setattr(godot_mod, "run_app", lambda cmd, **kw: real_run([sys.executable, str(fake), *cmd[1:]], **kw))
    fake.write_text(hang % crash)
    start = time.monotonic()
    r = run_game_tests("godot", game, 300)
    assert r["error"] == "Godot crashed during a.gd::test_x" and time.monotonic() - start < 30, r
    monkeypatch.setattr(tk, "TEST_QUIET_S", 1)
    fake.write_text(hang % "print('RUN a.gd::test_y', flush=True)")
    r = run_game_tests("godot", game, 300)
    assert r["error"].endswith("printed nothing for 1 seconds during a.gd::test_y"), r


def test_a_crash_report_shows_the_crash_backtrace_first():
    earlier = "SCRIPT ERROR: x\nGDScript backtrace (most recent call first):\n    [0] early (res://a.gd:1)\n"
    crash = "RUN c.gd::test_bed\nProgram crashed with signal 11\nGDScript backtrace (most recent call first):\n    [0] bed (res://bed.gd:9)\n"
    r = tk._halted(proc.Halted(["godot"], "Godot crashed", earlier + crash, ""))
    assert "res://bed.gd:9" in r["output"] and "res://a.gd:1" not in r["output"]


def test_many_failures_dont_crowd_out_the_crash_backtrace():
    fails = "".join(f"FAIL t.gd::test_{i} (1 ms) - expected {'x' * 120}\n" for i in range(30))
    crash = "RUN c.gd::test_bed\nProgram crashed with signal 11\nGDScript backtrace (most recent call first):\n    [0] bed (res://bed.gd:9)\n"
    problems = tk.tests_problems(tk._halted(proc.Halted(["godot"], "Godot crashed", fails + crash, "")))
    assert problems.startswith("Godot crashed during c.gd::test_bed") and "res://bed.gd:9" in problems


def test_no_suite_or_no_godot(tmp_path):
    (tmp_path / "project.godot").write_text("")
    assert run_game_tests(None, tmp_path)["setup"]
    assert "no test suite yet" in run_game_tests("/bin/true", tmp_path)["error"]


# ---- starting it from Jarvis -----------------------------------------------------------------------------------------
@pytest.fixture
def box(library, tmp_path, game, monkeypatch):
    hub = StudioHub(tmp_path / "home", default_parent=tmp_path / "games")
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.openclaw, tools.insaneprime = Turns({n: "STEP DONE" for n in range(1, 20)}), hub
    tools.openclaw_notify = (sent := []).append
    tools.sent = sent
    monkeypatch.setattr(tk, "run_game_tests", lambda godot, g: PASS)
    return tools


def wait_job(box, job_id):
    end = time.time() + 15
    while time.time() < end:
        job = box.jobs.get(job_id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("the job didn't finish")


def test_jarvis_starts_a_takeover_after_a_yes_and_it_runs_to_the_end(box, game):
    assert level_of("openclaw_take_over_game") == SYSTEM
    r = box.call("openclaw_take_over_game", {"game": "Starship Outbreak", "refine_rounds": 2})
    assert r["needs_approval"] and "take over the game Starship Outbreak" in r["asking"]
    assert "never pushed" in r["asking"] and "2 rounds" in r["asking"]
    started = box.gate.answer(True, r["request_id"])["result"]
    assert started["game"] == "Starship Outbreak" and started["steps"] == 3 and started["refine_rounds"] == 2
    assert "starting at step 1 of 3 (Step 2: supplies and progression)" in started["say"]
    job = wait_job(box, started["job_id"])
    assert job.status == "done", job.error
    assert job.result["refined"] == 2 and "finished 'Starship Outbreak'" in box.sent[-1]
    assert job.kind == "openclaw_takeover"


def test_only_one_takeover_at_a_time_and_unfinished_ones_resume(box, game):
    release = threading.Event()
    box.openclaw.answers = {1: lambda text: release.wait(10) and "STEP DONE", 2: "STEP DONE", 3: "STEP DONE"}
    first = box._t_openclaw_take_over_game("Starship Outbreak", 0)
    assert first["started"]
    assert "already taking over Starship Outbreak" in box._t_openclaw_take_over_game("Starship Outbreak")["error"]
    assert box.resume_takeovers()[0]["error"].startswith("Zubzero Studio is already taking over")
    release.set()
    assert wait_job(box, first["job_id"]).status == "done"
    assert box.resume_takeovers() == []


def test_a_takeover_never_waits_behind_other_jobs(box, game):
    hold = threading.Event()
    box.jobs.submit("chapter", "a long chapter", lambda p, c: hold.wait(10))  # fills the only ordinary slot
    started = box._t_openclaw_take_over_game("", 0)
    try:
        assert wait_job(box, started["job_id"]).status == "done"
    finally:
        hold.set()


def test_asking_in_the_laptop_chat_starts_a_takeover(box, library, engine):
    a = Assistant(engine, library, box)
    a.send("switch to Zubzero")
    reply = a.send("pick up the work on Starship Outbreak and don't stop till it's done")
    assert reply.startswith("Zubzero Studio wants to: Have Zubzero Studio take over the game") and \
        reply.endswith("Yes or no?")
    assert box.openclaw.asked == []


def test_asking_on_telegram_starts_a_takeover(library, tmp_path):
    b, api, gate = paired(library, relay=TelegramRelay(tmp_path))
    b.openclaw = Turns()
    b.make_game = lambda idea: pytest.fail("not a new game")
    started = []
    b.take_over = lambda text: started.append(text) or {"started": True, "say": "Taking over 'Starship Outbreak'."}
    b.handle(api, msg("Zubzero pick up the work and make sure it doesn't stop"))
    assert started == ["pick up the work and make sure it doesn't stop"]
    assert api.sent[-1]["text"] == "[Zubzero Studio] Taking over 'Starship Outbreak'."
    assert b.openclaw.asked == []


# ---- review fixes ----------------------------------------------------------------------------------------------------
def test_a_folder_that_isnt_a_game_is_refused_instead_of_picking_another(tmp_path, game):
    with pytest.raises(TakeoverError, match="isn't a Godot game folder"):
        find_game(game.parent, str(tmp_path / "games" / "Starshp Outbreak"))


@needs_git
def test_git_in_a_shared_checkout_only_commits_and_undoes_the_games_files(tmp_path):
    repo = tmp_path / "work"
    game = repo / "games" / "Starship Outbreak"
    game.mkdir(parents=True)
    (game / "project.godot").write_text("config_version=5\n")
    (repo / "notes.txt").write_text("Justin's notes\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "s"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git = GameGit(game)
    assert git.root == repo and git.scope == "games/Starship Outbreak"
    base = git.head()
    (repo / "notes.txt").write_text("edited outside the game\n")
    (repo / "draft.txt").write_text("not the game's\n")
    (game / "level.gd").write_text("x")
    assert git.commit("level") and git.clean()
    shown = subprocess.run(["git", "-C", str(repo), "show", "--name-only", "--format=", "HEAD"],
                           capture_output=True, text=True).stdout.split()
    assert shown == ["games/Starship", "Outbreak/level.gd"]
    (game / "scratch.gd").write_text("y")
    assert git.undo_to(base)
    assert not (game / "level.gd").exists() and not (game / "scratch.gd").exists()
    assert (repo / "draft.txt").read_text() == "not the game's\n"
    assert (repo / "notes.txt").read_text() == "edited outside the game\n"


@needs_git
def test_a_repository_in_the_home_folder_isnt_used_for_a_game(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    game = tmp_path / "Games" / "G"
    game.mkdir(parents=True)
    (game / "main.gd").write_text("# start\n")
    git = GameGit(game)
    assert not git.available and git.init() and git.root == game and git.commit("first")
    assert subprocess.run(["git", "-C", str(tmp_path), "rev-list", "--all"], capture_output=True, text=True).stdout == ""
    assert GameGit(tmp_path).root == tmp_path


@needs_git
def test_a_takeover_in_the_home_folder_gets_its_own_repository_for_its_checkpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    game = tmp_path / "Games" / "G"
    game.mkdir(parents=True)
    (game / "project.godot").write_text("config_version=5\n")
    (game / "HANDOFF.md").write_text(HANDOFF)
    t, _ = make(tmp_path, Turns(game=game), Results())
    t.store.save(refining(game, 1))
    out, _ = run(t, game)
    assert out["ok"] and (game / ".git").is_dir() and GameGit(game).head()
    assert subprocess.run(["git", "-C", str(tmp_path), "rev-list", "--all"], capture_output=True, text=True).stdout == ""


@needs_git
def test_a_new_repository_includes_the_hand_off_plan_beside_the_godot_folder(tmp_path):
    godot = tmp_path / "Starship Outbreak" / "godot"
    godot.mkdir(parents=True)
    (godot / "project.godot").write_text("config_version=5\n")
    plan = godot.parent / "HANDOFF.md"
    plan.write_text(HANDOFF)
    git = GameGit(godot)
    assert git.init() and git.root == godot.parent
    base = git.commit("first")
    plan.write_text(HANDOFF + "\n## Refinement 1\n")
    (godot / "new.gd").write_text("# new\n")
    assert GameGit(godot).undo_to(base)
    assert plan.read_text() == HANDOFF and not (godot / "new.gd").exists()


@needs_git
def test_a_plan_shared_by_several_games_doesnt_put_them_in_one_repository(tmp_path):
    for name in ("A", "B"):
        (tmp_path / "Games" / name).mkdir(parents=True)
        (tmp_path / "Games" / name / "project.godot").write_text("config_version=5\n")
    (tmp_path / "Games" / "HANDOFF.md").write_text(HANDOFF)
    git = GameGit(tmp_path / "Games" / "A")
    assert git.init() and git.root == tmp_path / "Games" / "A"
    assert not (tmp_path / "Games" / ".git").exists()


@needs_git
def test_undoing_to_a_commit_the_repository_doesnt_have_deletes_nothing(tmp_path):
    folder = tmp_path / "G"
    folder.mkdir()
    (folder / "project.godot").write_text("config_version=5\n")
    git = GameGit(folder)
    assert git.init()
    assert not git.undo_to("0123456789abcdef0123456789abcdef01234567")
    assert (folder / "project.godot").exists()


@needs_git
def test_a_resumed_round_from_a_home_folder_repository_never_rolls_back_into_the_new_one(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    game = tmp_path / "Games" / "G"
    game.mkdir(parents=True)
    (game / "project.godot").write_text("config_version=5\n")
    (game / "HANDOFF.md").write_text(HANDOFF)
    state = refining(game, 1)
    state.update(round_started=True, round_base="0123456789abcdef0123456789abcdef01234567", round_fixes=5)
    t, _ = make(tmp_path, Turns(), Results(failing("r1"), failing("r1"), PASS), refine_fixes=1)
    t.store.save(state)
    out, _ = run(t, game)
    assert out["ok"] and out["undone"] == 0 and (game / "project.godot").exists() and (game / "HANDOFF.md").exists()


def test_a_refinement_never_undoes_past_edits_git_couldnt_save(tmp_path, game):
    class NoCommits(GameGit):
        def commit(self, message):
            return ""
    (game / "before.gd").write_text("Justin's edit, not saved yet\n")
    oc = Turns()
    t, said = make(tmp_path, oc, Results(failing("r1"), failing("r1"), failing("r1"), PASS), refine_fixes=1,
                   git=NoCommits)
    t.store.save(refining(game, 1))
    out, _ = run(t, game)
    assert out["refined"] == 1 and out["undone"] == 0 and len(oc.asked) == 4
    assert (game / "before.gd").read_text() == "Justin's edit, not saved yet\n"


def test_a_restart_during_a_refinement_asks_again_instead_of_counting_the_round(tmp_path, game):
    oc = Turns()
    t, _ = make(tmp_path, oc, Results())
    state = refining(game, 1)
    state.update(round_started=True, round_base="", turns=1)
    t.store.save(state)
    out, _ = run(t, game)
    assert out["refined"] == 1 and len(oc.asked) == 1 and "Refinement round 1 of 1" in oc.asked[0][0]


def test_a_refused_second_takeover_isnt_saved_to_start_later(box, game):
    other = game.parent / "Ball Game"
    other.mkdir()
    (other / "project.godot").write_text("config_version=5\n")
    (other / "HANDOFF.md").write_text(HANDOFF)
    release = threading.Event()
    box.openclaw.answers = {1: lambda text: release.wait(10) and "STEP DONE", 2: "STEP DONE", 3: "STEP DONE"}
    first = box._t_openclaw_take_over_game("Starship Outbreak", 0)
    assert "already taking over" in box._t_openclaw_take_over_game("Ball Game", 0)["error"]
    assert [s["name"] for s in box._takeover().store.unfinished()] == ["Starship Outbreak"]
    release.set()
    assert wait_job(box, first["job_id"]).status == "done"
    assert box.resume_takeovers() == []


@needs_git
def test_undoing_a_refinement_also_undoes_its_line_in_a_handoff_beside_the_godot_folder(tmp_path):
    repo = tmp_path / "work"
    game = repo / "Ball Game" / "game"
    game.mkdir(parents=True)
    (game / "project.godot").write_text("config_version=5\n")
    (game.parent / "HANDOFF.md").write_text(HANDOFF)
    (repo / "other.txt").write_text("keep\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "s"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git = GameGit(game)
    assert git.scope == "Ball Game"
    base = git.head()
    (game.parent / "HANDOFF.md").write_text(HANDOFF + "\nRefinement: a change that broke tests\n")
    (repo / "other.txt").write_text("changed outside\n")
    assert git.undo_to(base)
    assert (game.parent / "HANDOFF.md").read_text() == HANDOFF
    assert (repo / "other.txt").read_text() == "changed outside\n"


def test_steps_added_to_the_plan_while_it_runs_join_the_end(tmp_path, game):
    def answer(text):
        if "Do step 1 of 3" in text:  # Justin adds a step and Zubzero rewords nothing
            plan = game / "HANDOFF.md"
            plan.write_text(plan.read_text().replace(
                "\nDesign documents", "5. **Floating disk and timed levels** (`documentation/design/10.md`): a "
                "personal disk.\n\nDesign documents"))
        return "STEP DONE"
    oc = Turns({n: answer for n in range(1, 10)}, game=game)
    t, said = make(tmp_path, oc, Results())
    t.store.save(tk.new_state(game, plan_steps(HANDOFF), refine_rounds=0))
    out, progress = run(t, game)
    prompts = [p for p, _ in oc.asked]
    assert out["ok"] and out["steps"] == 4
    assert "Do step 2 of 4" in prompts[1] and "Do step 4 of 4" in prompts[3] and "Floating disk" in prompts[3]
    assert sum("found 1 new step" in s and "Floating disk and timed levels" in s for s in said) == 1
    assert len(prompts) == 4


def test_a_step_added_during_refining_is_built_before_more_refining(tmp_path, game):
    def answer(text):
        if "Refinement round 1" in text:
            plan = game / "HANDOFF.md"
            plan.write_text(plan.read_text().replace(
                "\nDesign documents", "5. **Floating disk**: a personal disk.\n\nDesign documents"))
        return "STEP DONE"
    oc = Turns({n: answer for n in range(1, 10)}, game=game)
    t, said = make(tmp_path, oc, Results())
    t.store.save(refining(game, 2))
    out, progress = run(t, game)
    kinds = ["refine" if "Refinement round" in p else "step" for p, _ in oc.asked]
    assert kinds == ["refine", "step", "refine"] and out["refined"] == 2 and out["steps"] == 4
    assert "Floating disk" in oc.asked[1][0]


def test_a_reworded_or_done_step_isnt_added_again(tmp_path, game):
    oc = Turns({n: "STEP DONE" for n in range(1, 10)}, game=game)
    t, said = make(tmp_path, oc, Results())
    state = tk.new_state(game, plan_steps(HANDOFF), refine_rounds=0)
    t.store.save(state)
    plan = game / "HANDOFF.md"
    plan.write_text(plan.read_text().replace("2. **Step 3: co-op**:", "2. **Step 3: co-op** (done):")
                    .replace("**Art**", "**ART**"))
    out, _ = run(t, game)
    assert out["steps"] == 3 and not any("new step" in s for s in said)
