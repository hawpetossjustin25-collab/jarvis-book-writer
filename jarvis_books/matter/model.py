"""The Matter Compiler's canonical world model: every region, site, building, bridge, road, machine, vehicle,
business and person is one entity with a stable id, a type, a schema version, a parent, explicit connections,
units in meters and radians, and a full edit history.

All changes go through `WorldModel.edit()`: the whole edit is validated first and written in one SQLite
transaction, so a half-made or invalid change never reaches the save. History rows let a rollback rewind the
model to any earlier game day together with the rest of the world."""
from __future__ import annotations

import json
import math
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.matter.units import to_base

SCHEMA_VERSION = 1
MAX_DEPTH = 64  # parent chains deeper than this are treated as a loop


@dataclass(frozen=True)
class Kind:
    prefix: str
    parents: tuple[str, ...]  # allowed parent types; empty means a top-level entity
    spatial: bool  # has a position, rotation and size


TYPES: dict[str, Kind] = {
    "region": Kind("reg", (), False),
    "site": Kind("sit", ("region",), True),
    "building": Kind("bld", ("site", "region"), True),
    "bridge": Kind("brg", ("site", "region"), True),
    "road": Kind("rd", ("site", "region"), True),
    "machine": Kind("mac", ("building", "site"), True),
    "vehicle": Kind("veh", ("site", "region"), True),
    "business": Kind("biz", ("region",), False),
    "person": Kind("per", ("region",), False),
    "component": Kind("cmp", ("building", "bridge"), True),  # a column, beam, wall, deck... in the structure's frame
}
# connection kind -> (types it may start from, types it may end at)
CONNECTIONS: dict[str, tuple[frozenset, frozenset]] = {
    "road_link": (frozenset({"road", "bridge"}), frozenset({"road", "bridge", "site", "building"})),
    "supplies": (frozenset({"business", "machine"}), frozenset({"business", "machine"})),
    "powers": (frozenset({"machine", "building"}), frozenset({"machine", "building"})),
    "occupies": (frozenset({"business"}), frozenset({"building"})),
    "operates": (frozenset({"business"}), frozenset({"machine", "vehicle"})),
    "lives_in": (frozenset({"person"}), frozenset({"building"})),
    "works_at": (frozenset({"person"}), frozenset({"business"})),
    "related_to": (frozenset({"person"}), frozenset({"person"})),
    "supports": (frozenset({"component"}), frozenset({"component"})),  # the second rests on the first
    "hosts": (frozenset({"component"}), frozenset({"component"})),  # a wall and the door or window in it
}
ORIGIN = ("0 m", "0 m", "0 m")
LEVEL = ("0 rad", "0 rad", "0 rad")

MODEL_SQL = """
    CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT NOT NULL, schema INTEGER NOT NULL, parent TEXT,
                           name TEXT NOT NULL, version INTEGER NOT NULL, created_day INTEGER NOT NULL,
                           modified_day INTEGER NOT NULL, data TEXT NOT NULL);
    CREATE INDEX idx_entities_parent ON entities(parent);
    CREATE INDEX idx_entities_type ON entities(type, name);
    CREATE TABLE connections (a TEXT NOT NULL, kind TEXT NOT NULL, b TEXT NOT NULL, day INTEGER NOT NULL,
                              PRIMARY KEY (a, kind, b));
    CREATE INDEX idx_connections_b ON connections(b);
    CREATE TABLE entity_history (seq INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER NOT NULL, actor TEXT NOT NULL,
                                 op TEXT NOT NULL, ref TEXT NOT NULL, version INTEGER NOT NULL, before TEXT,
                                 after TEXT);
    CREATE INDEX idx_history_ref ON entity_history(ref, seq);
    CREATE INDEX idx_history_day ON entity_history(day);
"""
SEQ_KEY = "entity_seq"


