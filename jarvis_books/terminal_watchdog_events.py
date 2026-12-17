"""A process-start/stop source for the terminal watchdog.

The reliable Windows implementation is a light psutil polling loop. WMI process-event subscriptions hit
``Quota violation`` on the laptop and a long-lived PowerShell pipe buffered output indefinitely, so the
watchdog uses psutil and never starts a shell for monitoring.
"""
from __future__ import annotations

import logging
import threading
import time

from jarvis_books.terminal_watchdog_platform import ProcessScanner

log = logging.getLogger(__name__)


class ProcessPollingEventSource:
    """Poll the process table and call ``on_start``/``on_stop`` for new and departed processes."""

    def __init__(self, scanner=None, platform: str = "win32", interval: float = 0.5, names=None):
        self.scanner = scanner or ProcessScanner(platform)
        self.platform = platform
        self.interval = interval
        self.names = names
        self._stop = threading.Event()
        self._thread = None
        self.running = False
        self.seen: dict[int, object] = {}

    @property
    def can_poll(self) -> bool:
        return bool(getattr(self.scanner, "can_poll", False))

    def start(self, on_start, on_stop) -> bool:
        if self.platform != "win32" or not self.can_poll:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(on_start, on_stop),
                                        name="jarvis-terminal-events", daemon=True)
        self._thread.start()
        return True

    def _run(self, on_start, on_stop) -> None:
        self.running = True
        try:
            while not self._stop.is_set():
                current = {}
                for event in self.scanner.snapshot():
                    if not event.pid or (self.names and event.name.lower() not in self.names):
                        continue
                    current[event.pid] = event
                for pid, event in current.items():
                    if pid not in self.seen:
                        enrich = getattr(self.scanner, "enrich", None)
                        on_start(enrich(event) if enrich else event)
                for pid in list(self.seen):
                    if pid not in current:
                        on_stop(pid)
                self.seen = current
                self._stop.wait(self.interval)
        except Exception:
            log.exception("terminal watchdog polling source failed")
        finally:
            self.running = False

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3)
        self.running = False


class PowerShellEventSource(ProcessPollingEventSource):
    """Kept as the old import name; the implementation is the psutil poller (no PowerShell involved)."""

    def __init__(self, scanner=None, platform: str = "win32", interval: float = 0.5, names=None, **_ignored):
        super().__init__(scanner=scanner, platform=platform, interval=interval, names=names)