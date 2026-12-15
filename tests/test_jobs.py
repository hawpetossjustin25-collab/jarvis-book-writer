import sqlite3
import threading

import pytest

from jarvis_books.jobs import JobManager
from jarvis_books.storage.db import Database
from jarvis_books.storage.library import Library


def test_a_job_still_reporting_after_the_app_closed_its_database_ends_quietly(tmp_path):
    db = Database(tmp_path / "library.db")
    jobs = JobManager(Library(db), workers=1)
    started, closed = threading.Event(), threading.Event()
    seen = []
    jobs.subscribe(lambda j: seen.append(j.message))

    def slow(progress, cancel):
        started.set()
        closed.wait(5)
        progress(0.5, "still waiting for a brain")
        return "done"

    job = jobs.submit("upgrade", "build", slow)
    assert started.wait(5)
    jobs.shutdown(wait=False)
    db.close()
    closed.set()
    jobs.wait(job.id, timeout=5)
    assert job.status == "done" and "still waiting for a brain" not in seen


def test_a_closed_database_while_the_app_is_running_is_still_an_error(tmp_path):
    db = Database(tmp_path / "library.db")
    jobs = JobManager(Library(db), workers=1)
    db.close()
    with pytest.raises(sqlite3.ProgrammingError):
        jobs.submit("upgrade", "build", lambda progress, cancel: None)


def _hold(started: threading.Event, release: threading.Event):
    def fn(progress, cancel):
        started.set()
        release.wait(10)
        return "done"
    return fn


def test_upgrades_running_their_tests_never_hold_up_a_game_build(tmp_path):
    jobs = JobManager(Library(Database(tmp_path / "library.db")), workers=2)
    release = threading.Event()
    first, second, third = threading.Event(), threading.Event(), threading.Event()
    try:
        upgrade = jobs.submit("upgrade", "Building app upgrade #1", _hold(first, release))
        queued = jobs.submit("upgrade", "Building app upgrade #2", _hold(second, release))
        selftest = jobs.submit("selftest", "Testing the whole app", _hold(third, release))
        assert first.wait(5)
        game = jobs.submit("openclaw", "Zubzero Studio makes the game Ball", lambda progress, cancel: "built")
        assert jobs.wait(game.id, timeout=5).status == "done"
        # The test-suite jobs take turns: only the first has started.
        assert not second.is_set() and not third.is_set()
        assert queued.status == "queued" and selftest.status == "queued"
        release.set()
        for j in (upgrade, queued, selftest):
            assert jobs.wait(j.id, timeout=10).status == "done"
    finally:
        release.set()
        jobs.shutdown(wait=True)


def test_other_jobs_still_share_the_normal_slots(tmp_path):
    jobs = JobManager(Library(Database(tmp_path / "library.db")), workers=2)
    release = threading.Event()
    a, b = threading.Event(), threading.Event()
    try:
        jobs.submit("write", "chapter 1", _hold(a, release))
        jobs.submit("research", "topic", _hold(b, release))
        assert a.wait(5) and b.wait(5)
        third = jobs.submit("openclaw", "game", lambda progress, cancel: "built")
        assert third.status == "queued"  # both normal slots are taken
        release.set()
        assert jobs.wait(third.id, timeout=10).status == "done"
    finally:
        release.set()
        jobs.shutdown(wait=True)


def test_shutdown_cancels_test_suite_jobs_still_waiting_their_turn(tmp_path):
    jobs = JobManager(Library(Database(tmp_path / "library.db")), workers=2)
    release, started, never = threading.Event(), threading.Event(), threading.Event()
    running = jobs.submit("upgrade", "Building app upgrade #1", _hold(started, release))
    waiting = jobs.submit("upgrade", "Building app upgrade #2", _hold(never, release))
    assert started.wait(5)
    jobs.shutdown(wait=False)
    release.set()
    jobs.wait(running.id, timeout=10)
    assert not never.is_set() and waiting.status == "queued"
