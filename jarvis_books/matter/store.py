"""matter.db: The Matter Compiler's own SQLite file beside library.db. The living world is one JSON row (saved
after every catch-up batch); finished businesses, inventions, research, Manufacturing Knowledge Memory entries,
events, leaderboard submissions, Real-World Acceleration projects, named people (kept after they die), finished
Collective projects and rollback snapshots are kept in tables."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

from jarvis_books.errors import ValidationError
from jarvis_books.matter import data as D
from jarvis_books.matter.model import MODEL_SQL, SEQ_KEY, rewind
from jarvis_books.storage.db import Database

STATE_KEYS = ("version", "seed", "day", "start_date", "start_real", "regions", "company", "businesses",
              "inventions", "research", "next", "totals")


def _tables(version: int) -> set[str]:
    """The tables a save at `version` must have."""
    return {t for v, sql in MIGRATIONS.items() if v <= version for t in re.findall(r"CREATE TABLE (\w+)", sql)}


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)  # as_uri escapes "#" in folder names


MIGRATIONS = {1: """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE world (id INTEGER PRIMARY KEY CHECK (id = 1), day INTEGER NOT NULL, state TEXT NOT NULL,
                        saved_at REAL NOT NULL);
    CREATE TABLE snapshots (day INTEGER PRIMARY KEY, state TEXT NOT NULL, saved_at REAL NOT NULL,
                            checked TEXT NOT NULL DEFAULT '');
    CREATE TABLE events (id TEXT PRIMARY KEY, day INTEGER NOT NULL, kind TEXT NOT NULL, region TEXT NOT NULL,
                         text TEXT NOT NULL, importance INTEGER NOT NULL, ref TEXT NOT NULL DEFAULT '');
    CREATE INDEX idx_events_day ON events(day, importance);
    CREATE TABLE inventions (id TEXT PRIMARY KEY, day INTEGER NOT NULL, name TEXT NOT NULL, category TEXT NOT NULL,
                             sector TEXT NOT NULL, region TEXT NOT NULL, inventor TEXT NOT NULL,
                             performance REAL NOT NULL, adoption REAL NOT NULL, score REAL NOT NULL,
                             evidence TEXT NOT NULL, submitted_by TEXT NOT NULL DEFAULT '',
                             description TEXT NOT NULL DEFAULT '', data TEXT NOT NULL);
    CREATE INDEX idx_inventions_board ON inventions(category, score);
    CREATE TABLE businesses (id TEXT PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL, sector TEXT NOT NULL,
                             founded INTEGER NOT NULL, status TEXT NOT NULL, closed INTEGER, revenue REAL NOT NULL,
                             data TEXT NOT NULL);
    CREATE TABLE research (id TEXT PRIMARY KEY, field TEXT NOT NULL, aim TEXT NOT NULL, org TEXT NOT NULL,
                           region TEXT NOT NULL, stage INTEGER NOT NULL, status TEXT NOT NULL, ended INTEGER,
                           data TEXT NOT NULL);
    CREATE TABLE knowledge (id TEXT PRIMARY KEY, day INTEGER NOT NULL, sector TEXT NOT NULL, process TEXT NOT NULL,
                            level INTEGER NOT NULL, gain REAL NOT NULL, result TEXT NOT NULL, note TEXT NOT NULL,
                            asked INTEGER NOT NULL);
    CREATE TABLE acceleration (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL UNIQUE,
                               name TEXT NOT NULL, created_day INTEGER NOT NULL, evidence TEXT NOT NULL,
                               scores TEXT NOT NULL, history TEXT NOT NULL);
""", 2: MODEL_SQL, 3: """
    CREATE TABLE people (number INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, region TEXT NOT NULL,
                         named_day INTEGER NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL);
    CREATE TABLE collective_projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
                                      started INTEGER NOT NULL, finished INTEGER NOT NULL, members INTEGER NOT NULL,
                                      performance REAL NOT NULL, data TEXT NOT NULL);
