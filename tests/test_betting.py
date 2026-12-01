"""Sports Betting: exact odds math, the play-money MLB simulator (replay, pregame-only slates, tickets,
settlement), the Kalshi + MLB daily learner, Jarvis's tools and the tab. All offline with fake feeds."""
from __future__ import annotations

import datetime as dt
from fractions import Fraction

import pytest

from jarvis_books.assistant.betting_tools import BETTING_DECLARATIONS
from jarvis_books.assistant.permissions import READ, SAFE, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.betting import BettingError, BettingStore, Feeds, Simulator, Tracker, TrackerClock
from jarvis_books.betting.feeds import FeedError, MLBStats, utc
from jarvis_books.betting.odds import cents, implied, money, no_vig, profit_cents, wilson_lower
from jarvis_books.betting.simulator import START_CENTS, five_years_before
from jarvis_books.jobs import JobManager

TODAY = dt.date(2026, 11, 30)


def raw_game(pk, day, away, home, hour=23, state="Final", detailed="Final", ar=None, hr=None, num=1,
             ap="Pitcher A", hp="Pitcher H"):
    teams = {"away": {"team": {"name": away, "id": hash(away) % 1000}, "probablePitcher": {"fullName": ap}},
             "home": {"team": {"name": home, "id": hash(home) % 1000}, "probablePitcher": {"fullName": hp}}}
    if ar is not None:
        teams["away"]["score"], teams["home"]["score"] = ar, hr
    return {"gamePk": pk, "officialDate": day, "gameDate": f"{day}T{hour:02d}:05:00Z", "gameType": "R",
            "gameNumber": num, "teams": teams, "venue": {"name": f"{home} Park"},
            "status": {"abstractGameState": state, "detailedState": detailed}}


class FakeHttp:
    def __init__(self):
        self.games: dict[str, list[dict]] = {}
        self.odds_events: list[dict] = []
        self.odds_stamp = ""
        self.kalshi_pages: list[dict] = []
        self.settled: list[dict] = []
        self.fail_kalshi_page: int | None = None
        self.historical_error = ""
        self.calls: list[tuple[str, dict]] = []

    def get_json(self, url, params=None):
        params = dict(params or {})
        self.calls.append((url, params))
        if url.endswith("/schedule"):
            start, end = dt.date.fromisoformat(params["startDate"]), dt.date.fromisoformat(params["endDate"])
            dates = [{"date": d, "games": g} for d, g in sorted(self.games.items())
                     if start <= dt.date.fromisoformat(d) <= end]
            return {"dates": dates}, {}
        if "/historical/" in url:
            if self.historical_error:
                raise FeedError(self.historical_error)
            return {"timestamp": self.odds_stamp, "data": self.odds_events}, {}
        if url.endswith("/odds"):
            return self.odds_events, {}
        if url.endswith("/events"):
            i = int(params.get("cursor") or 0)
            if self.fail_kalshi_page == i:
                self.fail_kalshi_page = None
                raise FeedError("api.kalshi.com answered 503")
            page = self.kalshi_pages[i]
            return {"events": page, "cursor": str(i + 1) if i + 1 < len(self.kalshi_pages) else ""}, {}
        if url.endswith("/markets"):
            return {"markets": self.settled, "cursor": ""}, {}
        raise AssertionError(url)


def odds_event(away, home, start, ml=(-150, 130), spread=(1.5, -1.5, -160, 140), total=(8.5, -110, -110),
               book="FanDuel"):
    return {"id": f"ev-{away}-{start}", "away_team": away, "home_team": home, "commence_time": start,
            "bookmakers": [{"key": book.lower(), "title": book, "markets": [
                {"key": "h2h", "last_update": "x", "outcomes": [{"name": home, "price": ml[0]},
                                                                  {"name": away, "price": ml[1]}]},
                {"key": "spreads", "outcomes": [{"name": away, "price": spread[2], "point": spread[0]},
                                                {"name": home, "price": spread[3], "point": spread[1]}]},
                {"key": "totals", "outcomes": [{"name": "Over", "price": total[1], "point": total[0]},
                                               {"name": "Under", "price": total[2], "point": total[0]}]}]}]}


def season(http, year=2021, teams=("Seattle Mariners", "Texas Rangers", "Houston Astros", "Oakland Athletics")):
    """A short real-shaped season so the forecast has history: Seattle wins most of its games."""
    pk = year * 1000
    day = dt.date(year, 5, 1)
    for i in range(30):
        d = (day + dt.timedelta(days=i)).isoformat()
        a, b, c, e = teams
        http.games[d] = [raw_game(pk + 2 * i, d, b, a, ar=2, hr=5), raw_game(pk + 2 * i + 1, d, e, c, ar=4, hr=3)]


@pytest.fixture
def env(tmp_path):
    http = FakeHttp()
    season(http)
    key = {"value": None}
    store = BettingStore(tmp_path)
    feeds = Feeds(http, odds_key=lambda: key["value"])
    clock = {"today": TODAY, "now": dt.datetime(2026, 11, 30, 12, tzinfo=dt.timezone.utc)}
    sim = Simulator(store, feeds, today=lambda: clock["today"], now=lambda: clock["now"])
    yield http, store, sim, key, clock
    store.close()


def replay_day(http, day="2022-04-08"):
    http.games[day] = [raw_game(9001, day, "Texas Rangers", "Seattle Mariners", ar=3, hr=4),
                       raw_game(9002, day, "Oakland Athletics", "Houston Astros", ar=5, hr=5 + 2)]
    return day


