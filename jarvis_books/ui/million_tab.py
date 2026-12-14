"""The 2 a Million tab: the business plans (8 for each of the 3 money tiers) and their practice money, the
leaderboard, the catalog of proven ways to $1 million
with their sourced cases, the ways still being checked, the money record and what each round did. Rounds run by
themselves in the background (MillionClock); "Run a round now" and "Learn about" work off the window thread."""
from __future__ import annotations

import html
import logging
from typing import Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QProgressBar,
                             QPushButton, QSpinBox, QSplitter, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from jarvis_books.million import ALL_SLOTS, SLOTS, TIER_RULES, TIERS, tier_slots
from jarvis_books.ui.workers import run_async

log = logging.getLogger(__name__)
ROLE = Qt.ItemDataRole.UserRole
REFRESH_MS = 30_000


def _e(text) -> str:
    return html.escape(str(text or ""), quote=False)


def _link(url: str) -> str:
    return f'<a href="{html.escape(url)}">{_e(url)}</a>' if url else ""


def cloud_text(cloud: dict) -> str:
    """The GitHub copy that keeps 2 a Million going with the laptop off."""
    if not cloud.get("on"):
        return " GitHub copy: not set up, so it only runs while Jarvis is open."
    if cloud.get("problem"):
        return f" GitHub copy: {_e(cloud['problem'])}."
    return (f" GitHub copy saved {_e(cloud['last_saved'])}; it keeps going there with the laptop off."
            if cloud.get("last_saved") else " GitHub copy: checking.")


def states_html(states: list[dict]) -> str:
    if not states:
        return "<p><b>Best states:</b> <i>not found on a page yet</i></p>"
    return ("<p><b>Best states</b></p><ul>" + "".join(
        f"<li><b>{_e(s['state'])}</b>: {_e(s['why'])} ({_link(s['source'])})</li>" for s in states) + "</ul>")


def plan_html(p: dict) -> str:
    steps = "".join(f"<li>{_e(s)}</li>" for s in p["steps"])
    risks = "".join(f"<li>{_e(s)}</li>" for s in p["risks"])
    goods = "".join(
        f"<li>{g['quantity']} x {_e(g['item'])} at {g['paid_each']} each + {g['costs']} costs - <b>{g['state']}</b>"
        + (f", sold for {g['sold_for']} less {g['sale_fees']} fees ({_link(g['sold_at'])})" if "sold_for" in g else "")
        + f"<br><small>bought from {_link(g['bought_from'])}</small></li>" for g in p["goods"])
    recent = "".join(f"<li>{_e(r)}</li>" for r in p["recent"])
    backed = (f"proven by {p['proven_by_cases']} sourced cases" if p["proven_by_cases"] >= 3
              else "its way is still being checked") + ("; your idea" if p.get("your_idea") else "")
    return (f"<h2>Plan {p['slot']}: {_e(p['title'])}</h2><p><i>Tier {p['tier']} ({_e(p['tier_rule'])}), running "
            f"{_e(p['running_for'])}. {_e(p['way'])} - {backed}</i></p>"
            f"<p>{_e(p['summary'])}</p><p><b>Worth {p['value']}</b> (given {p['given']}, cash {p['cash']}, "
            f"monthly target {p['monthly_target']})</p>" + states_html(p.get("best_states", []))
            + f"<p><b>Steps</b></p><ol>{steps}</ol>"
            + (f"<p><b>Risks</b></p><ul>{risks}</ul>" if risks else "")
            + (f"<p><b>Goods</b></p><ul>{goods}</ul>" if goods else "<p><i>Nothing bought yet.</i></p>")
            + (f"<p><b>Latest rounds</b></p><ul>{recent}</ul>" if recent else ""))


def _pct(value) -> str:
    return "-" if value is None else f"{value:+.2f}%"


