"""The terminal-flash watchdog: detect short-lived repeaters, hide only safe background windows."""
from __future__ import annotations

from pathlib import Path

from jarvis_books.terminal_watchdog import TerminalWatchdog
from jarvis_books.terminal_watchdog_core import FlashDetector, ProcessEvent


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def event(pid=10, name="git.exe", command="git fetch", parent="Code.exe", parent_pid=1, at=1000.0):
    return ProcessEvent(pid=pid, name=name, command=command, parent_name=parent, parent_pid=parent_pid, at=at)


class FakeWindows:
    def __init__(self, foreground=()):
        self.hidden = []
        self.foreground = set(foreground)

    def hide(self, pid):
        self.hidden.append(pid)
        return True

    def is_foreground(self, pid):
        return pid in self.foreground


class Scanner:
    can_poll = True

    def __init__(self, events):
        self.events = list(events)

    def snapshot(self):
        return list(self.events)


def test_detector_records_short_lived_console_processes():
    clock = Clock()
    d = FlashDetector(clock=clock)
    e = event(at=clock.t)
    d.start(e, console=True, host_pid=99)
    clock.t += 0.5
    flash = d.stop(e.pid, clock.t)
    assert flash is not None and flash.count == 1
    assert flash.command == "git fetch" and flash.parent == "Code.exe"
    assert d.report()[0]["last_pid"] == e.pid


def test_long_running_console_is_not_a_flash():
    clock = Clock()
    d = FlashDetector(clock=clock, short_s=10)
    e = event(at=clock.t)
    d.start(e, console=True)
    clock.t += 30
    assert d.stop(e.pid, clock.t) is None
    assert d.report() == []


def test_repeated_signature_is_recognized_across_pids():
    clock = Clock()
    d = FlashDetector(clock=clock, repeat_after=2)
    for pid in (10, 11):
        e = event(pid=pid, at=clock.t)
        seen_before = d.start(e, console=True)
        assert seen_before is None if pid == 10 else seen_before is d.flashes[e.signature()]
        clock.t += 0.5
        flash = d.stop(pid, clock.t)
        assert flash.count == (1 if pid == 10 else 2)
    assert d.is_repeat(d.flashes[e.signature()])


def test_same_signature_ignores_hex_handles():
    a = event(name="OpenConsole.exe", command="OpenConsole.exe --signal 0xabc --server 0xdef")
    b = event(name="OpenConsole.exe", command="OpenConsole.exe --signal 0x123 --server 0x456")
    assert a.signature() == b.signature()


def test_known_probe_is_hidden_on_first_sighting(tmp_path):
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32",
                          scanner=Scanner([]))
    e = event(pid=20, name="cmd.exe", command='C:\\Windows\\system32\\cmd.exe /d /s /c "wsl.exe -l -q"',
              parent="Code.exe", at=clock.t)
    host = event(pid=21, name="conhost.exe", parent_pid=20, at=clock.t)
    wd._track(e, {20: e, 21: host})
    assert win.hidden == [21]
    assert wd.hidden_total == 1
    assert wd.detector.flashes[e.signature()].action == "hidden"


def test_foreground_interactive_terminal_is_never_hidden(tmp_path):
    clock = Clock()
    win = FakeWindows(foreground={21})
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    e = event(pid=20, name="powershell.exe", command="powershell -NoProfile -Command Get-Date",
              parent="WindowsTerminal.exe", at=clock.t)
    host = event(pid=21, name="conhost.exe", parent_pid=20, at=clock.t)
    wd._track(e, {20: e, 21: host})
    assert win.hidden == []


def test_windows_terminal_children_are_never_hidden(tmp_path):
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    e = event(pid=20, name="cmd.exe", command="cmd /c dir", parent="WindowsTerminal.exe", at=clock.t)
    host = event(pid=21, name="conhost.exe", parent_pid=20, at=clock.t)
    wd._track(e, {20: e, 21: host})
    assert win.hidden == []