# ---- odds math -----------------------------------------------------------------------------------
def test_american_odds_math_is_exact():
    assert implied(-150) == Fraction(3, 5) and implied(125) == Fraction(4, 9)
    assert profit_cents(10000, 125) == 12500 and profit_cents(10000, -150) == 6666  # rounded down, never up
    assert profit_cents(5000, -110) == 4545 and profit_cents(1, 150) == 1
    fair, margin = no_vig([-110, -110])
    assert fair == [Fraction(1, 2), Fraction(1, 2)] and margin == Fraction(1, 21)
    assert cents("$100") == 10000 and cents("12.34") == 1234 and money(-123456) == "-$1,234.56"
    for bad in ("0", "-5", "1.005", "abc"):
        with pytest.raises(BettingError):
            cents(bad)
    for bad in (0, 50, -99):
        with pytest.raises(BettingError):
            implied(bad)
    assert wilson_lower(0, 0) == 0 and 0.5 < wilson_lower(70, 100) < 0.7


def test_replay_starts_five_years_back_even_on_leap_day():
    assert five_years_before(dt.date(2026, 11, 30)) == dt.date(2021, 11, 30)
    assert five_years_before(dt.date(2028, 2, 29)) == dt.date(2023, 2, 28)


def test_migration_creates_its_own_database(tmp_path):
    store = BettingStore(tmp_path)
    tables = {r["name"] for r in store.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"sessions", "games", "odds", "forecasts", "tickets", "scan_runs", "quotes", "candidates"} <= tables
    assert store.db.query_one("PRAGMA user_version")[0] == 2 and (tmp_path / "betting.db").exists()
    store.close()


def test_a_version_1_database_is_upgraded_in_place(tmp_path):
    import jarvis_books.betting.store as store_mod
    from jarvis_books.storage.db import Database
    old = Database(tmp_path / "betting.db", migrations={1: store_mod.MIGRATIONS[1]})
    old.execute("INSERT INTO sessions (created_at, start_date, sim_date, end_date, start_cents, balance_cents, "
                "model_version) VALUES (1, '2021-11-30', '2022-04-07', '2026-11-30', 600000, 600000, 'v')")
    old.close()
    store = BettingStore(tmp_path)
    row = store.db.query_one("SELECT * FROM sessions")
    assert store.db.schema_version == 2 and row["live_since"] is None and row["balance_cents"] == 600000
    store.close()


def test_mlb_parser_reads_scores_pitchers_and_doubleheaders():
    g = MLBStats.game(raw_game(5, "2022-07-04", "A", "B", ar=1, hr=2, num=2))
    assert (g["away_runs"], g["home_runs"], g["game_number"], g["home_pitcher"]) == (1, 2, 2, "Pitcher H")
    later = raw_game(6, "2022-07-04", "A", "B", state="Preview", detailed="Scheduled")
    assert MLBStats.game(later)["home_runs"] is None


# ---- the simulator -------------------------------------------------------------------------------
def test_start_gives_6000_and_skips_the_offseason(env):
    http, store, sim, key, clock = env
    replay_day(http)
    s = sim.start()
    assert s["bankroll"] == "$6,000.00" and s["replay_from"] == "2021-11-30" and s["game_day"] == "2022-04-08"
    assert s["mode"] == "replay" and sim.session()["balance_cents"] == START_CENTS == 600000
    assert sim.start()["resumed"] is True  # saying it twice doesn't wipe the game
    assert sim.start(reset=True)["resumed"] is False


def test_slate_is_pregame_only_and_the_forecast_never_sees_the_result(env):
    http, store, sim, key, clock = env
    day = replay_day(http)
    sim.start()
    slate = sim.slate()
    assert [g["matchup"] for g in slate["games"]] == ["Texas Rangers at Seattle Mariners",
                                                        "Oakland Athletics at Houston Astros"]
    text = repr(slate)
    assert "away_runs" not in text and "home_runs" not in text and "Final" not in text
    sea = slate["games"][0]["jarvis"]
    assert sea["pick"] == "Seattle Mariners" and sea["model"] == "mlb-elo-v1"
    f = store.row(store.db.query_one("SELECT * FROM forecasts WHERE game_pk=9001"))
    assert f["cutoff_utc"] == f"{day}T00:00:00" and f["inputs"]["games_used"] == 60  # 2021 games only
    assert "earlier finished games" in sea["why"] and "not a sure thing" in sea["why"]


def test_not_enough_information_is_said_plainly(env):
    http, store, sim, key, clock = env
    http.games = {"2022-04-08": [raw_game(1, "2022-04-08", "New York Mets", "Miami Marlins", ar=1, hr=0)]}
    sim.start()
    j = sim.slate()["games"][0]["jarvis"]
    assert j["pick"] is None and j["why"].startswith("Not enough information")


def test_no_key_means_no_odds_and_no_bets(env):
    http, store, sim, key, clock = env
    replay_day(http)
    sim.start()
    slate = sim.slate()
    assert "Settings > API keys" in slate["odds_note"] and all(g["odds"] == [] for g in slate["games"])
    with pytest.raises(BettingError, match="never makes up a price"):
        sim.bet("Mariners", "moneyline", "Mariners", "100")
    assert sim.session()["balance_cents"] == START_CENTS


def _with_odds(env, stamp="2022-04-08T22:55:00Z", **kw):
    http, store, sim, key, clock = env
    day = replay_day(http)
    key["value"] = "secret-key"
    http.odds_stamp = stamp
    http.odds_events = [odds_event("Texas Rangers", "Seattle Mariners", f"{day}T23:05:00Z", **kw),
                        odds_event("Oakland Athletics", "Houston Astros", f"{day}T23:05:00Z")]
    sim.start()
    return sim.slate()