def leaderboard_html(board: dict) -> str:
    """The tiers and every plan ranked by money made, with every detail and how long each has run."""
    tiers = "".join(
        f"<tr><td><b>{t['rank']}</b></td><td><b>Tier {t['tier']}</b><br><small>{_e(t['rule'])}, plans "
        f"{t['slots']}</small></td><td>{t['given']}</td><td>{t['value']}</td><td><b>{t['gain']}</b></td>"
        f"<td>{_pct(t['return_percent'])}</td><td>{t['progress_percent']}%</td><td>{t['plans']} of {SLOTS}</td>"
        f"<td>{_e(t['time_with_money'])}" + (f"<br><small>starts in {_e(t['starts_in'])}</small>" if t["starts_in"]
                                              else "") + "</td></tr>" for t in board["tiers"])
    plans = "".join(
        f"<tr><td><b>{p['rank']}</b></td><td><b>{p['slot']}. {_e(p['title'])}</b><br><small>{_e(p['way'] or '')}"
        + (" (your idea)" if p["your_idea"] else "") + f", proven by {p['proven_by_cases']}</small>"
        + (f"<br><i>retired: {_e(p['retired_why'])}</i>" if p["status"] == "retired" else "")
        + f"</td><td>{p['tier']}</td><td>{p['given']}</td><td>{p['value']}</td><td><b>{p['gain']}</b></td>"
        f"<td>{_pct(p['return_percent'])}</td><td>{p['cash']}</td>"
        f"<td>{p['buys']} buys, {p['sales']} sales ({p['winning_sales']} won, {p['losing_sales']} lost), "
        f"{p['goods_held']} held" + (f"<br><small>best {p['best_sale']}, worst {p['worst_sale']}</small>"
                                     if p["best_sale"] else "")
        + f"</td><td>{p['monthly_target']}</td><td>{_e(', '.join(p['best_states']) or '-')}</td>"
        f"<td>{_e(p['running_for'])}<br><small>since {p['started']}; with money {_e(p['with_money_for'])}"
        + (f"; last trade {_e(p['since_last_trade'])} ago" if p["since_last_trade"] else "")
        + "</small></td></tr>" for p in board["plans"])
    return (f"<p><b>Run {board['run']}</b>, started {_e(board['run_started'] or '-')}, running "
            f"{_e(board['run_length'])}. <i>Ranked by {_e(board['ranked_by'])}.</i></p>"
            "<h3>Tiers</h3><table cellpadding='3'><tr><th>#</th><th>Tier</th><th>Given</th><th>Worth</th><th>Made</th>"
            "<th>Return</th><th>To $1M</th><th>Plans</th><th>Time with money</th></tr>" + tiers + "</table>"
            "<h3>Plans</h3>" + ("<table cellpadding='3'><tr><th>#</th><th>Plan</th><th>Tier</th><th>Given</th>"
                                "<th>Worth</th><th>Made</th><th>Return</th><th>Cash</th><th>Trades</th>"
                                "<th>Monthly target</th><th>Best states</th><th>Time</th></tr>" + plans + "</table>"
                                if plans else "<p><i>No plans yet.</i></p>"))


def catalog_html(cat: dict) -> str:
    if not cat["ways"]:
        return f"<p><i>Nothing proven yet. Rule: {_e(cat['rule'])}.</i></p>"
    out = [f"<p><i>Rule: {_e(cat['rule'])}.</i></p>"]
    places = [f"{c} {n}" for c, n in cat.get("by_country", {}).items() if n]
    if places:
        out.append(f"<p><b>Proven ways by country:</b> {_e(', '.join(places))}</p>")
    for w in cat["ways"]:
        cases = "".join(f"<li>{_e(c['who'])}: {_e(c['what'])} {_e(c['amount'])} ({_link(c['source'])})</li>"
                        for c in w["cases"])
        out.append(f"<h3>{_e(w['name'])} - {w['proven_by_cases']} cases</h3><p>{_e(w['summary'])}</p>"
                   f"<p>Countries: {_e(', '.join(w['countries']) or 'not stated')}. Start-up money: "
                   f"{_e(w['start_cost'])}. Needs: {_e(', '.join(w['needs']) or 'nothing special found')}.</p>"
                   + states_html(w.get("best_states", [])) + f"<ul>{cases}</ul>")
    return "".join(out)