def _vec(values, dim: str, what: str) -> list[float]:
    if isinstance(values, (str, bytes)) or len(values) != 3:
        raise ValidationError(f"{what} needs 3 values with units, like ('12 ft', '0 m', '3 m')")
    return [to_base(v, dim) for v in values]


def _row(r) -> dict:
    d = json.loads(r["data"])
    return {"id": r["id"], "type": r["type"], "schema": r["schema"], "parent": r["parent"], "name": r["name"],
            "version": r["version"], "created_day": r["created_day"], "modified_day": r["modified_day"], **d}


def _data(e: dict) -> str:
    return json.dumps({k: e[k] for k in ("position", "rotation", "size", "materials", "attrs", "state")})


def _ref(a: str, kind: str, b: str) -> str:
    return f"{a}|{kind}|{b}"


def describe(e: dict) -> dict:
    """An entity as Jarvis and the tab show it, with the units written out."""
    out = {k: e[k] for k in ("id", "type", "name", "parent", "version", "created_day", "modified_day",
                             "materials", "attrs", "state")}
    if e["position"] is not None:
        out.update(position_m=e["position"], rotation_rad=e["rotation"], size_m=e["size"])
    return out


class Edit:
    """One all-or-nothing change to the model. Reads see this edit's own changes first."""

    def __init__(self, model: "WorldModel", day: int, actor: str, seq: int):
        self.model, self.day, self.actor, self.seq = model, day, actor, seq
        self.changed: dict[str, Optional[dict]] = {}  # id -> final entity, or None when deleted
        self.linked: set[tuple[str, str, str]] = set()
        self.unlinked: set[tuple[str, str, str]] = set()

    # ---- reading through the edit ------------------------------------------------------------------
    def get(self, eid: str) -> Optional[dict]:
        if eid in self.changed:
            return self.changed[eid]
        return self.model.get(eid)

    def _need(self, eid: str) -> dict:
        e = self.get(eid)
        if e is None:
            raise NotFound(f"no entity {eid!r}")
        return e

    # ---- changes ---------------------------------------------------------------------------------------
    def create(self, type: str, name: str, parent: Optional[str] = None, position=None, rotation=None,
               size=None, materials: Optional[list[str]] = None, attrs: Optional[dict] = None,
               state: str = "active") -> str:
        if type not in TYPES:
            raise ValidationError(f"entity types: {', '.join(TYPES)}")
        kind = TYPES[type]
        self.seq += 1
        eid = f"{kind.prefix}-{self.seq:06d}"
        e = {"id": eid, "type": type, "schema": SCHEMA_VERSION, "parent": parent, "name": str(name).strip(),
             "version": 0, "created_day": self.day, "modified_day": self.day, "materials": list(materials or []),
             "attrs": dict(attrs or {}), "state": state, "position": None, "rotation": None, "size": None}
        if kind.spatial:
            if size is None:
                raise ValidationError(f"a {type} needs a size with units, like ('10 m', '8 m', '3 m')")
            e["position"] = _vec(position or ORIGIN, "length", "position")
            e["rotation"] = _vec(rotation or LEVEL, "angle", "rotation")
            e["size"] = _vec(size, "length", "size")
        elif position is not None or size is not None or rotation is not None:
            raise ValidationError(f"a {type} has no position or size")
        self.changed[eid] = e
        return eid

    def update(self, eid: str, *, name: Optional[str] = None, parent: Optional[str] = None, position=None,
               rotation=None, size=None, materials: Optional[list[str]] = None, attrs: Optional[dict] = None,
               state: Optional[str] = None) -> None:
        e = dict(self._need(eid))
        spatial = TYPES[e["type"]].spatial
        if not spatial and (position is not None or rotation is not None or size is not None):
            raise ValidationError(f"a {e['type']} has no position or size")
        if name is not None:
            e["name"] = str(name).strip()
        if parent is not None:
            e["parent"] = parent
        if position is not None:
            e["position"] = _vec(position, "length", "position")
        if rotation is not None:
            e["rotation"] = _vec(rotation, "angle", "rotation")
        if size is not None:
            e["size"] = _vec(size, "length", "size")
        if materials is not None:
            e["materials"] = list(materials)
        if attrs is not None:
            e["attrs"] = {**e["attrs"], **attrs}
        if state is not None:
            e["state"] = state
        e["modified_day"] = self.day
        self.changed[eid] = e

    def delete(self, eid: str) -> None:
        self._need(eid)
        self.changed[eid] = None
        for a, kind, b in self.model.links(eid) + [x for x in self.linked if eid in (x[0], x[2])]:
            self.disconnect(a, kind, b)

    def connect(self, a: str, kind: str, b: str) -> None:
        key = (a, kind, b)
        self.unlinked.discard(key)
        if not self.model.has_link(key):
            self.linked.add(key)

    def disconnect(self, a: str, kind: str, b: str) -> None:
        key = (a, kind, b)
        self.linked.discard(key)
        if self.model.has_link(key):
            self.unlinked.add(key)

    # ---- validation ------------------------------------------------------------------------------------
    def problems(self) -> list[str]:
        out = []
        for eid, e in self.changed.items():
            if e is None:
                kids = {c for c in self.model.children_ids(eid) if c not in self.changed}
                kids |= {k for k, x in self.changed.items() if x is not None and x["parent"] == eid}
                if kids:
                    out.append(f"{eid} still has {len(kids)} part(s) inside it, e.g. {sorted(kids)[0]}")
                continue
            out += entity_problems(e, self.get)
        for a, kind, b in self.linked:
            out += link_problems(a, kind, b, self.get)
        return out


