"""The Sports Betting tab: the play-money MLB Betting Simulator and the read-only Kalshi RSI Scanner, side by side
as their own pages. Every request (MLB schedules, odds, Kalshi pages) runs on a worker thread, so the window never
waits for the internet. The numbers shown are exactly what jarvis_books.betting worked out."""
from __future__ import annotations

import html
import logging
import threading
from typing import Callable

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                             QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
                             QVBoxLayout, QWidget)

from jarvis_books.betting import BettingError, Simulator, Tracker
from jarvis_books.betting.feeds import ODDS_KEY_NAME
from jarvis_books.betting.lessons import ORDER

log = logging.getLogger(__name__)
ROLE = Qt.ItemDataRole.UserRole
WARNING = "Play money only. Jarvis never places a real bet, and no pick is a sure thing."


class _Relay(QObject):
    done = pyqtSignal(str, object)


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    return t


def _fill(t: QTableWidget, rows: list[list], data: list = ()) -> None:
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            item = QTableWidgetItem(str(v))
            if c == 0 and data:
                item.setData(ROLE, data[r])
            t.setItem(r, c, item)


class _Worker(QWidget):
    """Runs one job at a time off the UI thread and hands the result back through a signal."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.relay = _Relay(self)
        self.relay.done.connect(self._finished)
        self.busy = False
        self.closed = False

    def run(self, what: str, job: Callable[[], object]) -> bool:
        if self.busy:
            self.say("Still working on the last request...")
            return False
        self.busy = True
        self.say("Working...")

        def go():
            try:
                out = job()
            except Exception as exc:  # noqa: BLE001 - shown to the author in plain words
                if not isinstance(exc, (BettingError, ValueError)):
                    log.exception("sports %s failed", what)
                out = exc
            if not self.closed:
                self.relay.done.emit(what, out)
        threading.Thread(target=go, name=f"sports-{what}", daemon=True).start()
        return True

    def _finished(self, what: str, out: object) -> None:
        self.busy = False
        if isinstance(out, Exception):
            self.say(f"Couldn't do that: {out}")
            return
        self.show_result(what, out)

    def say(self, text: str) -> None:
        raise NotImplementedError

    def show_result(self, what: str, out) -> None:
        raise NotImplementedError


class MLBPage(_Worker):
    def __init__(self, sim: Simulator, api_keys=None, parent=None):
        super().__init__(parent)
        self.sim, self.api_keys = sim, api_keys
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(WARNING))
        top = QHBoxLayout()
        self.start_btn = QPushButton("Start / resume game")
        self.reset_btn = QPushButton("New $6,000 game")
        self.games_btn = QPushButton("Show games")
        self.settle_btn = QPushButton("Settle bets")
        self.next_btn = QPushButton("Next game day")
        for b in (self.start_btn, self.reset_btn, self.games_btn, self.settle_btn, self.next_btn):
            top.addWidget(b)
        top.addStretch(1)
        lay.addLayout(top)
        self.state = QLabel("Start the game to see the bankroll.")
        self.state.setWordWrap(True)
        self.state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.state)
        self.games = _table(["Game", "First pitch (UTC)", "Pitchers", "Jarvis forecast", "Odds"])
        lay.addWidget(self.games, 2)
        self.odds = _table(["Bet", "Price", "Break-even", "Book", "As of"])
        lay.addWidget(self.odds, 1)
        bet = QGroupBox("Place a play-money bet")
        form = QHBoxLayout(bet)
        self.market = QComboBox()
        self.market.addItems(["moneyline", "run line", "total"])
        self.pick = QLineEdit()
        self.pick.setPlaceholderText("team, or over / under")
        self.line = QLineEdit()
        self.line.setPlaceholderText("line (optional)")
        self.line.setMaximumWidth(110)
        self.stake = QDoubleSpinBox()
        self.stake.setRange(0.01, 6000)
        self.stake.setDecimals(2)
        self.stake.setValue(100)
        self.stake.setPrefix("$")
        self.bet_btn = QPushButton("Place bet")
        for w in (QLabel("Market"), self.market, QLabel("Pick"), self.pick, self.line, QLabel("Stake"), self.stake,
                  self.bet_btn):
            form.addWidget(w)
        lay.addWidget(bet)
        self.tickets = _table(["Ticket", "Game", "Bet", "Stake", "To win", "Status", "Result"])
        lay.addWidget(self.tickets, 1)
        learn = QHBoxLayout()
        self.topic = QComboBox()
        self.topic.addItems(["next lesson"] + ORDER)
        self.lesson_btn = QPushButton("Teach me")
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("The Odds API key (saved encrypted; needed for real MLB odds)")
        self.key_btn = QPushButton("Save odds key")
        for w in (QLabel("Lesson"), self.topic, self.lesson_btn):
            learn.addWidget(w)
        learn.addStretch(1)
        learn.addWidget(self.key_edit, 1)
        learn.addWidget(self.key_btn)
        lay.addLayout(learn)
        self.out = QTextBrowser()
        self.out.setMaximumHeight(150)
        lay.addWidget(self.out)
        self.start_btn.clicked.connect(lambda: self.run("start", lambda: self.sim.start()))
        self.reset_btn.clicked.connect(lambda: self.run("start", lambda: self.sim.start(reset=True)))
        self.games_btn.clicked.connect(self.load_games)
        self.settle_btn.clicked.connect(lambda: self.run("settle", self.sim.settle))
        self.next_btn.clicked.connect(lambda: self.run("advance", self.sim.advance))
        self.games.itemSelectionChanged.connect(self._show_odds)
        self.bet_btn.clicked.connect(self.place)
        self.lesson_btn.clicked.connect(self.teach)
        self.key_btn.clicked.connect(self.save_key)
        self._slate: list[dict] = []
        self._odds_note = ""

    def say(self, text: str) -> None:
        self.out.setPlainText(text)

    def load_games(self) -> None:
        self.run("slate", self.sim.slate)

    def place(self) -> None:
        row = self.games.currentRow()
        if row < 0 or row >= len(self._slate):
            self.say("Pick a game in the list first.")
            return
        g = self._slate[row]
        line = self.line.text().strip()
        try:
            line_v = float(line) if line else None
        except ValueError:
            self.say("The line is a number, like -1.5 or 8.5.")
            return
        stake = f"{self.stake.value():.2f}"
        self.run("bet", lambda: self.sim.bet(str(g["game_pk"]), self.market.currentText(), self.pick.text(), stake,
                                             line_v))

    def teach(self) -> None:
        topic = self.topic.currentText()
        self.run("lesson", lambda: self.sim.lesson("" if topic == "next lesson" else topic))

    def save_key(self) -> None:
        key = self.key_edit.text().strip()
        if not key or self.api_keys is None:
            self.say("Paste the key from the-odds-api.com first.")
            return
        self.api_keys.save(ODDS_KEY_NAME, key)
        self.key_edit.clear()
        self.say("Saved the odds key (encrypted on this laptop). Show games to load real odds.")

    def _show_odds(self) -> None:
        row = self.games.currentRow()
        if 0 <= row < len(self._slate):
            g = self._slate[row]
            _fill(self.odds, [[o["bet"], o["price"], o["implied"], o["book"], o["as_of"]] for o in g["odds"]])
            why = g["jarvis"]["why"]
            if not g["odds"] and self._odds_note:
                why += f"\n\nOdds: {self._odds_note}"
            self.out.setPlainText(why)

    def _status(self, s: dict) -> None:
        self.state.setText(f"Bankroll {s['bankroll']} (started {s['started_with']}) | profit {s['profit']} | ROI "
                           f"{s['roi']} | record {s['record']} | open {s['open_bets']} ({s['at_risk']}) | streak "
                           f"{s['streak']} | game day {s['game_day']} ({s['mode']}, replay from {s['replay_from']})")

    def _tickets(self) -> None:
        ts = self.sim.tickets()
        _fill(self.tickets, [[t["id"], t["game"], t["bet"], t["stake"], t["to_win"], t["status"],
                              t.get("result", "")] for t in ts])

    def show_result(self, what: str, out) -> None:
        if what == "slate":
            self._slate, self._odds_note = out["games"], out["odds_note"] or ""
            rows = []
            for g in self._slate:
                j = g["jarvis"]
                rows.append([f"{g['matchup']}" + (f" (game {g['game']})" if g["game"] > 1 else ""),
                             g["first_pitch_utc"], g["pitchers"], f"{j['pick']} ({j['away']} / {j['home']})"
                             if j.get("pick") else "not enough information", len(g["odds"]) or "none (see below)"])
            _fill(self.games, rows)
            _fill(self.odds, [])
            self.say(f"{out['day']} ({out['mode']}): {len(self._slate)} games. " + (out["odds_note"] or ""))
            self._status(self.sim.status())
            self._tickets()
            return
        if what == "lesson":
            self.out.setHtml(f"<b>{html.escape(out['lesson'].title())}</b><p>{html.escape(out['text'])}</p>")
            return
        if what == "bet":
            t = out["ticket"]
            self.say(("Already placed: " if out["duplicate"] else "Placed: ") +
                     f"{t['bet']}, stake {t['stake']} to win {t['to_win']}. Bankroll {out['balance']}. {WARNING}")
        elif what in ("settle", "advance"):
            lines = [f"{t['bet']} - {t['status']} ({t.get('result', '')}). {t['final']}. {t['lesson']}"
                     for t in out.get("settled", [])]
            extra = "" if out.get("advanced", True) else out.get("why", "")
            self.say("\n".join(lines) or extra or "Nothing to settle yet.")
            if what == "advance" and out.get("advanced"):
                self.busy = False
                self._status(out)
                self.load_games()
                return
        if isinstance(out, dict) and "bankroll" in out:
            self._status(out)
        else:
            self._status(self.sim.status())
        self._tickets()


class KalshiPage(_Worker):
    def __init__(self, tracker: Tracker, parent=None):
        super().__init__(parent)
        self.tracker = tracker
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Public Kalshi market data in every category, read only. Ranked from earlier settled "
                             "results only; candidates can lose and Jarvis never places an order."))
        top = QHBoxLayout()
        self.scan_btn = QPushButton("Scan and learn now")
        self.rank_btn = QPushButton("Show candidates")
        self.status_btn = QPushButton("Learner status")
        for b in (self.scan_btn, self.rank_btn, self.status_btn):
            top.addWidget(b)
        top.addStretch(1)
        lay.addLayout(top)
        form = QFormLayout()
        self.fee = QLineEdit(self.tracker.opt("kalshi_fee"))
        self.fee.setPlaceholderText("your fee estimate in $ per contract, e.g. 0.02 (required before ranking)")
        self.min_samples = QLineEdit(self.tracker.opt("min_samples"))
        self.min_edge = QLineEdit(self.tracker.opt("min_edge"))
        save = QPushButton("Save thresholds")
        form.addRow("Kalshi fee estimate", self.fee)
        form.addRow("Earlier results needed", self.min_samples)
        form.addRow("Cautious value needed per $1", self.min_edge)
        form.addRow("", save)
        lay.addLayout(form)
        self.table = _table(["#", "Market", "Side", "Category", "Price", "Price chance", "Learned", "Cautious",
                             "Earlier results", "Cautious value"])
        lay.addWidget(self.table, 1)
        self.out = QTextBrowser()
        self.out.setMaximumHeight(170)
        lay.addWidget(self.out)
        self.scan_btn.clicked.connect(lambda: self.run("scan", self.tracker.run_daily))
        self.rank_btn.clicked.connect(lambda: self.run("rank", self.tracker.rank))
        self.status_btn.clicked.connect(lambda: self.run("status", self.tracker.status))
        save.clicked.connect(self.save)

    def say(self, text: str) -> None:
        self.out.setPlainText(text)

    def save(self) -> None:
        try:
            self.tracker.configure(kalshi_fee=self.fee.text().strip(), min_samples=self.min_samples.text().strip(),
                                   min_edge=self.min_edge.text().strip())
        except ValueError as exc:
            self.say(f"Couldn't save: {exc}")
            return
        self.say("Saved.")

    def _ranking(self, r: dict) -> None:
        _fill(self.table, [[c["rank"], c["market"], c["side"], c["category"], c["price"], c["price_chance"],
                            c["learned_chance"], c["cautious_chance"], c["earlier_results"],
                            c["cautious_value_per_dollar"]] for c in r["candidates"]])
        self.say("\n".join(filter(None, [r.get("why", ""), *r.get("notes", []), r.get("warning", "")])))

    def show_result(self, what: str, out) -> None:
        if what == "rank":
            self._ranking(out)
        elif what == "scan":
            self._ranking(out["ranking"])
            k, m = out["kalshi"], out["mlb"]
            self.out.append(f"Kalshi: {k['status']}, {k.get('rows', 0)} prices saved. MLB: {m['status']}"
                            f"{' - ' + m['why'] if m.get('why') else ''}. Graded "
                            f"{out['kalshi_graded']['graded'] + out['mlb_graded']['graded']}.")
        else:
            v = out["validation"]
            self.say(f"Saved {out['quotes']} prices, graded {out['graded']} ({out['wins']} won, {out['losses']} "
                     f"lost). Last run: {out['last_run']}. Walk-forward check on {v['tested']}: {v['verdict']}.")


class SportsTab(QWidget):
    def __init__(self, sim: Simulator, tracker: Tracker, api_keys=None, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        self.pages = QTabWidget()
        self.mlb = MLBPage(sim, api_keys)
        self.kalshi = KalshiPage(tracker)
        self.pages.addTab(self.mlb, "MLB Betting Simulator")
        self.pages.addTab(self.kalshi, "Kalshi RSI Scanner")
        lay.addWidget(self.pages)

    def shutdown(self) -> None:
        self.mlb.closed = self.kalshi.closed = True