def ways_html(ways: dict) -> str:
    def rows(items, aside=False):
        return "".join(f"<li><b>{_e(w['name'])}</b>{' (your idea)' if w.get('your_idea') else ''} - {_e(w['summary'])} ({w['cases']} case(s), checked "
                       f"{w['checks']} time(s))" + (f"<br><i>Set aside: {_e(w['set_aside'])}</i>" if aside else "")
                       + "</li>" for w in items)
    return (f"<h3>Being checked</h3><ul>{rows(ways['checking']) or '<li>none yet</li>'}</ul>"
            f"<h3>Set aside</h3><ul>{rows(ways['set_aside'], True) or '<li>none</li>'}</ul>")


def imports_html(imp: dict) -> str:
    out = [f"<p><i>Most profitable first. Rule: {_e(imp['rule'])}.</i></p>"]
    if imp["ranked"]:
        rows = "".join(
            f"<tr><td><b>{_e(g['good'])}</b><br><small>{_e(g['way'])}, {_e(g['country'])}</small></td>"
            f"<td>{_e(g['buy'])} {_e(g['unit'])}<br><small>{_link(g['bought_at'])}</small></td>"
            f"<td>{_e(g['sells_for'])}<br><small>{_link(g['sold_at'])}</small></td>"
            f"<td>{_e(', '.join(s['state'] for s in g.get('best_states', [])) or 'not found yet')}</td>"
            f"<td>{g['quantity']}</td><td>{_e(', '.join(c['what'] + ' ' + c['amount'] for c in g['costs']))}</td>"
            f"<td align='right'><b>{_e(g['profit'])}</b> ({g['profit_percent']}%)</td>"
            f"<td>{_e(g['money_needed'])}" + ("" if g["fits_the_seed_money"] else "<br><i>more than the seed money</i>")
            + "</td></tr>" for g in imp["ranked"])
        out.append("<table cellpadding='3'><tr><th>Good</th><th>Buy abroad</th><th>Sells in the USA</th><th>Best states</th>"
                   f"<th>How many</th><th>Costs</th><th>Profit</th><th>Money needed</th></tr>{rows}</table>")
    else:
        out.append("<p><i>Nothing priced yet.</i></p>")
    if imp["waiting"]:
        out.append(f"<p><b>Waiting to be priced:</b> {_e(', '.join(imp['waiting']))}</p>")
    if imp["dropped"]:
        out.append("<p><b>Dropped</b></p><ul>" + "".join(f"<li>{_e(d['good'])}: {_e(d['why'])}</li>"
                                                     for d in imp["dropped"]) + "</ul>")
    return "".join(out)


def ledger_html(entries: list[dict]) -> str:
    if not entries:
        return "<p><i>No money has moved yet.</i></p>"
    rows = "".join(f"<tr><td>{_e(e['when'])}</td><td>{_e(e['kind'])}</td><td align='right'>{_e(e['amount'])}</td>"
                   f"<td>{_e(e['note'])} {_link(e['source'])}</td></tr>" for e in entries)
    return f"<table cellpadding='3'><tr><th>When</th><th>What</th><th>Amount</th><th>Note</th></tr>{rows}</table>"


