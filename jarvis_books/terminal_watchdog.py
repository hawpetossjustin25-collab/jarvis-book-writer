"""Auto-detector for terminal windows that keep popping up and disappearing.

Watches process starts and stops, learns the signatures that repeat, and hides only the console window
of a short-lived background console process. It never kills a process, never touches Windows Terminal or
a foreground/interactive shell, and keeps a report of everything it sees and does.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.terminal_watchdog_core import (Flash, FlashDetector, ProcessEvent, CONSOLE_NAMES,
                                                 HOST_NAMES, INTERACTIVE_PARENTS, SHELL_NAMES)
from jarvis_books.terminal_watchdog_events import ProcessPollingEventSource
from jarvis_books.terminal_watchdog_platform import (NullWindowController, ProcessScanner,
                                                     WindowController, Win32WindowController)

log = logging.getLogger(__name__)

POLL_S = 1.0
MAX_EVENTS = 500


class TerminalWatchdog:
    """Watches for terminal flashes, hides only safe repeats, and keeps a plain report."""

    def __init__(self, home: Path, scanner: Optional[ProcessScanner] = None,
                 windows: Optional[WindowController] = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, poll_s: float = POLL_S,
                 short_s: float = 10.0, repeat_after: int = 2, platform: str = "",
                 event_source_factory: Optional[Callable] = None):
        import sys
        platform = platform or sys.platform
        self.home = Path(home)
        self.scanner = scanner or ProcessScanner(platform)
        self.windows = windows or (Win32WindowController() if platform == "win32" else NullWindowController())
        self.clock, self.sleep, self.poll_s = clock, sleep, poll_s
        self.platform = platform
        self.detector = FlashDetector(short_s=short_s, repeat_after=repeat_after, clock=clock)
        self.event_source_factory = event_source_factory or (
            lambda: ProcessPollingEventSource(scanner=self.scanner, platform=platform,
                                              interval=max(0.2, poll_s), names=set(CONSOLE_NAMES)))
        self.events_path = self.home / "terminal_watchdog" / "events.jsonl"
        self.error = ""
        self.running = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seen: set[tuple[int, float]] = set()
        self._lock = threading.RLock()
        self._source = None
        self._pending_hosts: dict[int, tuple[int, float]] = {}  # conhost pid -> (app pid, until)
        self.hidden_total = 0
        self.started_at = 0.0
        self.last_event_at = 0.0
        self.events_seen = 0
        self._load()

    # ---- lifecycle -------------------------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self.error = ""
            self.started_at = self.clock()
            self.running = True  # callers can rely on start() returning running
            self._thread = threading.Thread(target=self._run, name="jarvis-terminal-watchdog", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            thread, self._thread = self._thread, None
            source, self._source = self._source, None
        if source is not None:
            try:
                source.stop()
            except Exception:
                log.exception("terminal watchdog event source stop failed")
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self.running = False

    def _run(self) -> None:
        self.running = True
        try:
            if self.event_source_factory:
                self._source = self.event_source_factory()
                started = self._source.start(self._on_start, self._on_stop)
                if not started:
                    self.error = "process watching isn't available (psutil is needed on Windows)"
                    log.warning("terminal watchdog: %s", self.error)
                    self.running = False
                    return
            # The event source polls the process table; this thread just keeps the watchdog alive.
            while not self._stop.is_set():
                self._stop.wait(self.poll_s)
        except Exception as exc:
            self.error = f"terminal watchdog stopped: {type(exc).__name__}: {exc}"
            log.exception("terminal watchdog failed")
        finally:
            self.running = False
            self._thread = None

    def _on_start(self, event: ProcessEvent) -> None:
        if event.pid <= 0 or event.pid == os.getpid():
            return
        name = event.name.lower()
        if name not in CONSOLE_NAMES and name not in ("conhost.exe", "openconsole.exe"):
            return
        self.events_seen += 1
        self.last_event_at = self.clock()
        with self._lock:
            if name in ("conhost.exe", "openconsole.exe"):
                self._host_started(event)
            else:
                self._track(event)

    def _host_started(self, host: ProcessEvent) -> None:
        """conhost arrived for a console app. Link it, then hide it if it is a safe repeat."""
        app_pid = host.parent_pid
        live = self.detector.live.get(app_pid)
        if live is None:
            # The app is already gone; remember briefly in case a stray event arrives.
            self._pending_hosts[host.pid] = (app_pid, self.clock() + 5)
            return
        self._pending_hosts[host.pid] = (app_pid, self.clock() + 30)
        live.host_pid = host.pid
        flash = self.detector.flashes.get(live.event.signature())
        if not live.hidden and self._should_hide(live.event, flash, host.pid) and self._hide(host.pid, live.event, flash):
            live.hidden = True

    def _on_stop(self, pid: int, at: float = 0.0) -> None:
        with self._lock:
            self._pending_hosts.pop(pid, None)
            flash = self.detector.stop(pid, at)
            if flash is not None:
                self._append({"at": at or self.clock(), "event": "flash", **self._flash_dict(flash)})
                if self.detector.is_repeat(flash) and flash.action != "hidden":
                    flash.action = "recurring"
                    self._append({"at": at or self.clock(), "event": "recurring", "signature": flash.signature,
                                  "command": flash.command, "parent": flash.parent, "count": flash.count})

    # ---- scanning -------------------------------------------------------------------------------
    def scan_once(self, force: bool = False) -> dict:
        """One snapshot: notice new console processes and hide safe repeaters.

        The background loop only polls when psutil is available (a one-second PowerShell spawn would be a
        flasher itself). The manual tool may force a one-shot PowerShell snapshot.
        """
        now = self.clock()
        if self.platform != "win32":
            return self.status()
        if not force and not getattr(self.scanner, "can_poll", False):
            return self.status()
        events = self.scanner.snapshot()
        by_pid = {e.pid: e for e in events}
        new = [e for e in events if (e.pid, round(e.at, 3)) not in self._seen and e.pid != os.getpid()]
        for event in new:
            self._seen.add((event.pid, round(event.at, 3)))
            if event.name.lower() in ("conhost.exe", "openconsole.exe"):
                self._host_started(event)
            else:
                self._track(event, by_pid)
        live = {int(e.pid) for e in events}
        for pid in list(self.detector.live):
            if pid not in live:
                self._on_stop(pid, now)
        self.detector.prune(now)
        if len(self._seen) > MAX_EVENTS * 4:
            self._seen = set(sorted(self._seen, key=lambda x: x[1])[-MAX_EVENTS:])
        return self.status()

    def _track(self, event: ProcessEvent, by_pid: Optional[dict] = None) -> None:
        if event.name.lower() not in CONSOLE_NAMES or event.name.lower() == "conhost.exe":
            return
        by_pid = by_pid or {}
        if not event.parent_name:
            parent = by_pid.get(event.parent_pid)
            if parent:
                event.parent_name, event.parent_command = parent.name, parent.command
        host = self._console_host(event, by_pid)
        already = self.detector.live.get(event.pid)
        if already is not None:
            if host:
                already.host_pid = host
            flash = self.detector.flashes.get(event.signature())
            if host and not already.hidden and self._should_hide(event, flash, host) and \
                    self._hide(host, event, flash):
                already.hidden = True
            return
        flash = self.detector.start(event, console=True, host_pid=host)
        if flash is None:
            flash = self.detector.flashes.get(event.signature())
        if flash is None:
            self._append({"at": self.clock(), "event": "seen", "name": event.name, "command": event.command,
                          "parent": event.parent_name, "pid": event.pid})
        if host and self._should_hide(event, flash, host) and self._hide(host, event, flash):
            live = self.detector.live.get(event.pid)
            if live:
                live.hidden = True

    @staticmethod
    def _console_host(event: ProcessEvent, by_pid: dict) -> int:
        """Find the conhost/openconsole sibling that owns this console app's window."""
        for candidate in by_pid.values():
            if candidate.name.lower() in ("conhost.exe", "openconsole.exe") and candidate.parent_pid == event.pid:
                return candidate.pid
        near = [c for c in by_pid.values() if c.name.lower() == "conhost.exe" and c.parent_pid == event.parent_pid
                and abs(c.at - event.at) <= 2.0]
        if near:
            return min(near, key=lambda c: abs(c.at - event.at)).pid
        # No conhost yet (it usually starts just after the app): the event source will link it when it appears.
        return 0

    def _should_hide(self, event: ProcessEvent, flash: Optional[Flash], host_pid: int) -> bool:
        if not host_pid or event.name.lower() in HOST_NAMES:
            return False
        if (event.parent_name or "").lower() in INTERACTIVE_PARENTS:
            return False
        if self.windows.is_foreground(host_pid) or self.windows.is_foreground(event.pid):
            return False
        if event.signature() in self.detector.hidden_signatures:
            return True
        if self.detector.should_hide_again(flash):
            return True
        return self.detector.is_known_probe(event)

    def _hide(self, host_pid: int, event: ProcessEvent, flash: Optional[Flash]) -> bool:
        try:
            if not self.windows.hide(host_pid):
                return False
        except Exception:
            log.exception("terminal watchdog couldn't hide a console window")
            return False
        self.hidden_total += 1
        if flash is None:
            flash = Flash(event.signature(), event.name, event.parent_name or str(event.parent_pid),
                          event.command, first_seen=self.clock(), last_seen=self.clock())
            self.detector.flashes[flash.signature] = flash
        self.detector.mark_hidden(flash)
        self._append({"at": self.clock(), "event": "hidden", "signature": flash.signature, "pid": event.pid,
                      "host_pid": host_pid, "command": event.command, "parent": event.parent_name})
        log.info("terminal watchdog hid a background console for %s", event.name)
        return True

    # ---- report ----------------------------------------------------------------------------------
    def _load(self) -> None:
        if not self.events_path.exists():
            return
        try:
            for line in self.events_path.read_text(encoding="utf-8").splitlines()[-MAX_EVENTS:]:
                row = json.loads(line)
                if row.get("event") == "hidden":
                    self.hidden_total += 1
        except (OSError, ValueError):
            log.warning("terminal watchdog report couldn't be read")

    def _append(self, row: dict) -> None:
        try:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            log.exception("terminal watchdog report write failed")

    @staticmethod
    def _flash_dict(flash: Flash) -> dict:
        return {"signature": flash.signature, "name": flash.name, "parent": flash.parent,
                "command": flash.command, "count": flash.count, "hidden": flash.hidden,
                "action": flash.action, "last_pid": flash.last_pid}

    def status(self) -> dict:
        return {"running": self.running, "started_at": self.started_at, "last_event_at": self.last_event_at,
                "events_seen": self.events_seen, "hidden_total": self.hidden_total,
                "watching": len(self.detector.flashes), "error": self.error,
                "flashes": self.detector.report()[:20]}

    def report(self, limit: int = 50) -> list[dict]:
        try:
            lines = self.events_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines[-max(1, int(limit)):]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out


class TerminalWatchdogClock:
    """Starts and stops the watchdog with Jarvis."""

    def __init__(self, watchdog: TerminalWatchdog):
        self.watchdog = watchdog

    def start(self) -> None:
        self.watchdog.start()

    def stop(self) -> None:
        self.watchdog.stop()