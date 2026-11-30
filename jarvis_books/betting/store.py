"""betting.db: its own SQLite file beside library.db (books, chat and memory never share tables with betting), with
versioned migrations like the rest of Jarvis. Tickets, forecasts and odds rows are written once and never rewritten:
settlement only fills in the result columns."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from jarvis_books.storage.db import Database

MIGRATIONS = {1: """
    CREATE TABLE sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at REAL NOT NULL,
        start_date TEXT NOT NULL,
        sim_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        start_cents INTEGER NOT NULL,
        balance_cents INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        model_version TEXT NOT NULL,
        lessons_on INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE games (
        game_pk INTEGER PRIMARY KEY,
        official_date TEXT NOT NULL,
        start_utc TEXT NOT NULL,
        away TEXT NOT NULL,
        home TEXT NOT NULL,
        away_id INTEGER,
        home_id INTEGER,
        venue TEXT NOT NULL DEFAULT '',
        game_type TEXT NOT NULL DEFAULT 'R',
        state TEXT NOT NULL DEFAULT '',
        detailed_state TEXT NOT NULL DEFAULT '',
        away_runs INTEGER,
        home_runs INTEGER,
        away_pitcher TEXT NOT NULL DEFAULT '',
        home_pitcher TEXT NOT NULL DEFAULT '',
        game_number INTEGER NOT NULL DEFAULT 1,
        fetched_at REAL NOT NULL,
        source TEXT NOT NULL DEFAULT 'MLB Stats API'
    );
    CREATE INDEX idx_games_date ON games(official_date, start_utc);
    CREATE TABLE schedule_days (
        day TEXT PRIMARY KEY,
        games INTEGER NOT NULL,
        settled INTEGER NOT NULL,
        fetched_at REAL NOT NULL
    );
    CREATE TABLE odds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_pk INTEGER NOT NULL,
        provider TEXT NOT NULL,
        provider_event_id TEXT NOT NULL,
        bookmaker TEXT NOT NULL,
        market TEXT NOT NULL,
        selection TEXT NOT NULL,
        line REAL,
        american INTEGER NOT NULL,
        book_updated_at TEXT NOT NULL DEFAULT '',
        snapshot_at TEXT NOT NULL,
        fetched_at REAL NOT NULL,
        UNIQUE (game_pk, provider, bookmaker, market, selection, line, snapshot_at)
    );
    CREATE INDEX idx_odds_game ON odds(game_pk, snapshot_at);
    CREATE TABLE odds_gaps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider_event_id TEXT NOT NULL,
        reason TEXT NOT NULL,
        detail TEXT NOT NULL,
        created_at REAL NOT NULL
    );
    CREATE TABLE forecasts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_pk INTEGER NOT NULL,
        model_version TEXT NOT NULL,
        cutoff_utc TEXT NOT NULL,
        home_prob REAL,
        inputs TEXT NOT NULL,
        created_at REAL NOT NULL,
        UNIQUE (game_pk, model_version)
    );
    CREATE TABLE tickets (
        id TEXT PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        request_key TEXT NOT NULL,
        game_pk INTEGER NOT NULL,
        market TEXT NOT NULL,
        selection TEXT NOT NULL,
        line REAL,
        american INTEGER NOT NULL,
        bookmaker TEXT NOT NULL,
        odds_id INTEGER NOT NULL,
        odds_snapshot_at TEXT NOT NULL,
        stake_cents INTEGER NOT NULL,
        to_win_cents INTEGER NOT NULL,
        forecast_prob REAL,
        created_at REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        profit_cents INTEGER,
        settled_at REAL,
        UNIQUE (session_id, request_key)
    );
    CREATE INDEX idx_tickets_open ON tickets(session_id, status);
    CREATE TABLE lessons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson TEXT NOT NULL,
        action TEXT NOT NULL,
        created_at REAL NOT NULL
    );
    CREATE TABLE scan_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        day TEXT NOT NULL,
        started_at REAL NOT NULL,
        finished_at REAL,
        status TEXT NOT NULL DEFAULT 'running',
        cursor TEXT NOT NULL DEFAULT '',
        pages INTEGER NOT NULL DEFAULT 0,
        rows INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_scan_runs ON scan_runs(source, day);
    CREATE TABLE quotes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL REFERENCES scan_runs(id),
        source TEXT NOT NULL,
        market_id TEXT NOT NULL,
        event_id TEXT NOT NULL DEFAULT '',
        family TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        selection TEXT NOT NULL,
        line REAL,
        price REAL NOT NULL,
        probability REAL NOT NULL,
        american INTEGER,
        depth REAL,
        observed_at REAL NOT NULL,
        closes_at TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '{}',
        outcome INTEGER,
        settled_at REAL,
        settlement TEXT,
        seen_run INTEGER NOT NULL
    );
    CREATE INDEX idx_quotes_seen ON quotes(seen_run);
    CREATE INDEX idx_quotes_learn ON quotes(source, family, settled_at, outcome);
    CREATE INDEX idx_quotes_market ON quotes(source, market_id, settled_at);
    CREATE TABLE kalshi_events (
        event_id TEXT PRIMARY KEY,
        series TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '',
        settlement_sources TEXT NOT NULL DEFAULT '[]',
        updated_at REAL NOT NULL
    );
    CREATE TABLE kalshi_markets (
        ticker TEXT PRIMARY KEY,
        event_id TEXT NOT NULL,
        rules TEXT NOT NULL DEFAULT '',
        updated_at REAL NOT NULL
    );
    CREATE TABLE candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        day TEXT NOT NULL,
        quote_id INTEGER NOT NULL REFERENCES quotes(id),
        rank INTEGER NOT NULL,
        model_version TEXT NOT NULL,
        estimate REAL NOT NULL,
        lower REAL NOT NULL,
        samples INTEGER NOT NULL,
        ev REAL NOT NULL,
        conservative_ev REAL NOT NULL,
        created_at REAL NOT NULL,
        UNIQUE (day, quote_id, model_version)
    );
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
""",
    2: """
    ALTER TABLE sessions ADD COLUMN live_since TEXT;
    """}


class BettingStore:
    def __init__(self, home: Path | str):
        self.db = Database(Path(home) / "betting.db", migrations=MIGRATIONS)

    def close(self) -> None:
        self.db.close()

    def setting(self, key: str, default: str = "") -> str:
        row = self.db.query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                        "value=excluded.value", (key, str(value)))

    @staticmethod
    def row(r) -> Optional[dict]:
        if r is None:
            return None
        out = dict(r)
        for k in ("inputs", "detail"):
            if isinstance(out.get(k), str):
                out[k] = json.loads(out[k])
        return out