def test_archived_odds_are_matched_stamped_and_bet_at_the_ticket_price(env):
    http, store, sim, key, clock = env
    slate = _with_odds(env)
    sea = slate["games"][0]
    assert {"bet": "Moneyline: Seattle Mariners", "price": "-150", "implied": "60.0%", "book": "FanDuel",
            "as_of": "2022-04-08T22:55:00Z"}.items() <= sea["odds"][0].items() or any(
        o["bet"] == "Moneyline: Seattle Mariners" and o["price"] == "-150" for o in sea["odds"])
    hist = [c for c in http.calls if "/historical/" in c[0]]
    assert len(hist) == 1 and hist[0][1]["date"] == "2022-04-08T22:55:00Z"  # 10 minutes before first pitch
    sim.slate()
    assert len([c for c in http.calls if "/historical/" in c[0]]) == 1  # the paid archive is asked once a day
    out = sim.bet("Mariners", "moneyline", "Seattle Mariners", "$150")
    t = out["ticket"]
    assert not out["duplicate"] and t["stake"] == "$150.00" and t["to_win"] == "$100.00" and "-150" in t["bet"]
    assert sim.session()["balance_cents"] == START_CENTS - 15000
    again = sim.bet("Mariners", "moneyline", "Seattle Mariners", "$150")
    assert again["duplicate"] and sim.session()["balance_cents"] == START_CENTS - 15000
    assert "secret-key" not in repr(slate) + repr(out)


def test_snapshot_from_after_the_cutoff_is_refused(env):
    slate = _with_odds(env, stamp="2022-04-09T01:00:00Z")
    assert "archived odds unavailable" in slate["odds_note"] and all(g["odds"] == [] for g in slate["games"])


def test_doubleheader_odds_never_guess_which_game(env):
    http, store, sim, key, clock = env
    day = "2022-04-08"
    http.games[day] = [raw_game(1, day, "Texas Rangers", "Seattle Mariners", hour=17),
                       raw_game(2, day, "Texas Rangers", "Seattle Mariners", hour=21, num=2)]
    key["value"] = "k"
    http.odds_stamp = "2022-04-08T16:00:00Z"
    http.odds_events = [odds_event("Texas Rangers", "Seattle Mariners", f"{day}T19:00:00Z")]
    sim.start()
    sim.slate()
    assert store.db.query_one("SELECT COUNT(*) FROM odds")[0] == 0
    assert store.db.query_one("SELECT reason FROM odds_gaps")["reason"] == "ambiguous"


def test_bets_refuse_bad_markets_stakes_and_too_much_money(env):
    http, store, sim, key, clock = env
    _with_odds(env)
    with pytest.raises(BettingError, match="moneyline, run line and total"):
        sim.bet("Mariners", "parlay", "Mariners", "10")
    with pytest.raises(BettingError, match="more than"):
        sim.bet("Mariners", "moneyline", "Mariners", "6000.01")
    with pytest.raises(BettingError, match="no game"):
        sim.bet("Yankees", "moneyline", "Yankees", "10")


def test_settlement_win_push_loss_and_void_in_cents(env):
    http, store, sim, key, clock = env
    _with_odds(env, spread=(1.0, -1.0, -120, 100), total=(7.0, -105, -115))
    ml = sim.bet("Mariners", "moneyline", "Seattle Mariners", "100")["ticket"]      # SEA 4-3: won +66.66
    rl = sim.bet("Mariners", "run line", "Seattle Mariners", "50")["ticket"]        # -1 by 1: push
    tot = sim.bet("Mariners", "total", "under", "21")["ticket"]                     # 7 runs on 7: push
    hou = sim.bet("Astros", "total", "over", "10")["ticket"]                        # 12 runs over 8.5: won
    oak = sim.bet("Astros", "moneyline", "Oakland Athletics", "25")["ticket"]       # lost
    out = sim.settle()
    got = {t["id"]: (t["status"], t["result"]) for t in out["settled"]}
    assert got[ml["id"]] == ("won", "$66.66") and got[rl["id"]] == ("push", "$0.00")
    assert got[tot["id"]] == ("push", "$0.00") and got[hou["id"]] == ("won", "$9.09")
    assert got[oak["id"]] == ("lost", "-$25.00")
    assert sim.session()["balance_cents"] == START_CENTS + 6666 + 909 - 2500
    s = sim.status()
    assert s["record"] == "2-1-2" and s["open_bets"] == 0 and s["profit"] == "$50.75"
    assert sim.settle()["settled"] == []  # settling twice never pays twice
    assert sim.session()["balance_cents"] == START_CENTS + 6666 + 909 - 2500


def test_postponed_games_are_void_and_refund(env):
    http, store, sim, key, clock = env
    _with_odds(env)
    t = sim.bet("Mariners", "moneyline", "Seattle Mariners", "100")["ticket"]
    http.games["2022-04-08"][0] = raw_game(9001, "2022-04-08", "Texas Rangers", "Seattle Mariners",
                                           state="Final", detailed="Postponed")
    store.db.execute("UPDATE schedule_days SET settled=0")
    out = sim.settle()
    assert out["settled"][0]["status"] == "void" and sim.session()["balance_cents"] == START_CENTS
    assert t["id"] == out["settled"][0]["id"]