def test_repeated_background_console_is_hidden_not_killed(tmp_path):
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    for pid in (30, 31):
        e = event(pid=pid, name="git.exe", command='"C:\\Program Files\\Git\\cmd\\git.exe" fetch',
                  parent="Code.exe", at=clock.t)
        host = event(pid=pid + 100, name="conhost.exe", parent_pid=pid, at=clock.t)
        wd._track(e, {pid: e, pid + 100: host})
        clock.t += 1
        wd._on_stop(pid, clock.t)
        clock.t += 1
    assert win.hidden == [131]  # only the second, now-known repeat
    assert wd.detector.flashes[e.signature()].count == 2
    assert wd.detector.flashes[e.signature()].action == "hidden"


def test_status_and_report_survive_restart(tmp_path):
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    e = event(pid=40, name="cmd.exe", command="wsl.exe -l -q", parent="Code.exe", at=clock.t)
    wd._on_start(e)
    wd._on_start(event(pid=41, name="conhost.exe", parent_pid=40, at=clock.t))
    status = wd.status()
    assert status["hidden_total"] == 1 and status["flashes"][0]["action"] == "hidden"
    again = TerminalWatchdog(tmp_path, windows=FakeWindows(), clock=clock, platform="win32", scanner=Scanner([]))
    assert again.hidden_total == 1
    rows = again.report()
    assert [r["event"] for r in rows] == ["seen", "hidden"]
    assert "wsl" in rows[-1]["command"]
def test_watchdog_starts_and_stops_with_studio(tmp_path, monkeypatch):
    from conftest import hardware
    from fakes import FakeGemini
    from jarvis_books.studio import Studio
    monkeypatch.setattr("jarvis_books.studio.TERMINAL_WATCHDOG_AUTOSTART", True)
    clock = Clock()
    wd = TerminalWatchdog(tmp_path / "wd", windows=FakeWindows(), clock=clock, platform="win32",
                          scanner=Scanner([]))
    studio = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
                    engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None},
                    terminal_watchdog=wd)
    studio.start(probe=False)
    try:
        assert wd.running
        studio.set_setting("terminal_watchdog", "0")
        assert not wd.running
        studio.set_setting("terminal_watchdog", "1")
        assert wd.running
    finally:
        studio.close()
    assert not wd.running


def test_tools_report_scan_and_hide(tmp_path, library):
    from jarvis_books.assistant.tools import ToolBox
    from jarvis_books.jobs import JobManager
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    e = event(pid=40, name="cmd.exe", command="wsl.exe -l -q", parent="Code.exe", at=clock.t)
    wd._on_start(e)
    wd._on_start(event(pid=41, name="conhost.exe", parent_pid=40, at=clock.t))
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1))
    tools.terminal_watchdog = wd
    tools.gate.full_control = lambda: True
    status = tools.call("terminal_watchdog_status")
    assert status["hidden_total"] == 1 and status["flashes"][0]["name"] == "cmd.exe"
    assert tools.call("terminal_watchdog_scan")["watching"] == 1
    sig = status["flashes"][0]["signature"]
    wd.detector.hidden_signatures.discard(sig)
    assert tools.call("terminal_watchdog_hide", {"signature": sig})["hidden"]
    assert sig in wd.detector.hidden_signatures
    assert tools.call("terminal_watchdog_hide", {"signature": "nope"})["error"]


def test_game_git_init_makes_its_own_repo_even_inside_a_parent_repo(tmp_path, monkeypatch):
    from jarvis_books.openclaw.takeover import GameGit
    import subprocess

    parent = tmp_path / "home"
    game = parent / "Games" / "New Game"
    game.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(parent)], check=True, capture_output=True)
    g = GameGit(game)
    assert g.root == parent  # before init it sees the parent repo
    assert g.init()
    assert (game / ".git").is_dir()
    assert g.root == game
    assert g.scope == "."


