"""The daily learner behind the Kalshi RSI Scanner (the author's sports_bet_learning_tracker, built into Jarvis).
Once a day it saves every open Kalshi market in every category and, with a key, today's MLB sportsbook prices; it
grades them only after Kalshi settles them or MLB posts a final score; and it ranks today's prices using only
results that were already settled before today's scan. Every number comes from this code (no LLM), wins and losses
are both kept, and it says "no qualifying candidates" whenever the evidence is thin. It never places an order."""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from typing import Callable, Optional

from jarvis_books.betting.feeds import FeedError, Feeds, utc
from jarvis_books.betting.odds import implied, pct, wilson_lower
from jarvis_books.betting.simulator import Simulator
from jarvis_books.betting.store import BettingStore

log = logging.getLogger(__name__)
MODEL_VERSION = "calibration-v1"
DEFAULTS = {"min_samples": "30", "min_edge": "0.02", "kalshi_fee": "", "top": "20"}
BUCKET_SQL = "MIN(19, MAX(0, CAST(probability * 20 AS INTEGER)))"


def _price(text) -> Optional[float]:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if 0 < v < 1 else None


def _size(text) -> Optional[float]:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


class Tracker:
    def __init__(self, store: BettingStore, feeds: Feeds, sim: Simulator,
                 now: Callable[[], float] = time.time):
        self.store, self.db, self.feeds, self.sim, self.now = store, store.db, feeds, sim, now
        self._lock = threading.Lock()

    def opt(self, key: str) -> str:
        return self.store.setting("rsi." + key, DEFAULTS[key])

    def configure(self, **values) -> dict:
        for k, v in values.items():
            if k not in DEFAULTS or v is None:
                continue
            if v != "":
                float(v)  # refuse non-numbers
            if k == "kalshi_fee" and v != "" and not 0 <= float(v) < 1:
                raise ValueError("the Kalshi fee estimate is dollars per contract, between 0 and 1")
            self.store.set_setting("rsi." + k, v)
        return {k: self.opt(k) for k in DEFAULTS}

    def _day(self) -> str:
        return dt.datetime.fromtimestamp(self.now()).date().isoformat()

    # ---- runs -------------------------------------------------------------------------------
    def _run(self, source: str) -> dict:
        day = self._day()
        old = self.db.query_one("SELECT * FROM scan_runs WHERE source=? AND day=? ORDER BY id DESC LIMIT 1",
                                (source, day))
        if old and old["status"] in ("partial", "running"):
            return dict(old)
        if old and old["status"] == "complete":
            return {**dict(old), "done": True}
        cur = self.db.execute("INSERT INTO scan_runs(source, day, started_at) VALUES(?,?,?)",
                              (source, day, self.now()))
        return dict(self.db.query_one("SELECT * FROM scan_runs WHERE id=?", (cur.lastrowid,)))

    def _finish(self, run_id: int, status: str, note: str = "") -> None:
        self.db.execute("UPDATE scan_runs SET status=?, finished_at=?, note=? WHERE id=?",
                        (status, self.now(), note, run_id))

    def _quote(self, run_id: int, **q) -> None:
        self.db.execute(
            "INSERT INTO quotes(run_id, source, market_id, event_id, family, category, title, selection, line, "
            "price, probability, american, depth, observed_at, closes_at, detail, seen_run) VALUES(:run_id,:source,"
            ":market_id,:event_id,:family,:category,:title,:selection,:line,:price,:probability,:american,:depth,"
            ":observed_at,:closes_at,:detail,:run_id)",
            {"run_id": run_id, "event_id": "", "category": "", "line": None, "american": None, "depth": None,
             "closes_at": "", **q, "detail": json.dumps(q.get("detail", {}))})

    # ---- Kalshi -----------------------------------------------------------------------------
    def scan_kalshi(self, max_pages: Optional[int] = None) -> dict:
        """Every open event in every category, page by page. A failure leaves the run 'partial' with its cursor
        saved, so the next try carries on from that page instead of starting over.

        Only prices someone could actually buy at are kept (an ask under $1 with contracts behind it), and a side
        whose price hasn't moved since its last unsettled quote isn't saved again (that quote is marked as seen in
        this run instead): Kalshi lists about 200,000
        sides a day and most never change, and counting the same unchanged price daily would also over-weight
        long-running markets when learning."""
        run = self._run("kalshi")
        if run.get("done"):
            return {"status": "complete", "already": True, "rows": run["rows"]}
        seen = {(r["market_id"], r["selection"]) for r in self.db.query(
            "SELECT market_id, selection FROM quotes WHERE seen_run=?", (run["id"],))}
        last = {(r["market_id"], r["selection"]): (r["id"], r["price"]) for r in self.db.query(
            "SELECT id, market_id, selection, price FROM quotes WHERE id IN (SELECT MAX(id) FROM quotes "
            "WHERE source='kalshi' AND settled_at IS NULL GROUP BY market_id, selection)")}
        cursor, pages, rows = run["cursor"], run["pages"], run["rows"]
        try:
            for events, nxt in self.feeds.kalshi.events_pages(cursor):
                with self.db.transaction():
                    for e in events:
                        for m in e.get("markets", []):
                            rows += self._kalshi_market(run["id"], e, m, seen, last)
                    pages += 1
                    self.db.execute("UPDATE scan_runs SET cursor=?, pages=?, rows=?, status='partial' WHERE id=?",
                                    (nxt, pages, rows, run["id"]))
                cursor = nxt
                if max_pages and pages >= max_pages and nxt:
                    return {"status": "partial", "pages": pages, "rows": rows, "why": "page limit for this run"}
        except FeedError as exc:
            self._finish(run["id"], "partial", str(exc))
            return {"status": "partial", "pages": pages, "rows": rows, "why": str(exc)}
        self.db.execute("UPDATE scan_runs SET rows=?, pages=? WHERE id=?", (rows, pages, run["id"]))
        self._finish(run["id"], "complete")
        return {"status": "complete", "pages": pages, "rows": rows}

    def _kalshi_market(self, run_id: int, e: dict, m: dict, seen: set, last: dict) -> int:
        if m.get("status") not in ("active", "open"):
            return 0
        yes_ask, no_ask = _price(m.get("yes_ask_dollars")), _price(m.get("no_ask_dollars"))
        yes_bid, no_bid = _price(m.get("yes_bid_dollars")), _price(m.get("no_bid_dollars"))
        # A binary contract's YES ask is 1 - the best NO bid (and the other way round) on Kalshi's book.
        sides = {"yes": (yes_ask or (round(1 - no_bid, 4) if no_bid else None), m.get("yes_ask_size_fp"),
                         "ask" if yes_ask else "opposite bid"),
                 "no": (no_ask or (round(1 - yes_bid, 4) if yes_bid else None), m.get("no_ask_size_fp"),
                        "ask" if no_ask else "opposite bid")}
        category = e.get("category") or "Other"
        n = 0
        for side, (ask, size, source) in sides.items():
            key = (m["ticker"], side)
            depth = _size(size) if source == "ask" else None
            if ask is None or not 0 < ask < 0.995 or key in seen or (source == "ask" and not depth):
                continue
            seen.add(key)
            if key in last and abs(last[key][1] - ask) < 1e-9:
                self.db.execute("UPDATE quotes SET seen_run=? WHERE id=?", (run_id, last[key][0]))
                continue
            if not n:
                self._kalshi_rules(e, m, category)
            self._quote(run_id, source="kalshi", market_id=m["ticker"], event_id=e.get("event_ticker", ""),
                        family=f"kalshi:{category}:{side}", category=category,
                        title=m.get("title") or e.get("title", ""), selection=side, price=ask, probability=ask,
                        depth=depth, observed_at=self.now(), closes_at=m.get("close_time", ""),
                        detail={k: v for k, v in (("subtitle", (m.get(f"{side}_sub_title") or "")[:120]),
                                                  ("price_source", source)) if v})
            n += 1
        return n

    def _kalshi_rules(self, e: dict, m: dict, category: str) -> None:
        """How the market settles and who decides it, saved once per market and event (not on every quote)."""
        now = self.now()
        self.db.execute(
            "INSERT INTO kalshi_events(event_id, series, category, settlement_sources, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(event_id) DO UPDATE SET settlement_sources=excluded.settlement_sources, "
            "updated_at=excluded.updated_at",
            (e.get("event_ticker", ""), e.get("series_ticker", ""), category,
             json.dumps(e.get("settlement_sources", [])), now))
        self.db.execute(
            "INSERT INTO kalshi_markets(ticker, event_id, rules, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(ticker) DO UPDATE SET rules=excluded.rules, updated_at=excluded.updated_at",
            (m["ticker"], e.get("event_ticker", ""), (m.get("rules_primary") or "")[:1000], now))

    def settle_kalshi(self) -> dict:
        """Grade saved Kalshi quotes from markets Kalshi has settled since the last check (so days Jarvis was off are
        caught up). YES/NO results grade; anything else is kept as a void, never as a win or loss."""
        open_ids = {r["market_id"] for r in self.db.query(
            "SELECT DISTINCT market_id FROM quotes WHERE source='kalshi' AND settled_at IS NULL")}
        if not open_ids:
            return {"graded": 0}
        oldest = self.db.query_one("SELECT MIN(observed_at) AS t FROM quotes WHERE source='kalshi' AND "
                                   "settled_at IS NULL")["t"]
        since = max(float(self.store.setting("kalshi.settled_since", "0") or 0), oldest) - 3600
        graded, checked = 0, self.now()
        try:
            for markets, _ in self.feeds.kalshi.pages("settled", min_settled_ts=int(since)):
                with self.db.transaction():
                    for m in markets:
                        if m.get("ticker") in open_ids:
                            graded += self._grade_kalshi(m)
        except FeedError as exc:
            return {"graded": graded, "why": str(exc)}
        self.store.set_setting("kalshi.settled_since", checked)
        return {"graded": graded}

    def _grade_kalshi(self, m: dict) -> int:
        result = (m.get("result") or "").lower()
        n = 0
        for side in ("yes", "no"):
            outcome = None if result not in ("yes", "no") else int(result == side)
            cur = self.db.execute("UPDATE quotes SET outcome=?, settled_at=?, settlement=? WHERE source='kalshi' AND "
                                  "market_id=? AND selection=? AND settled_at IS NULL",
                                  (outcome, self.now(), result or "void", m["ticker"], side))
            n += cur.rowcount
        return n

    # ---- MLB --------------------------------------------------------------------------------
    def scan_mlb(self) -> dict:
        run = self._run("mlb")
        if run.get("done"):
            return {"status": "complete", "already": True, "rows": run["rows"]}
        today = dt.datetime.fromtimestamp(self.now()).date()
        try:
            self.sim.ensure_days(today, today + dt.timedelta(days=2))
            rows, snap = self.feeds.odds.current(lambda: dt.datetime.fromtimestamp(self.now(), dt.timezone.utc))
        except FeedError as exc:
            self._finish(run["id"], "unavailable", str(exc))
            return {"status": "unavailable", "why": str(exc)}
        games = [dict(r) for r in self.db.query("SELECT * FROM games WHERE official_date BETWEEN ? AND ?",
                                                (today.isoformat(), (today + dt.timedelta(days=2)).isoformat()))]
        self.sim.save_odds(rows, snap, games)
        n = 0
        with self.db.transaction():
            for g in games:
                if utc(g["start_utc"]) <= utc(snap):
                    continue
                for p in self.sim.odds_for(g):
                    if p["snapshot_at"] != snap:
                        continue
                    self._quote(run["id"], source="mlb", market_id=str(g["game_pk"]), event_id=p["provider_event_id"],
                                family=f"mlb:{p['market']}", category="MLB", title=f"{g['away']} at {g['home']}",
                                selection=p["selection"], line=p["line"], price=float(implied(p["american"])),
                                probability=float(implied(p["american"])), american=p["american"],
                                observed_at=self.now(), closes_at=g["start_utc"],
                                detail={"bookmaker": p["bookmaker"], "snapshot": snap, "odds_id": p["id"]})
                    n += 1
            self.db.execute("UPDATE scan_runs SET rows=? WHERE id=?", (n, run["id"]))
        self._finish(run["id"], "complete")
        return {"status": "complete", "rows": n}

    def settle_mlb(self) -> dict:
        rows = [dict(r) for r in self.db.query("SELECT * FROM quotes WHERE source='mlb' AND settled_at IS NULL")]
        days = sorted({g["official_date"] for g in self.db.query(
            "SELECT official_date FROM games WHERE game_pk IN (%s)" % ",".join("?" * len(rows)),
            tuple(int(r["market_id"]) for r in rows))}) if rows else []
        today = dt.datetime.fromtimestamp(self.now()).date().isoformat()
        try:
            for d in days:
                if d <= today:
                    self.sim.ensure_days(dt.date.fromisoformat(d), dt.date.fromisoformat(d))
        except FeedError as exc:
            return {"graded": 0, "why": str(exc)}
        graded = 0
        for q in rows:
            g = dict(self.db.query_one("SELECT * FROM games WHERE game_pk=?", (int(q["market_id"]),)))
            result = Simulator.grade({"market": q["family"].split(":", 1)[1], "selection": q["selection"],
                                      "line": q["line"]}, g)
            if result is None:
                continue
            self.db.execute("UPDATE quotes SET outcome=?, settled_at=?, settlement=? WHERE id=?",
                            (1 if result == "won" else 0 if result == "lost" else None, self.now(), result, q["id"]))
            graded += 1
        return {"graded": graded}

    # ---- learning ---------------------------------------------------------------------------
    def history(self, before: float) -> dict:
        """Wins and counts per (source, family, 5-point price bucket), from results settled before `before`. One
        outcome counts once per bucket however many books or days quoted it there."""
        rows = self.db.query(
            "SELECT source, family, b, COUNT(*) AS n, SUM(o) AS w FROM (SELECT source, family, "
            f"{BUCKET_SQL} AS b, MAX(outcome) AS o FROM quotes WHERE outcome IS NOT NULL AND settled_at < ? AND "
            "observed_at < ? GROUP BY source, family, b, market_id, selection, line) GROUP BY source, family, b",
            (before, before))
        return {(r["source"], r["family"], r["b"]): (r["w"], r["n"]) for r in rows}

    @staticmethod
    def score(q: dict, wins: int, count: int, fee: float) -> dict:
        est = (wins + 1) / (count + 2)
        low = wilson_lower(wins, count)
        if q["source"] == "kalshi":
            cost = q["price"] + fee
            ev, cons = est - cost, low - cost  # per $1 contract: win pays 1, cost is price + fee
        else:
            b = (1 - q["probability"]) / q["probability"]  # profit per $1 staked at this price
            ev, cons = est * b - (1 - est), low * b - (1 - low)
        return {"estimate": est, "lower": low, "ev": ev, "conservative_ev": cons}

    def rank(self) -> dict:
        day = self._day()
        min_n, edge, top = int(float(self.opt("min_samples"))), float(self.opt("min_edge")), int(self.opt("top"))
        fee_txt = self.opt("kalshi_fee")
        runs = self.db.query("SELECT id, source, started_at FROM scan_runs WHERE day=?", (day,))
        if not runs:
            return {"day": day, "candidates": [], "why": "nothing has been scanned today yet"}
        start = min(r["started_at"] for r in runs)
        hist = self.history(start)
        out, notes = [], []
        if not fee_txt:
            notes.append("Kalshi candidates need a fee estimate first (say 'set the Kalshi fee to 2 cents'); Kalshi's "
                         "fees change by market, so Jarvis won't assume one")
        for q in map(dict, self.db.query(
                f"SELECT q.*, {BUCKET_SQL} AS b, km.rules, ke.settlement_sources FROM quotes q "
                "JOIN scan_runs r ON r.id=q.seen_run LEFT JOIN kalshi_markets km ON q.source='kalshi' AND "
                "km.ticker=q.market_id LEFT JOIN kalshi_events ke ON ke.event_id=km.event_id "
                "WHERE r.day=? AND q.settled_at IS NULL", (day,))):
            if q["source"] == "kalshi" and (not fee_txt or not (q["depth"] or 0) > 0):
                continue
            w, n = hist.get((q["source"], q["family"], q["b"]), (0, 0))
            if n < min_n:
                continue
            s = self.score(q, w or 0, n, float(fee_txt or 0))
            if s["conservative_ev"] < edge:
                continue
            out.append({**q, **s, "samples": n})
        out.sort(key=lambda c: (-c["conservative_ev"], -c["samples"]))
        out = out[:top]
        with self.db.transaction():
            for i, c in enumerate(out, 1):
                self.db.execute("INSERT OR IGNORE INTO candidates(day, quote_id, rank, model_version, estimate, lower, "
                                "samples, ev, conservative_ev, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (day, c["id"], i, MODEL_VERSION, c["estimate"], c["lower"], c["samples"], c["ev"],
                                 c["conservative_ev"], self.now()))
        view = [{"rank": i, "market": c["title"], "side": c["selection"] + ("" if c["line"] is None else
                                                                             f" {c['line']:g}"),
                 "source": c["source"], "category": c["category"], "price": (f"{c['american']:+d}" if c["american"]
                                                                             else f"${c['price']:.2f}"),
                 "price_chance": pct(c["probability"]), "learned_chance": pct(c["estimate"]),
                 "cautious_chance": pct(c["lower"]), "earlier_results": c["samples"],
                 "cautious_value_per_dollar": f"{c['conservative_ev']:+.3f}", "id": c["market_id"],
                 "price_seen": dt.datetime.fromtimestamp(c["observed_at"], dt.timezone.utc).strftime(
                     "%Y-%m-%d %H:%M UTC"),
                 "rules": (c.get("rules") or "")[:300],
                 "settled_by": ", ".join(x.get("name", "") for x in json.loads(c.get("settlement_sources") or "[]"))}
                for i, c in enumerate(out, 1)]
        return {"day": day, "model": MODEL_VERSION, "candidates": view, "notes": notes,
                "why": "" if view else "no qualifying candidates: not enough earlier settled results beat these "
                                       "prices by a safe margin",
                "warning": "Ranked from past results only. These can lose; Jarvis never places a bet."}

    def walk_forward(self, limit: int = 5000) -> dict:
        """Score the learner the honest way: each outcome is predicted at its first quote, from outcomes that had
        already settled when that quote was seen (the same rule rank() uses)."""
        rows = [dict(r) for r in self.db.query(
            f"SELECT source, family, {BUCKET_SQL} AS b, probability, outcome, settled_at, observed_at FROM quotes q "
            "WHERE outcome IS NOT NULL AND id = (SELECT MIN(id) FROM quotes p WHERE p.source=q.source AND "
            "p.market_id=q.market_id AND p.selection=q.selection AND p.line IS q.line) "
            "ORDER BY observed_at")]
        score_from = max(0, len(rows) - limit)  # every result builds history; the newest `limit` are scored
        settled = sorted(rows, key=lambda r: r["settled_at"])
        seen: dict[tuple, list[int]] = {}
        learned = market = 0.0
        n = i = 0
        for j, r in enumerate(rows):
            while i < len(settled) and settled[i]["settled_at"] < r["observed_at"]:
                done = settled[i]
                k = (done["source"], done["family"], done["b"])
                w, c = seen.get(k, [0, 0])
                seen[k] = [w + done["outcome"], c + 1]
                i += 1
            w, c = seen.get((r["source"], r["family"], r["b"]), [0, 0])
            if c and j >= score_from:
                est = (w + 1) / (c + 2)
                learned += (est - r["outcome"]) ** 2
                market += (r["probability"] - r["outcome"]) ** 2
                n += 1
        return {"tested": n, "learner_brier": round(learned / n, 4) if n else None,
                "price_brier": round(market / n, 4) if n else None,
                "verdict": "not enough settled results yet" if n < 100 else (
                    "the learner beat the prices' own chances" if learned < market else
                    "the prices were better calibrated than the learner (so no edge)")}

    # ---- daily ------------------------------------------------------------------------------
    def run_daily(self) -> dict:
        with self._lock:
            out = {"kalshi": self.scan_kalshi(), "kalshi_graded": self.settle_kalshi(), "mlb": self.scan_mlb(),
                   "mlb_graded": self.settle_mlb()}
            out["ranking"] = self.rank()
            self.store.set_setting("rsi.last_run", self._day())
            return out

    def status(self) -> dict:
        q = self.db.query_one("SELECT COUNT(*) AS n, SUM(settled_at IS NOT NULL) AS s, SUM(outcome=1) AS w, "
                              "SUM(outcome=0) AS l FROM quotes")
        runs = [dict(r) for r in self.db.query("SELECT source, day, status, pages, rows, note FROM scan_runs "
                                               "ORDER BY id DESC LIMIT 6")]
        return {"quotes": q["n"], "graded": q["s"] or 0, "wins": q["w"] or 0, "losses": q["l"] or 0,
                "last_run": self.store.setting("rsi.last_run", "never"), "recent_runs": runs,
                "settings": {k: self.opt(k) for k in DEFAULTS}, "validation": self.walk_forward(),
                "read_only": "public data only; no account, no orders"}


class TrackerClock:
    """Runs the daily learner once a day in the background (and catches up on start after Jarvis was off)."""

    def __init__(self, tracker: Tracker, enabled: Callable[[], bool], notify: Callable[[str], object] = lambda t: None,
                 start_delay: float = 900, check_every: float = 3600):
        self.tracker, self.enabled, self.notify = tracker, enabled, notify
        self.start_delay, self.check_every = start_delay, check_every
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="betting-learner", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> Optional[dict]:
        if not self.enabled() or self.tracker.store.setting("rsi.last_run") == self.tracker._day():
            return None
        out = self.tracker.run_daily()
        found = out["ranking"]["candidates"]
        if found:
            self.notify(f"Kalshi RSI Scanner: {len(found)} candidates today (play/learning only; they can lose).")
        return out

    def _loop(self) -> None:
        if self._stop.wait(self.start_delay):
            return
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - a bad day of data must not stop the clock
                log.exception("daily betting learner failed")
            if self._stop.wait(self.check_every):
                return