"""}


class MatterStore:
    def __init__(self, path: Path | str):
        self.db = Database(Path(path), migrations=MIGRATIONS)

    def close(self) -> None:
        self.db.close()

    def setting(self, key: str, default: str = "") -> str:
        row = self.db.query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                        "value=excluded.value", (key, str(value)))

    def load(self) -> Optional[dict]:
        row = self.db.query_one("SELECT state FROM world WHERE id=1")
        return json.loads(row["state"]) if row else None

    def save(self, state: dict, records: list, now: float) -> None:
        """The world and everything that happened since the last save, in one transaction."""
        with self.db.transaction() as con:
            con.execute("INSERT INTO world(id, day, state, saved_at) VALUES(1, ?, ?, ?) ON CONFLICT(id) DO UPDATE "
                        "SET day=excluded.day, state=excluded.state, saved_at=excluded.saved_at",
                        (state["day"], json.dumps(state), now))
            for kind, rec in records:
                self._write(con, kind, rec)
            for inv in state["inventions"]:
                self._write(con, "invention", inv)
            for b in state["businesses"]:
                self._write(con, "business", b)
            for p in state["research"]:
                self._write(con, "research", p)
            people = state.get("people", {})
            for p in people.get("named", {}).values():
                self._write(con, "person", p)
            # people who died during the active project: a rollback must take back credit for its future end
            for d in ((people.get("collective") or {}).get("project") or {}).get("departed", []):
                self._write(con, "person", d["person"])

    @staticmethod
    def _write(con, kind: str, r: dict) -> None:
        if kind == "event":
            con.execute("INSERT OR IGNORE INTO events(id, day, kind, region, text, importance, ref) VALUES "
                        "(?, ?, ?, ?, ?, ?, ?)", (r["id"], r["day"], r["kind"], r["region"], r["text"],
                                                  r["importance"], r["ref"]))
        elif kind == "invention":
            con.execute("INSERT INTO inventions(id, day, name, category, sector, region, inventor, performance, "
                        "adoption, score, evidence, submitted_by, description, data) VALUES "
                        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                        "adoption=excluded.adoption, score=excluded.score, data=excluded.data",
                        (r["id"], r["day"], r["name"], r["category"], r["sector"], r["region"], r["inventor"],
                         r["performance"], r["adoption"], r["score"], r["evidence"], r["submitted_by"],
                         r["description"], json.dumps(r)))
        elif kind == "business":
            con.execute("INSERT INTO businesses(id, name, region, sector, founded, status, closed, revenue, data) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
                        "closed=excluded.closed, revenue=excluded.revenue, data=excluded.data",
                        (r["id"], r["name"], r["region"], r["sector"], r["founded"], r["status"], r["closed"],
                         r["revenue"], json.dumps(r)))
        elif kind == "research":
            con.execute("INSERT INTO research(id, field, aim, org, region, stage, status, ended, data) VALUES "
                        "(?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET stage=excluded.stage, "
                        "status=excluded.status, ended=excluded.ended, data=excluded.data",
                        (r["id"], r["field"], r["aim"], r["org"], r["region"], r["stage"], r["status"],
                         r["ended"], json.dumps(r)))
        elif kind == "knowledge":
            con.execute("INSERT OR IGNORE INTO knowledge(id, day, sector, process, level, gain, result, note, asked) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (r["id"], r["day"], r["sector"], r["process"],
                                                               r["level"], r["gain"], r["result"], r["note"],
                                                               int(r["asked"])))
        elif kind == "person":
            con.execute("INSERT INTO people(number, name, region, named_day, status, data) VALUES (?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(number) DO UPDATE SET status=excluded.status, data=excluded.data",
                        (r["number"], r["name"], r["region"], r["named_day"], r["status"], json.dumps(r)))
        elif kind == "collective":
            con.execute("INSERT OR REPLACE INTO collective_projects(id, name, category, started, finished, members, "
                        "performance, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (r["id"], r["name"], r["category"], r["started"], r["finished"], r["members"],
                         r["performance"], json.dumps(r)))
        else:
            raise ValueError(f"unknown record kind {kind}")

    def prune(self, day: int, active: list[str]) -> dict:
        """Thin old history so matter.db stays small while the world runs for centuries. Kept forever: the
        Manufacturing Knowledge Memory, each leaderboard category's best KEEP_BOARD, the player's submissions,
        anything a Real-World Acceleration project points at, and the live inventions."""
        recent, major = day - D.KEEP_HISTORY_DAYS, day - D.KEEP_MAJOR_DAYS
        if recent <= 0:
            return {}
        marks = ",".join("?" * len(active)) or "''"
        with self.db.transaction() as con:
            gone = {
                "events": con.execute("DELETE FROM events WHERE (day < ? AND importance < 3) OR day < ?",
                                      (recent, major)).rowcount,
                "inventions": con.execute(
                    f"DELETE FROM inventions WHERE day < ? AND submitted_by = '' AND id NOT IN ({marks}) "
                    "AND id NOT IN (SELECT source FROM acceleration) "
                    "AND id NOT IN (SELECT j.value FROM people, json_each(people.data, '$.inventions') AS j) "
                    "AND id NOT IN (SELECT json_extract(data, '$.named_for') FROM people) "
                    "AND id NOT IN (SELECT json_extract(data, '$.invention') FROM collective_projects) "
                    "AND id NOT IN (SELECT id FROM (SELECT id, "
                    "ROW_NUMBER() OVER (PARTITION BY category ORDER BY score DESC, day) AS place FROM inventions) "
                    "WHERE place <= ?)", (recent, *active, D.KEEP_BOARD)).rowcount,
                "research": con.execute("DELETE FROM research WHERE ended IS NOT NULL AND ended < ?",
                                        (recent,)).rowcount,
            }
        return gone

    def snapshot(self, state: dict, now: float, keep: int = 24) -> None:
        with self.db.transaction() as con:
            con.execute("INSERT OR REPLACE INTO snapshots(day, state, saved_at) VALUES (?, ?, ?)",
                        (state["day"], json.dumps(state), now))
            con.execute("DELETE FROM snapshots WHERE day NOT IN (SELECT day FROM snapshots ORDER BY day DESC "
                        "LIMIT ?)", (keep,))

    def snapshots(self) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT day, saved_at, checked FROM snapshots ORDER BY day")]

    def snapshot_state(self, day: int) -> Optional[dict]:
        row = self.db.query_one("SELECT state FROM snapshots WHERE day=?", (day,))
        return json.loads(row["state"]) if row else None

    def mark_snapshot(self, day: int, result: str) -> None:
        self.db.execute("UPDATE snapshots SET checked=? WHERE day=?", (result, day))

    def forget_after(self, day: int) -> None:
        """A rollback to `day`: what happened after it never happened."""
        with self.db.transaction() as con:
            for table, col in (("events", "day"), ("inventions", "day"), ("knowledge", "day"),
                               ("snapshots", "day")):
                con.execute(f"DELETE FROM {table} WHERE {col} > ?", (day,))
            con.execute("DELETE FROM businesses WHERE founded > ?", (day,))
            con.execute("DELETE FROM acceleration WHERE created_day > ?", (day,))
            con.execute("DELETE FROM people WHERE named_day > ?", (day,))  # the rewound world re-saves the rest
            con.execute("DELETE FROM collective_projects WHERE finished > ?", (day,))  # their sources are gone too
            con.execute("DELETE FROM research WHERE json_extract(data, '$.started') > ?", (day,))
            rewind(con, day)

    def reset(self) -> None:
        with self.db.transaction() as con:
            for table in ("world", "snapshots", "events", "inventions", "businesses", "research", "knowledge",
                          "acceleration", "entities", "connections", "entity_history", "people", "collective_projects"):
                con.execute(f"DELETE FROM {table}")
            con.execute("DELETE FROM settings WHERE key=?", (SEQ_KEY,))

    def backup(self, target: Path) -> Path:
        """A consistent copy of the whole save while the world keeps running (SQLite's online backup)."""
        return self.db.backup_to(Path(target))

    @staticmethod
    def check_backup(source: Path) -> dict:
        """Proves a backup file is a whole, readable Matter Compiler save before anything is replaced with it."""
        source = Path(source)
        if not source.is_file():
            raise ValidationError(f"no backup file at {source}")
        try:
            con = _read_only(source)
        except sqlite3.Error as exc:
            raise ValidationError(f"{source.name} can't be opened: {exc}") from exc
        try:
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValidationError(f"{source.name} is damaged (SQLite integrity check failed)")
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version > max(MIGRATIONS):
                raise ValidationError(f"{source.name} was saved by a newer Jarvis (save version {version})")
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if missing := sorted(_tables(version) - have):
                raise ValidationError(f"{source.name} is missing part of the save: {', '.join(missing)}")
            row = con.execute("SELECT day, state FROM world WHERE id=1").fetchone()
            state = json.loads(row[1]) if row else None
            if not isinstance(state, dict) or state.get("day") != row[0] \
                    or any(k not in state for k in STATE_KEYS) or not state["regions"]:
                raise ValidationError(f"{source.name} has no complete world in it")
            return {"day": row[0], "version": version}
        except (sqlite3.Error, ValueError) as exc:  # ValueError: the state isn't JSON
            raise ValidationError(f"{source.name} is not a Matter Compiler save: {exc}") from exc
        finally:
            con.close()

    def restore_from(self, source: Path) -> dict:
        """Replace this save with a checked backup in one step; older saves are brought up to date after."""
        info = self.check_backup(source)
        src = _read_only(Path(source))
        try:
            with self.db._lock:
                src.backup(self.db._conn)
                self.db._migrate()
        finally:
            src.close()
        return info

    def query(self, sql: str, args: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.db.query(sql, args)]