def entity_problems(e: dict, get) -> list[str]:
    eid, kind = e["id"], TYPES.get(e["type"])
    if kind is None:
        return [f"{eid} has unknown type {e['type']!r}"]
    out = []
    if e["schema"] > SCHEMA_VERSION:
        out.append(f"{eid} uses schema {e['schema']}, newer than this Jarvis ({SCHEMA_VERSION})")
    if not e["name"]:
        out.append(f"{eid} has no name")
    if kind.parents and e["parent"] is None:
        out.append(f"{eid} ({e['type']}) must be inside a {' or '.join(kind.parents)}")
    if e["parent"] is not None:
        p = get(e["parent"])
        if p is None:
            out.append(f"{eid}'s parent {e['parent']} doesn't exist")
        elif p["type"] not in kind.parents:
            out.append(f"a {e['type']} can't be inside a {p['type']} ({e['parent']})")
        else:
            seen, cur = {eid}, p
            for _ in range(MAX_DEPTH):
                if cur is None or cur["parent"] is None:
                    break
                if cur["id"] in seen:
                    out.append(f"{eid} is inside itself through {cur['id']}")
                    break
                seen.add(cur["id"])
                cur = get(cur["parent"])
            else:
                out.append(f"{eid}'s parent chain is deeper than {MAX_DEPTH}")
    if kind.spatial:
        vecs = (e["position"], e["rotation"], e["size"])
        if any(v is None or len(v) != 3 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)
               for v in vecs):
            out.append(f"{eid} has a missing or non-finite position, rotation or size")
        elif min(e["size"]) <= 0:
            out.append(f"{eid} has a size of zero or less: {e['size']} m")
    return out


def link_problems(a: str, kind: str, b: str, get) -> list[str]:
    if kind not in CONNECTIONS:
        return [f"connection kinds: {', '.join(CONNECTIONS)}"]
    if a == b:
        return [f"{a} can't connect to itself"]
    ea, eb = get(a), get(b)
    if ea is None or eb is None:
        return [f"{_ref(a, kind, b)} connects something that doesn't exist"]
    starts, ends = CONNECTIONS[kind]
    if ea["type"] not in starts or eb["type"] not in ends:
        return [f"a {ea['type']} can't {kind.replace('_', ' ')} a {eb['type']} ({a} -> {b})"]
    return []


