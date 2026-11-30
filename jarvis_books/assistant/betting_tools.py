"""Sports Betting tools for Jarvis (typed, voice, phone and Telegram all use these): the play-money MLB Betting
Simulator and the read-only Kalshi RSI Scanner. Every number comes from jarvis_books.betting, never from the brain,
and none of these can place a real bet: there is no account and no order code to call."""
from __future__ import annotations

from typing import Optional

from jarvis_books.betting import BettingError, Simulator, Tracker

S = {"type": "STRING"}
I = {"type": "INTEGER"}
N = {"type": "NUMBER"}
B = {"type": "BOOLEAN"}
PLAY = " Play money only: Jarvis never bets real money."


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


BETTING_DECLARATIONS = [
    _decl("sports_game_start", "Start (or carry on) the MLB baseball betting game: $6,000.00 of play money, replaying "
          "real MLB game days from five years ago up to today. reset=true starts a fresh $6,000 game." + PLAY,
          {"reset": B}),
    _decl("sports_games", "Show the current game day's MLB games: first pitch, probable pitchers, real sportsbook "
          "odds with their time and book, and Jarvis's own forecast with why. Read the numbers exactly as given."),
    _decl("sports_bet", "Place a play-money bet on a game in the current slate. game is a team name or the game id (blank = the "
          "picked team's game); "
          "market is moneyline, run line or total; pick is the team, or over/under for totals; stake in dollars; "
          "line only to choose a specific run line or total." + PLAY,
          {"game": S, "market": S, "pick": S, "stake": S, "line": N}, ["market", "pick", "stake"]),
    _decl("sports_settle", "Settle finished play-money bets from MLB's final scores and say what each one teaches."),
    _decl("sports_advance", "Settle today's bets and move the baseball game to the next MLB game day."),
    _decl("sports_bankroll", "The play-money bankroll, profit, ROI, record (wins-losses-pushes), streak, open bets "
          "and the current game day."),
    _decl("sports_tickets", "List play-money bet tickets. status: pending, won, lost, push or void (blank = all).",
          {"status": S}),
    _decl("sports_lesson", "Teach a betting lesson from the fixed beginner course (moneyline, American odds, implied "
          "probability, break-even, payout, vig, run line, totals, expected value, price shopping, game factors, "
          "variance, closing line value). topic blank = the next lesson. action: show, again, pause or resume.",
          {"topic": S, "action": S}),
    _decl("sports_explain_odds", "Explain an American odds price exactly (what +125 or -150 means, profit on $100, "
          "break-even chance).", {"price": I}, ["price"]),
    _decl("kalshi_scan", "Run the Kalshi RSI Scanner's daily learning now: save every open Kalshi market in every "
          "category (public data, read only), grade settled ones, save today's MLB prices if the odds key is set, "
          "then rank."),
    _decl("kalshi_candidates", "Show today's ranked candidates from the Kalshi RSI Scanner and MLB prices, learned "
          "only from earlier settled results, or why there are none. They can lose; never call them winners."),
    _decl("kalshi_settings", "Change the scanner's thresholds: fee is Jarvis's Kalshi fee estimate in dollars per "
          "contract (e.g. 0.02), min_samples is how many earlier settled results a price bucket needs, min_edge is "
          "the cautious value per $1 a candidate must clear.", {"fee": S, "min_samples": S, "min_edge": S}),
    _decl("kalshi_learner_status", "How much the daily learner has saved and graded, its recent runs, and the honest "
          "walk-forward check of whether it beats the prices."),
]
BETTING_WORDS = ("bet", "betting", "baseball", "mlb", "odds", "moneyline", "money line", "run line", "total",
                 "over", "under", "kalshi", "bankroll", "wager", "sportsbook", "game day", "lesson", "plus", "minus",
                 "vig", "mariners", "yankees", "dodgers", "sports", "rsi", "prediction market", "candidates")


class BettingTools:
    betting_sim: Optional[Simulator] = None  # set by the Studio
    betting_tracker: Optional[Tracker] = None

    def _sim(self) -> Simulator:
        if self.betting_sim is None:
            raise ValueError("Sports Betting isn't running")
        return self.betting_sim

    def _tracker(self) -> Tracker:
        if self.betting_tracker is None:
            raise ValueError("the Kalshi RSI Scanner isn't running")
        return self.betting_tracker

    def _t_sports_game_start(self, reset: bool = False) -> dict:
        return self._sim().start(reset=bool(reset))

    def _t_sports_games(self) -> dict:
        return self._sim().slate()

    def _t_sports_bet(self, market: str, pick: str, stake: str, game: str = "", line: Optional[float] = None) -> dict:
        try:
            return self._sim().bet(game, market, pick, stake, line)
        except BettingError as exc:
            return {"placed": False, "why": str(exc)}

    def _t_sports_settle(self) -> dict:
        return self._sim().settle()

    def _t_sports_advance(self) -> dict:
        return self._sim().advance()

    def _t_sports_bankroll(self) -> dict:
        return self._sim().status()

    def _t_sports_tickets(self, status: str = "") -> dict:
        return {"tickets": self._sim().tickets(status.strip().lower())}

    def _t_sports_lesson(self, topic: str = "", action: str = "show") -> dict:
        return self._sim().lesson(topic.strip().lower(), (action or "show").strip().lower())

    def _t_sports_explain_odds(self, price: int) -> dict:
        try:
            return Simulator.explain_price(int(price))
        except BettingError as exc:
            return {"why": str(exc)}

    def _t_kalshi_scan(self) -> dict:
        out = self._tracker().run_daily()
        r = out["ranking"]
        return {"kalshi": out["kalshi"], "graded": out["kalshi_graded"]["graded"] + out["mlb_graded"]["graded"],
                "mlb": out["mlb"], "candidates": r["candidates"][:10], "why": r["why"], "notes": r["notes"]}

    def _t_kalshi_candidates(self) -> dict:
        return self._tracker().rank()

    def _t_kalshi_settings(self, fee: Optional[str] = None, min_samples: Optional[str] = None,
                           min_edge: Optional[str] = None) -> dict:
        fee = None if fee is None else str(fee).replace("$", "").strip()
        if fee and fee.endswith(("c", "cents", "cent")):
            fee = str(float(fee.rstrip("cents ").strip()) / 100)
        return self._tracker().configure(kalshi_fee=fee, min_samples=min_samples, min_edge=min_edge)

    def _t_kalshi_learner_status(self) -> dict:
        return self._tracker().status()
