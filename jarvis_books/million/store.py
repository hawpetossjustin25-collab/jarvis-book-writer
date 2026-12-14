"""million.db: the ways to $1 million found on the web, the sourced cases behind them, the business plans (8 for each
of the 3 money tiers), what each plan bought and sold, and every dollar of practice money moving between them."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.errors import NotFound
from jarvis_books.storage.db import Database

MIGRATIONS = {1: """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE ways (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '',
        countries TEXT NOT NULL DEFAULT '[]',
        start_cost_cents INTEGER NOT NULL DEFAULT 0,
        needs TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'candidate',
        blocked_why TEXT NOT NULL DEFAULT '',
        cases INTEGER NOT NULL DEFAULT 0,
        checks INTEGER NOT NULL DEFAULT 0,
        checked_at REAL,
        owner INTEGER NOT NULL DEFAULT 0,
        states TEXT NOT NULL DEFAULT '[]',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE TABLE evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        way_id INTEGER NOT NULL REFERENCES ways(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        who TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '',
        amount_cents INTEGER NOT NULL DEFAULT 0,
        reached_million INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL,
        added_at REAL NOT NULL,
        UNIQUE (way_id, kind, url, who)
    );
    CREATE INDEX idx_evidence_way ON evidence(way_id);
    CREATE TABLE plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run INTEGER NOT NULL,
        slot INTEGER NOT NULL,
        way_id INTEGER REFERENCES ways(id) ON DELETE SET NULL,
        title TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        steps TEXT NOT NULL DEFAULT '[]',
        risks TEXT NOT NULL DEFAULT '[]',
        buy_search TEXT NOT NULL DEFAULT '',
        sell_search TEXT NOT NULL DEFAULT '',
        monthly_target_cents INTEGER NOT NULL DEFAULT 0,
        proven INTEGER NOT NULL DEFAULT 0,
        states TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active',
        started_at REAL NOT NULL,
        last_worked REAL,
        last_trade REAL,
        retired_at REAL,
        retired_why TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_plans_run ON plans(run, status, slot);
    CREATE TABLE holdings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
        item TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        unit_cents INTEGER NOT NULL,
        costs_cents INTEGER NOT NULL DEFAULT 0,
        costs TEXT NOT NULL DEFAULT '[]',
        buy_url TEXT NOT NULL,
        bought_at REAL NOT NULL,
        ready_at REAL NOT NULL,
        sold_at REAL,
        sale_cents INTEGER,
        sale_costs_cents INTEGER,
        sale_costs TEXT NOT NULL DEFAULT '[]',
        sell_url TEXT NOT NULL DEFAULT '',
        payout_at REAL,
        paid INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_holdings_plan ON holdings(plan_id);
    CREATE TABLE ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run INTEGER NOT NULL,
        at REAL NOT NULL,
        kind TEXT NOT NULL,
        plan_id INTEGER REFERENCES plans(id) ON DELETE SET NULL,
        cents INTEGER NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_ledger_run ON ledger(run, plan_id);
    CREATE TABLE goods (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'ship',
        status TEXT NOT NULL DEFAULT 'waiting',
        country TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        quantity INTEGER NOT NULL DEFAULT 1,
        buy_cents INTEGER NOT NULL DEFAULT 0,
        buy_url TEXT NOT NULL DEFAULT '',
        sell_cents INTEGER NOT NULL DEFAULT 0,
        sell_url TEXT NOT NULL DEFAULT '',
        costs_cents INTEGER NOT NULL DEFAULT 0,
        costs TEXT NOT NULL DEFAULT '[]',
        profit_cents INTEGER NOT NULL DEFAULT 0,
        margin REAL NOT NULL DEFAULT 0,
        needs TEXT NOT NULL DEFAULT '[]',
        states TEXT NOT NULL DEFAULT '[]',
        note TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        checks INTEGER NOT NULL DEFAULT 0,
        checked_at REAL,
        created_at REAL NOT NULL,
        UNIQUE(name, mode)
    );
    CREATE TABLE rounds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at REAL NOT NULL,
        kind TEXT NOT NULL,
        plan_id INTEGER,
        ok INTEGER NOT NULL,
        summary TEXT NOT NULL
    );
""", 2: """
    ALTER TABLE ledger ADD COLUMN tier INTEGER NOT NULL DEFAULT 1;
    UPDATE ledger SET tier=2 WHERE kind='grant2';
    UPDATE ledger SET tier=3 WHERE kind='grant3';
    UPDATE ledger SET tier=COALESCE((SELECT (p.slot - 1) / 8 + 1 FROM plans p WHERE p.id=ledger.plan_id), 1)
        WHERE plan_id IS NOT NULL;
    CREATE INDEX idx_ledger_tier ON ledger(run, tier);
