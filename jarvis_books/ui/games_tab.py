"""The Games tab: Atlanta Real Estate, The Matter Compiler, and Game Tests (the games' test suite). Pages redraw
only while on screen and only when what they show changed; anything slow (starting a world, a test run) runs on a
worker thread so the window never waits for it."""
from __future__ import annotations

import html
import logging
import threading

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QMessageBox, QPushButton, QTabWidget, QTextBrowser, QVBoxLayout,
                             QWidget)

from jarvis_books.matter import usd
from jarvis_books.ui.game import _rows

log = logging.getLogger(__name__)
REFRESH_MS = 3000


class _Done(QObject):
    finished = pyqtSignal(str, object)  # job name, result (or the error text)


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


class _Worker:
    """Runs one job at a time off the window thread and hands the result back through a Qt signal."""

    def __init__(self, on_done):
        self.signal = _Done()
        self.signal.finished.connect(on_done)
        self.busy = ""

    def run(self, name: str, fn) -> bool:
        if self.busy:
            return False
        self.busy = name

        def work():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 - shown on the page, never lost
                log.exception("games job %s failed", name)
                result = {"error": str(exc)}
            self.signal.finished.emit(name, result)

        threading.Thread(target=work, name=f"games-{name}", daemon=True).start()
        return True


class MatterTab(QWidget):
    def __init__(self, game, parent=None):
        super().__init__(parent)
        self.game = game
        self.worker = _Worker(self._done)
        self._shown: dict[str, str] = {}
        lay = QVBoxLayout(self)
        self.header = QLabel()
        self.header.setStyleSheet("font-size: 18px; font-weight: bold; color: #1b4f7f;")
        self.header.setWordWrap(True)
        lay.addWidget(self.header)
        self.when = QLabel()
        lay.addWidget(self.when)
        row = QHBoxLayout()
        self.start_btn = QPushButton("Start / resume")
        self.start_btn.clicked.connect(self.start)
        self.brief_btn = QPushButton("What happened while I was away?")
        self.brief_btn.clicked.connect(self.show_briefing)
        self.new_btn = QPushButton("New world")
        self.new_btn.clicked.connect(self._new_world)
        for b in (self.start_btn, self.brief_btn, self.new_btn):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.status = QLabel("Talk to Jarvis to play: \"build 50 production lines in India\", \"improve vehicles\", "
                             "\"show the leaderboard\", \"submit my phone to the leaderboard\".")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.views = QTabWidget()
        self.pages = {}
        for key, title in (("world", "World"), ("regions", "Countries"), ("company", "My company"),
                           ("businesses", "Businesses"), ("inventions", "Inventions"),
                           ("collective", "The Collective"),
                           ("leaderboard", "Leaderboard"), ("research", "Research and medicine"),
                           ("knowledge", "Knowledge Memory"), ("acceleration", "Real-World Acceleration"),
                           ("briefing", "Briefing")):
            self.pages[key] = QTextBrowser()
            self.views.addTab(self.pages[key], title)
        self.views.currentChanged.connect(lambda _i: self.refresh())
        lay.addWidget(self.views, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(REFRESH_MS)
        self.refresh(force=True)

    def shutdown(self) -> None:
        self.timer.stop()

    def _set(self, key: str, text: str) -> None:
        if self._shown.get(key) != text:
            self._shown[key] = text
            self.pages[key].setHtml(text)

    def start(self) -> bool:
        self.status.setText("Starting the world...")
        return self.worker.run("start", self.game.start)

    def show_briefing(self) -> None:
        if self.game.started:
            self._briefing(self.game.briefing())
            self.views.setCurrentWidget(self.pages["briefing"])

    def _new_world(self) -> None:
        if QMessageBox.question(self, "New world", "Erase this world and start again from distribution day?") \
                == QMessageBox.StandardButton.Yes:
            self.worker.run("new", lambda: self.game.start(reset=True))

    def _done(self, name: str, result) -> None:
        self.worker.busy = ""
        if isinstance(result, dict) and result.get("error"):
            self.status.setText(f"That didn't work: {result['error']}")
        elif name in ("start", "new"):
            self.status.setText("The world is running: every 40 seconds is one game day, even while Jarvis is closed.")
        self.refresh(force=True)

    def refresh(self, force: bool = False) -> None:
        if not force and not self.isVisible():
            return
        if not self.game.started:
            self.header.setText("The Matter Compiler")
            self.when.setText("Every person on Earth gets a free Matter Compiler from your company. "
                              "Press Start to begin on distribution day.")
            self.new_btn.setEnabled(False)
            return
        self.new_btn.setEnabled(True)
        st = self.game.status()
        w, c = st["world"], st["company"]
        self.header.setText(f"{c['name']}: {c['cash_text']}  |  World GDP {w['gdp_text']}  |  "
                            f"{_pct(w['share_with_compilers'])} of {w['population']:,} people have compilers")
        behind = f", catching up {st['days_behind']} days" if st["days_behind"] else ""
        self.when.setText(f"Day {st['day']:,}: {st['date']} (next day in {st['next_day_in_s']} s{behind}; "
                          f"{st['work_days_per_day']} work days a day)")
        page = [k for k, v in self.pages.items() if v is self.views.currentWidget()]
        key = page[0] if page else "world"
        if key == "world":
            t = st["totals"]
            self._set("world", _rows(["", ""], [
                ["Population", f"{w['population']:,}"], ["People with compilers", f"{w['with_compilers']:,}"],
                ["World GDP", w["gdp_text"]], ["Unemployment", _pct(w["unemployment"])],
                ["Tallest building", f"{w['tallest_building_m']:,.0f} m"],
                ["Businesses started / closed", f"{t['businesses_founded']:,} / {t['businesses_closed']:,}"],
                ["Inventions", f"{t['inventions']:,}"],
                ["People with a number / with a name", f"{st['people']['numbered']:,} / "
                                                       f"{st['people']['named_alive']:,}"],
                ["Research approved / failed", f"{t['approved']:,} / {t['research_failed']:,}"],
                ["Births / deaths / migrants", f"{t['births']:,} / {t['deaths']:,} / {t['migrants']:,}"]]))
        elif key == "regions":
            self._set("regions", _rows(["Region", "People", "With compilers", "GDP a year", "Jobless", "Prices",
                                        "Currency vs US", "Buildings", "Roads km", "Bridges"],
                                       [[r["region"], f"{r['population']:,}", _pct(r["share_with_compilers"]),
                                         r["gdp_text"], _pct(r["unemployment"]), f"{r['price_index']:.3f}",
                                         f"{r['currency_vs_us']:.3f}", f"{r['buildings_built']:,}",
                                         f"{r['roads_km']:,.0f}", f"{r['bridges_built']:,}"]
                                        for r in self.game.regions()]))
        elif key == "company":
            self._set("company", _rows(["", ""], [
                ["Cash", c["cash_text"]], ["Production lines running / building",
                                           f"{c['lines_running']:,} / {c['lines_building']:,}"],
                ["Free compilers shipped a day", f"{c['ships_per_day']:,}"],
                ["Shipped so far", f"{c['shipped_total']:,}"],
                ["Cost to make one compiler", f"${c['compiler_cost']:,.2f}"],
                ["Cost of one new line", usd(c["line_cost"])], ["Research budget a day", usd(c["rd_budget_per_day"])],
                ["Compiler improves itself", "on" if c["self_evolution"] else "off"],
                ["Improvement projects / queued", f"{c['improvement_projects']} / {c['queued']}"],
                ["Processes in the Knowledge Memory", f"{c['known_processes']}"]]))
        elif key == "businesses":
            self._set("businesses", _rows(["Business", "Region", "Industry", "Founded", "Sales a year", "Staff"],
                                          [[b["name"], b["region"], b["sector"], b["founded"],
                                            usd(b["sales_per_year"]), f"{b['employees']:,}"]
                                           for b in self.game.businesses(30)]))
        elif key == "inventions":
            self._set("inventions", _rows(["Id", "Invention", "Category", "By", "Date", "Rating", "Using it",
                                           "Evidence"],
                                          [[i["id"], i["name"], i["category"], i["inventor"], i["date"],
                                            i["performance"], _pct(i["share_using"]), i["evidence"]]
                                           for i in self.game.inventions(40)]))
        elif key == "collective":
            col = self.game.collective(15)
            p = col["project"]
            now = (f"<p><b>Working on:</b> {html.escape(p['name'])} ({html.escape(p['category'])}), "
                   f"{_pct(p['progress'])} done" + (f", about {p['days_left']} days left" if p["days_left"] else "")
                   + "</p>") if p else (f"<p>The Collective starts its first project when "
                                         f"{col['needed_to_start']} people have earned a name "
                                         f"({col['members']} so far).</p>")
            self._set("collective", "<p><i>Everyone is a number. Making something innovative earns a permanent "
                      "name and a place in the Collective, where every named person works on one project "
                      f"together.</i></p><p><b>Members:</b> {col['members']:,} | <b>Projects finished:</b> "
                      f"{col['finished']:,}</p>" + now + "<h3>Made by the Collective</h3>" + _rows(
                          ["Id", "Project", "Category", "Finished", "Members", "Rating", "Top contributors"],
                          [[d["id"], d["name"], d["category"], d["finished"], d["members"], d["rating"],
                            ", ".join(d["top_contributors"])] for d in col["made"]])
                      + "<h3>Members</h3>" + _rows(
                          ["Number", "Name", "Region", "Age", "Named on", "Inventions", "Best", "Projects"],
                          [[m["number"], m["name"], m["region"], m["age"], m["named_on"], m["inventions"],
                            m["best_rating"], m["collective_projects"]] for m in col["top_members"]]))
        elif key == "leaderboard":
            board = self.game.leaderboard(limit=5)
            parts = [f"<p><i>{html.escape(board['scoring'])}</i></p>"]
            for cat, rows in board["leaderboard"].items():
                parts.append(f"<h3>{html.escape(cat.capitalize())}</h3>" + _rows(
                    ["#", "Name", "By", "Score", "Using it"],
                    [[n + 1, i["name"], i["inventor"], i["score"], _pct(i["share_using"])]
                     for n, i in enumerate(rows)]))
            self._set("leaderboard", "".join(parts))
        elif key == "research":
            self._set("research", "<p><i>Game research only: no real lab steps, and a game result is not a real "
                      "medical finding.</i></p>" + _rows(["Id", "Field", "Aim", "Lab", "Region", "Stage"], [
                          [p["id"], p["field"], p["aim"], p["org"], p["region"], p["stage"]]
                          for p in self.game.research("active")]))
        elif key == "knowledge":
            k = self.game.knowledge(40)
            self._set("knowledge", "<h3>Under way</h3>" + _rows(
                ["Id", "Industry", "Process", "Generation", "Step"],
                [[p["id"], p["sector"], p["process"], p["generation"], p["step"]] for p in k["projects"]])
                + "<h3>Remembered</h3>" + _rows(["Date", "Industry", "Process", "Generation", "Result", "Gain"],
                                                [[e["date"], e["sector"], e["process"], e["level"], e["result"],
                                                  _pct(e["gain"])] for e in k["entries"]]))
        elif key == "acceleration":
            a = self.game.acceleration()
            self._set("acceleration", f"<p><b>{html.escape(a['rule'])}</b></p>" + _rows(
                ["#", "Project", "Evidence", "Feasibility", "Impact", "Cost ($M)", "Months", "Rank"],
                [[p["id"], p["name"], p["evidence"], p["scores"]["feasibility"], p["scores"]["impact"],
                  p["scores"]["cost_musd"], p["scores"]["dev_months"], p["rank_score"]] for p in a["projects"]]))
        elif key == "briefing" and "briefing" not in self._shown:
            self._briefing(self.game.briefing(mark_seen=False))

    def _briefing(self, b: dict) -> None:
        ch = b["changes"]
        rows = [["Days that passed", f"{b['days']:,} ({b['from_date']} to {b['to_date']})"],
                ["World GDP", f"{usd(ch['gdp']['was'])} -> {usd(ch['gdp']['now'])} a year"],
                ["People with compilers", f"{ch['compilers']['was']:,} -> {ch['compilers']['now']:,}"],
                ["Your cash", f"{usd(ch['cash']['was'])} -> {usd(ch['cash']['now'])}"],
                ["Inventions", f"{ch['inventions']['was']:,} -> {ch['inventions']['now']:,}"]]
        events = "".join(f"<li>{html.escape(e['date'])}: {html.escape(e['text'])}</li>" for e in b["events"])
        news = f"<h3>The biggest news</h3><ul>{events}</ul>" if events else "<p>Nothing big happened.</p>"
        self._set("briefing", _rows(["", ""], rows) + news)


class GameTestsTab(QWidget):
    def __init__(self, quality, parent=None):
        super().__init__(parent)
        self.quality = quality
        self.worker = _Worker(self._done)
        self._shown: dict[str, str] = {}
        lay = QVBoxLayout(self)
        self.header = QLabel()
        self.header.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.header.setWordWrap(True)
        lay.addWidget(self.header)
        row = QHBoxLayout()
        self.buttons = {}
        for scope, label in (("everything", "Test everything"), ("today", "Test what was made today"),
                             ("civilization", "Civilization"), ("economy", "Economy"), ("compiler", "Compiler"),
                             ("long run", "1 day to 100 years"), ("assets", "Game assets"),
                             ("apps", "Studio apps (slow)"), ("software", "Jarvis program (slow)")):
            b = QPushButton(label)
            b.clicked.connect(lambda _c=False, s=scope: self.run(s))
            row.addWidget(b)
            self.buttons[scope] = b
        drill = QPushButton("Dark RSI drill")
        drill.setToolTip("A controlled failure on a throwaway copy of the world, repaired and re-tested")
        drill.clicked.connect(self.drill)
        row.addWidget(drill)
        self.buttons["drill"] = drill
        row.addStretch(1)
        lay.addLayout(row)
        self.status = QLabel("Dark RSI repairs what it safely can, proves it by re-testing and keeps a checkpoint; "
                             "the rest gets a follow-up task and waits for you.")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.views = QTabWidget()
        self.pages = {k: QTextBrowser() for k in ("report", "failures", "rsi", "repairs", "library", "profiles")}
        for k, title in (("report", "Report"), ("failures", "What failed"), ("rsi", "Dark RSI"),
                         ("repairs", "Repairs"), ("library", "Test library"), ("profiles", "Test profiles")):
            self.views.addTab(self.pages[k], title)
        lay.addWidget(self.views, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(REFRESH_MS)
        self.refresh(force=True)

    def shutdown(self) -> None:
        self.timer.stop()

    def run(self, scope: str) -> bool:
        if not self.worker.run(scope, lambda: self.quality.run(scope)):
            self.status.setText(f"A test run is already going ({self.worker.busy}).")
            return False
        self.status.setText(f"Testing: {scope}...")
        return True

    def drill(self) -> bool:
        if not self.worker.run("drill", self.quality.drill):
            self.status.setText(f"A test run is already going ({self.worker.busy}).")
            return False
        self.status.setText("Dark RSI drill: breaking a copy of the world and repairing it...")
        return True

    def _done(self, name: str, result) -> None:
        self.worker.busy = ""
        if name == "drill" and "drill" in result:
            self.status.setText(f"Dark RSI drill {result['drill']}: {result['fault']}. Repair: {result['repair']}; "
                                f"afterwards {result['after']}. {result['world']}.")
        elif result.get("error"):
            self.status.setText(f"The test run couldn't finish: {result['error']}")
        elif not result.get("started", True):
            self.status.setText(result["why"])
        else:
            counts = ", ".join(f"{v} {k.lower()}" for k, v in result["counts"].items()) or "no tests"
            verdict = "Everything passed." if result["complete"] else "Not complete: see What failed."
            self.status.setText(f"{name}: {result['tests']} tests, {counts}. {verdict}")
        self.refresh(force=True)

    def _set(self, key: str, text: str) -> None:
        if self._shown.get(key) != text:
            self._shown[key] = text
            self.pages[key].setHtml(text)

    def refresh(self, force: bool = False) -> None:
        if not force and not self.isVisible():
            return
        rep = self.quality.report()
        states = ", ".join(f"{v} {k}" for k, v in rep["by_state"].items()) or "nothing tested yet"
        self.header.setText(f"{rep['objects']} objects: {states}. "
                            + ("Complete." if rep["complete"] else "Not complete."))
        self._set("report", f"<p>{html.escape(rep['note'])}</p>" + _rows(
            ["Object", "Type", "State"], [[a["object"], a["type"], a["state"]] for a in rep["needs_attention"]]))
        self._set("failures", _rows(["Object", "Test", "Expected", "Found"],
                                    [[f["object"], f["test"], f["expected"], f["found"]]
                                     for f in self.quality.failures()]))
        self._set("repairs", _rows(["Object", "Repair", "Outcome", "Detail"],
                                   [[r["object_id"], r["action"], r["outcome"], r["detail"]]
                                    for r in self.quality.store.repairs()]))
        repairs = _rows(["Strategy", "Objects", "Root cause", "Outcome", "Stages"],
                        [[r["strategy"], ", ".join(r["objects"]), r["root_cause"], r["outcome"], "; ".join(r["stages"])]
                         for r in self.quality.rsi_history(30)])
        tasks = _rows(["Object", "Test", "Task"],
                      [[f["object"], f["test"], f["task"]] for f in self.quality.followups()])
        self._set("rsi", repairs + "<h4>Open follow-up tasks</h4>" + tasks)
        self._set("library", _rows(["Test", "Type", "Category", "Owner", "Runs", "Caught", "Protected", "Last"],
                                   [[t["test"], t["type"], t["category"], t["owner"], t["runs"], t["caught"],
                                     "yes" if t["protected"] else "", t["last"]] for t in self.quality.library()]))
        self._set("profiles", _rows(["Object", "Type", "Purpose", "State"],
                                    [[p["object_id"], p["object_type"], p["purpose"], p["status"]]
                                     for p in self.quality.store.profiles()[:300]]))


class GamesTab(QWidget):
    def __init__(self, studio, atlanta: QWidget, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.pages = QTabWidget()
        self.atlanta = atlanta
        self.matter = MatterTab(studio.matter)
        self.tests = GameTestsTab(studio.quality)
        self.pages.addTab(self.atlanta, "Atlanta Real Estate")
        self.pages.addTab(self.matter, "Matter Compiler")
        self.pages.addTab(self.tests, "Game Tests")
        lay.addWidget(self.pages)

    def shutdown(self) -> None:
        self.matter.shutdown()
        self.tests.shutdown()
