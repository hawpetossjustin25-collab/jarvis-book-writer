"""quality.db: test profiles, every test result with its evidence, and every repair attempt. Results are written
once; a profile's status and history follow from them."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from jarvis_books.quality.profiles import TestProfile
from jarvis_books.storage.db import Database

# Saves from before the library: every test already run joins it, and one that ever failed is protected.
BACKFILL = """
    INSERT OR IGNORE INTO library(test_id, object_type, category, component, preconditions, added_at, runs, caught,
                                  protected, last_at)
    SELECT test_id, json_extract(inputs, '$.object_type'), 'simulation', json_extract(inputs, '$.object_type'),
           'a started world', MIN(tested_at), COUNT(*), SUM(state = 'FAILED'), MAX(state = 'FAILED'), MAX(tested_at)
    FROM results WHERE json_extract(inputs, '$.object_type') IS NOT NULL
    GROUP BY test_id, json_extract(inputs, '$.object_type')"""

MIGRATIONS = {1: """
    CREATE TABLE profiles (object_id TEXT PRIMARY KEY, object_type TEXT NOT NULL, status TEXT NOT NULL,
                           profile TEXT NOT NULL, updated_at REAL NOT NULL);
    CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, started_at REAL NOT NULL,
                       finished_at REAL, suite_version TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE results (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES runs(id),
                          test_id TEXT NOT NULL, object_id TEXT NOT NULL, software_version TEXT NOT NULL,
                          suite_version TEXT NOT NULL, tested_at REAL NOT NULL, environment TEXT NOT NULL,
                          inputs TEXT NOT NULL, expected TEXT NOT NULL, actual TEXT NOT NULL, state TEXT NOT NULL,
                          logs TEXT NOT NULL, measurements TEXT NOT NULL, reproduce TEXT NOT NULL);
    CREATE INDEX idx_results_object ON results(object_id, id);
    CREATE TABLE repairs (id INTEGER PRIMARY KEY AUTOINCREMENT, result_id INTEGER NOT NULL REFERENCES results(id),
                          object_id TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL,
                          at REAL NOT NULL);
""", 2: """
    CREATE TABLE library (test_id TEXT NOT NULL, object_type TEXT NOT NULL, category TEXT NOT NULL,
                          component TEXT NOT NULL, preconditions TEXT NOT NULL, expected TEXT NOT NULL DEFAULT '',
                          added_at REAL NOT NULL, runs INTEGER NOT NULL DEFAULT 0, caught INTEGER NOT NULL DEFAULT 0,
                          protected INTEGER NOT NULL DEFAULT 0, last_state TEXT NOT NULL DEFAULT 'NOT TESTED',
                          last_at REAL, PRIMARY KEY (test_id, object_type));
    CREATE TABLE rsi_repairs (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, strategy TEXT NOT NULL,
                              component TEXT NOT NULL, objects TEXT NOT NULL, tests TEXT NOT NULL,
                              root_cause TEXT NOT NULL, checkpoint TEXT NOT NULL, stages TEXT NOT NULL,
                              outcome TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL NOT NULL);
    CREATE TABLE followups (id INTEGER PRIMARY KEY AUTOINCREMENT, repair_id INTEGER REFERENCES rsi_repairs(id),
                            object_id TEXT NOT NULL, test_id TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
                            status TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL, closed_at REAL);
    CREATE INDEX idx_followups_open ON followups(status, object_id, test_id);