class WorldModel:
    def __init__(self, db):
        self.db = db
        self.lock = threading.RLock()

    # ---- reads -----------------------------------------------------------------------------------------
    def get(self, eid: str) -> Optional[dict]:
        r = self.db.query_one("SELECT * FROM entities WHERE id=?", (eid,))
        return _row(r) if r else None

    def find(self, type: str = "", name: str = "", parent: str = "", limit: int = 50) -> list[dict]:
        sql, args = "SELECT * FROM entities WHERE 1=1", []
        for col, val in (("type", type), ("parent", parent)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        if name:
            sql += " AND name LIKE ? ESCAPE '\\'"
            args.append("%" + name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        sql += " ORDER BY id LIMIT ?"
        return [_row(r) for r in self.db.query(sql, (*args, max(1, int(limit))))]

    def children_ids(self, eid: str) -> list[str]:
        return [r["id"] for r in self.db.query("SELECT id FROM entities WHERE parent=?", (eid,))]

    def links(self, eid: str) -> list[tuple[str, str, str]]:
        return [(r["a"], r["kind"], r["b"]) for r in
                self.db.query("SELECT a, kind, b FROM connections WHERE a=? OR b=? ORDER BY a, kind, b",
                              (eid, eid))]

    def has_link(self, key: tuple[str, str, str]) -> bool:
        return self.db.query_one("SELECT 1 FROM connections WHERE a=? AND kind=? AND b=?", key) is not None

    def history(self, eid: str, limit: int = 20) -> list[dict]:
        rows = self.db.query("SELECT seq, day, actor, op, ref, version FROM entity_history WHERE ref=? OR ref "
                             "LIKE ? OR ref LIKE ? ORDER BY seq DESC LIMIT ?",
                             (eid, f"{eid}|%", f"%|{eid}", max(1, int(limit))))
        return [dict(r) for r in rows]

    def counts(self) -> dict:
        rows = self.db.query("SELECT type, COUNT(*) AS n FROM entities GROUP BY type")
        n = self.db.query_one("SELECT COUNT(*) AS n FROM connections")["n"]
        return {"entities": {r["type"]: r["n"] for r in rows}, "connections": n}

    def lookup(self, key: str) -> dict:
        """An entity by id, or the first whose name matches, with its parts, connections and recent history."""
        key = key.strip()
        e = self.get(key) or next(iter(self.find(name=key, limit=1)), None)
        if e is None:
            raise NotFound(f"nothing in the world model called {key!r}")
        kids = self.children_ids(e["id"])
        return {**describe(e), "parts": len(kids), "first_parts": kids[:20],
                "connections": [{"from": a, "kind": k, "to": b} for a, k, b in self.links(e["id"])],
                "history": self.history(e["id"], 10)}

    # ---- writes ----------------------------------------------------------------------------------------
    @contextmanager
    def edit(self, day: int, actor: str) -> Iterator[Edit]:
        """with model.edit(day, 'jarvis') as ed: ... Everything in the block is checked, then saved together;
        any problem raises ValidationError and nothing is saved."""
        with self.lock:
            row = self.db.query_one("SELECT value FROM settings WHERE key=?", (SEQ_KEY,))
            ed = Edit(self, int(day), str(actor), int(row["value"]) if row else 0)
            yield ed
            bad = ed.problems()
            if bad:
                raise ValidationError("the world model change was not saved: " + "; ".join(bad[:10]))
            self._commit(ed)

    def _commit(self, ed: Edit) -> None:
        def log(con, op, ref, version, before, after):
            con.execute("INSERT INTO entity_history(day, actor, op, ref, version, before, after) VALUES "
                        "(?, ?, ?, ?, ?, ?, ?)", (ed.day, ed.actor, op, ref, version,
                                                  None if before is None else json.dumps(before),
                                                  None if after is None else json.dumps(after)))

        with self.db.transaction() as con:
            for a, kind, b in sorted(ed.unlinked):
                was = con.execute("SELECT day FROM connections WHERE a=? AND kind=? AND b=?", (a, kind, b)).fetchone()
                con.execute("DELETE FROM connections WHERE a=? AND kind=? AND b=?", (a, kind, b))
                log(con, "disconnect", _ref(a, kind, b), 0, {"day": was["day"] if was else ed.day}, None)
            for eid, e in ed.changed.items():
                old = self.get(eid)
                if e is None:
                    if old is not None:
                        con.execute("DELETE FROM entities WHERE id=?", (eid,))
                        log(con, "delete", eid, old["version"] + 1, old, None)
                    continue
                e = {**e, "version": (old["version"] if old else 0) + 1}
                con.execute("INSERT OR REPLACE INTO entities(id, type, schema, parent, name, version, created_day, "
                            "modified_day, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (eid, e["type"], e["schema"], e["parent"], e["name"], e["version"], e["created_day"],
                             e["modified_day"], _data(e)))
                log(con, "update" if old else "create", eid, e["version"], old, e)
            for a, kind, b in sorted(ed.linked):
                con.execute("INSERT INTO connections(a, kind, b, day) VALUES (?, ?, ?, ?)", (a, kind, b, ed.day))
                log(con, "connect", _ref(a, kind, b), 0, None, {"day": ed.day})
            con.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                        "value=excluded.value", (SEQ_KEY, str(ed.seq)))

    # ---- integrity -------------------------------------------------------------------------------------
    def audit(self) -> list[str]:
        """Every problem in the saved model: broken parents, loops, bad connections, bad sizes, schemas newer
        than this program, and history that doesn't match the entity's version."""
        ents = {r["id"]: _row(r) for r in self.db.query("SELECT * FROM entities")}
        out = []
        for e in ents.values():
            out += entity_problems(e, ents.get)
        for r in self.db.query("SELECT a, kind, b FROM connections"):
            out += link_problems(r["a"], r["kind"], r["b"], ents.get)
        last = {r["ref"]: r["version"] for r in self.db.query(
            "SELECT ref, version FROM entity_history WHERE op IN ('create', 'update', 'delete') AND seq IN "
            "(SELECT MAX(seq) FROM entity_history WHERE op IN ('create', 'update', 'delete') GROUP BY ref)")}
        for eid, e in ents.items():
            if last.get(eid) != e["version"]:
                out.append(f"{eid} is at version {e['version']} but its history ends at {last.get(eid)}")
        return out


