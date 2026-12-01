"""Dark RSI for the games: the repair half of the Universal Super Test Suite (Deep Doc 2, sections 11-14).

A failing test goes through one recorded pipeline: detect it, find the component, keep the evidence, find the root
cause, list what depends on it, plan, make a checkpoint (a checked backup of the save), try the repair in isolation
(on copies; nothing is written), apply it, re-run the original failing test, the other tests of the same objects and
the regression tests (everything that passed this run plus every test that ever caught a defect), compare with the
results from before, and keep the repair only if the failure is gone and nothing got worse. Otherwise the checkpoint
is restored. Every stage is recorded, the test that caught the defect stays in the library for good, and whatever
can't be repaired safely gets a follow-up task and waits for Justin.

Dark RSI only changes the evolvable capability plane (the world simulation and saved designs). The control plane
(identity, permissions, audit logs, safety rules, backups, rollback and promotion) is never a repair target."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

from jarvis_books.matter import construct as K
from jarvis_books.quality import checks as C

log = logging.getLogger(__name__)

PROTECTED = frozenset({"identity", "permissions", "audit logs", "safety policies", "backups", "rollback",
                       "promotion"})
STAGES = ("detect", "component", "evidence", "root cause", "dependents", "plan", "checkpoint", "isolated repair",
          "retest original", "integration", "regression", "compare", "promote", "record", "library")
KINDS = {"matter.buildings": "building", "matter.bridges": "bridge"}


@dataclass(frozen=True)
class Strategy:
    name: str  # the check's repair code and what the Repairs page shows: rollback, rebuild
    component: str  # the capability-plane part it changes
    tests: frozenset
    diagnose: Callable[[Any, list[dict]], dict]  # (engine, failed results) -> {"cause", "plan", ...}
    trial: Callable[[Any, dict], tuple[bool, str, Any]]  # reads copies only: (ok, detail, what apply needs)
    apply: Callable[[Any, Any], str]
    done: str  # outcome when the repair is kept
    stuck: str  # outcome when no isolated repair works
    promoted: str  # the state the repaired objects get
    after: Optional[Callable[[Any, Any], None]] = None  # run once the repair is kept


STRATEGIES: dict[str, Strategy] = {}


def register(s: Strategy) -> Strategy:
    if s.component in PROTECTED:
        raise PermissionError(f"Dark RSI can't repair {s.component}: it is part of the protected control plane")
    STRATEGIES[s.name] = s
    return s


def _cause(failed: list[dict]) -> str:
    return "; ".join(f"{r['object_id']} {r['test']}: expected {r['expected']}; found {r['actual']}"
                     for r in failed)[:2000]


# ---- world rollback: the simulation state goes back to its newest snapshot that passes ----------------------------
def _world_diagnose(q, failed: list[dict]) -> dict:
    tests = sorted({r["test"] for r in failed})
    return {"cause": _cause(failed), "tests": tests,
            "plan": f"find the newest saved snapshot whose world passes {', '.join(tests)} and go back to it"}


def _world_trial(q, diag: dict):
    for snap in reversed(q.game.store.snapshots()):
        state = q.game.store.snapshot_state(snap["day"])
        if state is not None and all(C.WORLD_TESTS[t](state).state == "PASSED" for t in diag["tests"]):
            return True, f"the snapshot from day {snap['day']} passes {', '.join(diag['tests'])} on a copy", snap["day"]
    return False, "no saved snapshot passes those tests", None


def _world_apply(q, day: int) -> str:
    return f"world restored to day {q.game.restore(day)['restored_day']}"


register(Strategy("rollback", "world simulation", frozenset(C.WORLD_TESTS), _world_diagnose, _world_trial,
                  _world_apply, done="restored", stuck="no passing snapshot", promoted="PASSED WITH LIMITATIONS",
                  after=lambda q, day: q.game.store.mark_snapshot(day, "passed")))


# ---- structure rebuild: a damaged building or bridge is recompiled from its saved settings ------------------------
def _structure_diagnose(q, failed: list[dict]) -> dict:
    bad = []
    for r in failed:
        for e in q.game.model.find(type=KINDS.get(r["object_id"], ""), limit=100_000):
            rep = q.game.check_structure(e["id"])
            if rep["problems"]:
                bad.append(rep)
    cause = "; ".join(f"{b['id']} {b['name']}: {', '.join(b['problems'][:3])}" for b in bad)[:2000]
    return {"cause": cause or _cause(failed), "targets": [b["id"] for b in bad],
            "plan": "recompile each broken structure from its saved settings, check the new parts on a copy, then "
                    "replace its parts in one all-or-nothing edit"}


def _structure_trial(q, diag: dict):
    if not diag["targets"]:
        return False, "no broken structure was found to rebuild", None
    model = q.game.model
    for sid in diag["targets"]:
        e = model.get(sid)
        try:
            spec = e["attrs"].get("spec") or {}
            d = K.compile_building(K.BuildingSpec.of(spec)) if e["type"] == "building" \
                else K.compile_bridge(K.BridgeSpec.of(spec))
        except Exception as exc:  # noqa: BLE001 - damaged settings are a reason not to repair, not a crash
            return False, f"{sid}'s saved settings don't compile: {exc}", None
        problems = K.check(d, K.road_links(model, sid) if d.kind == "bridge" else None)["problems"]
        if not problems and d.kind == "bridge":
            problems = K.road_problems(model, sid, d)
        if problems:
            return False, f"rebuilding {sid} from its settings still fails: {problems[0]}", None
    return True, f"{len(diag['targets'])} structure(s) recompile to valid geometry on a copy", diag["targets"]


def _structure_apply(q, sids: list[str]) -> str:
    for sid in sids:
        q.game.redesign(sid, actor="Dark RSI")
    return "rebuilt " + ", ".join(sids)


register(Strategy("rebuild", "construction", frozenset({"structure.geometry"}), _structure_diagnose,
                  _structure_trial, _structure_apply, done="rebuilt", stuck="can't rebuild", promoted="PASSED"))


class DarkRSI:
    def __init__(self, engine):
        self.q = engine

    def repair(self, run_id: int, results: list[dict], profiles: dict) -> list[dict]:
        done, groups = [], {}
        for r in (r for r in results if r["state"] == "FAILED"):
            s = STRATEGIES.get(r["repair"])
            if s is not None and r["test"] in s.tests and self.q.game is not None:
                groups.setdefault(s.name, []).append(r)
            elif r["repair"] == "upgrade" and self.q.start_upgrade is not None:
                done.append(self._upgrade(run_id, r))
            else:
                why = ("no snapshot can be checked against this test, so nothing was rolled back"
                       if r["repair"] == "rollback" else "no safe automatic repair for this test")
                self._needs_person(run_id, r, why)
        for name, failed in groups.items():
            done.append(self._pipeline(run_id, STRATEGIES[name], failed, results, profiles))
        return done

    # ---- the pipeline ------------------------------------------------------------------------------------------
    def _pipeline(self, run_id: int, s: Strategy, failed: list[dict], results: list[dict], profiles: dict) -> dict:
        # The world lock is held from the checkpoint until the repair is kept or undone, so nothing else changes
        # the save in between (restoring the checkpoint can't erase a player's edit) and closing Jarvis waits for
        # the proof instead of leaving an unproven repair in the save.
        with self.q.game.lock:
            return self._locked_pipeline(run_id, s, failed, results, profiles)

    def _locked_pipeline(self, run_id: int, s: Strategy, failed: list[dict], results: list[dict],
                         profiles: dict) -> dict:
        q, now, stages = self.q, self.q.clock, []
        started = now()

        def stage(name: str, ok: bool, detail) -> None:
            stages.append({"stage": name, "ok": bool(ok), "detail": str(detail)[:2000]})

        objects = sorted({r["object_id"] for r in failed})
        original = sorted({(r["object_id"], r["test"]) for r in failed})
        before = {(r["object_id"], r["test"]): r["state"] for r in results}
        integration = sorted(k for k in before if k[0] in objects and k not in original)
        pool = dict(profiles)  # protected tests run even when this run's scope left their objects out
        for p in q.profiles_for("everything"):
            if p.object_type != "jarvis software":
                pool.setdefault(p.object_id, p)
        regression = {k for k, st in before.items() if st == "PASSED" and k[0] not in objects
                      and k[1] != "software.suite" and k[0] in pool}
        for lib in q.store.library(protected=True):
            p = next((p for p in pool.values() if p.object_type == lib["object_type"]), None)
            if p is not None and lib["test_id"] != "software.suite" and lib["test_id"] in p.tests:
                regression.add((p.object_id, lib["test_id"]))
        regression = sorted(regression - set(original) - set(integration))
        stage("detect", True, f"{len(failed)} failing: " + ", ".join(f"{o} {t}" for o, t in original))
        stage("component", True, f"{s.component} ({', '.join(objects)})")
        stage("evidence", True, "kept in results " + ", ".join(str(r["result_id"]) for r in failed)
              + ": expected and found values, logs, measurements and how to reproduce")
        diag = s.diagnose(q, failed)
        stage("root cause", True, diag["cause"])
        stage("dependents", True, f"{len(integration)} other tests of the same objects, {len(regression)} "
              "regression tests")
        stage("plan", True, diag["plan"])
        checkpoint, kept, detail = "", False, ""
        try:
            checkpoint = q.game.backup(label="rsi")["backup"]
            stage("checkpoint", True, f"{checkpoint} in matter_backups")
        except Exception as exc:  # noqa: BLE001 - without a checkpoint nothing is changed
            log.exception("Dark RSI couldn't make a checkpoint")
            stage("checkpoint", False, f"no checkpoint could be made, so nothing was changed: {exc}")
            outcome, detail = "no checkpoint", str(exc)
        if checkpoint:
            for k in regression:
                if k not in before:  # a baseline from before the repair to compare against
                    before[k] = q._one(run_id, pool[k[0]], k[1])[1].state
            ok, detail, data = s.trial(q, diag)
            stage("isolated repair", ok, detail)
            outcome = s.stuck
            if ok:
                outcome, detail, kept = self._apply_and_prove(run_id, s, data, original, integration, regression,
                                                              before, pool, checkpoint, stage)
        status = s.promoted if kept else "REQUIRES HUMAN REVIEW"
        for r in failed:
            q.store.add_repair(r["result_id"], r["object_id"], s.name, outcome,
                               detail if kept or outcome != s.stuck else "kept the current world for a person to "
                               f"look at: {detail}", now())
            q.store.set_status(r["object_id"], status, now())
        stage("record", True, f"outcome {outcome}; objects now {status}")
        stage("library", True, "kept for good: " + ", ".join(sorted({t for _, t in original})))
        rid = q.store.add_rsi(run_id, s.name, s.component, objects, [t for _, t in original], diag["cause"],
                              checkpoint, stages, outcome, started, now())
        if not kept:
            for r in failed:
                q.store.add_followup(rid, r["object_id"], r["test"], f"{r['object_id']} {r['test']}: {outcome}",
                                     f"{diag['cause']}\n{detail}", now())
        return {"action": s.name, "outcome": outcome, "repair_id": rid, "detail": detail}

    def _apply_and_prove(self, run_id, s, data, original, integration, regression, before, profiles, checkpoint,
                         stage):
        q = self.q
        try:
            applied = s.apply(q, data)
        except Exception as exc:  # noqa: BLE001 - a repair that crashes is undone
            log.exception("Dark RSI repair %s crashed", s.name)
            stage("retest original", False, f"the repair crashed: {exc}")
            stage("promote", False, self._restore(checkpoint))
            return "rolled back", f"the repair crashed: {exc}", False

        def retest(pairs):
            return {k: q._one(run_id, profiles[k[0]], k[1])[1] for k in pairs}

        def says(checks):
            return ", ".join(f"{o} {t} {c.state}" for (o, t), c in checks.items()) or "none to run"

        orig, integ, regr = retest(original), retest(integration), retest(regression)
        fixed = all(c.state == "PASSED" for c in orig.values())
        stage("retest original", fixed, says(orig))
        worse = [f"{o} {t}" for (o, t), c in {**integ, **regr}.items()
                 if c.state != "PASSED" and before.get((o, t)) == "PASSED"]
        stage("integration", not any(f"{o} {t}" in worse for o, t in integ), says(integ))
        stage("regression", not any(f"{o} {t}" in worse for o, t in regr), says(regr))
        stage("compare", fixed and not worse, "the failure is gone and nothing that passed before fails" if
              fixed and not worse else f"still failing: {not fixed}; got worse: {', '.join(worse) or 'nothing'}")
        if fixed and not worse:
            if s.after is not None:
                s.after(q, data)
            stage("promote", True, f"kept: {applied}")
            return s.done, applied, True
        stage("promote", False, f"not kept ({applied}); " + self._restore(checkpoint))
        return "rolled back", f"{applied}, but {'the failure stayed' if not fixed else 'it broke ' + ', '.join(worse)}"\
            "; the checkpoint was restored", False

    def _restore(self, checkpoint: str) -> str:
        try:
            self.q.game.restore_backup(checkpoint)
            return f"checkpoint {checkpoint} restored"
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            log.exception("Dark RSI couldn't restore checkpoint %s", checkpoint)
            return f"restoring checkpoint {checkpoint} FAILED: {exc}"

    # ---- failures it hands on --------------------------------------------------------------------------------
    def _upgrade(self, run_id: int, r: dict) -> dict:
        q, now = self.q, self.q.clock
        started = now()
        request = ("Fix the failing Jarvis tests, then keep going until the full test suite passes:\n"
                   + r["logs"][-4000:])
        out = q.start_upgrade(request)
        ok = isinstance(out, dict) and out.get("started") is True
        outcome = "started" if ok else "not started"
        q.store.add_repair(r["result_id"], r["object_id"], "self-upgrade", outcome, str(out)[:2000], now())
        stages = [{"stage": n, "ok": True, "detail": d} for n, d in (
            ("detect", f"{r['object_id']} {r['test']} failed"), ("component", "jarvis software"),
            ("evidence", f"kept in result {r['result_id']}"), ("root cause", r["actual"] or "see the test log"),
            ("dependents", "the whole program"),
            ("plan", "the self-upgrade edits a copy, re-runs the failing tests and the full suite, and keeps fixing"),
            ("checkpoint", "the installed program stays as it is until a fixed copy passes everything"))]
        stages.append({"stage": "isolated repair", "ok": ok, "detail": f"self-upgrade {outcome}: {out}"[:2000]})
        stages += [{"stage": n, "ok": ok, "detail": "done by the self-upgrade loop, which only installs a copy that "
                    "passes the full suite" if ok else "not done: the self-upgrade didn't start"}
                   for n in ("retest original", "integration", "regression", "compare", "promote")]
        stages += [{"stage": "record", "ok": True, "detail": f"outcome {outcome}"},
                   {"stage": "library", "ok": True, "detail": f"kept for good: {r['test']}"}]
        rid = q.store.add_rsi(run_id, "self-upgrade", "jarvis software", [r["object_id"]], [r["test"]],
                              r["actual"], "", stages, outcome, started, now())
        if not ok:
            q.store.set_status(r["object_id"], "REQUIRES HUMAN REVIEW", now())
            q.store.add_followup(rid, r["object_id"], r["test"], f"{r['object_id']} {r['test']}: upgrade not started",
                                 str(out)[:2000], now())
        return {"action": "self-upgrade", "object": r["object_id"], "outcome": outcome}

    def _needs_person(self, run_id: int, r: dict, why: str) -> None:
        q, now = self.q, self.q.clock
        q.store.set_status(r["object_id"], "REQUIRES HUMAN REVIEW", now())
        q.store.add_repair(r["result_id"], r["object_id"], "none", "needs a person", why, now())
        stages = [{"stage": n, "ok": True, "detail": d} for n, d in (
            ("detect", f"{r['object_id']} {r['test']} failed"), ("component", r["object_id"]),
            ("evidence", f"kept in result {r['result_id']}"),
            ("root cause", f"expected {r['expected']}; found {r['actual']}"))]
        stages += [{"stage": "plan", "ok": False, "detail": why},
                   {"stage": "library", "ok": True, "detail": f"kept for good: {r['test']}"}]
        rid = q.store.add_rsi(run_id, "none", r["object_id"], [r["object_id"]], [r["test"]],
                              f"expected {r['expected']}; found {r['actual']}", "", stages, "needs a person", now(),
                              now())
        q.store.add_followup(rid, r["object_id"], r["test"], f"{r['object_id']} {r['test']}: needs a person", why,
                             now())