"""}

WAY_STATUSES = ("candidate", "proven", "blocked")
SLOTS = 8  # plans in each tier
TIERS = (1, 2, 3)  # each tier's money goes only to its own 8 plans: slots 1-8, 9-16 and 17-24


def tier_of(slot: int) -> int:
    return (int(slot) - 1) // SLOTS + 1


def tier_slots(tier: int) -> range:
    return range((tier - 1) * SLOTS + 1, tier * SLOTS + 1)


class MillionStore:
    def __init__(self, home: Path | str, clock: Callable[[], float] = time.time):
        self.db = Database(Path(home) / "million.db", migrations=MIGRATIONS)
        self.clock = clock

    def close(self) -> None:
        self.db.close()

    def round_count(self) -> int:
        """Rounds done so far, all runs: how much work this copy holds (cloud sync compares it)."""
        return int(self.db.query_one("SELECT COUNT(*) FROM rounds")[0])

    # ---- meta --------------------------------------------------------------------------
    def get(self, key: str, default=None):
        row = self.db.query_one("SELECT value FROM meta WHERE key=?", (key,))
        return default if row is None else json.loads(row["value"])

    def put(self, key: str, value) -> None:
        self.db.execute("INSERT INTO meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))

    # ---- ways and their evidence ---------------------------------------------------------
    @staticmethod
    def _way(r) -> dict:
        d = dict(r)
        d["countries"], d["needs"] = json.loads(d["countries"]), json.loads(d["needs"])
        d["states"] = json.loads(d["states"])
        return d

    def ways(self, statuses: tuple[str, ...] = WAY_STATUSES) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return [self._way(r) for r in self.db.query(
            f"SELECT * FROM ways WHERE status IN ({marks}) ORDER BY owner DESC, cases DESC, start_cost_cents, id",
            statuses)]

    def way(self, way_id: int) -> dict:
        r = self.db.query_one("SELECT * FROM ways WHERE id=?", (way_id,))
        if r is None:
            raise NotFound(f"no way {way_id}")
        return self._way(r)

    def add_way(self, name: str, summary: str, category: str, countries: list[str], start_cost_cents: int,
                needs: list[str], status: str = "candidate", blocked_why: str = "", owner: bool = False) -> dict:
        now = self.clock()
        wid = self.db.execute(
            "INSERT INTO ways (name, summary, category, countries, start_cost_cents, needs, status, blocked_why, "
            "owner, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (name, summary, category, json.dumps(countries), int(start_cost_cents), json.dumps(needs), status,
             blocked_why, int(bool(owner)), now, now)).lastrowid
        return self.way(wid)

    def update_way(self, way_id: int, **fields) -> dict:
        for key in ("countries", "needs", "states"):
            if key in fields:
                fields[key] = json.dumps(fields[key])
        fields["updated_at"] = self.clock()
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE ways SET {sets} WHERE id=?", (*fields.values(), way_id))
        return self.way(way_id)

    def add_evidence(self, way_id: int, kind: str, url: str, title: str = "", who: str = "", detail: str = "",
                     amount_cents: int = 0, reached_million: bool = False) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO evidence (way_id, kind, who, detail, amount_cents, reached_million, title, url, "
            "added_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (way_id, kind, who, detail, int(amount_cents), int(bool(reached_million)), title, url, self.clock()))
        return cur.rowcount > 0

    def evidence(self, way_id: int, kind: Optional[str] = None) -> list[dict]:
        sql, args = "SELECT * FROM evidence WHERE way_id=?", [way_id]
        if kind:
            sql, args = sql + " AND kind=?", args + [kind]
        return [dict(r) for r in self.db.query(sql + " ORDER BY id", args)]

    # ---- plans -------------------------------------------------------------------------
    @staticmethod
    def _plan(r) -> dict:
        d = dict(r)
        d["steps"], d["risks"], d["states"] = json.loads(d["steps"]), json.loads(d["risks"]), json.loads(d["states"])
        return d

    def plans(self, run: int, status: Optional[str] = "active", tier: Optional[int] = None) -> list[dict]:
        sql, args = "SELECT * FROM plans WHERE run=?", [run]
        if status:
            sql, args = sql + " AND status=?", args + [status]
        if tier is not None:
            slots = tier_slots(tier)
            sql, args = sql + " AND slot BETWEEN ? AND ?", args + [slots[0], slots[-1]]
        return [self._plan(r) for r in self.db.query(sql + " ORDER BY slot, id", args)]

    def plan(self, plan_id: int) -> dict:
        r = self.db.query_one("SELECT * FROM plans WHERE id=?", (plan_id,))
        if r is None:
            raise NotFound(f"no plan {plan_id}")
        return self._plan(r)

    def add_plan(self, run: int, slot: int, way_id: Optional[int], title: str, summary: str, steps: list[str],
                 risks: list[str], buy_search: str, sell_search: str, monthly_target_cents: int,
                 proven: bool, states: Optional[list[dict]] = None) -> dict:
        pid = self.db.execute(
            "INSERT INTO plans (run, slot, way_id, title, summary, steps, risks, buy_search, sell_search, "
            "monthly_target_cents, proven, states, started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run, slot, way_id, title, summary, json.dumps(steps), json.dumps(risks), buy_search, sell_search,
             int(monthly_target_cents), int(bool(proven)), json.dumps(states or []), self.clock())).lastrowid
        return self.plan(pid)

    def touch_plan(self, plan_id: int, traded: bool = False) -> None:
        now = self.clock()
        self.db.execute("UPDATE plans SET last_worked=?" + (", last_trade=?" if traded else "") + " WHERE id=?",
                        (now, now, plan_id) if traded else (now, plan_id))

    def retire_plan(self, plan_id: int, why: str) -> None:
        self.db.execute("UPDATE plans SET status='retired', retired_at=?, retired_why=? WHERE id=?",
                        (self.clock(), why, plan_id))

    # ---- holdings ----------------------------------------------------------------------
    @staticmethod
    def _holding(r) -> dict:
        d = dict(r)
        d["costs"], d["sale_costs"] = json.loads(d["costs"]), json.loads(d["sale_costs"])
        return d

    def holdings(self, plan_id: int, open_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM holdings WHERE plan_id=?" + (" AND sold_at IS NULL" if open_only else "")
        return [self._holding(r) for r in self.db.query(sql + " ORDER BY id", (plan_id,))]

    def holding(self, holding_id: int) -> dict:
        r = self.db.query_one("SELECT * FROM holdings WHERE id=?", (holding_id,))
        if r is None:
            raise NotFound(f"no holding {holding_id}")
        return self._holding(r)

    def unpaid_due(self, run: int, now: float) -> list[dict]:
        return [self._holding(r) for r in self.db.query(
            "SELECT h.* FROM holdings h JOIN plans p ON p.id=h.plan_id WHERE p.run=? AND h.sold_at IS NOT NULL "
            "AND h.paid=0 AND h.payout_at<=? ORDER BY h.id", (run, now))]

    # ---- money -------------------------------------------------------------------------
    def entries(self, run: int, plan_id: Optional[int] = None, limit: int = 50) -> list[dict]:
        sql, args = "SELECT * FROM ledger WHERE run=?", [run]
        if plan_id is not None:
            sql, args = sql + " AND plan_id=?", args + [plan_id]
        return [dict(r) for r in self.db.query(sql + " ORDER BY id DESC LIMIT ?", args + [int(limit)])]

    def cash(self, run: int, plan_id: Optional[int], tier: Optional[int] = None) -> int:
        """Practice cash in hand: a plan's own, or the unshared pool (plan_id None) of one tier or of all of them."""
        if plan_id is None and tier is not None:
            row = self.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=? AND plan_id IS NULL "
                                    "AND tier=?", (run, tier))
        elif plan_id is None:
            row = self.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=? AND plan_id IS NULL",
                                    (run,))
        else:
            row = self.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=? AND plan_id=?",
                                    (run, plan_id))
        return int(row[0])

    def given(self, run: int, plan_id: int) -> int:
        """Money moved into a plan from the pool, less what was moved back."""
        row = self.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=? AND plan_id=? AND "
                                "kind IN ('allocate','return')", (run, plan_id))
        return int(row[0])

    def moved(self, run: int, plan_id: int) -> tuple[int, int]:
        """(money its tier put into a plan, money that went back to the tier's pool), so a retired plan that handed
        its cash back still shows what it made."""
        row = self.db.query_one(
            "SELECT COALESCE(SUM(CASE WHEN kind='allocate' AND cents>0 THEN cents ELSE 0 END),0), "
            "COALESCE(SUM(CASE WHEN kind='return' OR (kind='allocate' AND cents<0) THEN -cents ELSE 0 END),0) "
            "FROM ledger WHERE run=? AND plan_id=?", (run, plan_id))
        return int(row[0]), int(row[1])

    def tier_cash(self, run: int, tier: int) -> int:
        """All of a tier's cash: its pool and its plans' own."""
        row = self.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=? AND tier=?", (run, tier))
        return int(row[0])

    def funded_at(self, plan_id: int) -> Optional[float]:
        """When a plan first got money from its tier: its clock for being judged starts then."""
        row = self.db.query_one("SELECT MIN(at) FROM ledger WHERE plan_id=? AND kind='allocate' AND cents>0",
                                (plan_id,))
        return row[0]

    def grants(self, run: int, kind: str = "grant") -> int:
        """Payments of seed money made in a run: tier 1 ('grant'), tier 2 ('grant2') or tier 3 ('grant3')."""
        row = self.db.query_one("SELECT COUNT(*) FROM ledger WHERE run=? AND kind=?", (run, kind))
        return int(row[0])

    def granted(self, run: int, kind: str) -> int:
        """Cents of one tier's money paid into a run."""
        row = self.db.query_one("SELECT COALESCE(SUM(cents),0) FROM ledger WHERE run=? AND kind=?", (run, kind))
        return int(row[0])

    def record(self, conn, run: int, kind: str, plan_id: Optional[int], cents: int, note: str = "",
               url: str = "", tier: Optional[int] = None) -> None:
        """One money move. A plan's moves belong to its slot's tier; pool moves name their tier."""
        if plan_id is not None:
            row = conn.execute("SELECT slot FROM plans WHERE id=?", (plan_id,)).fetchone()
            if row is None:
                raise NotFound(f"no plan {plan_id}")
            tier = tier_of(row[0])
        elif tier not in TIERS:
            raise ValueError(f"a pool move needs its tier ({', '.join(map(str, TIERS))}), not {tier!r}")
        conn.execute("INSERT INTO ledger (run, at, kind, plan_id, cents, note, url, tier) VALUES (?,?,?,?,?,?,?,?)",
                     (run, self.clock(), kind, plan_id, int(cents), note, url, tier))

    # ---- rounds ------------------------------------------------------------------------
    # ---- goods compared for buying abroad and selling in the USA ---------------------------
    @staticmethod
    def _good(r) -> dict:
        d = dict(r)
        d["costs"], d["needs"], d["states"] = json.loads(d["costs"]), json.loads(d["needs"]), json.loads(d["states"])
        return d

    def add_good(self, name: str, mode: str, source: str = "") -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO goods (name, mode, source, created_at) VALUES (?,?,?,?)",
                              (name, mode, source, self.clock()))
        return cur.rowcount > 0

    def goods(self, status: Optional[str] = None) -> list[dict]:
        sql, args = "SELECT * FROM goods", []
        if status:
            sql, args = sql + " WHERE status=?", [status]
        return [self._good(r) for r in self.db.query(sql + " ORDER BY margin DESC, profit_cents DESC, id", args)]

    def good(self, good_id: int) -> dict:
        r = self.db.query_one("SELECT * FROM goods WHERE id=?", (good_id,))
        if r is None:
            raise NotFound(f"no good {good_id}")
        return self._good(r)

    def update_good(self, good_id: int, **fields) -> dict:
        for key in ("costs", "needs", "states"):
            if key in fields:
                fields[key] = json.dumps(fields[key])
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE goods SET {sets} WHERE id=?", (*fields.values(), good_id))
        return self.good(good_id)

    def log_round(self, kind: str, ok: bool, summary: str, plan_id: Optional[int] = None) -> dict:
        rid = self.db.execute("INSERT INTO rounds (at, kind, plan_id, ok, summary) VALUES (?,?,?,?,?)",
                              (self.clock(), kind, plan_id, int(ok), summary[:1000])).lastrowid
        return dict(self.db.query_one("SELECT * FROM rounds WHERE id=?", (rid,)))

    def rounds(self, limit: int = 30, plan_id: Optional[int] = None, ok: Optional[bool] = None) -> list[dict]:
        sql, args = "SELECT * FROM rounds WHERE 1=1", []
        if plan_id is not None:
            sql, args = sql + " AND plan_id=?", args + [plan_id]
        if ok is not None:
            sql, args = sql + " AND ok=?", args + [int(ok)]
        return [dict(r) for r in self.db.query(sql + " ORDER BY id DESC LIMIT ?", args + [int(limit)])]
