"""The MLB Betting Simulator: $6,000.00 of play money, a replay that walks real MLB game days from five years ago up
to today and then follows live games. Slates show only what was known before first pitch; tickets keep the exact
price they were placed at; settlement uses MLB's final scores and whole-cent math. No real money, ever."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import threading
import time
from typing import Callable, Optional

from jarvis_books.betting import lessons
from jarvis_books.betting.feeds import FeedError, Feeds, iso, team_key, utc
from jarvis_books.betting.forecast import MODEL_VERSION, forecast
from jarvis_books.betting.odds import BettingError, cents, implied, money, no_vig, pct, profit_cents
from jarvis_books.betting.store import BettingStore

log = logging.getLogger(__name__)
START_CENTS = 600_000
MATCH_HOURS = 6
ARCHIVE_RETRY_S = 24 * 3600
UNPLAYED = ("postponed", "cancelled", "canceled")
MARKET_NAMES = {"moneyline": "h2h", "ml": "h2h", "h2h": "h2h", "run line": "spreads", "runline": "spreads",
                "spread": "spreads", "spreads": "spreads", "total": "totals", "totals": "totals",
                "over/under": "totals"}


def five_years_before(day: dt.date) -> dt.date:
    try:
        return day.replace(year=day.year - 5)
    except ValueError:  # Feb 29 -> Feb 28
        return day.replace(year=day.year - 5, day=28)


def _streak(n: int, kind: str) -> str:
    if not n:
        return "none"
    word = "win" if kind == "won" else "loss"
    return f"{n} {word}" if n == 1 else f"{n} {word}{'s' if kind == 'won' else 'es'}"


class Simulator:
    def __init__(self, store: BettingStore, feeds: Feeds, today: Callable[[], dt.date] = dt.date.today,
                 now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)):
        self.store, self.db, self.feeds = store, store.db, feeds
        self.today, self.now = today, now
        self._lock = threading.RLock()

    # ---- sessions ---------------------------------------------------------------------------
    def session(self) -> Optional[dict]:
        return self.store.row(self.db.query_one(
            "SELECT * FROM sessions WHERE status='active' ORDER BY id DESC LIMIT 1"))

    def _need_session(self) -> dict:
        s = self.session()
        if not s:
            raise BettingError("there's no betting game going yet: say 'start the baseball betting game'")
        return s

    def start(self, reset: bool = False) -> dict:
        with self._lock:
            s = self.session()
            if s and not reset:
                return {"resumed": True, **self.status()}
            if s:
                self.db.execute("UPDATE sessions SET status='ended' WHERE id=?", (s["id"],))
            today = self.today()
            start = five_years_before(today)
            self.db.execute("INSERT INTO sessions(created_at, start_date, sim_date, end_date, start_cents, "
                            "balance_cents, model_version) VALUES(?,?,?,?,?,?,?)",
                            (time.time(), start.isoformat(), start.isoformat(), today.isoformat(), START_CENTS,
                             START_CENTS, MODEL_VERSION))
            first = self._next_game_day(start)
            if first:
                self.db.execute("UPDATE sessions SET sim_date=? WHERE id=?", (first, self.session()["id"]))
            return {"resumed": False, **self.status()}

    def mode(self, s: dict) -> str:
        return "live" if s["sim_date"] >= self.today().isoformat() else "replay"

    # ---- schedule cache ---------------------------------------------------------------------
    def ensure_days(self, start: dt.date, end: dt.date) -> None:
        """Fetch MLB schedules for any day in [start, end] not already final in the cache (31-day requests)."""
        today = self.today()
        day = start
        while day <= end:
            chunk_end = min(end, day + dt.timedelta(days=30))
            have = {r["day"] for r in self.db.query(
                "SELECT day FROM schedule_days WHERE day BETWEEN ? AND ? AND settled=1",
                (day.isoformat(), chunk_end.isoformat()))}
            span = (chunk_end - day).days + 1
            if len(have) < span:
                self._store_games(self.feeds.mlb.schedule(day, chunk_end), day, chunk_end, today)
            day = chunk_end + dt.timedelta(days=1)

    def _store_games(self, games: list[dict], start: dt.date, end: dt.date, today: dt.date) -> None:
        now = time.time()
        per_day: dict[str, list[dict]] = {}
        with self.db.transaction():
            for g in games:
                per_day.setdefault(g["official_date"], []).append(g)
                self.db.execute(
                    "INSERT INTO games(game_pk, official_date, start_utc, away, home, away_id, home_id, venue, "
                    "game_type, state, detailed_state, away_runs, home_runs, away_pitcher, home_pitcher, game_number, "
                    "fetched_at) VALUES(:game_pk,:official_date,:start_utc,:away,:home,:away_id,:home_id,:venue,"
                    ":game_type,:state,:detailed_state,:away_runs,:home_runs,:away_pitcher,:home_pitcher,"
                    ":game_number,:fetched_at) ON CONFLICT(game_pk) DO UPDATE SET official_date=excluded.official_date,"
                    " start_utc=excluded.start_utc, state=excluded.state, detailed_state=excluded.detailed_state, "
                    "away_runs=excluded.away_runs, home_runs=excluded.home_runs, venue=excluded.venue, "
                    "away_pitcher=CASE WHEN games.state='Final' THEN games.away_pitcher ELSE excluded.away_pitcher END,"
                    " home_pitcher=CASE WHEN games.state='Final' THEN games.home_pitcher ELSE excluded.home_pitcher "
                    "END, fetched_at=excluded.fetched_at", {**g, "fetched_at": now})
            day = start
            while day <= end:
                d = day.isoformat()
                rows = per_day.get(d, [])
                settled = day < today and all(g["state"] == "Final" or
                                              g["detailed_state"].lower().startswith(UNPLAYED) for g in rows)
                self.db.execute("INSERT INTO schedule_days(day, games, settled, fetched_at) VALUES(?,?,?,?) "
                                "ON CONFLICT(day) DO UPDATE SET games=excluded.games, settled=excluded.settled, "
                                "fetched_at=excluded.fetched_at", (d, len(rows), int(settled), now))
                day += dt.timedelta(days=1)

    def _next_game_day(self, after: dt.date, inclusive: bool = True) -> Optional[str]:
        """The next date on or after `after` with MLB games, looking ahead up to a year (offseasons are long)."""
        first = after if inclusive else after + dt.timedelta(days=1)
        last = min(self.today() + dt.timedelta(days=7), first + dt.timedelta(days=365))
        day = first
        while day <= last:
            chunk = min(last, day + dt.timedelta(days=60))
            self.ensure_days(day, chunk)
            row = self.db.query_one("SELECT MIN(official_date) AS d FROM games WHERE official_date BETWEEN ? AND ?",
                                    (day.isoformat(), chunk.isoformat()))
            if row and row["d"]:
                return row["d"]
            day = chunk + dt.timedelta(days=1)
        return None

    # ---- slate ------------------------------------------------------------------------------
    def _games_on(self, day: str) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM games WHERE official_date=? ORDER BY start_utc, "
                                               "game_number", (day,))]

    def _finals_before(self, day: str) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT official_date, home, away, home_runs, away_runs FROM games WHERE official_date < ? AND "
            "state='Final' AND home_runs IS NOT NULL AND away_runs IS NOT NULL AND game_type='R' "
            "ORDER BY start_utc", (day,))]

    def _history_for(self, day: str) -> None:
        """Make sure the forecast has the season before the replay start and everything up to `day`."""
        s = self.session()
        begin = dt.date.fromisoformat(s["start_date"] if s else day) - dt.timedelta(days=365)
        self.ensure_days(begin, dt.date.fromisoformat(day) - dt.timedelta(days=1))

    def forecast_for(self, game: dict) -> dict:
        row = self.db.query_one("SELECT * FROM forecasts WHERE game_pk=? AND model_version=?",
                                (game["game_pk"], MODEL_VERSION))
        if row:
            f = self.store.row(row)
            return {"home_prob": f["home_prob"], "inputs": f["inputs"], "why": f["inputs"].get("why", "")}
        cutoff = game["official_date"] + "T00:00:00"
        f = forecast(game, self._finals_before(game["official_date"]), cutoff)
        f["inputs"]["why"] = f["why"]
        self.db.execute("INSERT OR IGNORE INTO forecasts(game_pk, model_version, cutoff_utc, home_prob, inputs, "
                        "created_at) VALUES(?,?,?,?,?,?)", (game["game_pk"], MODEL_VERSION, cutoff, f["home_prob"],
                                                            json.dumps(f["inputs"]), time.time()))
        return f

    def _load_odds(self, day: str, games: list[dict], live: bool) -> str:
        """Fetch and store real odds for the day's games once. Returns '' or why there are none."""
        tag = f"odds_checked:{day}"
        cached = self.store.setting(tag) if not live else ""
        if cached == "ok":
            return ""
        if cached:
            when, _, why = cached.partition("|")
            if when.replace(".", "", 1).isdigit() and time.time() - float(when) < ARCHIVE_RETRY_S:
                return why
        try:
            if live:
                rows, snap = self.feeds.odds.current(self.now())
            else:
                first = min(utc(g["start_utc"]) for g in games)
                rows, snap = self.feeds.odds.historical(first - dt.timedelta(minutes=10))
        except FeedError as exc:
            why = str(exc) if live or "key" in str(exc) else (
                f"archived odds unavailable for {day} ({exc}); old odds need The Odds API's paid history plan")
            if not live and "key" not in str(exc) and " answered " in str(exc):
                self.store.set_setting(tag, f"{time.time()}|{why}")  # the provider said no: ask again tomorrow
            return why
        self.save_odds(rows, snap, games)
        if not live:
            self.store.set_setting(tag, "ok")
        return ""

    def save_odds(self, rows: list[dict], snap: str, games: list[dict]) -> int:
        """Match provider rows to MLB games by both team names and a start time within 6 hours; ambiguous or
        unmatched events are logged as gaps, never guessed."""
        saved, now = 0, self.now().timestamp()
        by_teams: dict[tuple, list[dict]] = {}
        for g in games:
            by_teams.setdefault((team_key(g["away"]), team_key(g["home"])), []).append(g)
        for r in rows:
            start = utc(r["commence"])
            near = [g for g in by_teams.get((team_key(r["away"]), team_key(r["home"])), [])
                    if start and abs((utc(g["start_utc"]) - start).total_seconds()) <= MATCH_HOURS * 3600]
            if len(near) != 1:
                self.db.execute("INSERT INTO odds_gaps(provider_event_id, reason, detail, created_at) VALUES(?,?,?,?)",
                                (r["event_id"], "unmatched" if not near else "ambiguous",
                                 f"{r['away']} at {r['home']} {r['commence']}", now))
                continue
            g = near[0]
            if start and utc(snap) and utc(snap) >= utc(g["start_utc"]):
                continue  # in-game prices are not pregame odds
            cur = self.db.execute(
                "INSERT OR IGNORE INTO odds(game_pk, provider, provider_event_id, bookmaker, market, selection, line, "
                "american, book_updated_at, snapshot_at, fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (g["game_pk"], self.feeds.odds.source, r["event_id"], r["bookmaker"], r["market"], r["selection"],
                 r["line"], r["american"], r["book_updated_at"], snap, now))
            saved += cur.rowcount
        return saved

    def odds_for(self, game: dict) -> list[dict]:
        """Each bookmaker's newest pregame board per market for a game: a line the book has since moved off
        (an old total or spread) is gone, not still bettable at its old price."""
        rows = self.db.query(
            "SELECT * FROM odds o WHERE game_pk=? AND snapshot_at < ? AND snapshot_at = (SELECT MAX(snapshot_at) "
            "FROM odds p WHERE p.game_pk=o.game_pk AND p.bookmaker=o.bookmaker AND p.market=o.market AND "
            "p.snapshot_at < ?) ORDER BY market, selection, bookmaker",
            (game["game_pk"], self._game_start(game), self._game_start(game)))
        return [dict(r) for r in rows]

    @staticmethod
    def _game_start(game: dict) -> str:
        return iso(utc(game["start_utc"]))

    def _mark_live(self, s: dict) -> None:
        """Remember the first game day this game was played live: from then on the real clock closes betting,
        even after midnight turns a live day into a past one."""
        if not s.get("live_since"):
            self.db.execute("UPDATE sessions SET live_since=? WHERE id=? AND live_since IS NULL",
                            (s["sim_date"], s["id"]))
            s["live_since"] = s["sim_date"]

    def slate(self) -> dict:
        s = self._need_session()
        day = s["sim_date"]
        live = self.mode(s) == "live"
        if live:
            self._mark_live(s)
        self._history_for(day)
        self.ensure_days(dt.date.fromisoformat(day), dt.date.fromisoformat(day))
        games = self._games_on(day)
        note = self._load_odds(day, games, live) if games else ""
        out = []
        now = self.now()
        for g in games:
            f = self.forecast_for(g)
            prices = self.odds_for(g)
            started = live and utc(g["start_utc"]) <= now
            out.append({"game_pk": g["game_pk"], "matchup": f"{g['away']} at {g['home']}", "away": g["away"],
                        "home": g["home"], "first_pitch_utc": g["start_utc"], "venue": g["venue"],
                        "game": g["game_number"], "status": "started - betting closed" if started else (
                            g["detailed_state"] if g["detailed_state"].lower().startswith(UNPLAYED) else "pregame"),
                        "pitchers": f"{g['away_pitcher'] or 'TBD'} vs {g['home_pitcher'] or 'TBD'}",
                        "odds": [self._price_view(p) for p in prices], "jarvis": self._forecast_view(g, f)})
        return {"day": day, "mode": s and self.mode(s), "games": out, "odds_note": note or (
            "" if any(g["odds"] for g in out) or not out else "no stored odds for these games"),
                "source": "MLB Stats API (games); The Odds API (prices, stamped with their snapshot time)"}

    @staticmethod
    def _price_view(p: dict) -> dict:
        line = "" if p["line"] is None else f" {p['line']:+g}" if p["market"] == "spreads" else f" {p['line']:g}"
        return {"odds_id": p["id"], "bet": f"{lessons_market(p['market'])}: {p['selection']}{line}",
                "price": f"{p['american']:+d}", "implied": pct(implied(p["american"])), "book": p["bookmaker"],
                "as_of": p["snapshot_at"]}

    @staticmethod
    def _forecast_view(g: dict, f: dict) -> dict:
        if f["home_prob"] is None:
            return {"pick": None, "why": f["why"]}
        hp = f["home_prob"]
        return {"home": pct(hp), "away": pct(1 - hp), "pick": g["home"] if hp >= 0.5 else g["away"],
                "model": MODEL_VERSION, "why": f["why"]}

    # ---- betting ----------------------------------------------------------------------------
    def _find_game(self, day: str, game: str) -> dict:
        games = self._games_on(day)
        if str(game).isdigit():
            hit = [g for g in games if g["game_pk"] == int(game)]
        else:
            k = team_key(game)
            hit = [g for g in games if k and (k in team_key(g["home"]) or k in team_key(g["away"]))]
        if len(hit) != 1:
            raise BettingError("no game today matches that" if not hit else
                               "that matches more than one game today (a doubleheader?): use the game number")
        return hit[0]

    def bet(self, game: str, market: str, selection: str, stake, line: Optional[float] = None,
            request_key: str = "") -> dict:
        with self._lock:
            s = self._need_session()
            m = MARKET_NAMES.get(market.strip().lower())
            if not m:
                raise BettingError("the bets here are moneyline, run line and total")
            if not team_key(selection):
                raise BettingError("say what to bet on: a team, or over/under for a total")
            if not str(game).strip():
                if m == "totals":
                    raise BettingError("say which game the total is for (a team in it)")
                game = selection
            g = self._find_game(s["sim_date"], game)
            if g["detailed_state"].lower().startswith(UNPLAYED):
                raise BettingError(f"that game was {g['detailed_state'].lower()}")
            if self.mode(s) == "live":
                self._mark_live(s)
            start = utc(g["start_utc"])
            if s.get("live_since") and s["sim_date"] >= s["live_since"] and start <= self.now():
                raise BettingError("that game has started, so betting on it is closed")
            stake_c = cents(stake)
            want = team_key(selection)
            if m == "totals":
                want = "over" if "over" in want else "under" if "under" in want else want
            prices = [p for p in self.odds_for(g) if p["market"] == m and (
                want in team_key(p["selection"])) and (line is None or p["line"] == float(line))]
            if not prices:
                raise BettingError("there are no real odds stored for that bet, so it can't be placed (Jarvis never "
                                   "makes up a price)")
            best = max(prices, key=lambda p: profit_cents(10000, p["american"]))  # best price for the bettor
            key = request_key or hashlib.sha256(
                f"{s['id']}|{g['game_pk']}|{m}|{best['selection']}|{best['line']}|{stake_c}|{best['id']}".encode()
            ).hexdigest()[:24]
            old = self.db.query_one("SELECT * FROM tickets WHERE session_id=? AND request_key=?", (s["id"], key))
            if old:
                return {"duplicate": True, "ticket": self._ticket_view(dict(old)), "balance": money(s["balance_cents"])}
            if stake_c > s["balance_cents"]:
                raise BettingError(f"that's more than the {money(s['balance_cents'])} left in the bankroll")
            f = self.forecast_for(g)
            hp = f["home_prob"]
            fp = None if hp is None or m != "h2h" else (hp if team_key(best["selection"]) == team_key(g["home"])
                                                         else 1 - hp)
            tid = "T" + hashlib.sha256(f"{s['id']}|{key}".encode()).hexdigest()[:10].upper()
            to_win = profit_cents(stake_c, best["american"])
            with self.db.transaction():
                self.db.execute(
                    "INSERT INTO tickets(id, session_id, request_key, game_pk, market, selection, line, american, "
                    "bookmaker, odds_id, odds_snapshot_at, stake_cents, to_win_cents, forecast_prob, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, s["id"], key, g["game_pk"], m, best["selection"], best["line"], best["american"],
                     best["bookmaker"], best["id"], best["snapshot_at"], stake_c, to_win, fp, time.time()))
                self.db.execute("UPDATE sessions SET balance_cents=balance_cents-? WHERE id=?", (stake_c, s["id"]))
            t = dict(self.db.query_one("SELECT * FROM tickets WHERE id=?", (tid,)))
            return {"duplicate": False, "ticket": self._ticket_view(t),
                    "balance": money(self.session()["balance_cents"]),
                    "note": "Play money only. A good price can still lose."}

    def _ticket_view(self, t: dict) -> dict:
        g = self.db.query_one("SELECT away, home, official_date FROM games WHERE game_pk=?", (t["game_pk"],))
        line = "" if t["line"] is None else f" {t['line']:+g}" if t["market"] == "spreads" else f" {t['line']:g}"
        out = {"id": t["id"], "game": f"{g['away']} at {g['home']} ({g['official_date']})",
               "bet": f"{lessons_market(t['market'])}: {t['selection']}{line} at {t['american']:+d} ({t['bookmaker']})",
               "stake": money(t["stake_cents"]), "to_win": money(t["to_win_cents"]), "status": t["status"]}
        if t["profit_cents"] is not None:
            out["result"] = money(t["profit_cents"])
        return out

    def tickets(self, status: str = "") -> list[dict]:
        s = self._need_session()
        rows = self.db.query("SELECT * FROM tickets WHERE session_id=? AND (?='' OR status=?) ORDER BY created_at",
                             (s["id"], status, status))
        return [self._ticket_view(dict(r)) for r in rows]

    # ---- settlement -------------------------------------------------------------------------
    @staticmethod
    def grade(t: dict, g: dict) -> Optional[str]:
        """won / lost / push / void from the final score, or None while the game isn't decided."""
        if g["detailed_state"].lower().startswith(UNPLAYED):
            return "void"
        if g["state"] != "Final" or g["home_runs"] is None or g["away_runs"] is None:
            return None
        home, away = g["home_runs"], g["away_runs"]
        sel = team_key(t["selection"])
        if t["market"] in ("h2h", "spreads"):
            if sel not in (team_key(g["home"]), team_key(g["away"])):
                return "void"
            mine, theirs = (home, away) if sel == team_key(g["home"]) else (away, home)
            margin = mine + (t["line"] or 0) - theirs if t["market"] == "spreads" else mine - theirs
        else:
            total = home + away
            margin = total - t["line"] if sel == "over" else t["line"] - total
        return "won" if margin > 0 else "lost" if margin < 0 else "push"

    def settle(self) -> dict:
        with self._lock:
            s = self._need_session()
            open_t = [dict(r) for r in self.db.query("SELECT * FROM tickets WHERE session_id=? AND status='pending'",
                                                     (s["id"],))]
            days = sorted({self.db.query_one("SELECT official_date FROM games WHERE game_pk=?",
                                             (t["game_pk"],))["official_date"] for t in open_t})
            for d in days:
                if d < self.today().isoformat() or self.mode(s) == "live":
                    self.ensure_days(dt.date.fromisoformat(d), dt.date.fromisoformat(d))
            done = []
            for t in open_t:
                g = dict(self.db.query_one("SELECT * FROM games WHERE game_pk=?", (t["game_pk"],)))
                result = self.grade(t, g)
                if result is None:
                    continue
                profit = t["to_win_cents"] if result == "won" else -t["stake_cents"] if result == "lost" else 0
                back = t["stake_cents"] + profit
                with self.db.transaction():
                    cur = self.db.execute("UPDATE tickets SET status=?, profit_cents=?, settled_at=? WHERE id=? AND "
                                          "status='pending'", (result, profit, time.time(), t["id"]))
                    if cur.rowcount:
                        self.db.execute("UPDATE sessions SET balance_cents=balance_cents+? WHERE id=?",
                                        (back, s["id"]))
                t.update(status=result, profit_cents=profit)
                view = self._ticket_view(t)
                view["final"] = f"{g['away']} {g['away_runs']}, {g['home']} {g['home_runs']}" \
                    if result != "void" else g["detailed_state"]
                view["lesson"] = self._lesson_for(t, result)
                done.append(view)
            return {"settled": done, "still_open": len(open_t) - len(done), **self.status()}

    @staticmethod
    def _lesson_for(t: dict, result: str) -> str:
        p = implied(t["american"])
        if result in ("push", "void"):
            return "A push or a void gives the stake back: no win, no loss."
        msg = f"This price needed a {pct(p)} chance to break even."
        if t["forecast_prob"] is not None:
            msg += f" Jarvis had it at {pct(t['forecast_prob'])}."
        return msg + " One result can't show whether a bet was good; hundreds can."

    def advance(self) -> dict:
        """Close the current game day (settle what's final) and move to the next day with MLB games."""
        with self._lock:
            s = self._need_session()
            if self.mode(s) == "live" and s["sim_date"] >= self.today().isoformat():
                nxt = self._next_game_day(dt.date.fromisoformat(s["sim_date"]), inclusive=False)
                if not nxt or nxt > self.today().isoformat():
                    return {"advanced": False, "why": "you're caught up to today; new games appear as they're "
                                                      "scheduled", **self.status()}
            settled = self.settle()
            nxt = self._next_game_day(dt.date.fromisoformat(s["sim_date"]), inclusive=False)
            if not nxt:
                return {"advanced": False, "why": "MLB hasn't scheduled any more games yet", **self.status()}
            self.db.execute("UPDATE sessions SET sim_date=? WHERE id=?", (nxt, s["id"]))
            if nxt >= self.today().isoformat():
                self._mark_live({**s, "sim_date": nxt})
            return {"advanced": True, "settled": settled["settled"], **self.status()}

    # ---- numbers ----------------------------------------------------------------------------
    def status(self) -> dict:
        s = self._need_session()
        rows = [dict(r) for r in self.db.query("SELECT * FROM tickets WHERE session_id=? ORDER BY settled_at",
                                               (s["id"],))]
        done = [t for t in rows if t["status"] != "pending"]
        risked = sum(t["stake_cents"] for t in done if t["status"] in ("won", "lost"))
        profit = sum(t["profit_cents"] or 0 for t in done)
        streak, kind = 0, ""
        for t in reversed([t for t in done if t["status"] in ("won", "lost")]):
            if kind and t["status"] != kind:
                break
            kind, streak = t["status"], streak + 1
        count = {k: sum(t["status"] == k for t in done) for k in ("won", "lost", "push", "void")}
        return {"bankroll": money(s["balance_cents"]), "started_with": money(s["start_cents"]),
                "profit": money(profit), "roi": pct(profit / risked) if risked else "n/a",
                "record": f"{count['won']}-{count['lost']}-{count['push']}", "voids": count["void"],
                "open_bets": sum(t["status"] == "pending" for t in rows),
                "at_risk": money(sum(t["stake_cents"] for t in rows if t["status"] == "pending")),
                "streak": _streak(streak, kind),
                "game_day": s["sim_date"], "mode": self.mode(s), "replay_from": s["start_date"],
                "money": "play money only"}

    # ---- teaching ---------------------------------------------------------------------------
    def lesson(self, topic: str = "", action: str = "show") -> dict:
        if action in ("pause", "resume"):
            on = action == "resume"
            s = self._need_session()
            self.db.execute("UPDATE sessions SET lessons_on=? WHERE id=?", (int(on), s["id"]))
            return {"lessons": "on" if on else "paused"}
        name = topic if topic in lessons.ORDER else lessons.find(topic)
        if not name:
            seen = {r["lesson"] for r in self.db.query("SELECT DISTINCT lesson FROM lessons")}
            name = next((n for n in lessons.ORDER if n not in seen), lessons.ORDER[0])
        self.db.execute("INSERT INTO lessons(lesson, action, created_at) VALUES(?,?,?)",
                        (name, "again" if action == "again" else "show", time.time()))
        return {"lesson": name, "text": lessons.text(name), "next": next(
            (n for n in lessons.ORDER[lessons.ORDER.index(name) + 1:]), "")}

    @staticmethod
    def explain_price(odds: int) -> dict:
        p = implied(odds)
        out = {"price": f"{odds:+d}", "means": (f"risk ${-odds} to win $100" if odds < 0 else
                                                f"a $100 bet wins ${odds}"),
               "profit_on_100": money(profit_cents(10000, odds)), "break_even": pct(p)}
        if odds > 0:
            out["paired_with_same_minus"] = f"versus {-odds:+d} the margin would be {pct(no_vig([odds, -odds])[1])}"
        return out


def lessons_market(m: str) -> str:
    return {"h2h": "Moneyline", "spreads": "Run line", "totals": "Total"}.get(m, m)