def test_advance_settles_and_moves_to_the_next_game_day(env):
    http, store, sim, key, clock = env
    replay_day(http)
    replay_day(http, "2022-04-11")
    http.games["2022-04-11"] = [raw_game(9101, "2022-04-11", "Seattle Mariners", "Texas Rangers", ar=1, hr=0)]
    sim.start()
    out = sim.advance()
    assert out["advanced"] and out["game_day"] == "2022-04-11"


def test_live_mode_closes_betting_at_first_pitch(env):
    http, store, sim, key, clock = env
    day = TODAY.isoformat()
    http.games = {day: [raw_game(7, day, "Texas Rangers", "Seattle Mariners", hour=11, state="Live",
                                 detailed="In Progress")]}
    key["value"] = "k"
    http.odds_events = [odds_event("Texas Rangers", "Seattle Mariners", f"{day}T11:05:00Z")]
    store_sid = sim.start()
    store.db.execute("UPDATE sessions SET sim_date=?", (day,))
    assert sim.status()["mode"] == "live"
    slate = sim.slate()
    assert slate["games"][0]["status"] == "started - betting closed"
    with pytest.raises(BettingError, match="started"):
        sim.bet("Mariners", "moneyline", "Seattle Mariners", "10")
    assert store_sid


def test_a_game_watched_live_stays_closed_after_midnight(env):
    http, store, sim, key, clock = env
    day = TODAY.isoformat()
    http.games = {day: [raw_game(8, day, "Texas Rangers", "Seattle Mariners", hour=23, state="Preview",
                                 detailed="Scheduled")]}
    key["value"] = "k"
    http.odds_events = [odds_event("Texas Rangers", "Seattle Mariners", f"{day}T23:05:00Z")]
    sim.start()
    store.db.execute("UPDATE sessions SET sim_date=?", (day,))
    assert sim.slate()["games"][0]["odds"]  # prices saved at noon, before first pitch
    http.games[day] = [raw_game(8, day, "Texas Rangers", "Seattle Mariners", hour=23, ar=1, hr=6)]
    clock["today"] = TODAY + dt.timedelta(days=1)
    clock["now"] = dt.datetime(2026, 12, 1, 6, tzinfo=dt.timezone.utc)
    assert sim.status()["mode"] == "replay"
    with pytest.raises(BettingError, match="started"):
        sim.bet("Mariners", "moneyline", "Seattle Mariners", "10")


def test_advancing_into_today_closes_at_first_pitch_even_if_never_opened(env):
    http, store, sim, key, clock = env
    today, yday = TODAY.isoformat(), (TODAY - dt.timedelta(days=1)).isoformat()
    http.games = {yday: [raw_game(9, yday, "Houston Astros", "Oakland Athletics", hour=20, ar=2, hr=1)],
                  today: [raw_game(10, today, "Texas Rangers", "Seattle Mariners", hour=23, state="Preview",
                                   detailed="Scheduled")]}
    sim.start()
    store.db.execute("UPDATE sessions SET sim_date=?", (yday,))
    assert sim.advance()["advanced"] and sim.session()["sim_date"] == today
    g = sim._find_game(today, "Mariners")
    sim.save_odds(sim.feeds.odds.rows([odds_event("Texas Rangers", "Seattle Mariners", g["start_utc"])]),
                  f"{today}T12:00:00Z", [g])  # the daily learner's pregame prices
    clock["today"] = TODAY + dt.timedelta(days=1)
    clock["now"] = dt.datetime(2026, 12, 1, 6, tzinfo=dt.timezone.utc)
    with pytest.raises(BettingError, match="started"):
        sim.bet("Mariners", "moneyline", "Seattle Mariners", "10")


def test_a_day_priced_by_the_daily_learner_is_still_bettable_in_replay(env):
    http, store, sim, key, clock = env
    slate = _with_odds(env)  # replay day 2022-04-08 with pregame prices
    g = sim._find_game(sim.session()["sim_date"], "Mariners")
    store.db.execute("UPDATE odds SET fetched_at=?", (utc(g["start_utc"]).timestamp() - 3600,))  # saved pregame
    assert sim.session()["live_since"] is None and slate["games"][0]["odds"]
    assert sim.bet("Mariners", "moneyline", "Seattle Mariners", "10")["ticket"]


def test_walk_forward_scores_the_newest_results(learner):
    http, store, tr, t = learner
    run = tr._run("kalshi")
    for i in range(150):
        tr._quote(run["id"], source="kalshi", market_id=f"M{i}", family="kalshi:Economics:yes", category="Economics",
                  title="m", selection="yes", price=0.40, probability=0.40, depth=50, observed_at=t["now"] + i * 100)
        store.db.execute("UPDATE quotes SET settled_at=?, outcome=? WHERE market_id=?",
                         (t["now"] + i * 100 + 50, int(i % 5 != 0), f"M{i}"))
    assert tr.walk_forward(limit=20)["tested"] == 20


def test_a_moved_line_is_no_longer_bettable(env):
    http, store, sim, key, clock = env
    slate = _with_odds(env, total=(8.5, -110, -110))
    game = slate["games"][0]
    g = sim._find_game(sim.session()["sim_date"], "Mariners")
    rows = [r for r in sim.feeds.odds.rows([odds_event("Texas Rangers", "Seattle Mariners", g["start_utc"],
                                                        total=(9.0, -105, -115))])]
    sim.save_odds(rows, "2022-04-08T23:00:00Z", [g])
    totals = [o for o in sim.odds_for(g) if o["market"] == "totals"]
    assert {o["line"] for o in totals} == {9.0} and game
    with pytest.raises(BettingError, match="no real odds"):
        sim.bet("Mariners", "total", "over", "10", line=8.5)
    assert "9" in sim.bet("Mariners", "total", "over", "10")["ticket"]["bet"]