class MillionTab(QWidget):
    def __init__(self, studio, parent=None, run: Callable = run_async):
        super().__init__(parent)
        self.studio, self.engine, self._run = studio, studio.million, run
        self._busy = False
        lay = QVBoxLayout(self)
        self.headline = QLabel()
        self.headline.setWordWrap(True)
        lay.addWidget(self.headline)
        self.progress = QProgressBar()
        self.progress.setRange(0, 10_000)
        self.progress.setFormat("%p% of $1,000,000")
        lay.addWidget(self.progress)

        controls = QHBoxLayout()
        self.on_box = QCheckBox("Keep researching (never stops while on)")
        self.on_box.setChecked(studio.settings()["million"] != "0")
        self.on_box.toggled.connect(self._switch)
        self.pace = QSpinBox()
        self.pace.setRange(1, 240)
        self.pace.setSuffix(" min between rounds")
        self.pace.setValue(int(float(studio.settings()["million_pace"] or 15)))
        self.pace.valueChanged.connect(lambda v: self.studio.set_setting("million_pace", str(int(v))))
        self.round_btn = QPushButton("Run a round now")
        self.round_btn.clicked.connect(self._round)
        self.learn = QLineEdit()
        self.learn.setPlaceholderText("Learn about... e.g. 'flipping antiques in Mexico', 'vending machines'")
        self.learn.returnPressed.connect(self._learn)
        self.learn_btn = QPushButton("Learn about it")
        self.learn_btn.clicked.connect(self._learn)
        self.idea_btn = QPushButton("Make it one of my plans")
        self.idea_btn.setToolTip("Your own business idea gets one of the 8 plans before researched ways")
        self.idea_btn.clicked.connect(self._idea)
        for w, stretch in ((self.on_box, 0), (self.pace, 0), (self.round_btn, 0), (self.learn, 1),
                           (self.learn_btn, 0), (self.idea_btn, 0)):
            controls.addWidget(w, stretch)
        lay.addLayout(controls)

        self.pages = QTabWidget()
        split = QSplitter()
        self.plan_list = QListWidget()
        self.plan_list.currentItemChanged.connect(lambda *_: self._show_plan())
        self.plan_view = QTextBrowser()
        self.plan_view.setOpenExternalLinks(True)
        split.addWidget(self.plan_list)
        split.addWidget(self.plan_view)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 5)
        self.pages.addTab(split, f"{ALL_SLOTS} Plans")
        self.leaderboard_view, self.catalog_view, self.imports_view, self.ways_view, self.ledger_view, \
            self.activity_view = (QTextBrowser() for _ in range(6))
        for view, name in ((self.leaderboard_view, "Leaderboard"), (self.catalog_view, "Catalog"),
                           (self.imports_view, "Imports"),
                           (self.ways_view, "Being checked"),
                           (self.ledger_view, "Money"), (self.activity_view, "Activity")):
            view.setOpenExternalLinks(True)
            self.pages.addTab(view, name)
        lay.addWidget(self.pages, 1)
        self.status = QLabel("Practice money that follows real prices, fees and waiting times. Updates go to the "
                             "NEXUS bot on Telegram, and you can text it to ask about the plans or the catalog.")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick_refresh)
        self.timer.start(REFRESH_MS)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _tick_refresh(self) -> None:
        if self.isVisible() and not self._busy:
            self.refresh()

    def refresh(self) -> None:
        try:
            s = self.engine.status()
        except Exception as exc:  # the database closing as the app quits
            log.warning("2 a Million status failed: %s", exc)
            return
        seed = (f"tier 1 seed money given {s['seed_given']}; next {s['next_seed']}" if s["seed_months_left"]
                else f"tier 1 done ({s['seed_given']}); tier 2 given {s['tier2_given']}, next $2,000 on "
                     f"{s['next_tier2']}; tier 3 given {s['tier3_given']}, next $10,000 on {s['next_tier3']}")
        self.headline.setText(f"<b>Run {s['run']}, month {s['month']}: {s['total']}</b> of practice money - {seed}. "
                              f"Catalog: {s['catalog']} proven way(s), {s['checking']} being checked, "
                              f"{s['set_aside']} set aside. Limits: {_e('; '.join(s['limits']))}."
                              + cloud_text(s.get("cloud") or {})
                              + (f" <i>Problem: {_e(s['problem'])}</i>" if s["problem"] else ""))
        self.progress.setValue(int(min(max(s["progress_percent"], 0), 100) * 100))
        chosen = self.plan_list.currentItem().data(ROLE) if self.plan_list.currentItem() else None
        self.plan_list.blockSignals(True)
        self.plan_list.clear()
        taken = {p["slot"]: p for p in s["plans"]}
        tiers = {t["tier"]: t for t in s.get("tiers", [])}
        for tier in TIERS:
            t = tiers.get(tier)
            head = QListWidgetItem(f"Tier {tier} ({TIER_RULES[tier]})" + (f": worth {t['value']}" if t else ""))
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            font = head.font()
            font.setBold(True)
            head.setFont(font)
            self.plan_list.addItem(head)
            for slot in tier_slots(tier):
                p = taken.get(slot)
                item = QListWidgetItem(f"{slot}. {p['title']} - {p['value']}" if p else f"{slot}. (planning...)")
                item.setData(ROLE, slot if p else None)
                self.plan_list.addItem(item)
        self.plan_list.blockSignals(False)
        rows = [self.plan_list.item(i).data(ROLE) for i in range(self.plan_list.count())]
        self.plan_list.setCurrentRow(rows.index(chosen) if chosen is not None and chosen in rows else 1)
        self._show_plan()
        self.leaderboard_view.setHtml(leaderboard_html(self.engine.leaderboard()))
        self.catalog_view.setHtml(catalog_html(self.engine.catalog()))
        self.imports_view.setHtml(imports_html(self.engine.imports()))
        self.ways_view.setHtml(ways_html(self.engine.ways_report()))
        self.ledger_view.setHtml(ledger_html(self.engine.ledger(limit=100)["entries"]))
        self.activity_view.setHtml("<ul>" + "".join(f"<li>{_e(r)}</li>" for r in s["recent"]) + "</ul>"
                                   if s["recent"] else "<p><i>The first round starts a few minutes after Jarvis "
                                                       "starts.</i></p>")

    def _show_plan(self) -> None:
        item = self.plan_list.currentItem()
        slot = item.data(ROLE) if item is not None else None
        if slot is None:
            self.plan_view.setHtml("<p><i>This slot fills once a researched way is ready for a plan.</i></p>")
            return
        try:
            self.plan_view.setHtml(plan_html(self.engine.plan_report(str(slot))["plans"][0]))
        except Exception as exc:
            self.plan_view.setHtml(f"<p>{_e(exc)}</p>")

    def _switch(self, on: bool) -> None:
        self.studio.set_setting("million", "1" if on else "0")
        if on:
            self.studio.million_clock.poke()
        self.status.setText("2 a Million is on and keeps going." if on else
                            "2 a Million is paused. Its plans and money are kept.")

    def _work(self, note: str, fn: Callable, done: Callable[[object], None]) -> None:
        self._busy = True
        for b in (self.round_btn, self.learn_btn, self.idea_btn):
            b.setEnabled(False)
        self.status.setText(note)

        def finish():
            self._busy = False
            for b in (self.round_btn, self.learn_btn, self.idea_btn):
                b.setEnabled(True)

        def ok(result):
            finish()
            try:
                done(result)
            finally:
                self.refresh()

        def failed(message: str):
            finish()
            self.status.setText(f"That didn't work: {message}")

        self._run(fn, ok, failed)

    def _round(self) -> None:
        if self._busy:
            return
        self._work("Running a round (searching the web and thinking; this can take a few minutes)...",
                   self.engine.tick, lambda r: self.status.setText(f"Round done: {r.get('summary', '')}"))

    def _learn(self) -> None:
        what = self.learn.text().strip()
        if not what or self._busy:
            return

        def done(r):
            self.learn.clear()
            self.status.setText(f"Next research rounds start from '{r['queued']}'.")
            self.studio.million_clock.poke()

        self._work("Adding it...", lambda: self.engine.learn(what), done)

    def _idea(self) -> None:
        idea = self.learn.text().strip()
        if not idea or self._busy:
            return

        def done(r):
            self.learn.clear()
            self.status.setText(f"'{r['idea']}' gets a plan in each tier next; it is checked like any other way.")
            self.studio.million_clock.poke()

        self._work("Adding your idea...", lambda: self.engine.add_idea(idea), done)
