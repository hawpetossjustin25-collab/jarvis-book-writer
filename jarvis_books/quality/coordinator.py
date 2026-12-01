"""The Universal Quality Intelligence Engine's coordinator: gives every object a test profile, runs the tests its
type calls for (one run at a time, so a 2-core laptop keeps its window), stores every result as evidence, and
repairs what it safely can: a broken world is rolled back to its last snapshot that passes, a failing Jarvis test
goes to the self-upgrade loop that keeps fixing until the full suite passes. Anything else waits for a person."""
from __future__ import annotations

import logging
import platform
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.matter import construct as K
from jarvis_books.quality import checks as C
from jarvis_books.quality.profiles import NEEDS_ATTENTION, STATES, TestProfile
from jarvis_books.quality.store import QualityStore

log = logging.getLogger(__name__)
SUITE_VERSION = "uqie-1"
SCOPES = ("everything", "today", "software", "civilization", "economy", "compiler", "research", "inventions",
          "long run", "world model", "structures")


class QualityEngine:
    def __init__(self, store: QualityStore, game=None, app_root: Optional[Path] = None,
                 run_suite: Optional[Callable[[Path], tuple[bool, str]]] = None,
                 start_upgrade: Optional[Callable[[str], dict]] = None, version: Callable[[], str] = lambda: "dev",
                 clock: Callable[[], float] = time.time):
        self.store, self.game, self.app_root = store, game, app_root
        self.run_suite, self.start_upgrade, self.version, self.clock = run_suite, start_upgrade, version, clock
        self._run_lock = threading.Lock()
        self.running = ""

    # ---- profiles ----------------------------------------------------------------------------------
    def _world_profiles(self) -> list[TestProfile]:
        if self.game is None or not self.game.started:
            return []
        v = self.version()
        base = dict(source="Matter Compiler simulation", application="Jarvis Book Writer - Games", version=v)
        return [
            TestProfile("matter.civilization", "civilization", purpose="people, households, migration and time",
                        limitations=["a first model; formulas are open for design"], **base),
            TestProfile("matter.economy", "economy", purpose="output, prices, jobs, trade, governments, businesses",
                        limitations=["simulation results are not real economic forecasts"], **base),
            TestProfile("matter.compiler", "matter compiler", purpose="self-improving production and its memory",
                        safety=["a simulated design is never proof it is safe to build or use"], **base),
            TestProfile("matter.long_run", "long run", purpose="the world at 1 day to 100 years on a test clock",
                        **base),
            TestProfile("matter.world_model", "world model", purpose="every entity's id, parent, connections, "
                        "units and edit history", **base),
            TestProfile("matter.buildings", "building", purpose="every saved building's parts fit, connect and rest "
                        "on each other", safety=[K.SAFETY_NOTE], **base),
            TestProfile("matter.bridges", "bridge", purpose="every saved bridge's spans, supports, deck, clearance "
                        "and road connections", safety=[K.SAFETY_NOTE], **base),
        ]

    def profiles_for(self, scope: str) -> list[TestProfile]:
        scope = scope.strip().lower() or "everything"
        if scope not in SCOPES:
            raise ValueError(f"test scopes: {', '.join(SCOPES)}")
        world = {p.object_type: p for p in self._world_profiles()}
        out: list[TestProfile] = []
        if scope in ("everything", "software") and self.run_suite is not None and self.app_root is not None:
            out.append(TestProfile("jarvis", "jarvis software", "Jarvis Book Writer source", "Jarvis Book Writer",
                                   self.version(), "the whole program: books, voice, tools, games",
                                   dependencies=["Python 3.12", "PyQt6"]))
        picks = {"everything": ("civilization", "economy", "matter compiler", "world model", "building", "bridge",
                                "long run"),
                 "today": ("civilization", "economy", "matter compiler", "world model", "building", "bridge"),
                 "structures": ("building", "bridge"),
                 "world model": ("world model",), "civilization": ("civilization",),
                 "economy": ("economy",), "compiler": ("matter compiler",), "long run": ("long run",)}
        out += [world[t] for t in picks.get(scope, ()) if t in world]
        if world and scope in ("everything", "today", "research", "inventions"):
            s = self.game.state
            since = s["day"] - 1 if scope == "today" else -1
            if scope != "inventions":
                out += [TestProfile(p["id"], "research program", p["org"], "Matter Compiler simulation",
                                    self.version(), f"{p['field']}: {p['aim']}") for p in s["research"]
                        if p["started"] > since]
            if scope != "research":
                out += [TestProfile(i["id"], "invention", i["inventor"], "Matter Compiler simulation",
                                    self.version(), i["name"]) for i in s["inventions"] if i["day"] > since]
        return out

    # ---- running ----------------------------------------------------------------------------------------
    def run(self, scope: str = "everything", repair: bool = True) -> dict:
        if not self._run_lock.acquire(blocking=False):
            return {"started": False, "why": f"a test run is already going ({self.running})"}
        try:
            self.running = scope
            profiles = self.profiles_for(scope)
            run_id = self.store.start_run(scope, SUITE_VERSION, self.clock())
            results = []
            for p in profiles:
                self.store.put_profile(p, self.clock())
                self.store.set_status(p.object_id, "TESTING", self.clock())
                states = []
                for test_id in p.tests:
                    rid, check = self._one(run_id, p, test_id)
                    states.append(check.state)
                    results.append({"result_id": rid, "object_id": p.object_id, "test": test_id, **vars(check)})
                self.store.set_status(p.object_id, self._overall(states), self.clock())
            repaired = self._repair(results) if repair else []
            summary = self._summarize(results, repaired)
            self.store.finish_run(run_id, summary, self.clock())
            return {"run": run_id, "scope": scope, **summary}
        finally:
            self.running = ""
            self._run_lock.release()

    @staticmethod
    def _overall(states: list[str]) -> str:
        for s in ("FAILED", "BLOCKED", "REQUIRES HUMAN REVIEW", "PASSED WITH LIMITATIONS"):
            if s in states:
                return s
        return "PASSED" if states else "NOT TESTED"

    def _one(self, run_id: int, p: TestProfile, test_id: str) -> tuple[int, C.Check]:
        started = time.perf_counter()
        try:
            check = self._execute(p, test_id)
        except Exception as exc:  # noqa: BLE001 - a crashing test is a failed test, with its error kept
            log.exception("quality test %s crashed", test_id)
            check = C.Check("FAILED", "the test runs", f"it crashed: {exc}", logs=repr(exc), repair="")
        check.measurements.setdefault("seconds", round(time.perf_counter() - started, 3))
        rid = self.store.add_result(run_id, {
            "test_id": test_id, "object_id": p.object_id, "software_version": self.version(),
            "suite_version": SUITE_VERSION, "tested_at": self.clock(),
            "environment": f"{platform.system()} {platform.release()}, Python {platform.python_version()}",
            "inputs": {"object_type": p.object_type, "world_day": self.game.state["day"]
                       if self.game is not None and self.game.started else None},
            "expected": check.expected, "actual": check.actual, "state": check.state, "logs": check.logs,
            "measurements": check.measurements,
            "reproduce": f"Ask Jarvis to run the '{p.object_type}' tests, or run test {test_id} on {p.object_id}"})
        return rid, check

    def _execute(self, p: TestProfile, test_id: str) -> C.Check:
        if test_id == "software.suite":
            ok, report = self.run_suite(self.app_root)
            return C.Check("PASSED" if ok else "FAILED", "every test file in the Jarvis test suite passes",
                           report.splitlines()[0] if report else "", logs=report, repair="" if ok else "upgrade")
        if test_id == "model.integrity":
            return C.model_integrity(self.game.model.audit())
        if test_id == "structure.geometry":
            kind = p.object_type
            return C.structure_geometry(kind, [self.game.check_structure(e["id"])
                                               for e in self.game.model.find(type=kind, limit=100_000)])
        with self.game.lock:
            state = self.game.state
            if test_id in C.WORLD_TESTS:
                import copy
                snapshot = copy.deepcopy(state)
        if test_id in C.WORLD_TESTS:
            return C.WORLD_TESTS[test_id](snapshot)
        entries = self.game.store.query("SELECT * FROM knowledge")
        if test_id == "compiler.knowledge_memory":
            return C.knowledge_memory(state, entries)
        if test_id == "compiler.failures_kept":
            return C.failures_kept(state, entries)
        if test_id == "compiler.bounded_gains":
            return C.bounded_gains(state, entries)
        if test_id == "compiler.evidence_levels":
            return C.evidence_levels(self.game.acceleration()["projects"])
        if test_id == "research.stage_order":
            return C.research_stage_order(next(r for r in state["research"] if r["id"] == p.object_id))
        inv = next(i for i in state["inventions"] if i["id"] == p.object_id)
        return C.invention_fields(inv) if test_id == "invention.fields" else C.invention_evidence(inv)

    # ---- repair ----------------------------------------------------------------------------------------
    def _repair(self, results: list[dict]) -> list[dict]:
        done, failed = [], [r for r in results if r["state"] == "FAILED"]
        # only the world tests can be re-run on an old snapshot to prove it is good; other failures go to a person
        world = [r for r in failed if r["repair"] == "rollback" and r["test"] in C.WORLD_TESTS]
        if world:
            done.append(self._rollback(world))
        for r in failed:
            if r["repair"] == "upgrade" and self.start_upgrade is not None:
                request = ("Fix the failing Jarvis tests, then keep going until the full test suite passes:\n"
                           + r["logs"][-4000:])
                out = self.start_upgrade(request)
                started = isinstance(out, dict) and out.get("started") is True
                outcome = "started" if started else "not started"
                self.store.add_repair(r["result_id"], r["object_id"], "self-upgrade", outcome, str(out)[:2000],
                                      self.clock())
                if not started:
                    self.store.set_status(r["object_id"], "REQUIRES HUMAN REVIEW", self.clock())
                done.append({"action": "self-upgrade", "object": r["object_id"], "outcome": outcome})
            elif r["repair"] == "rollback" and r["test"] not in C.WORLD_TESTS:
                self.store.set_status(r["object_id"], "REQUIRES HUMAN REVIEW", self.clock())
                self.store.add_repair(r["result_id"], r["object_id"], "none", "needs a person",
                                      "no snapshot can be checked against this test, so nothing was rolled back",
                                      self.clock())
            elif r["repair"] == "":
                self.store.set_status(r["object_id"], "REQUIRES HUMAN REVIEW", self.clock())
                self.store.add_repair(r["result_id"], r["object_id"], "none", "needs a person",
                                      "no safe automatic repair for this test", self.clock())
        return done

    def _rollback(self, failed: list[dict]) -> dict:
        """Restore the newest snapshot whose world passes the same tests; mark it so it is trusted next time."""
        tests = sorted({r["test"] for r in failed})
        for snap in reversed(self.game.store.snapshots()):
            state = self.game.store.snapshot_state(snap["day"])
            if all(C.WORLD_TESTS[t](state).state == "PASSED" for t in tests if t in C.WORLD_TESTS):
                out = self.game.restore(snap["day"])
                self.game.store.mark_snapshot(snap["day"], "passed")
                for r in failed:
                    self.store.add_repair(r["result_id"], r["object_id"], "rollback", "restored",
                                          f"world restored to day {snap['day']}", self.clock())
                    self.store.set_status(r["object_id"], "PASSED WITH LIMITATIONS", self.clock())
                return {"action": "rollback", "outcome": "restored", **out}
        for r in failed:
            self.store.add_repair(r["result_id"], r["object_id"], "rollback", "no passing snapshot",
                                  "kept the current world for a person to look at", self.clock())
            self.store.set_status(r["object_id"], "REQUIRES HUMAN REVIEW", self.clock())
        return {"action": "rollback", "outcome": "no passing snapshot"}

    # ---- reports ----------------------------------------------------------------------------------------
    @staticmethod
    def _summarize(results: list[dict], repaired: list[dict]) -> dict:
        counts = {s: sum(r["state"] == s for r in results) for s in STATES if any(r["state"] == s for r in results)}
        open_ = [r for r in results if r["state"] in NEEDS_ATTENTION]
        return {"tests": len(results), "counts": counts, "complete": bool(results) and not open_,
                "failed": [{"object": r["object_id"], "test": r["test"], "expected": r["expected"],
                            "found": r["actual"]} for r in open_][:30],
                "repairs": repaired}

    def report(self) -> dict:
        profiles = self.store.profiles()
        counts = {s: sum(p["status"] == s for p in profiles) for s in STATES}
        attention = [p for p in profiles if p["status"] in NEEDS_ATTENTION]
        last = self.store.runs(1)
        return {"objects": len(profiles), "by_state": {k: v for k, v in counts.items() if v},
                "needs_attention": [{"object": p["object_id"], "type": p["object_type"], "state": p["status"]}
                                    for p in attention][:50],
                "complete": bool(profiles) and not attention and counts["NOT TESTED"] == 0,
                "last_run": last[0] if last else None,
                "note": "Passing these tests is evidence, not proof: software can still have defects, and a "
                        "simulated design is not a real-world tested one."}

    def failures(self, limit: int = 30) -> list[dict]:
        return [{"object": r["object_id"], "test": r["test_id"], "expected": r["expected"], "found": r["actual"],
                 "when": r["tested_at"]} for r in self.store.results(state="FAILED", limit=limit)]

    def human_review(self) -> list[dict]:
        return [{"object": p["object_id"], "type": p["object_type"], "purpose": p["purpose"]}
                for p in self.store.profiles() if p["status"] == "REQUIRES HUMAN REVIEW"]