def test_a_blank_pick_is_refused(env):
    http, store, sim, key, clock = env
    _with_odds(env)
    with pytest.raises(BettingError, match="say what to bet on"):
        sim.bet("Mariners", "moneyline", "", "10")
    assert sim.session()["balance_cents"] == START_CENTS


def test_a_refused_archive_request_is_retried_after_a_day(env, monkeypatch):
    import jarvis_books.betting.simulator as simmod
    http, store, sim, key, clock = env
    http.historical_error = "api.the-odds-api.com answered 401: historical data needs a paid plan"
    first = _with_odds(env)
    assert "archived odds unavailable" in first["odds_note"]
    asked = lambda: len([c for c in http.calls if "/historical/" in c[0]])  # noqa: E731
    sim.slate()
    assert asked() == 1  # cached for now
    http.historical_error = ""
    real = simmod.time.time()
    monkeypatch.setattr(simmod.time, "time", lambda: real + simmod.ARCHIVE_RETRY_S + 1)
    assert sim.slate()["games"][0]["odds"] and asked() == 2


def test_network_errors_on_the_archive_are_not_cached(env):
    http, store, sim, key, clock = env
    http.historical_error = "couldn't reach api.the-odds-api.com (ConnectionError)"
    _with_odds(env)
    http.historical_error = ""
    assert sim.slate()["games"][0]["odds"]


def test_lessons_and_odds_explanations_are_fixed_and_exact(env):
    http, store, sim, key, clock = env
    replay_day(http)
    sim.start()
    first = sim.lesson()
    assert first["lesson"] == "moneyline" and "$66.66" in first["text"]
    assert sim.lesson()["lesson"] == "american odds"
    assert sim.lesson("what is the vig")["lesson"] == "vig"
    assert "4.8%" in sim.lesson("vig")["text"]
    assert sim.lesson(action="pause") == {"lessons": "paused"}
    e = Simulator.explain_price(125)
    assert e["means"] == "a $100 bet wins $125" and e["profit_on_100"] == "$125.00" and e["break_even"] == "44.4%"


# ---- the Kalshi + MLB learner --------------------------------------------------------------------
def market(ticker, yes_ask="0.40", no_ask="0.62", size="100.00"):
    return {"ticker": ticker, "status": "active", "title": f"Will {ticker} happen?", "yes_ask_dollars": yes_ask,
            "no_ask_dollars": no_ask, "yes_bid_dollars": "0.38", "no_bid_dollars": "0.60", "yes_ask_size_fp": size,
            "no_ask_size_fp": size, "close_time": "2026-12-01T00:00:00Z", "rules_primary": "Resolves Yes if..."}


def event(i, category, markets):
    return {"event_ticker": f"EV{i}", "category": category, "series_ticker": f"S{i}", "title": f"Event {i}",
            "settlement_sources": [{"name": "Official"}], "markets": markets}


@pytest.fixture
def learner(env):
    http, store, sim, key, clock = env
    t = {"now": 1_000_000.0}
    tr = Tracker(store, sim.feeds, sim, now=lambda: t["now"])
    return http, store, tr, t


def test_kalshi_scan_reads_every_page_and_every_category(learner):
    http, store, tr, t = learner
    http.kalshi_pages = [[event(1, "Economics", [market("A"), market("B")])],
                         [event(2, "Climate and Weather", [market("C", yes_ask="0", no_ask="0")])]]
    out = tr.scan_kalshi()
    assert out == {"status": "complete", "pages": 2, "rows": 6}
    c = store.db.query_one("SELECT price, detail FROM quotes WHERE market_id='C' AND selection='yes'")
    assert c["price"] == pytest.approx(0.40) and '"opposite bid"' in c["detail"]  # 1 - the 0.60 NO bid
    cats = {r[0] for r in store.db.query("SELECT DISTINCT category FROM quotes")}
    assert cats == {"Economics", "Climate and Weather"}
    assert tr.scan_kalshi()["already"]  # once a day


def test_kalshi_keeps_only_buyable_prices_and_rules_once(learner):
    http, store, tr, t = learner
    http.kalshi_pages = [[event(1, "Economics", [market("A", yes_ask="0.999"), market("B", size="0.00"),
                                                 market("D")])]]
    assert tr.scan_kalshi()["rows"] == 3  # A: only NO; B: neither ask has contracts; D: both sides
    sides = {(r[0], r[1]) for r in store.db.query("SELECT market_id, selection FROM quotes")}
    assert sides == {("A", "no"), ("D", "yes"), ("D", "no")}
    rules = store.db.query("SELECT ticker, rules, settlement_sources FROM kalshi_markets JOIN kalshi_events "
                           "USING(event_id) ORDER BY ticker")
    assert [r[0] for r in rules] == ["A", "D"] and rules[1][1] == "Resolves Yes if..."
    assert "Official" in rules[1][2] and store.db.query_one("SELECT COUNT(*) FROM kalshi_events")[0] == 1
    assert all("rules" not in r[0] for r in store.db.query("SELECT detail FROM quotes"))