""" + BACKFILL + ";"}


class QualityStore:
    def __init__(self, path: Path | str):
        self.db = Database(Path(path), migrations=MIGRATIONS)

    def close(self) -> None:
        self.db.close()

    def put_profile(self, p: TestProfile, now: float) -> None:
        self.db.execute("INSERT INTO profiles(object_id, object_type, status, profile, updated_at) VALUES "
                        "(?, ?, ?, ?, ?) ON CONFLICT(object_id) DO UPDATE SET object_type=excluded.object_type, "
                        "profile=excluded.profile, updated_at=excluded.updated_at",
                        (p.object_id, p.object_type, p.status, json.dumps(p.to_dict()), now))

    def retire(self, object_id: str, now: float) -> None:
        """The object no longer exists: it leaves the profiles and its open follow-ups close."""
        self.db.execute("DELETE FROM profiles WHERE object_id=?", (object_id,))
        self.db.execute("UPDATE followups SET status='done', closed_at=? WHERE status='open' AND object_id=?",
                        (now, object_id))

    def set_status(self, object_id: str, status: str, now: float) -> None:
        self.db.execute("UPDATE profiles SET status=?, updated_at=? WHERE object_id=?", (status, now, object_id))

    def profiles(self) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM profiles ORDER BY object_id"):
            p = json.loads(r["profile"])
            p["status"] = r["status"]
            out.append(p)
        return out

    def start_run(self, scope: str, suite_version: str, now: float) -> int:
        return self.db.execute("INSERT INTO runs(scope, started_at, suite_version) VALUES (?, ?, ?)",
                               (scope, now, suite_version)).lastrowid

    def finish_run(self, run_id: int, summary: dict, now: float) -> None:
        self.db.execute("UPDATE runs SET finished_at=?, summary=? WHERE id=?", (now, json.dumps(summary), run_id))

    def add_result(self, run_id: int, r: dict) -> int:
        return self.db.execute(
            "INSERT INTO results(run_id, test_id, object_id, software_version, suite_version, tested_at, environment, "
            "inputs, expected, actual, state, logs, measurements, reproduce) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, r["test_id"], r["object_id"], r["software_version"], r["suite_version"], r["tested_at"],
             r["environment"], json.dumps(r["inputs"]), r["expected"], r["actual"], r["state"], r["logs"][-20000:],
             json.dumps(r["measurements"]), r["reproduce"])).lastrowid

    def results(self, run_id: Optional[int] = None, state: str = "", limit: int = 200) -> list[dict]:
        sql, args = "SELECT * FROM results WHERE 1=1", []
        if run_id is not None:
            sql, args = sql + " AND run_id=?", args + [run_id]
        if state:
            sql, args = sql + " AND state=?", args + [state]
        rows = [dict(r) for r in self.db.query(sql + " ORDER BY id DESC LIMIT ?", tuple(args + [limit]))]
        for r in rows:
            r["inputs"], r["measurements"] = json.loads(r["inputs"]), json.loads(r["measurements"])
        return rows

    def runs(self, limit: int = 20) -> list[dict]:
        rows = [dict(r) for r in self.db.query("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]
        for r in rows:
            r["summary"] = json.loads(r["summary"])
        return rows

    def last_run(self, scope: str) -> Optional[dict]:
        rows = self.db.query("SELECT * FROM runs WHERE scope=? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1",
                             (scope,))
        if not rows:
            return None
        r = dict(rows[0])
        r["summary"] = json.loads(r["summary"])
        return r

    def add_repair(self, result_id: int, object_id: str, action: str, outcome: str, detail: str, now: float) -> None:
        self.db.execute("INSERT INTO repairs(result_id, object_id, action, outcome, detail, at) VALUES "
                        "(?, ?, ?, ?, ?, ?)", (result_id, object_id, action, outcome, detail, now))

    def repairs(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM repairs ORDER BY id DESC LIMIT ?", (limit,))]

    # ---- test library -----------------------------------------------------------------------------------------
    def register_test(self, test_id: str, object_type: str, category: str, component: str, preconditions: str,
                      now: float) -> None:
        self.db.execute("INSERT INTO library(test_id, object_type, category, component, preconditions, added_at) "
                        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(test_id, object_type) DO UPDATE SET "
                        "category=excluded.category, component=excluded.component, "
                        "preconditions=excluded.preconditions",
                        (test_id, object_type, category, component, preconditions, now))

    def note_result(self, test_id: str, object_type: str, state: str, expected: str, now: float) -> None:
        failed = int(state == "FAILED")
        self.db.execute("UPDATE library SET runs=runs+1, caught=caught+?, protected=MAX(protected, ?), "
                        "last_state=?, last_at=?, expected=? WHERE test_id=? AND object_type=?",
                        (failed, failed, state, now, expected, test_id, object_type))

    def library(self, protected: Optional[bool] = None) -> list[dict]:
        sql = ("SELECT l.*, (SELECT COUNT(*) FROM repairs rp JOIN results rs ON rs.id = rp.result_id "
               "WHERE rs.test_id = l.test_id AND json_extract(rs.inputs, '$.object_type') = l.object_type) AS repairs "
               "FROM library l")
        if protected is not None:
            sql += f" WHERE l.protected = {int(protected)}"
        return [dict(r, protected=bool(r["protected"])) for r in
                self.db.query(sql + " ORDER BY l.object_type, l.test_id")]

    # ---- Dark RSI ---------------------------------------------------------------------------------------------
    def add_rsi(self, run_id: Optional[int], strategy: str, component: str, objects: list[str], tests: list[str],
                root_cause: str, checkpoint: str, stages: list[dict], outcome: str, started: float,
                finished: float) -> int:
        return self.db.execute(
            "INSERT INTO rsi_repairs(run_id, strategy, component, objects, tests, root_cause, checkpoint, stages, "
            "outcome, started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, strategy, component, json.dumps(objects), json.dumps(tests), root_cause, checkpoint,
             json.dumps(stages), outcome, started, finished)).lastrowid

    def rsi_repairs(self, limit: int = 20) -> list[dict]:
        rows = [dict(r) for r in self.db.query("SELECT * FROM rsi_repairs ORDER BY id DESC LIMIT ?", (limit,))]
        for r in rows:
            r["objects"], r["tests"], r["stages"] = (json.loads(r[k]) for k in ("objects", "tests", "stages"))
        return rows

    def add_followup(self, repair_id: Optional[int], object_id: str, test_id: str, title: str, detail: str,
                     now: float) -> None:
        if not self.db.query("SELECT 1 FROM followups WHERE status='open' AND object_id=? AND test_id=?",
                             (object_id, test_id)):
            self.db.execute("INSERT INTO followups(repair_id, object_id, test_id, title, detail, created_at) VALUES "
                            "(?, ?, ?, ?, ?, ?)", (repair_id, object_id, test_id, title, detail[:4000], now))

    def close_followups(self, object_id: str, test_id: str, now: float) -> None:
        self.db.execute("UPDATE followups SET status='done', closed_at=? WHERE status='open' AND object_id=? AND "
                        "test_id=?", (now, object_id, test_id))

    def followups(self, status: str = "open", limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM followups WHERE status=? ORDER BY id DESC LIMIT ?",
                                               (status, limit))]
