"""The OpenClaw tab: OpenClaw inside Jarvis. It shows whether OpenClaw is installed and running on
Ergo 1.0, installs, starts and stops it, holds the two switches (start with Jarvis, full control of Jarvis) and has
a chat with OpenClaw. Everything slow (installing, starting, asking) runs off the window thread."""
from __future__ import annotations

import html
import logging
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
                             QWidget)

from jarvis_books.openclaw import BUSINESS, NAME as STUDIO
from jarvis_books.ui.workers import run_async

log = logging.getLogger(__name__)
REFRESH_MS = 5_000
CHANNELS = {"tab": "here", "telegram": "Telegram", "tasks": "from Jarvis"}


def _e(text) -> str:
    return html.escape(str(text or ""), quote=False)


def status_html(s: dict) -> str:
    """One paragraph about OpenClaw for the top of the tab."""
    if s.get("installing"):
        state = f"<b>Installing {STUDIO}...</b>"
    elif not s.get("installed"):
        state = f"<b>{STUDIO} isn't installed.</b> Press Install (it takes a few minutes)."
    elif s.get("running"):
        state = f"<b>{STUDIO} is running</b> ({_e(s.get('version'))})."
    else:
        state = f"<b>{STUDIO} is stopped</b> ({_e(s.get('version'))})."
    bridge = s.get("bridge") or {}
    lines = [state, f"Thinks with: {_e(s.get('model'))}."
             + ("" if s.get("ergo_key") else f" <b>No Ergo key is saved in Jarvis</b>, so {STUDIO} can't start."),
             (f"Jarvis bridge: {STUDIO} can use Jarvis's tools"
              + (f" ({bridge.get('calls', 0)} call(s) so far)." if bridge.get("running") else f" once {STUDIO} starts."))
             + (f" Problem: {_e(bridge['error'])}" if bridge.get("error") else ""),
             'On Telegram, start a message with "Zubzero" to talk to it in your Jarvis chat.']
    if s.get("error"):
        lines.append(f"<span style='color:#c0392b'>Last problem: {_e(s['error'])}</span>")
    return "<br>".join(lines)


def history_html(history) -> str:
    rows = []
    for item in history:
        when = time.strftime("%H:%M", time.localtime(item.get("at") or 0))
        where = CHANNELS.get(item.get("channel"), item.get("channel"))
        text = _e(item.get("text")).replace("\n", "<br>")
        who = {"you": "You", "openclaw": STUDIO, "error": "Problem"}.get(item.get("who"), item.get("who"))
        rows.append(f"<p><small>{when} · {_e(where)}</small><br><b>{_e(who)}:</b> {text}</p>")
    return "".join(rows) or f"<p><i>Nothing said to {STUDIO} yet.</i></p>"


class OpenClawTab(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.openclaw = studio.openclaw
        self._busy = False
        self._shown = None
        lay = QVBoxLayout(self)
        intro = QLabel(f"<h2>{STUDIO}</h2>{BUSINESS}' game maker: the OpenClaw agent, running on Ergo 1.0 only. Through the Jarvis "
                       "bridge it can use all of Jarvis's features, and Jarvis can hand it big jobs.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.status = QLabel(f"Checking {STUDIO}...")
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
        self.autostart = QCheckBox(f"Start {STUDIO} with Jarvis")
        self.autostart.setChecked(s["openclaw"] != "0")
        self.autostart.toggled.connect(lambda on: studio.set_setting("openclaw", "1" if on else "0"))
        lay.addWidget(self.autostart)
        self.full = QCheckBox(f"{STUDIO} has full control of Jarvis (no yes/no questions)")
        self.full.setToolTip("Installing or undoing an upgrade still waits for your yes, and commands that could "
                             "wipe a drive or break Windows stay blocked.")
        self.full.setChecked(s["openclaw_full_control"] == "1")
        self.full.toggled.connect(lambda on: studio.set_setting("openclaw_full_control", "1" if on else "0"))
        lay.addWidget(self.full)
        detail = QHBoxLayout()
        detail.addWidget(QLabel("Asset detail (free pictures and 3D models):"))
        self.detail = QComboBox()
        self.detail.addItems(["normal", "high", "max"])
        self.detail.setToolTip("normal: the quickest. high: best of 3 pictures, 2048 px textures with bump maps, "
                               "models with a painted texture (about 15-20 more minutes a game). max: best of 5 and "
                               "2048 px model textures.")
        self.detail.setCurrentText(s.get("asset_detail", "high"))
        self.detail.currentTextChanged.connect(lambda v: studio.set_setting("asset_detail", v))
        detail.addWidget(self.detail)
        detail.addStretch(1)
        lay.addLayout(detail)
        self.chat = QTextBrowser()
        self.chat.setOpenExternalLinks(True)
        lay.addWidget(self.chat, 1)
        ask = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText(f"Ask {STUDIO} to do something...")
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
        run_async(self.openclaw.status, self._show_status, self._status_failed)

    def _show_status(self, s: dict) -> None:
        self._busy = False
        self.status.setText(status_html(s))
        self.install_btn.setEnabled(not s["installed"] and not s["installing"])
        self.start_btn.setEnabled(s["installed"] and not s["running"] and s["ergo_key"])
        self.stop_btn.setEnabled(s["running"])

    def _status_failed(self, why: str) -> None:
        self._busy = False
        log.warning("OpenClaw status failed: %s", why)

    def show_history(self) -> None:
        history = list(self.openclaw.history)
        shown = (len(history), id(history[-1]) if history else 0)  # the history drops old entries when full
        if shown != self._shown:
            self._shown = shown
            self.chat.setHtml(history_html(history))
            bar = self.chat.verticalScrollBar()
            bar.setValue(bar.maximum())

    def setup(self, action: str) -> None:
        out = self.studio.tools.run("openclaw_setup", {"action": action})  # the author pressed it: no question
        self.note.setText(out.get("error") or out.get("say") or f"{STUDIO} stopped.")
        self.refresh()

    def send(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.send_btn.setEnabled(False)
        self.note.setText(f"{STUDIO} is working on it...")
        run_async(lambda: self.openclaw.ask(text, "tab"), self._answered, self._failed)
        QTimer.singleShot(200, self.show_history)

    def _answered(self, _answer) -> None:
        self.send_btn.setEnabled(True)
        self.note.setText("")
        self.show_history()

    def _failed(self, why: str) -> None:
        self.send_btn.setEnabled(True)
        self.note.setText(f"{STUDIO} couldn't answer: {why}")
        self.show_history()