def test_unchanged_kalshi_prices_are_marked_seen_not_saved_again(learner):
    http, store, tr, t = learner
    http.kalshi_pages = [[event(1, "Economics", [market("A"), market("B")])]]
    tr.scan_kalshi()
    t["now"] += 86_400
    http.kalshi_pages = [[event(1, "Economics", [market("A"), market("B", yes_ask="0.45")])]]
    out = tr.scan_kalshi()
    assert out["status"] == "complete" and out["rows"] == 1  # only B's new YES price
    today = store.db.query_one("SELECT MAX(id) AS id FROM scan_runs")["id"]
    seen = {(r[0], r[1], r[2]) for r in store.db.query(
        "SELECT market_id, selection, price FROM quotes WHERE seen_run=?", (today,))}
    assert seen == {("A", "yes", 0.40), ("A", "no", 0.62), ("B", "yes", 0.45), ("B", "no", 0.62)}
    assert store.db.query_one("SELECT COUNT(*) AS n FROM quotes")["n"] == 5


def test_a_failed_page_leaves_a_partial_scan_that_resumes(learner):
    http, store, tr, t = learner
    http.kalshi_pages = [[event(1, "Economics", [market("A")])], [event(2, "Sports", [market("B")])]]
    http.fail_kalshi_page = 1
    first = tr.scan_kalshi()
    assert first["status"] == "partial" and "503" in first["why"] and first["rows"] == 2
    second = tr.scan_kalshi()
    assert second["status"] == "complete" and second["rows"] == 4
    pages = [c[1].get("cursor") for c in http.calls if c[0].endswith("/events")]
    assert pages == [None, "1", "1"]  # the retry starts at the failed page, not page 1


def _history(store, tr, t, n=40, wins=30, price=0.40, family="kalshi:Economics:yes"):
    run = tr._run("kalshi")
    for i in range(n):
        tr._quote(run["id"], source="kalshi", market_id=f"OLD{i}", family=family, category="Economics",
                  title="old", selection="yes", price=price, probability=price, depth=50, observed_at=t["now"])
    store.db.execute("UPDATE quotes SET settled_at=?, outcome=(CAST(SUBSTR(market_id, 4) AS INTEGER) < ?) WHERE "
                     "market_id LIKE 'OLD%'", (t["now"] + 10, wins))
    tr._finish(run["id"], "complete")


def test_settlement_grades_both_sides_and_keeps_voids(learner):
    http, store, tr, t = learner
    http.kalshi_pages = [[event(1, "Economics", [market("A"), market("B")])]]
    tr.scan_kalshi()
    http.settled = [{"ticker": "A", "result": "yes"}, {"ticker": "B", "result": "scalar"}]
    t["now"] += 86400
    assert tr.settle_kalshi() == {"graded": 4}
    rows = {(r["market_id"], r["selection"]): (r["outcome"], r["settlement"]) for r in
            store.db.query("SELECT * FROM quotes")}
    assert rows[("A", "yes")] == (1, "yes") and rows[("A", "no")] == (0, "yes") and rows[("B", "yes")] == (None,
                                                                                                         "scalar")
    since = [c[1] for c in http.calls if c[0].endswith("/markets")][0]["min_settled_ts"]
    assert since <= 1_000_000 - 3600  # catches up from the oldest unsettled quote


def test_ranking_needs_a_fee_and_uses_only_earlier_settled_results(learner):
    http, store, tr, t = learner
    _history(store, tr, t)                       # yesterday: 30 of 40 YES at $0.40 won
    t["now"] += 86400
    http.kalshi_pages = [[event(1, "Economics", [market("NEW", yes_ask="0.41", no_ask="0.61")])]]
    tr.scan_kalshi()
    r = tr.rank()
    assert r["candidates"] == [] and "fee estimate" in r["notes"][0]
    tr.configure(kalshi_fee="0.02")
    r = tr.rank()
    top = r["candidates"][0]
    assert top["id"] == "NEW" and top["side"] == "yes" and top["earlier_results"] == 40
    assert top["rules"] == "Resolves Yes if..." and top["settled_by"] == "Official"
    assert top["price_seen"].endswith("UTC")
    assert float(top["cautious_value_per_dollar"]) == pytest.approx(wilson_lower(30, 40) - 0.43, abs=1e-3)
    assert "can lose" in r["warning"] and store.db.query_one("SELECT COUNT(*) FROM candidates")[0] == 1
    # results settled after today's scan started are not used for today's ranking
    store.db.execute("UPDATE quotes SET settled_at=? WHERE market_id LIKE 'OLD%'", (t["now"] + 5,))
    assert tr.rank()["candidates"] == []


def test_thin_or_bad_evidence_gives_no_candidates(learner):
    http, store, tr, t = learner
    _history(store, tr, t, n=40, wins=14)        # 35% at a 40-cent price: no edge
    t["now"] += 86400
    tr.configure(kalshi_fee="0.01")
    http.kalshi_pages = [[event(1, "Economics", [market("NEW", yes_ask="0.41")])]]
    tr.scan_kalshi()
    r = tr.rank()
    assert r["candidates"] == [] and r["why"].startswith("no qualifying candidates")
    with pytest.raises(ValueError):
        tr.configure(kalshi_fee="2")


def test_walk_forward_scores_each_result_from_earlier_ones_only(learner):
    http, store, tr, t = learner
    run = tr._run("kalshi")
    for i in range(150):  # one market a day: seen, then settled before the next one is seen
        tr._quote(run["id"], source="kalshi", market_id=f"M{i}", family="kalshi:Economics:yes", category="Economics",
                  title="m", selection="yes", price=0.40, probability=0.40, depth=50, observed_at=t["now"] + i * 100)
        store.db.execute("UPDATE quotes SET settled_at=?, outcome=? WHERE market_id=?",
                         (t["now"] + i * 100 + 50, int(i % 5 != 0), f"M{i}"))
    tr._quote(run["id"], source="kalshi", market_id="M0", family="kalshi:Economics:yes", category="Economics",
              title="m", selection="yes", price=0.45, probability=0.45, depth=50, observed_at=t["now"] + 20)
    v = tr.walk_forward()
    assert v["tested"] == 149 and v["learner_brier"] < v["price_brier"]  # M0's second quote isn't a new result