def rewind(con, day: int) -> int:
    """Undo, newest first, every model change made after `day` (part of a world rollback's transaction).
    Ids are never handed out again, so an old id can't come back meaning something else."""
    rows = con.execute("SELECT * FROM entity_history WHERE day > ? ORDER BY seq DESC", (day,)).fetchall()
    for r in rows:
        before: Any = json.loads(r["before"]) if r["before"] else None
        if r["op"] in ("create", "update", "delete"):
            if before is None:
                con.execute("DELETE FROM entities WHERE id=?", (r["ref"],))
            else:
                con.execute("INSERT OR REPLACE INTO entities(id, type, schema, parent, name, version, created_day, "
                            "modified_day, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (before["id"], before["type"], before["schema"], before["parent"], before["name"],
                             before["version"], before["created_day"], before["modified_day"], _data(before)))
        else:
            a, kind, b = r["ref"].split("|")
            if r["op"] == "connect":
                con.execute("DELETE FROM connections WHERE a=? AND kind=? AND b=?", (a, kind, b))
            else:
                con.execute("INSERT OR IGNORE INTO connections(a, kind, b, day) VALUES (?, ?, ?, ?)",
                            (a, kind, b, before["day"]))
    con.execute("DELETE FROM entity_history WHERE day > ?", (day,))
    return len(rows)
