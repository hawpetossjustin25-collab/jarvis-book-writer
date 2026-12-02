"""The Universal Quality Intelligence Engine's coordinator: gives every object a test profile, runs the tests its
type calls for (one run at a time, so a 2-core laptop keeps its window), stores every result as evidence, and
repairs what it safely can through Dark RSI (quality/rsi.py): a broken world is rolled back to its last snapshot
that passes, a damaged building or bridge is rebuilt from its saved settings, each proven by re-testing against a
checkpoint, and a failing Jarvis test goes to the self-upgrade loop that keeps fixing until the full suite passes.
Anything else gets a follow-up task and waits for a person."""
from __future__ import annotations

import hashlib
import logging
import os
import platform
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.matter import construct as K
from jarvis_books.matter.game import MatterGame
from jarvis_books.quality import assets as A
from jarvis_books.quality import checks as C
from jarvis_books.quality.apps import APPS, LABELS, Adapters
from jarvis_books.quality.profiles import NEEDS_ATTENTION, STATES, TestProfile
from jarvis_books.quality.rsi import DarkRSI
from jarvis_books.quality.store import QualityStore

log = logging.getLogger(__name__)
SUITE_VERSION = "uqie-2"
# test id prefix -> the component that owns it, for the test library
OWNERS = {"population": "civilization", "time": "time", "economy": "economy", "business": "economy",
          "compiler": "matter compiler", "research": "research", "invention": "research", "model": "world model",
          "structure": "construction", "software": "jarvis software", "mesh": "assets", "texture": "assets",
          "artwork": "assets", "material": "assets", "scene": "assets", "app": "studio apps",
          "pipeline": "studio apps"}
CATEGORIES = {"software.suite": "unit and integration", "model.integrity": "data integrity",
              "structure.geometry": "validation", "time.save_restore": "save and recovery",
              "time.long_run": "long-duration simulation", "time.catch_up_matches": "simulation",
              "mesh.geometry": "3D geometry", "mesh.export": "import and export", "mesh.animation": "animation",
              "texture.image": "textures", "artwork.layers": "artwork", "material.graph": "materials",
              "scene.references": "asset references", "app.integration": "application integration",
              "pipeline.transfer": "cross-application integration"}
PRECONDITIONS = {"software": "the Jarvis source folder", "mesh": "the asset file", "texture": "the asset file",
                 "artwork": "the asset file", "material": "the asset file", "scene": "the asset file",
                 "app": "the app installed on this computer", "pipeline": "Blender and Godot installed"}
SCOPES = ("everything", "today", "software", "civilization", "economy", "compiler", "research", "inventions",
          "long run", "world model", "structures", "assets", "apps")
HEAVY = ("everything", "software", "apps")  # scopes that start Blender, Godot or the full Jarvis suite


def asset_tag(root: Path) -> str:
    """The game folder's name plus a short fingerprint of its full path, so two games with the same folder name
    never share test records."""
    full = os.path.normcase(os.path.abspath(str(root)))
    return f"{Path(root).name}-{hashlib.sha1(full.encode('utf-8')).hexdigest()[:6]}"


