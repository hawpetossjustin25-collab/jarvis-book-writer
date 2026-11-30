"""The beginner course: fixed, checked explanations of how betting works, each with a worked example computed by the
same odds math the simulator pays with. Written once in code, so a lesson never changes from telling to telling."""
from __future__ import annotations

from jarvis_books.betting.odds import implied, money, no_vig, pct, profit_cents

ORDER = ["moneyline", "american odds", "implied probability", "break-even", "payout", "vig", "run line", "totals",
         "expected value", "price shopping", "game factors", "variance", "closing line value"]


def _odds_example(odds: int) -> str:
    p = implied(odds)
    return (f"At {odds:+d}, a $100 bet wins {money(profit_cents(10000, odds))} profit and gets the $100 back too. "
            f"The price implies {pct(p)}: that's how often it has to win just to break even.")


def text(name: str) -> str:
    nv, margin = no_vig([-110, -110])
    lessons = {
        "moneyline": "A moneyline bet is simply picking who wins the game. Extra innings count. The favorite has a "
                     "minus price (like -150) and the underdog a plus price (like +130). " + _odds_example(-150),
        "american odds": "American odds tell you profit. Minus numbers say how much you risk to win $100 "
                         "(-150 means risk $150 to win $100). Plus numbers say how much $100 wins (+125 means a $100 "
                         "bet profits $125). " + _odds_example(125),
        "implied probability": "Every price hides a chance. For minus odds it is odds / (odds + 100) with the sign "
                               "dropped; for plus odds it is 100 / (odds + 100). -150 is "
                               f"{pct(implied(-150))}; +150 is {pct(implied(150))}.",
        "break-even": "The implied chance is also your break-even rate: win more often than that over many bets and "
                      f"you come out ahead. At -110 you must win {pct(implied(-110))} of the time.",
        "payout": "Payout = your stake back plus the profit. A $50 bet at +200 profits "
                  f"{money(profit_cents(5000, 200))}, so you get $150 back. A $50 bet at -200 profits "
                  f"{money(profit_cents(5000, -200))}, so you get $75 back.",
        "vig": "The vig is the book's cut. Add up both sides' implied chances: -110 and -110 is "
               f"{pct(implied(-110) * 2)}, not 100%. The extra {pct(margin)} is the margin. Scaling both back to "
               f"100% gives the no-vig chance: {pct(nv[0])} each.",
        "run line": "The run line is baseball's point spread, usually 1.5 runs. Favorite -1.5 must win by 2 or "
                    "more. Underdog +1.5 wins the bet if it wins the game or loses by exactly 1. With half runs "
                    "there are no ties; a whole-number line can push (stake back).",
        "totals": "A total (over/under) bets on the combined runs of both teams. Over 8.5 wins with 9 or more runs, "
                  "Under 8.5 with 8 or fewer. On a whole number like 8, exactly 8 runs is a push.",
        "expected value": "Expected value is what a bet earns on average if you could repeat it forever: (your chance "
                          "x profit) - (chance of losing x stake). If you think a +120 team wins 50%, a $100 bet "
                          "averages 0.5 x $120 - 0.5 x $100 = +$10. If the true chance is only 40%, it's -$12. Your "
                          "chance is the hard part, and it can be wrong.",
        "price shopping": "Different sportsbooks post different prices for the same bet. +130 instead of +120 pays "
                          "$10 more per $100 for the exact same team. Over hundreds of bets, small price gaps decide "
                          "most of the result.",
        "game factors": "Things that move a baseball game before it starts: the starting pitchers (the biggest), the "
                        "lineups and who is resting, how tired each bullpen is, the ballpark (Coors Field adds runs) "
                        "and the weather (wind blowing out adds runs). Only facts known before first pitch count.",
        "variance": "Even good bets lose often: a 55% bet loses 45% of the time, and losing streaks of 5 or 6 in a "
                    "row are normal. That's why you size every bet small compared with your bankroll and judge "
                    "yourself on hundreds of bets, not a week.",
        "closing line value": "The closing line is the last price before first pitch, when the most information is "
                              "in. If you regularly get better prices than the close, that's a sign your bets were "
                              "priced well, even when a single bet loses.",
    }
    return lessons[name]


def find(question: str) -> str:
    q = question.lower()
    keys = {"moneyline": ("moneyline", "money line", "who wins"), "run line": ("run line", "runline", "spread", "1.5"),
            "totals": ("total", "over", "under"), "vig": ("vig", "juice", "margin", "no-vig", "no vig"),
            "implied probability": ("implied", "probability", "chance"), "break-even": ("break even", "break-even"),
            "payout": ("payout", "pay", "win back"), "expected value": ("expected value", " ev", "value"),
            "price shopping": ("shop", "best price", "different books"), "closing line value": ("closing", "clv"),
            "game factors": ("pitcher", "lineup", "bullpen", "park", "weather"),
            "variance": ("variance", "streak", "bankroll", "luck"),
            "american odds": ("plus", "minus", "+", "-", "odds", "mean")}
    for name, words in keys.items():
        if any(w in f" {q}" for w in words):
            return name
    return ""