def test_game_git_init_uses_quiet_flags(tmp_path, monkeypatch):
    from jarvis_books.openclaw import takeover as tk
    calls = []

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return Done()

    monkeypatch.setattr(tk.shutil, "which", lambda name: "git")
    g = tk.GameGit(tmp_path / "game", run=fake_run)
    (tmp_path / "game").mkdir()
    assert g.init()
    argv, kwargs = calls[0]
    assert argv[:2] == ["git", "init"]
    assert kwargs["creationflags"] == tk.quiet_kwargs()["creationflags"]
def test_conhost_arriving_after_the_app_is_linked_and_hidden(tmp_path):
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    e = event(pid=70, name="cmd.exe", command="wsl.exe -l -q", parent="Code.exe", at=clock.t)
    wd._on_start(e)
    assert win.hidden == []
    host = event(pid=71, name="conhost.exe", parent_pid=70, at=clock.t)
    wd._on_start(host)
    assert win.hidden == [71]
    assert wd.detector.live[70].host_pid == 71


def test_repeated_scan_does_not_restart_lifetime_or_duplicate_hides(tmp_path):
    clock = Clock()
    win = FakeWindows()
    wd = TerminalWatchdog(tmp_path, windows=win, clock=clock, platform="win32", scanner=Scanner([]))
    e = event(pid=80, name="cmd.exe", command="wsl.exe -l -q", parent="Code.exe", at=clock.t)
    host = event(pid=81, name="conhost.exe", parent_pid=80, at=clock.t)
    wd._track(e, {80: e, 81: host})
    wd._track(e, {80: e, 81: host})
    assert win.hidden == [81]
    assert wd.detector.live[80].started == clock.t


class PollingScanner:
    can_poll = True

    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.calls = 0

    def snapshot(self):
        self.calls += 1
        return self.snapshots.pop(0) if self.snapshots else []

    @staticmethod
    def enrich(event):
        event.command = event.command or "enriched " + event.name
        return event


def test_polling_event_source_reports_new_and_departed_processes():
    from jarvis_books.terminal_watchdog_events import ProcessPollingEventSource
    one = ProcessEvent(pid=1, name="cmd.exe", parent_name="Code.exe")
    two = ProcessEvent(pid=2, name="conhost.exe", parent_pid=1)
    scanner = PollingScanner([[one], [one, two], [two]])
    starts, stops = [], []
    source = ProcessPollingEventSource(scanner=scanner, platform="win32", interval=0.01)
    assert source.start(lambda e: starts.append(e), lambda pid: stops.append(pid))
    for _ in range(200):
        if len(stops) >= 1:
            break
        import time
        time.sleep(0.01)
    source.stop()
    assert [e.pid for e in starts] == [1, 2]
    assert starts[0].command == "enriched cmd.exe"
    assert stops == [1]


def test_event_source_is_noop_off_windows():
    from jarvis_books.terminal_watchdog_events import ProcessPollingEventSource
    assert ProcessPollingEventSource(platform="linux").start(lambda e: None, lambda p: None) is False


def test_event_source_needs_psutil_to_poll():
    from jarvis_books.terminal_watchdog_events import ProcessPollingEventSource

    class NoPoll:
        can_poll = False

    assert ProcessPollingEventSource(scanner=NoPoll(), platform="win32").start(
        lambda e: None, lambda p: None) is False
def test_background_loop_never_spawns_powershell_without_psutil(tmp_path):
    class NoPollScanner(Scanner):
        can_poll = False

        def snapshot(self, force=False):
            raise AssertionError("a background scan must not spawn PowerShell when psutil is unavailable")

    wd = TerminalWatchdog(tmp_path, scanner=NoPollScanner([]), windows=FakeWindows(), clock=Clock(),
                          platform="win32")
    assert wd.scan_once()["running"] is False  # no exception: it relied on the event source