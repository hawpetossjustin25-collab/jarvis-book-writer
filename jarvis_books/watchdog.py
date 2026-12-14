"""Notices when the window stops responding, records what was stuck, and restarts the app."""
from __future__ import annotations

import gc
import json
import logging
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)


def thread_stacks() -> str:
    """Where every thread is right now, for the log."""
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        parts.append(f"--- thread {names.get(ident, ident)}\n" + "".join(traceback.format_stack(frame)))
    return "\n".join(parts)


class GcTimer:
    """Logs Python garbage collections slow enough to be felt: while one runs, every thread of Jarvis waits."""

    def __init__(self, slow_s: float = 0.5, clock: Callable[[], float] = time.perf_counter):
        self.slow_s, self.clock = slow_s, clock
        self._began: Optional[float] = None
        self.last_slow = ""

    def install(self) -> None:
        if self.callback not in gc.callbacks:
            gc.callbacks.append(self.callback)

    def remove(self) -> None:
        if self.callback in gc.callbacks:
            gc.callbacks.remove(self.callback)

    def callback(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._began = self.clock()
            return
        if self._began is None:
            return
        took, self._began = self.clock() - self._began, None
        if took >= self.slow_s:
            self.last_slow = (f"{time.strftime('%H:%M:%S')} generation {info.get('generation')} took {took:.1f} s "
                              f"(freed {info.get('collected', 0)})")
            log.warning("a Python memory clean-up paused Jarvis: %s", self.last_slow)


class FreezeWatchdog:
    """beat() is called from the window's own thread every second. If the beats stop for dump_after_s, the
    stacks of every thread go to the log; at restart_after_s, on_stuck() runs once (it restarts the app).
    Restarts are capped (max_restarts within window_s, remembered in history) so a freeze that comes back
    on every start can't turn into a restart loop."""

    def __init__(self, on_stuck: Callable[[], None], history: Optional[Path] = None, dump_after_s: float = 20.0,
                 restart_after_s: float = 90.0, check_s: float = 2.0, max_restarts: int = 3,
                 window_s: float = 1800.0, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time):
        self.on_stuck, self.history = on_stuck, history
        self.dump_after_s, self.restart_after_s, self.check_s = dump_after_s, restart_after_s, check_s
        self.max_restarts, self.window_s = max_restarts, window_s
        self.clock, self.wall = clock, wall
        self._last = self._last_check = clock()
        self._dumped = self._fired = False
        self._paused = 0.0  # longest stretch this thread itself couldn't run during the current freeze
        self.gc_timer: Optional[GcTimer] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def beat(self) -> None:
        self._last = self.clock()

    def start(self) -> None:
        if self.gc_timer is None:
            self.gc_timer = GcTimer()
            self.gc_timer.install()
        self.beat()
        self._last_check = self.clock()
        self._thread = threading.Thread(target=self._run, name="freeze-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self.gc_timer is not None:
            self.gc_timer.remove()

    def _run(self) -> None:
        while not self._stop.wait(self.check_s):
            try:
                self.check()
            except Exception:
                log.exception("freeze watchdog check failed")

    def check(self) -> Optional[str]:
        """One look: None (fine), "dump" (stacks logged), "restart" (on_stuck ran) or "gave_up"."""
        if self._stop.is_set():
            return None
        now = self.clock()
        late = now - self._last_check - self.check_s
        slept = now - self._last_check > max(30.0, self.check_s * 10)
        self._last_check = now
        if slept:  # this thread didn't run either: the computer was asleep (or all of Jarvis was paused)
            log.info("the freeze watchdog itself didn't run for %.0f s (sleep, or all of Jarvis paused)",
                     late + self.check_s)
            self._last = now
            self._paused = 0.0
            return None
        stuck = now - self._last
        if stuck < self.dump_after_s:
            self._dumped = False
            self._paused = 0.0
            return None
        self._paused = max(self._paused, late)
        result = None
        if not self._dumped:
            self._dumped = True
            log.error("the window has not responded for %.0f s%s; threads:\n%s", stuck, self._why(),
                      thread_stacks())
            result = "dump"
        if stuck >= self.restart_after_s and not self._fired:
            self._fired = True
            if not self._allowed():
                log.error("the window is stuck again, but Jarvis already restarted %d times in %.0f min; "
                          "not restarting", self.max_restarts, self.window_s / 60)
                return "gave_up"
            log.error("the window has not responded for %.0f s; restarting Jarvis", stuck)
            self.on_stuck()
            return "restart"
        return result

    def _why(self) -> str:
        """Whether only the window was stuck, or every thread was (then the stacks show what ran after)."""
        parts = []
        if self._paused >= 2 * self.check_s:
            parts.append(f"all of Jarvis was paused for {self._paused:.0f} s, this watchdog too, so the stacks "
                         "below are from after the pause")
        if self.gc_timer is not None and self.gc_timer.last_slow:
            parts.append(f"last slow memory clean-up {self.gc_timer.last_slow}")
        return " (" + "; ".join(parts) + ")" if parts else ""

    def _allowed(self) -> bool:
        now = self.wall()
        times: list[float] = []
        if self.history is not None:
            try:
                times = [float(t) for t in json.loads(self.history.read_text(encoding="utf-8"))]
            except (OSError, ValueError, TypeError):
                times = []
        times = [t for t in times if now - t < self.window_s]
        if len(times) >= self.max_restarts:
            return False
        if self.history is not None:
            try:
                self.history.write_text(json.dumps(times + [now]), encoding="utf-8")
            except OSError:
                log.exception("could not record the restart")
        return True
