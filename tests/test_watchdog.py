import json
import threading

from jarvis_books.watchdog import FreezeWatchdog, thread_stacks


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(tmp_path, clock, **kw):
    fired = []
    dog = FreezeWatchdog(lambda: fired.append(clock()), history=tmp_path / "restarts.json", clock=clock,
                         wall=clock, dump_after_s=20, restart_after_s=90, check_s=2, **kw)
    return dog, fired


def run(dog, clock, seconds, beat=False):
    """Advance time in check-sized steps, as the watchdog thread would."""
    out = []
    for _ in range(int(seconds / 2)):
        clock.t += 2
        if beat:
            dog.beat()
        out.append(dog.check())
    return out


def test_a_window_that_keeps_beating_is_left_alone(tmp_path):
    clock = Clock()
    dog, fired = make(tmp_path, clock)
    assert set(run(dog, clock, 600, beat=True)) == {None} and not fired


def test_a_stuck_window_gets_its_threads_logged_then_one_restart(tmp_path, caplog):
    clock = Clock()
    dog, fired = make(tmp_path, clock)
    results = run(dog, clock, 200)
    assert results.index("dump") == 9  # 20 s without a beat
    assert results.count("dump") == 1 and results.count("restart") == 1
    assert results.index("restart") == 44 and fired == [1090.0]
    assert "has not responded" in caplog.text and "--- thread" in caplog.text


def test_a_short_hiccup_only_logs_and_the_next_one_logs_again(tmp_path):
    clock = Clock()
    dog, fired = make(tmp_path, clock)
    assert "dump" in run(dog, clock, 30)
    run(dog, clock, 10, beat=True)
    assert "dump" in run(dog, clock, 30) and not fired


def test_a_sleeping_computer_is_not_a_frozen_window(tmp_path):
    clock = Clock()
    dog, fired = make(tmp_path, clock)
    clock.t += 3 * 3600  # lid closed: neither the window nor the watchdog ran
    assert dog.check() is None
    assert set(run(dog, clock, 10)) == {None} and not fired


def test_restarts_are_capped_so_a_freeze_on_every_start_cannot_loop(tmp_path):
    clock = Clock()
    for n in range(3):
        dog, fired = make(tmp_path, clock)
        assert "restart" in run(dog, clock, 100) and fired
    dog, fired = make(tmp_path, clock)
    assert "gave_up" in run(dog, clock, 100) and not fired
    assert len(json.loads((tmp_path / "restarts.json").read_text())) == 3
    clock.t += 1801  # half an hour later it may restart again
    dog, fired = make(tmp_path, clock)
    assert "restart" in run(dog, clock, 100) and fired


def test_a_stopped_watchdog_never_restarts_a_closing_window(tmp_path):
    clock = Clock()
    dog, fired = make(tmp_path, clock)
    dog.stop()
    assert set(run(dog, clock, 200)) == {None} and not fired


def test_the_watchdog_thread_fires_on_a_real_stuck_beat():
    hit = threading.Event()
    dog = FreezeWatchdog(hit.set, dump_after_s=0.1, restart_after_s=0.2, check_s=0.05)
    dog.start()
    try:
        assert hit.wait(5)
    finally:
        dog.stop()


def test_thread_stacks_names_every_thread():
    stop = threading.Event()
    t = threading.Thread(target=stop.wait, name="busy-upgrade", daemon=True)
    t.start()
    try:
        text = thread_stacks()
        assert "--- thread busy-upgrade" in text and "--- thread MainThread" in text
    finally:
        stop.set()


def test_a_freeze_where_every_thread_was_paused_says_the_stacks_are_from_after(tmp_path, caplog):
    clock = Clock()
    dog, _ = make(tmp_path, clock)
    run(dog, clock, 4, beat=True)
    clock.t += 24  # neither the window nor the watchdog thread ran for 24 s
    with caplog.at_level("ERROR", logger="jarvis_books.watchdog"):
        assert dog.check() == "dump"
    assert "all of Jarvis was paused for 22 s" in caplog.text and "from after the pause" in caplog.text


def test_a_freeze_of_the_window_alone_does_not_blame_a_pause(tmp_path, caplog):
    clock = Clock()
    dog, _ = make(tmp_path, clock)
    with caplog.at_level("ERROR", logger="jarvis_books.watchdog"):
        assert "dump" in run(dog, clock, 22)  # the watchdog kept checking every 2 s
    assert "has not responded" in caplog.text and "paused" not in caplog.text


def test_a_long_pause_of_the_watchdog_itself_is_logged_not_ignored(tmp_path, caplog):
    clock = Clock()
    dog, fired = make(tmp_path, clock)
    clock.t += 45
    with caplog.at_level("INFO", logger="jarvis_books.watchdog"):
        assert dog.check() is None
    assert "didn't run for 45 s" in caplog.text and not fired


def test_slow_garbage_collections_are_logged_and_named_in_the_freeze_report(tmp_path, caplog):
    import gc

    from jarvis_books.watchdog import GcTimer
    ticks = iter([10.0, 10.1, 20.0, 23.5])
    timer = GcTimer(slow_s=0.5, clock=lambda: next(ticks))
    with caplog.at_level("WARNING", logger="jarvis_books.watchdog"):
        timer.callback("start", {"generation": 0})
        timer.callback("stop", {"generation": 0, "collected": 3})  # 0.1 s: not worth a line
        assert timer.last_slow == "" and not caplog.text
        timer.callback("start", {"generation": 2})
        timer.callback("stop", {"generation": 2, "collected": 900})
    assert "generation 2 took 3.5 s (freed 900)" in caplog.text
    clock = Clock()
    dog, _ = make(tmp_path, clock)
    dog.gc_timer = timer
    caplog.clear()
    with caplog.at_level("ERROR", logger="jarvis_books.watchdog"):
        run(dog, clock, 22)
    assert "last slow memory clean-up" in caplog.text and "generation 2 took 3.5 s" in caplog.text
    timer.install()
    timer.install()
    assert gc.callbacks.count(timer.callback) == 1
    timer.remove()
    assert timer.callback not in gc.callbacks


def test_starting_the_watchdog_times_real_collections_and_stopping_it_lets_go():
    import gc
    dog = FreezeWatchdog(lambda: None, check_s=60)
    dog.start()
    try:
        assert dog.gc_timer.callback in gc.callbacks
        gc.collect()
    finally:
        dog.stop()
    assert dog.gc_timer.callback not in gc.callbacks
