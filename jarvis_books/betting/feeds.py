"""The real data Jarvis bets and learns with, each from its own source and stamped with where and when it came from:
MLB's own Stats API (schedules, probable pitchers, final scores; free), The Odds API (sportsbook moneyline, run line
and totals; needs the author's key, history needs its paid plan) and Kalshi's public market data (no key, read only).
Nothing here can place an order: there are only GET requests to read-only endpoints."""
from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any, Callable, Iterator, Optional

import requests

from jarvis_books.betting.odds import BettingError, check_american

log = logging.getLogger(__name__)
MLB_ROOT = "https://statsapi.mlb.com/api/v1"
ODDS_ROOT = "https://api.the-odds-api.com/v4"
KALSHI_ROOT = "https://external-api.kalshi.com/trade-api/v2"
ODDS_KEY_NAME = "the-odds-api"  # the name in Settings > API keys
MARKETS = {"h2h": "moneyline", "spreads": "run line", "totals": "total"}
UA = "JarvisBookWriter/1 (read-only market data; never places orders)"


class FeedError(BettingError):
    pass


def utc(text: str) -> Optional[dt.datetime]:
    if not text:
        return None
    try:
        t = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def team_key(name: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in name or "").split())


class Http:
    """GET JSON with a timeout and plain-words errors. Tests pass a fake with the same get_json.

    Kalshi's public API allows about 20 reads a second, so requests to one host are spaced by ``GAP_S`` and a
    429 (too many requests) is retried after the server's Retry-After, or a doubling wait, before giving up."""

    GAP_S = {"external-api.kalshi.com": 0.12, "api.elections.kalshi.com": 0.12}
    RETRIES = 4

    def __init__(self, session: Optional[requests.Session] = None, timeout_s: float = 30,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", UA)
        self.timeout_s = timeout_s
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}

    def _pace(self, host: str) -> None:
        gap = self.GAP_S.get(host, 0)
        last = self._last.get(host)
        if gap and last is not None:
            wait = last + gap - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last[host] = self._clock()

    def get_json(self, url: str, params: Optional[dict] = None) -> tuple[Any, dict]:
        host = url.split("/")[2]
        for attempt in range(self.RETRIES + 1):
            self._pace(host)
            try:
                resp = self.session.get(url, params=params or {}, timeout=self.timeout_s,
                                        headers={"Accept": "application/json"})
            except requests.RequestException as exc:
                raise FeedError(f"couldn't reach {host} ({type(exc).__name__})") from exc
            if resp.status_code != 429:
                break
            if attempt == self.RETRIES:
                raise FeedError(f"{host} says too many requests; try again later")
            try:
                wait = float(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = 0.5 * 2 ** attempt
            self._sleep(min(max(wait, 0.1), 30.0))
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("message", "")
            except ValueError:
                msg = ""
            raise FeedError(f"{host} answered {resp.status_code}{': ' + msg if msg else ''}")
        try:
            return resp.json(), dict(resp.headers)
        except ValueError as exc:
            raise FeedError(f"{host} didn't send JSON") from exc


class MLBStats:
    """Schedules, probable pitchers and final scores from MLB's own Stats API."""
    source = "MLB Stats API"

    def __init__(self, http: Http):
        self.http = http

    def schedule(self, start: dt.date, end: dt.date) -> list[dict]:
        data, _ = self.http.get_json(MLB_ROOT + "/schedule", {
            "sportId": 1, "startDate": start.isoformat(), "endDate": end.isoformat(),
            "gameType": "R,F,D,L,W", "hydrate": "linescore,probablePitcher,venue"})
        return [self.game(g) for d in data.get("dates", []) for g in d.get("games", [])]

    @staticmethod
    def game(g: dict) -> dict:
        teams = g.get("teams", {})
        side = {k: teams.get(k, {}) for k in ("away", "home")}
        line = g.get("linescore", {}).get("teams", {})
        status = g.get("status", {})

        def runs(k):
            v = side[k].get("score", line.get(k, {}).get("runs"))
            return None if v is None else int(v)
        return {"game_pk": int(g["gamePk"]), "official_date": g.get("officialDate") or g.get("gameDate", "")[:10],
                "start_utc": g.get("gameDate", ""), "away": side["away"].get("team", {}).get("name", ""),
                "home": side["home"].get("team", {}).get("name", ""),
                "away_id": side["away"].get("team", {}).get("id"), "home_id": side["home"].get("team", {}).get("id"),
                "venue": g.get("venue", {}).get("name", ""), "game_type": g.get("gameType", "R"),
                "state": status.get("abstractGameState", ""), "detailed_state": status.get("detailedState", ""),
                "away_runs": runs("away"), "home_runs": runs("home"),
                "away_pitcher": side["away"].get("probablePitcher", {}).get("fullName", ""),
                "home_pitcher": side["home"].get("probablePitcher", {}).get("fullName", ""),
                "game_number": int(g.get("gameNumber") or 1)}


class OddsAPI:
    """Sportsbook prices from The Odds API. Current odds need any key; history (pregame snapshots of past games)
    needs its paid plan, and a key without it gets an honest 'unavailable', never made-up odds."""
    source = "The Odds API"

    def __init__(self, http: Http, key: Callable[[], Optional[str]]):
        self.http = http
        self.key = key

    def _params(self, **extra) -> dict:
        k = self.key()
        if not k:
            raise FeedError("MLB sportsbook odds need a key from the-odds-api.com: save it in Settings > API keys "
                            f"as {ODDS_KEY_NAME}")
        return {"apiKey": k, "regions": "us", "markets": ",".join(MARKETS), "oddsFormat": "american",
                "dateFormat": "iso", **extra}

    def current(self, now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)
                ) -> tuple[list[dict], str]:
        """Today's prices, stamped by the caller's clock when the answer arrived: a request that crossed first
        pitch may hold in-game prices, so the stamp must not be from before it was sent."""
        data, _ = self.http.get_json(ODDS_ROOT + "/sports/baseball_mlb/odds", self._params())
        return self.rows(data), iso(now())

    def historical(self, at: dt.datetime) -> tuple[list[dict], str]:
        """The closest snapshot at or before `at` (the provider's rule); returns its real timestamp."""
        data, _ = self.http.get_json(ODDS_ROOT + "/historical/sports/baseball_mlb/odds", self._params(date=iso(at)))
        stamp = data.get("timestamp", "")
        snap = utc(stamp)
        if not snap or snap > at:
            raise FeedError("the odds archive sent a snapshot from after the cutoff, so it wasn't used")
        return self.rows(data.get("data", [])), iso(snap)

    @staticmethod
    def rows(events: list[dict]) -> list[dict]:
        out = []
        for e in events or []:
            for book in e.get("bookmakers", []):
                for m in book.get("markets", []):
                    if m.get("key") not in MARKETS:
                        continue
                    for o in m.get("outcomes", []):
                        try:
                            price = check_american(int(round(float(o["price"]))))
                        except (KeyError, TypeError, ValueError):
                            continue
                        out.append({"event_id": e.get("id", ""), "away": e.get("away_team", ""),
                                    "home": e.get("home_team", ""), "commence": e.get("commence_time", ""),
                                    "bookmaker": book.get("title") or book.get("key", ""), "market": m["key"],
                                    "selection": o.get("name", ""), "line": o.get("point"), "american": price,
                                    "book_updated_at": m.get("last_update") or book.get("last_update", "")})
        return out