class QualityEngine:
    def __init__(self, store: QualityStore, game=None, app_root: Optional[Path] = None,
                 run_suite: Optional[Callable[[Path], tuple[bool, str]]] = None,
                 start_upgrade: Optional[Callable[[str], dict]] = None, version: Callable[[], str] = lambda: "dev",
                 clock: Callable[[], float] = time.time, asset_roots: Callable[[], list[Path]] = lambda: [],
                 adapters: Optional[Adapters] = None):
        self.store, self.game, self.app_root = store, game, app_root
        self.asset_roots, self.adapters = asset_roots, adapters
        self.run_suite, self.start_upgrade, self.version, self.clock = run_suite, start_upgrade, version, clock
        self._run_lock = threading.Lock()
        self.running = ""
        self.rsi = DarkRSI(self)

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

    def _asset_profiles(self) -> list[TestProfile]:
        out, v = [], self.version()
        found = A.discover([Path(r) for r in self.asset_roots()], A.MAX_ASSETS)
        self._assets_capped = len(found) >= A.MAX_ASSETS
        for f, kind, root in found:
            rel = f.relative_to(root).as_posix()
            out.append(TestProfile(f"asset:{asset_tag(root)}/{rel}", kind, str(root), "Jarvis game studio", v,
                                   f"{kind}: {rel}", specs={"path": str(f), "root": str(root)}))
        return out

    def _app_profiles(self) -> list[TestProfile]:
        v = self.version()
        out = [TestProfile(f"app:{a}", "studio app", self.adapters.path(a) or "not installed", LABELS[a], v,
                           f"{LABELS[a]} runs and makes correct files for the game", specs={"app": a})
               for a in APPS]
        out.append(TestProfile("pipeline:blender-godot", "asset pipeline", "Blender -> Godot", "Jarvis game studio",
                               v, "a model made in Blender arrives in Godot unchanged",
                               dependencies=["Blender", "Godot 4.8"]))
        return out

    def profiles_for(self, scope: str, apps: bool = True) -> list[TestProfile]:
        """`apps` False leaves out the studio app tests, which start Blender and Godot."""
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
        if scope in ("everything", "assets"):
            out += self._asset_profiles()
        if apps and scope in ("everything", "apps") and self.adapters is not None:
            out += self._app_profiles()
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
    def run(self, scope: str = "everything", repair: bool = True, apps: bool = True,
            stop: Callable[[], bool] = lambda: False) -> dict:
        """Runs every test in `scope`. `apps` False skips the studio app tests; `stop` is asked before each object
        and ends the run early (recorded as stopped, never complete) when it says yes."""
        if not self._run_lock.acquire(blocking=False):
            return {"started": False, "why": f"a test run is already going ({self.running})"}
        try:
            self.running = scope
            profiles = self.profiles_for(scope, apps)
            if scope.strip().lower() in ("everything", "assets") or not scope.strip():
                self._retire_assets({p.object_id for p in profiles})
            run_id = self.store.start_run(scope, SUITE_VERSION, self.clock())
            results, stopped = [], False
            for p in profiles:
                if stop():
                    stopped = True
                    break
                self.store.put_profile(p, self.clock())
                self.store.set_status(p.object_id, "TESTING", self.clock())
                states = []
                for test_id in p.tests:
                    rid, check = self._one(run_id, p, test_id)
                    states.append(check.state)
                    results.append({"result_id": rid, "object_id": p.object_id, "object_type": p.object_type,
                                    "test": test_id, **vars(check)})
                self.store.set_status(p.object_id, self._overall(states), self.clock())
            repaired = self.rsi.repair(run_id, results, {p.object_id: p for p in profiles}) \
                if repair and not stopped else []
            summary = self._summarize(results, repaired)
            if stopped:
                summary.update(complete=False, stopped=f"stopped after {len(results)} tests because Jarvis is closing")
            self.store.finish_run(run_id, summary, self.clock())
            return {"run": run_id, "scope": scope, **summary}
        finally:
            self.running = ""
            self._run_lock.release()

    def _retire_assets(self, current: set[str]) -> None:
        """An asset file that is gone (or no longer found in a folder that was just scanned) stops counting: its
        profile leaves the report and its open follow-ups close. Its old results stay in the history. When the scan
        stopped at its file limit, only files that are really gone count."""
        scanned = set() if getattr(self, "_assets_capped", False) else \
            {os.path.normcase(os.path.abspath(str(r))) for r in self.asset_roots()}
        for p in self.store.profiles():
            oid, specs = p["object_id"], p.get("specs") or {}
            if not oid.startswith("asset:") or oid in current:
                continue
            root = os.path.normcase(os.path.abspath(specs.get("root", "")))
            if root in scanned or not Path(specs.get("path", "")).is_file():
                self.store.retire(oid, self.clock())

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
        now = self.clock()
        self.store.register_test(test_id, p.object_type, CATEGORIES.get(test_id, "simulation"),
                                 OWNERS.get(test_id.split(".")[0], p.object_type),
                                 PRECONDITIONS.get(test_id.split(".")[0], "a started world"),
                                 now)
        self.store.note_result(test_id, p.object_type, check.state, check.expected, now)
        if check.state == "PASSED":
            self.store.close_followups(p.object_id, test_id, now)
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
        if test_id in A.TESTS:
            return A.run_test(test_id, Path(p.specs["path"]), Path(p.specs["root"]))
        if test_id == "app.integration":
            return self.adapters.integration(p.specs["app"])
        if test_id == "pipeline.transfer":
            return self.adapters.pipeline()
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

    # ---- Dark RSI drill --------------------------------------------------------------------------------------
    def drill(self) -> dict:
        """A controlled failure on a throwaway copy of the world: a column of a new building is moved so it floats
        and runs into a beam, then the structure tests and Dark RSI run on the copy. The player's world is never
        touched, and the copy is deleted afterwards."""
        if not self._run_lock.acquire(blocking=False):
            return {"started": False, "why": f"a test run is already going ({self.running})"}
        try:
            self.running = "Dark RSI drill"
            with tempfile.TemporaryDirectory(prefix="jarvis-rsi-drill-", ignore_cleanup_errors=True) as tmp:
                return self._drill(Path(tmp))
        finally:
            self.running = ""
            self._run_lock.release()

    def _drill(self, tmp: Path) -> dict:
        world = "a new test world"
        if self.game is not None and self.game.started:
            with self.game.lock:
                self.game.store.backup(tmp / "matter.db")
            world = "a copy of your world"
        g = MatterGame(tmp / "matter.db", clock=self.game.clock if self.game is not None else self.clock, seed=7)
        store = None
        try:
            g.start()
            region = next(iter(g.state["regions"]))
            sid = g.design_building(region, "Dark RSI drill hall", actor="Dark RSI drill", storeys=2, width="12 m",
                                    depth="10 m", bays_x=2, bays_y=2)["id"]
            col = next(c for c in g.model.find(parent=sid, type="component", limit=100_000)
                       if c["attrs"]["class"] == "column")
            x, y, z = col["position"]
            with g.model.edit(g.state["day"], "Dark RSI drill") as ed:
                ed.update(col["id"], position=(f"{x} m", f"{y} m", f"{z + 1.5} m"))
            fault = f"column {col['attrs']['key']} of {sid} moved 1.5 m up, so it floats and runs into the beam above"
            store = QualityStore(tmp / "quality.db")
            q = QualityEngine(store, g, version=self.version, clock=self.clock)
            run = q.run("structures")
            rep = next((r for r in store.rsi_repairs(5) if r["strategy"] == "rebuild"), None)
            after = g.check_structure(sid)
            ok = rep is not None and rep["outcome"] == "rebuilt" and after["status"] == "geometry valid" \
                and run["failed"] and all(st["ok"] for st in rep["stages"])
            return {"drill": "passed" if ok else "failed",
                    "world": f"{world}, deleted afterwards; your own world was not touched",
                    "fault": fault, "found": [f["found"] for f in run["failed"]],
                    "root_cause": rep["root_cause"] if rep else "", "repair": rep["outcome"] if rep else "none",
                    "stages": [f"{st['stage']}: {'ok' if st['ok'] else 'FAILED'} - {st['detail']}"
                               for st in (rep["stages"] if rep else [])],
                    "after": after["status"]}
        finally:
            if store is not None:
                store.close()
            g.close()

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
                "follow_ups": [f["title"] for f in self.store.followups(limit=10)],
                "note": "Passing these tests is evidence, not proof: software can still have defects, and a "
                        "simulated design is not a real-world tested one."}

    def failures(self, limit: int = 30) -> list[dict]:
        return [{"object": r["object_id"], "test": r["test_id"], "expected": r["expected"], "found": r["actual"],
                 "when": r["tested_at"]} for r in self.store.results(state="FAILED", limit=limit)]

    def human_review(self) -> list[dict]:
        return [{"object": p["object_id"], "type": p["object_type"], "purpose": p["purpose"]}
                for p in self.store.profiles() if p["status"] == "REQUIRES HUMAN REVIEW"]

    def library(self) -> list[dict]:
        return [{"test": t["test_id"], "type": t["object_type"], "category": t["category"], "owner": t["component"],
                 "preconditions": t["preconditions"], "expected": t["expected"], "runs": t["runs"],
                 "caught": t["caught"], "protected": t["protected"], "last": t["last_state"], "repairs": t["repairs"]}
                for t in self.store.library()]

    def rsi_history(self, limit: int = 10) -> list[dict]:
        return [{"id": r["id"], "strategy": r["strategy"], "component": r["component"], "objects": r["objects"],
                 "tests": r["tests"], "root_cause": r["root_cause"], "checkpoint": r["checkpoint"],
                 "outcome": r["outcome"],
                 "stages": [f"{st['stage']}: {'ok' if st['ok'] else 'FAILED'} - {st['detail']}" for st in r["stages"]]}
                for r in self.store.rsi_repairs(limit)]

    def followups(self) -> list[dict]:
        return [{"object": f["object_id"], "test": f["test_id"], "task": f["title"], "detail": f["detail"]}
                for f in self.store.followups()]
