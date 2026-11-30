"""Jarvis's own win forecast for an MLB game: a fixed, versioned Elo model built only from games that were final
before the game's day began, so it can never see the result it predicts. Same data in, same number out; no LLM."""
from __future__ import annotations

from collections import defaultdict

MODEL_VERSION = "mlb-elo-v1"
HOME_EDGE = 24.0      # Elo points: roughly MLB's long-run home win rate of 53-54%
K = 4.0               # small step: one baseball game says little
CARRY = 2 / 3         # each new season keeps two thirds of a team's distance from average
MIN_GAMES = 10        # fewer games than this for either team and Jarvis says he doesn't know enough


def expected(diff: float) -> float:
    return 1 / (1 + 10 ** (-diff / 400))


def ratings(finals: list[dict]) -> tuple[dict, dict, dict]:
    """finals sorted by start time: (Elo ratings, games counted, last-10 results) per team name."""
    elo: dict[str, float] = defaultdict(lambda: 1500.0)
    games: dict[str, int] = defaultdict(int)
    recent: dict[str, list[str]] = defaultdict(list)
    season = None
    for g in finals:
        year = g["official_date"][:4]
        if year != season:
            for t in list(elo):
                elo[t] = 1500 + (elo[t] - 1500) * CARRY
            season = year
        h, a = g["home"], g["away"]
        if g["home_runs"] == g["away_runs"]:
            continue
        home_won = g["home_runs"] > g["away_runs"]
        margin = abs(g["home_runs"] - g["away_runs"])
        step = K * (1 + min(margin, 6) / 6) * ((1.0 if home_won else 0.0) - expected(elo[h] + HOME_EDGE - elo[a]))
        elo[h] += step
        elo[a] -= step
        for team, won in ((h, home_won), (a, not home_won)):
            games[team] += 1
            recent[team] = (recent[team] + ["W" if won else "L"])[-10:]
    return dict(elo), dict(games), dict(recent)


def forecast(game: dict, finals: list[dict], cutoff: str) -> dict:
    """The forecast with every input it used. home_prob is None when either team has too few earlier games."""
    elo, games, recent = ratings(finals)
    h, a = game["home"], game["away"]
    rh, ra = elo.get(h, 1500.0), elo.get(a, 1500.0)
    inputs = {"model": MODEL_VERSION, "cutoff": cutoff, "home_rating": round(rh, 1), "away_rating": round(ra, 1),
              "home_edge": HOME_EDGE, "home_games": games.get(h, 0), "away_games": games.get(a, 0),
              "home_last10": "".join(recent.get(h, [])), "away_last10": "".join(recent.get(a, [])),
              "home_pitcher": game.get("home_pitcher", ""), "away_pitcher": game.get("away_pitcher", ""),
              "games_used": len(finals)}
    if min(inputs["home_games"], inputs["away_games"]) < MIN_GAMES:
        return {"home_prob": None, "inputs": inputs,
                "why": f"Not enough information: Jarvis needs {MIN_GAMES} earlier finished games for both teams "
                       f"(has {inputs['away_games']} for the {a} and {inputs['home_games']} for the {h})."}
    p = expected(rh + HOME_EDGE - ra)
    fav, fp = (h, p) if p >= 0.5 else (a, 1 - p)
    why = (f"Jarvis gives the {fav} {fp * 100:.1f}%. Ratings from {len(finals)} earlier finished games: {h} "
           f"{rh:.0f} (+{HOME_EDGE:.0f} at home), {a} {ra:.0f}. Last 10: {h} {inputs['home_last10'] or '-'}, "
           f"{a} {inputs['away_last10'] or '-'}.")
    if inputs["home_pitcher"] or inputs["away_pitcher"]:
        why += (f" Probable pitchers: {inputs['away_pitcher'] or 'not announced'} vs "
                f"{inputs['home_pitcher'] or 'not announced'} (listed for you; this model version doesn't rate "
                f"pitchers yet).")
    why += " This is an estimate with real uncertainty, not a sure thing."
    return {"home_prob": p, "inputs": inputs, "why": why}
