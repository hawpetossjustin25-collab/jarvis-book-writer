"""When the games' test suite runs by itself (UQIE section 15: resource-aware execution on limited hardware).

Light runs (what was made today, the asset files) happen once a day; heavy runs (the studio apps, which start
Blender and Godot, and the full Jarvis suite) once a week. A heavy run only starts while the processor is mostly
idle and enough memory is free, never at the same time as another test run, so the 2-core laptop keeps its window.
A run that isn't complete is reported on Telegram."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger(__name__)
DAY = 86_400.0


@dataclass(frozen=True)
class Job:
    scope: str
    every_s: float
    max_cpu_percent: float
    min_free_gb: float


JOBS = (Job("today", DAY, 50.0, 1.0), Job("assets", DAY, 50.0, 1.0), Job("apps", 7 * DAY, 30.0, 2.0),
        Job("software", 7 * DAY, 30.0, 2.0))


def telemetry() -> dict:
    from jarvis_books.nexus.resources import ResourceProvider
    r = ResourceProvider()
    return {"cpu_percent": r.cpu_load(), "memory_free_gb": r.detect_memory().get("free_gb")}


class QualityClock:
    def __init__(self, engine, enabled: Callable[[], bool], notify: Callable[[str], object] = lambda t: None,
                 measure: Callable[[], dict] = telemetry, clock: Callable[[], float] = time.time,
                 jobs: tuple = JOBS, start_delay: float = 1800, check_every: float = 900):
        self.q, self.enabled, self.notify, self.measure, self.clock = engine, enabled, notify, measure, clock
        self.jobs, self.start_delay, self.check_every = jobs, start_delay, check_every
        self.last_skip = ""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="game-tests-clock", daemon=True)
        self._thread.start()

    def stop(self, wait_s: float = 60.0) -> None:
        """Asks a scheduled run to stop after the object it is testing, and waits for it so its result is saved
        before the database closes."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=wait_s)

    def _run(self) -> None:
        if self._stop.wait(self.start_delay):
            return
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("scheduled game tests failed")
            self._stop.wait(self.check_every)

    def due(self) -> list[Job]:
        now = self.clock()
        out = []
        for j in self.jobs:
            last = self.q.store.last_run(j.scope)
            if last is None or last["summary"].get("stopped") or now - last["started_at"] >= j.every_s:
                out.append(j)
        return out

    def why_not(self, job: Job, t: dict) -> str:
        cpu, free = t.get("cpu_percent"), t.get("memory_free_gb")
        if self.q.running:
            return f"another test run is going ({self.q.running})"
        if cpu is None or cpu >= job.max_cpu_percent:
            return f"the processor is {'unmeasured' if cpu is None else f'{cpu:.0f}% busy'}, the limit is " \
                   f"{job.max_cpu_percent:.0f}%"
        if free is None or free < job.min_free_gb:
            return f"{'unknown' if free is None else f'{free:.1f} GB'} memory free, {job.min_free_gb:.0f} GB needed"
        return ""

    def tick(self) -> Optional[dict]:
        """Runs at most one due job (the first whose resource limits are met) and returns its result."""
        if not self.enabled():
            return None
        due = self.due()
        if not due:
            return None
        t = self.measure()
        for job in due:
            why = self.why_not(job, t)
            if why:
                self.last_skip = f"{job.scope} waits: {why}"
                continue
            self.last_skip = ""
            result = self.q.run(job.scope, stop=self._stop.is_set)
            if result.get("started", True) and not result.get("complete", False) and not result.get("stopped"):
                failed = "; ".join(f"{f['object']} {f['test']}: {f['found']}" for f in result.get("failed", [])[:3])
                self.notify(f"The games' scheduled '{job.scope}' tests aren't complete: {result.get('tests', 0)} "
                            f"tests, {result.get('counts', {})}. {failed}".strip())
            return {"scope": job.scope, **result}
        return None