def test_walk_forward_never_uses_results_settled_after_a_quote_was_seen(learner):
    http, store, tr, t = learner
    _history(store, tr, t, n=150, wins=120)  # all seen at once, all settled later: nothing was known in advance
    assert tr.walk_forward()["tested"] == 0


def test_ranking_counts_an_outcome_once_however_many_quotes(learner):
    http, store, tr, t = learner
    run = tr._run("kalshi")
    for i in range(40):  # 40 quotes of the same market at the same price
        tr._quote(run["id"], source="kalshi", market_id="SAME", family="kalshi:Economics:yes", category="Economics",
                  title="same", selection="yes", price=0.40, probability=0.40, depth=50, observed_at=t["now"])
    store.db.execute("UPDATE quotes SET settled_at=?, outcome=1", (t["now"] + 10,))
    assert list(tr.history(t["now"] + 20).values()) == [(1, 1)]


def test_mlb_learning_without_a_key_is_unavailable_and_grades_with_a_key(learner, env):
    http, store, tr, t = learner
    _, _, sim, key, clock = env
    assert tr.scan_mlb()["status"] == "unavailable"
    day = dt.date.fromtimestamp(t["now"] + 86400 * 2).isoformat()
    t["now"] += 86400 * 2
    store.db.execute("DELETE FROM scan_runs WHERE source='mlb'")
    http.games[day] = [raw_game(77, day, "Texas Rangers", "Seattle Mariners", hour=23, state="Preview",
                                detailed="Scheduled")]
    key["value"] = "k"
    http.odds_events = [odds_event("Texas Rangers", "Seattle Mariners", f"{day}T23:05:00Z")]
    sim.now = lambda: dt.datetime.fromtimestamp(t["now"], dt.timezone.utc)
    import jarvis_books.betting.feeds as feeds_mod
    real_iso = feeds_mod.iso
    feeds_mod_now = dt.datetime.fromtimestamp(t["now"], dt.timezone.utc).replace(hour=12)
    tr.feeds.odds.current = lambda now=None: (tr.feeds.odds.rows(http.odds_events), real_iso(feeds_mod_now))
    assert tr.scan_mlb()["rows"] == 6
    http.games[day] = [raw_game(77, day, "Texas Rangers", "Seattle Mariners", hour=23, ar=2, hr=6)]
    store.db.execute("UPDATE schedule_days SET settled=0")
    t["now"] += 86400
    assert tr.settle_mlb()["graded"] == 6
    got = {(r["family"], r["selection"]): r["settlement"] for r in store.db.query("SELECT * FROM quotes")}
    assert got[("mlb:h2h", "Seattle Mariners")] == "won" and got[("mlb:spreads", "Texas Rangers")] == "lost"
    assert got[("mlb:totals", "Under")] == "won"


def test_daily_clock_runs_once_a_day(learner):
    http, store, tr, t = learner
    http.kalshi_pages = [[event(1, "Economics", [market("A")])]]
    clock = TrackerClock(tr, lambda: True, start_delay=0, check_every=3600)
    assert clock.tick() is not None and clock.tick() is None
    off = TrackerClock(tr, lambda: False)
    t["now"] += 86400
    assert off.tick() is None


# ---- Jarvis's tools -----------------------------------------------------------------------------
def test_tools_are_read_or_play_money_only(library, env):
    http, store, sim, key, clock = env
    names = {d["name"] for d in BETTING_DECLARATIONS}
    assert all(level_of(n) in (READ, SAFE) for n in names)
    assert level_of("kalshi_scan") == SAFE  # it writes learning data and spends the odds quota
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    box.betting_sim = sim
    box.betting_tracker = Tracker(store, sim.feeds, sim)
    replay_day(http)
    chosen = {d["name"] for d in box.select("bet $100 on the mariners moneyline")}
    assert {"sports_bet", "sports_games"} <= chosen
    assert box.call("sports_game_start", {})["bankroll"] == "$6,000.00"
    r = box.call("sports_bet", {"game": "Mariners", "market": "moneyline", "pick": "Mariners", "stake": "100"})
    assert r["placed"] is False and "never makes up a price" in r["why"]
    r = box.call("sports_bet", {"market": "moneyline", "pick": "Mariners", "stake": "100"})  # game from the pick
    assert r["placed"] is False and "never makes up a price" in r["why"]
    r = box.call("sports_bet", {"market": "total", "pick": "over", "stake": "100"})
    assert r["placed"] is False and "which game" in r["why"]
    assert box.call("sports_explain_odds", {"price": 125})["break_even"] == "44.4%"
    fee = box.call("kalshi_settings", {"fee": "2 cents"})
    assert fee["kalshi_fee"] == "0.02"
    assert "no-vig" in box.call("sports_lesson", {"topic": "vig"})["text"]


# ---- the Sports Betting tab ------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _wait(qapp, page, until):
    import time
    for _ in range(400):
        qapp.processEvents()
        if not page.busy and until():
            return
        time.sleep(0.01)
    raise AssertionError("the tab didn't finish")