class Kalshi:
    """Kalshi's public market data (no key, read only): every open market in every category, page by page."""
    source = "Kalshi"

    def __init__(self, http: Http):
        self.http = http

    def pages(self, status: str, cursor: str = "", **extra) -> Iterator[tuple[list[dict], str]]:
        while True:
            params = {"status": status, "limit": 1000, "mve_filter": "exclude", **extra}
            if cursor:
                params["cursor"] = cursor
            data, _ = self.http.get_json(KALSHI_ROOT + "/markets", params)
            cursor = data.get("cursor") or ""
            yield data.get("markets", []), cursor
            if not cursor:
                return

    def events_pages(self, cursor: str = "") -> Iterator[tuple[list[dict], str]]:
        """Open events with their markets nested in: this is where Kalshi says each one's category."""
        while True:
            params = {"status": "open", "limit": 200, "with_nested_markets": "true"}
            if cursor:
                params["cursor"] = cursor
            data, _ = self.http.get_json(KALSHI_ROOT + "/events", params)
            cursor = data.get("cursor") or ""
            yield data.get("events", []), cursor
            if not cursor:
                return

    def series(self, ticker: str) -> dict:
        data, _ = self.http.get_json(f"{KALSHI_ROOT}/series/{ticker}")
        return data.get("series", {})


class Feeds:
    def __init__(self, http: Optional[Http] = None, odds_key: Callable[[], Optional[str]] = lambda: None):
        self.http = http or Http()
        self.mlb = MLBStats(self.http)
        self.odds = OddsAPI(self.http, odds_key)
        self.kalshi = Kalshi(self.http)
