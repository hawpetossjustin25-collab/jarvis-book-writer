"""The parts brain: every piece of code Jarvis took from a GitHub project, with where it came from (repo and exact
commit), its licence and credit notice, what it does, and its files, kept under <home>/parts/store/<id>/."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
    repo TEXT PRIMARY KEY, description TEXT, stars INTEGER, license TEXT, language TEXT, updated TEXT,
    topics TEXT, archived INTEGER, score REAL, reasons TEXT, need TEXT, found_at REAL, status TEXT
);
CREATE TABLE IF NOT EXISTS parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, repo TEXT, commit_sha TEXT, license TEXT,
    summary TEXT, tags TEXT, files TEXT, bytes INTEGER, sha256 TEXT, added_at REAL, used INTEGER DEFAULT 0
);
"""
STATUSES = ("new", "shown", "taken", "skipped")
WORD = re.compile(r"[a-z0-9][a-z0-9+#_.-]*")


def words(text: str) -> set[str]:
    return set(WORD.findall((text or "").lower()))


class PartsCatalog:
    def __init__(self, home: Path):
        self.root = Path(home) / "parts"
        self.store = self.root / "store"
        self.store.mkdir(parents=True, exist_ok=True)
        for half in self.store.glob(".new-*"):  # a copy that was cut off when Jarvis closed
            shutil.rmtree(half, ignore_errors=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.root / "parts.db"), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- projects the scout found
    def save_candidate(self, c: dict) -> None:
        """Adds a found project, keeping its best score and the author's decision about it."""
        with self._lock, self._db:
            old = self._db.execute("SELECT score, status FROM candidates WHERE repo = ?", (c["repo"],)).fetchone()
            if old is not None and old["score"] >= c["score"]:
                return
            self._db.execute(
                "INSERT OR REPLACE INTO candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c["repo"], c.get("description") or "", int(c.get("stars") or 0), c.get("license") or "",
                 c.get("language") or "", c.get("updated") or "", json.dumps(c.get("topics") or []),
                 int(bool(c.get("archived"))), float(c["score"]), json.dumps(c.get("reasons") or []),
                 c.get("need") or "", time.time(), old["status"] if old is not None else "new"))

    def candidates(self, limit: int = 10, statuses: Iterable[str] = ("new", "shown")) -> list[dict]:
        statuses = tuple(statuses)
        q = ",".join("?" * len(statuses))
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM candidates WHERE status IN ({q}) ORDER BY score DESC, stars DESC "
                                    "LIMIT ?", (*statuses, limit)).fetchall()
        return [self._candidate(r) for r in rows]

    def candidate(self, repo: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM candidates WHERE lower(repo) = lower(?)", (repo,)).fetchone()
        return self._candidate(r) if r else None

    def set_status(self, repo: str, status: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"status is one of {', '.join(STATUSES)}")
        with self._lock, self._db:
            self._db.execute("UPDATE candidates SET status = ? WHERE lower(repo) = lower(?)", (status, repo))

    @staticmethod
    def _candidate(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["topics"], d["reasons"], d["archived"] = json.loads(d["topics"]), json.loads(d["reasons"]), bool(d["archived"])
        return d

    # ---- parts taken from them
    def add_part(self, name: str, repo: str, commit: str, license: str, summary: str, tags: list[str],
                 source: Path, files: list[str]) -> dict:
        """Copies `files` (relative to `source`) into the store and records the part."""
        name = (name or "").strip()
        if not re.fullmatch(r"[\w .-]{2,80}", name):
            raise ValueError("a part's name is 2-80 letters, digits, spaces, '.', '-' or '_'")
        if self.get(name) is not None:
            raise ValueError(f"there's already a part called '{name}'")
        # Copy first, then record the part and move its files into place in one transaction, so a part is
        # either fully in the catalog or not at all, even if Jarvis closes in the middle.
        tmp = self.store / f".new-{uuid.uuid4().hex[:12]}"
        sha, total = hashlib.sha256(), 0
        try:
            for rel in sorted(files):
                src = Path(source) / rel
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, tmp / rel)
                data = (tmp / rel).read_bytes()
                sha.update(rel.encode() + b"\0" + data)
                total += len(data)
            tmp.mkdir(parents=True, exist_ok=True)
            with self._lock, self._db:
                cur = self._db.execute(
                    "INSERT INTO parts (name, repo, commit_sha, license, summary, tags, files, bytes, sha256, "
                    "added_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (name, repo, commit, license, summary or "", json.dumps(sorted(set(tags or []))),
                     json.dumps(sorted(files)), total, sha.hexdigest(), time.time()))
                part_id = cur.lastrowid
                dest = self.store / str(part_id)
                shutil.rmtree(dest, ignore_errors=True)
                os.replace(tmp, dest)
        except sqlite3.IntegrityError:
            raise ValueError(f"there's already a part called '{name}'") from None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return self.get(part_id)

    def get(self, part) -> Optional[dict]:
        with self._lock:
            r = None
            if not isinstance(part, int):  # a name always wins, so a part called "02" is never mistaken for id 2
                r = self._db.execute("SELECT * FROM parts WHERE lower(name) = lower(?)", (str(part).strip(),)).fetchone()
            if r is None and (isinstance(part, int) or str(part).strip().isdigit()):
                r = self._db.execute("SELECT * FROM parts WHERE id = ?", (int(part),)).fetchone()
        return self._part(r) if r else None

    def need(self, part) -> dict:
        p = self.get(part)
        if p is None:
            raise ValueError(f"no part called {part!r} in the catalog")
        return p

    def parts(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM parts ORDER BY used DESC, added_at DESC").fetchall()
        return [self._part(r) for r in rows]

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Parts whose name, summary, tags, files or source project share the most words with the query."""
        want = words(query)
        scored = []
        for p in self.parts():
            have = words(" ".join([p["name"], p["summary"], " ".join(p["tags"]), " ".join(p["files"]), p["repo"]]))
            hits = len(want & have) + sum(0.5 for w in want for h in have if w != h and len(w) > 3 and w in h)
            if hits or not want:
                scored.append((hits, p))
        scored.sort(key=lambda t: (-t[0], -t[1]["used"]))
        return [p for _, p in scored[:limit]]

    def read(self, part, max_chars: int = 20000) -> dict:
        p = self.need(part)
        out, left = {}, max_chars
        for rel in p["files"]:
            if left <= 0:
                break
            text = (self.store / str(p["id"]) / rel).read_text(encoding="utf-8", errors="replace")
            out[rel] = text[:left]
            left -= len(out[rel])
        return {**p, "texts": out, "more": left <= 0}

    def mark_used(self, part) -> None:
        p = self.need(part)
        with self._lock, self._db:
            self._db.execute("UPDATE parts SET used = used + 1 WHERE id = ?", (p["id"],))

    def remove(self, part) -> dict:
        p = self.need(part)
        shutil.rmtree(self.store / str(p["id"]), ignore_errors=True)
        with self._lock, self._db:
            self._db.execute("DELETE FROM parts WHERE id = ?", (p["id"],))
        return {"removed": p["name"]}

    def path(self, part) -> Path:
        return self.store / str(self.need(part)["id"])

    def stats(self) -> dict:
        parts = self.parts()
        return {"parts": len(parts), "bytes": sum(p["bytes"] for p in parts),
                "projects_waiting": len(self.candidates(1000))}

    @staticmethod
    def _part(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["tags"], d["files"] = json.loads(d["tags"]), json.loads(d["files"])
        return d