def test_sports_tab_starts_shows_games_bets_and_ranks(qapp, env):
    from jarvis_books.ui.sports_tab import SportsTab
    http, store, sim, key, clock = env
    _with_odds(env)
    tracker = Tracker(store, sim.feeds, sim)
    tab = SportsTab(sim, tracker)
    assert [tab.pages.tabText(i) for i in range(tab.pages.count())] == ["MLB Betting Simulator",
                                                                        "Kalshi RSI Scanner"]
    page = tab.mlb
    page.start_btn.click()
    _wait(qapp, page, lambda: "Bankroll" in page.state.text())
    assert "$6,000.00" in page.state.text()
    page.games_btn.click()
    _wait(qapp, page, lambda: page.games.rowCount() == 2)
    assert page.games.item(0, 0).text() == "Texas Rangers at Seattle Mariners"
    page.games.selectRow(0)
    assert page.odds.rowCount() == 6
    page.pick.setText("Seattle Mariners")
    page.stake.setValue(150)
    page.bet_btn.click()
    _wait(qapp, page, lambda: page.tickets.rowCount() == 1)
    assert "Placed" in page.out.toPlainText() and "$5,850.00" in page.state.text()
    page.settle_btn.click()
    _wait(qapp, page, lambda: page.tickets.item(0, 5).text() == "won")
    assert "$6,100.00" in page.state.text()
    k = tab.kalshi
    http.kalshi_pages = [[event(1, "Economics", [market("A")])]]
    k.fee.setText("0.02")
    k.save()
    assert tracker.opt("kalshi_fee") == "0.02"
    k.scan_btn.click()
    _wait(qapp, k, lambda: "Kalshi: complete" in k.out.toPlainText())
    assert "no qualifying candidates" in k.out.toPlainText()
    tab.shutdown()


# ---- real HTTP pacing ------------------------------------------------------------------------------
class _Resp:
    def __init__(self, code, body=None, headers=None):
        self.status_code, self._body, self.headers = code, body or {}, headers or {}

    def json(self):
        return self._body


class _Session:
    def __init__(self, replies):
        self.headers, self.replies, self.calls = {}, list(replies), 0

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls += 1
        return self.replies.pop(0)


def _http(replies):
    from jarvis_books.betting.feeds import Http
    t = {"now": 0.0, "slept": []}

    def sleep(s):
        t["slept"].append(round(s, 3))
        t["now"] += s
    return Http(_Session(replies), sleep=sleep, clock=lambda: t["now"]), t


def test_http_retries_too_many_requests_after_retry_after():
    http, t = _http([_Resp(429, headers={"Retry-After": "2"}), _Resp(429), _Resp(200, {"ok": 1})])
    data, _ = http.get_json("https://external-api.kalshi.com/trade-api/v2/markets")
    assert data == {"ok": 1} and http.session.calls == 3
    assert 2.0 in t["slept"] and 1.0 in t["slept"]


def test_http_gives_up_in_plain_words_after_retries():
    from jarvis_books.betting.feeds import FeedError, Http
    http, _ = _http([_Resp(429)] * (Http.RETRIES + 1))
    with pytest.raises(FeedError, match="too many requests"):
        http.get_json("https://external-api.kalshi.com/trade-api/v2/markets")


def test_http_spaces_kalshi_requests_but_not_mlb():
    http, t = _http([_Resp(200, {})] * 4)
    http.get_json("https://external-api.kalshi.com/trade-api/v2/events")
    http.get_json("https://external-api.kalshi.com/trade-api/v2/events")
    assert t["slept"] == [0.12]
    http.get_json("https://statsapi.mlb.com/api/v1/schedule")
    http.get_json("https://statsapi.mlb.com/api/v1/schedule")
    assert t["slept"] == [0.12]


def test_http_reports_provider_error_message():
    from jarvis_books.betting.feeds import FeedError
    http, _ = _http([_Resp(401, {"message": "API key is not valid"})])
    with pytest.raises(FeedError, match="answered 401: API key is not valid"):
        http.get_json("https://api.the-odds-api.com/v4/sports/baseball_mlb/odds")


def test_streak_words():
    from jarvis_books.betting.simulator import _streak
    assert [_streak(0, "won"), _streak(1, "won"), _streak(3, "won"), _streak(1, "lost"), _streak(2, "lost")] == \
        ["none", "1 win", "3 wins", "1 loss", "2 losses"]


def test_sports_tab_says_why_there_are_no_odds(qapp, env):
    from jarvis_books.ui.sports_tab import SportsTab
    http, store, sim, key, clock = env
    replay_day(http)
    tab = SportsTab(sim, Tracker(store, sim.feeds, sim))
    page = tab.mlb
    page.start_btn.click()
    _wait(qapp, page, lambda: "Bankroll" in page.state.text())
    page.games_btn.click()
    _wait(qapp, page, lambda: page.games.rowCount() > 0)
    assert page.games.item(0, 4).text() == "none (see below)"
    page.games.selectRow(0)
    assert "Odds: " in page.out.toPlainText() and "Settings > API keys" in page.out.toPlainText()
    tab.shutdown()


def test_current_odds_are_stamped_when_the_answer_arrives_not_when_asked():
    from jarvis_books.betting.feeds import OddsAPI
    clock = {"now": dt.datetime(2026, 11, 30, 23, 4, 50, tzinfo=dt.timezone.utc)}

    class SlowHttp:  # the request is sent before first pitch and answered after it
        def get_json(self, url, params=None):
            clock["now"] += dt.timedelta(seconds=30)
            return [odds_event("Texas Rangers", "Seattle Mariners", "2026-11-30T23:05:00Z")], {}

    rows, snap = OddsAPI(SlowHttp(), lambda: "k").current(lambda: clock["now"])
    assert rows and snap == "2026-11-30T23:05:20Z"
