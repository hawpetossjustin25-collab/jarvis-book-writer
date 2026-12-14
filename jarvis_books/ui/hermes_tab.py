"""The Hermes tab: Hermes Agent (Nous Research) inside Jarvis. It shows whether Hermes is installed and running on
Ergo 1.0, installs, starts and stops it, holds the two switches (start with Jarvis, full control of Jarvis) and has
a chat with Hermes. Everything slow (installing, starting, asking) runs off the window thread."""
from __future__ import annotations

import html
import logging
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
                             QWidget)

from jarvis_books.ui.workers import run_async

log = logging.getLogger(__name__)
REFRESH_MS = 5_000
CHANNELS = {"tab": "here", "telegram": "Telegram", "tasks": "from Jarvis"}


def _e(text) -> str:
    return html.escape(str(text or ""), quote=False)


def status_html(s: dict) -> str:
    """One paragraph about Hermes for the top of the tab."""
    if s.get("installing"):
        state = "<b>Installing Hermes Agent...</b>"
    elif not s.get("installed"):
        state = "<b>Hermes Agent isn't installed.</b> Press Install (it takes a few minutes)."
    elif s.get("running"):
        state = f"<b>Hermes is running</b> ({_e(s.get('version'))})."
    else:
        state = f"<b>Hermes is stopped</b> ({_e(s.get('version'))})."
    bridge = s.get("bridge") or {}
    lines = [state, f"Thinks with: {_e(s.get('model'))}."
             + ("" if s.get("ergo_key") else " <b>No Ergo key is saved in Jarvis</b>, so Hermes can't start."),
             ("Jarvis bridge: Hermes can use Jarvis's tools"
              + (f" ({bridge.get('calls', 0)} call(s) so far)." if bridge.get("running") else " once Hermes starts."))
             + (f" Problem: {_e(bridge['error'])}" if bridge.get("error") else ""),
             'On Telegram, start a message with "Hermes" to talk to him in your Jarvis chat.']
    if s.get("error"):
        lines.append(f"<span style='color:#c0392b'>Last problem: {_e(s['error'])}</span>")
    return "<br>".join(lines)


def history_html(history) -> str:
    rows = []
    for item in history:
        when = time.strftime("%H:%M", time.localtime(item.get("at") or 0))
        where = CHANNELS.get(item.get("channel"), item.get("channel"))
        text = _e(item.get("text")).replace("\n", "<br>")
        who = {"you": "You", "hermes": "Hermes", "error": "Problem"}.get(item.get("who"), item.get("who"))
        rows.append(f"<p><small>{when} · {_e(where)}</small><br><b>{_e(who)}:</b> {text}</p>")
    return "".join(rows) or "<p><i>Nothing said to Hermes yet.</i></p>"


class HermesTab(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.hermes = studio.hermes
        self._busy = False
        self._shown = None
        lay = QVBoxLayout(self)
        intro = QLabel("<h2>Hermes Agent</h2>Nous Research's agent, running on Ergo 1.0 only. Through the Jarvis "
                       "bridge it can use all of Jarvis's features, and Jarvis can hand it big jobs.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.status = QLabel("Checking Hermes...")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        row = QHBoxLayout()
        self.install_btn = QPushButton("Install")
        self.start_btn = QPushButton("Start")
        self.stop_btn = QPushButton("Stop")
        for btn, action in ((self.install_btn, "install"), (self.start_btn, "start"), (self.stop_btn, "stop")):
            btn.clicked.connect(lambda _=False, a=action: self.setup(a))
            row.addWidget(btn)
        row.addStretch(1)
        lay.addLayout(row)
        s = studio.settings()
        self.autostart = QCheckBox("Start Hermes with Jarvis")
        self.autostart.setChecked(s["hermes"] != "0")
        self.autostart.toggled.connect(lambda on: studio.set_setting("hermes", "1" if on else "0"))
        lay.addWidget(self.autostart)
        self.full = QCheckBox("Hermes has full control of Jarvis (no yes/no questions)")
        self.full.setToolTip("Installing or undoing an upgrade still waits for your yes, and commands that could "
                             "wipe a drive or break Windows stay blocked.")
        self.full.setChecked(s["hermes_full_control"] == "1")
        self.full.toggled.connect(lambda on: studio.set_setting("hermes_full_control", "1" if on else "0"))
        lay.addWidget(self.full)
        self.chat = QTextBrowser()
        self.chat.setOpenExternalLinks(True)
        lay.addWidget(self.chat, 1)
        ask = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask Hermes to do something...")
        self.input.returnPressed.connect(self.send)
        self.send_btn = QPushButton("Send")
        self.send_btn.clicked.connect(self.send)
        ask.addWidget(self.input, 1)
        ask.addWidget(self.send_btn)
        lay.addLayout(ask)
        self.note = QLabel("")
        lay.addWidget(self.note)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(REFRESH_MS)
        self.show_history()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _tick(self) -> None:
        self.show_history()
        if self.isVisible() and not self._busy:
            self.refresh()

    def refresh(self) -> None:
        self._busy = True
        run_async(self.hermes.status, self._show_status, self._status_failed)

    def _show_status(self, s: dict) -> None:
        self._busy = False
        self.status.setText(status_html(s))
        self.install_btn.setEnabled(not s["installed"] and not s["installing"])
        self.start_btn.setEnabled(s["installed"] and not s["running"] and s["ergo_key"])
        self.stop_btn.setEnabled(s["running"])

    def _status_failed(self, why: str) -> None:
        self._busy = False
        log.warning("Hermes status failed: %s", why)

    def show_history(self) -> None:
        history = list(self.hermes.history)
        shown = (len(history), id(history[-1]) if history else 0)  # the history drops old entries when full
        if shown != self._shown:
            self._shown = shown
            self.chat.setHtml(history_html(history))
            bar = self.chat.verticalScrollBar()
            bar.setValue(bar.maximum())

    def setup(self, action: str) -> None:
        out = self.studio.tools.run("hermes_setup", {"action": action})  # the author pressed it: no question
        self.note.setText(out.get("error") or out.get("say") or "Hermes stopped.")
        self.refresh()

    def send(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.send_btn.setEnabled(False)
        self.note.setText("Hermes is working on it...")
        run_async(lambda: self.hermes.ask(text, "tab"), self._answered, self._failed)
        QTimer.singleShot(200, self.show_history)

    def _answered(self, _answer) -> None:
        self.send_btn.setEnabled(True)
        self.note.setText("")
        self.show_history()

    def _failed(self, why: str) -> None:
        self.send_btn.setEnabled(True)
        self.note.setText(f"Hermes couldn't answer: {why}")
        self.show_history()
