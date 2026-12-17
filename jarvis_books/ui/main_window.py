"""Main window: Jarvis (voice), Chat, Library, Write, Listen and Settings tabs."""
from __future__ import annotations

import html
import logging
import os
import sys
import threading
import time
from typing import Optional

from PyQt6.QtCore import QThread, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont, QTextCursor
from PyQt6.QtWidgets import (QTableWidgetItem, QTableWidget, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                             QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                             QPlainTextEdit, QProgressBar, QPushButton, QSlider, QSpinBox, QSplitter, QTabWidget,
                             QTextBrowser, QVBoxLayout, QWidget, QApplication)

from jarvis_books.assistant.chat import now_line
from jarvis_books.assistant.permissions import LEVEL_LABELS, outcome_note
from jarvis_books.assistant.tools import SPEEDS, step_speed
from jarvis_books.audio.narrator import EDGE_VOICES, GEMINI_VOICES
from jarvis_books.audio.voices import GEMINI_CATALOG, NARRATOR, describe_voice, who
from jarvis_books.craft import GENRES
from jarvis_books.errors import JarvisError
from jarvis_books.lifecycle import relaunch
from jarvis_books.llm.keypool import PROVIDERS
from jarvis_books.llm.local import LABEL
from jarvis_books.studio import Studio
from jarvis_books.telegram import telegram_line
from jarvis_books.text import word_count, linkify
from jarvis_books.writer.pipeline import MAX_CHAPTERS
from jarvis_books.ui.approval import ApprovalBar
from jarvis_books.upgrade import describe as describe_upgrade
from jarvis_books.ui.planner import AlarmCenter, PlannerTab
from jarvis_books.ui.player import AudiobookPlayer
from jarvis_books.ui.game import GameTab
from jarvis_books.ui.games_tab import GamesTab
from jarvis_books.ui.nexus_tab import NexusTab
from jarvis_books.ui.insaneprime_tab import InsanePrimeTab
from jarvis_books.ui.sports_tab import SportsTab
from jarvis_books.ui.tell_panel import TellPanel
from jarvis_books.ui.category_bar import CategoryBar
from jarvis_books.ui.tutor import TutorTab
from jarvis_books.ui.million_tab import MillionTab
from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.ui.openclaw_tab import OpenClawTab
from jarvis_books.ui.research import ResearchTab
from jarvis_books.ui.voice_bridge import VoiceBridge
from jarvis_books.ui.workers import Bridge, run_async, wait_for_tasks
from jarvis_books.ui.workshop import Workshop
from jarvis_books.voice.live import LiveSession
from jarvis_books.warroom import WAR_ROOM_GUIDE
from jarvis_books.writer import prompts

log = logging.getLogger(__name__)

NO_BRAIN = f"Add your Gemini API key in Settings, or download {LABEL} there so Jarvis can think on this computer."

STYLE = """
QWidget { background:#11151c; color:#e6e9ef; font-size:14px; }
QTabBar::tab { background:#1b2130; padding:7px 14px; margin-right:2px; border-top-left-radius:6px;
               border-top-right-radius:6px; }
QTabBar::tab:selected { background:#2b6cb0; color:white; }
QPushButton { background:#2b6cb0; border:none; padding:8px 14px; border-radius:6px; color:white; }
QPushButton:hover { background:#3182ce; } QPushButton:disabled { background:#2d3748; color:#718096; }
QPushButton#danger { background:#9b2c2c; }
QWidget#categoryBar { background:#0d1117; border-bottom:1px solid #2d3748; }
QPushButton#category { background:#1b2130; color:#cbd5e0; padding:6px 12px; font-size:13px; border-radius:6px; }
QPushButton#category:hover { background:#2a3347; }
QPushButton#category:checked { background:#2b6cb0; color:white; }
QLineEdit, QPlainTextEdit, QTextBrowser, QListWidget, QComboBox, QSpinBox { background:#1a202c;
    border:1px solid #2d3748; border-radius:6px; padding:6px; }
QPlainTextEdit#editor { font-family:Georgia, 'Times New Roman'; font-size:16px; padding:18px; }
QProgressBar { border:1px solid #2d3748; border-radius:6px; text-align:center; }
QProgressBar::chunk { background:#38a169; border-radius:6px; }
QLabel#orb { font-size:20px; padding:30px; border-radius:90px; background:#1e3a5f; min-width:180px;
             min-height:180px; max-width:180px; max-height:180px; qproperty-alignment:AlignCenter; }
"""


BOOK_ROWS = 300  # chapters listed on the Books tab (a long serial lists the rest as a count)

class NewBookDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New book")
        self.resize(560, 360)
        form = QFormLayout(self)
        self.idea = QPlainTextEdit()
        self.idea.setPlaceholderText("Tell me the story you want: who, where, what goes wrong, the feel...")
        self.title = QLineEdit()
        self.title.setPlaceholderText("optional - I'll suggest one")
        self.genre = QComboBox()
        self.genre.addItem("Let Jarvis decide", "")
        for g in GENRES.values():
            self.genre.addItem(g.name, g.name)
        self.chapters = QSpinBox()
        self.chapters.setRange(0, MAX_CHAPTERS)
        self.chapters.setSpecialValueText("Recommended for the genre")
        form.addRow("Story idea", self.idea)
        form.addRow("Title", self.title)
        form.addRow("Genre", self.genre)
        form.addRow("Chapters", self.chapters)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class MainWindow(QMainWindow):
    chat_partial = pyqtSignal(str)  # Jarvis's reply so far, from the worker thread
    _perm_event = pyqtSignal(str, object)
    _ui_call = pyqtSignal(object)
    _brain_event = pyqtSignal(str, str, str)

    def __init__(self, studio: Studio, watchdog=None):
        super().__init__()
        self.watchdog = watchdog  # FreezeWatchdog: restarts the app if this window stops responding
        self.studio = studio
        self.tray = None  # Jarvis Voice by the clock (background.VoiceTray); None means closing quits
        self.autostart_sync = None  # autostart.sync, set by the real app only: tests never touch Windows sign-in
        self._quitting = False
        self._told_background = False
        self.chat_partial.connect(self._chat_streamed)
        self.approval_bars: list[ApprovalBar] = []
        self.setWindowTitle("Jarvis Book Writer")
        self.resize(1280, 820)
        self.setStyleSheet(STYLE)
        self.bridge = Bridge()
        studio.library.subscribe(lambda e, b, d: self.bridge.library_changed.emit(e, b))
        studio.jobs.subscribe(self.bridge.job_updated.emit)
        self.bridge.library_changed.connect(self._on_library_changed)
        self.bridge.job_updated.connect(self._on_job)
        studio.tools.audio_handler = self._audio_tool
        self.player = AudiobookPlayer(studio.narrator, self)
        self.voice = VoiceBridge(self._make_live_session, self)
        self.war_voice = VoiceBridge(self._make_war_live_session, self)
        for bridge in (self.voice, self.war_voice):
            bridge.external_playing = lambda: self.player.audible
            bridge.external_barge.connect(self.player.pause)
        self.voice.auto_mute = self.war_voice.auto_mute = self.studio.settings()["auto_mute"] == "1"
        self._war_loaded: Optional[str] = None
        self.tabs = QTabWidget()
        self.tabs.addTab(self._jarvis_tab(), "Jarvis")
        self.tabs.addTab(self._chat_tab(), "Chat")
        self.tabs.addTab(self._library_tab(), "Library")
        self.tabs.addTab(self._write_tab(), "Write")
        self.tabs.addTab(self._listen_tab(), "Listen")
        self.tabs.addTab(self._settings_tab(), "Settings")
        self.tabs.addTab(self._war_tab(), "War Room")
        self.tabs.addTab(self._publish_tab(), "Publish")
        self.workshop = Workshop(self.studio)
        self.tabs.addTab(self.workshop, "Workshop")
        self.planner_tab = PlannerTab(self.studio)
        self.tabs.addTab(self.planner_tab, "Planner")
        self.research_tab = ResearchTab(self.studio)
        self.tabs.addTab(self.research_tab, "Research")
        self.nexus_tab = NexusTab(self.studio)
        self.tabs.addTab(self.nexus_tab, "NEXUS")
        self.game_tab = GameTab(self.studio, announce=self._game_news)
        self.games_tab = GamesTab(self.studio, self.game_tab)
        self.tabs.addTab(self.games_tab, "Games")
        self.insaneprime_tab = InsanePrimeTab(self.studio.insaneprime)
        self.insaneprime_tab.told.connect(self._insaneprime_to_jarvis)
        self.tabs.addTab(self.insaneprime_tab, "InsanePrime")
        self.sports_tab = SportsTab(self.studio.betting_sim, self.studio.betting_tracker, self.studio.api_keys)
        self.tabs.addTab(self.sports_tab, "Sports Betting")
        self.work_panel = TellPanel(lambda: self.studio.work_desk, lambda d: "Jarvis's work queue",
                                    "Tell Jarvis something: a message, a task (a book, an upgrade, research, a "
                                    "computer job) or a suggestion")
        self.tutor_tab = TutorTab(self.studio)
        self.tabs.addTab(self.tutor_tab, "AI Tutor")
        self.million_tab = MillionTab(self.studio)
        self.tabs.addTab(self.million_tab, "2 a Million")
        self.openclaw_tab = OpenClawTab(self.studio)
        self.tabs.addTab(self.openclaw_tab, STUDIO)
        self.work_panel.told.connect(self._insaneprime_to_jarvis)
        self.tabs.addTab(self.work_panel, "Tell Jarvis")
        self.categories = CategoryBar(self.tabs)  # the categories wrap onto more rows instead of running off the side
        central = QWidget()
        page = QVBoxLayout(central)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addWidget(self.categories)
        page.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.work_timer = QTimer(self)  # Jarvis moves his own work from worker threads; keep the panel current
        self.work_timer.setInterval(3000)
        self.work_timer.timeout.connect(lambda: self.work_panel.isVisible() and self.work_panel.refresh())
        self.work_timer.start()
        waiting = (self.work_panel.refresh() or {}).get("needs_resume")
        if waiting:
            self.statusBar().showMessage(f"Jarvis was working on '{waiting[0]['title']}' when he closed: "
                                         "press Resume in the Tell Jarvis tab to carry on", 30000)
        self.alarms = AlarmCenter(studio.planner, self, studio.home / "alarm.wav", tell_jarvis=self._alarm_to_jarvis)
        self.job_bar = QProgressBar()
        self.job_bar.setMaximumWidth(380)
        self.job_bar.hide()
        self.statusBar().addPermanentWidget(self.job_bar)
        self._closed = False
        self._perm_event.connect(self._on_permission)
        self._ui_call.connect(self._run_ui_call)
        self._brain_event.connect(self._on_brain_switch)
        studio.brain.subscribe(lambda new, old, why: None if self._closed else self._brain_event.emit(new, old, why))
        studio.tools.app_handler = studio.war_tools.app_handler = self._app_tool
        studio.gate.subscribe(lambda event, info: self._perm_event.emit(event, info))
        self._expire_timer = QTimer(self)
        self._expire_timer.setInterval(5000)
        self._expire_timer.timeout.connect(studio.gate.expire_stale)
        self._expire_timer.timeout.connect(self._refresh_telegram)
        self._expire_timer.start()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(400)
        self._refresh_timer.timeout.connect(self.refresh_books)
        self._autosave = QTimer(self)
        self._autosave.setSingleShot(True)
        self._autosave.setInterval(1500)
        self._autosave.timeout.connect(self._save_editor)
        self.current_chapter_id: Optional[str] = None
        self._loading_editor = False
        self.refresh_books()
        self.statusBar().showMessage("Starting Gemini...")
        run_async(lambda: (studio.ready.wait(), studio.start_error)[1], self._on_started)

    # ---- startup -----------------------------------------------------------------------
    def _on_started(self, error) -> None:
        if self._closed:  # startup finished after the window closed: don't open the mic or touch storage
            return
        if error or self.studio.engine is None or self.studio.engine._config is None:
            msg = error or self.studio.start_error or "Gemini is not connected"
            if self.studio.local.available and self.studio.brain.automatic():
                msg += f" Jarvis is thinking with {LABEL} on this computer meanwhile."
            self.statusBar().showMessage(msg)
            self.tabs.setCurrentIndex(5)
        else:
            cfg = self.studio.engine.get_runtime_configuration()
            self.statusBar().showMessage(f"Ready - writing with {cfg.routes['writer'][0]}, "
                                         f"planning with {cfg.routes['planner'][0]}", 8000)
            if self.studio.settings()["wake_word"] == "1":
                self.wake_box.setChecked(True)
        if self.tray is not None and not self.isVisible():
            self._background_voice(True)
        self._refresh_settings()

    # ---- Jarvis -----------------------------------------------------------------------
    def _jarvis_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self.orb = QLabel("Jarvis")
        self.orb.setObjectName("orb")
        top.addStretch()
        top.addWidget(self.orb)
        top.addStretch()
        lay.addLayout(top)
        self.voice_state = QLabel("Press Talk or say \"Hey Jarvis\"")
        self.voice_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.voice_state)
        self.mic_level = QProgressBar()
        self.mic_level.setRange(0, 100)
        self.mic_level.setTextVisible(False)
        self.mic_level.setMaximumHeight(8)
        lay.addWidget(self.mic_level)
        lay.addWidget(self._approval_bar())
        row = QHBoxLayout()
        self.talk_btn = QPushButton("Talk to Jarvis")
        self.talk_btn.setMinimumHeight(48)
        self.talk_btn.clicked.connect(self._toggle_talk)
        self.mute_box = QCheckBox("Mute mic")
        self.mute_box.setToolTip("Jarvis can't hear you while this is on. Say \"Hey Jarvis\", untick it, or "
                                 "right-click his icon by the clock to unmute.")
        self.mute_box.toggled.connect(self._mute_toggled)
        self.voice.muted_changed.connect(self.mute_box.setChecked)
        self.auto_mute_box = QCheckBox("Auto-mute while Jarvis talks")
        self.auto_mute_box.setToolTip("Keeps Jarvis from hearing himself. Talk over him for about half a sentence "
                                      "and he stops and listens. Turn off if you use a headset.")
        self.auto_mute_box.setChecked(self.studio.settings()["auto_mute"] == "1")
        self.auto_mute_box.toggled.connect(self._toggle_auto_mute)
        self.wake_box = QCheckBox("Listen for \"Hey Jarvis\"")
        self.wake_box.toggled.connect(self._toggle_wake)
        self.helper_box = QCheckBox("Jarvis Voice when closed")
        self.helper_box.setToolTip("Closing this window leaves Jarvis listening for \"Hey Jarvis\" by the clock, "
                                   "and he starts that way when Windows starts. Quit from his icon by the clock.")
        self.helper_box.setChecked(self.studio.settings()["voice_helper"] == "1")
        self.helper_box.toggled.connect(self._toggle_helper)
        row.addWidget(self.talk_btn, 2)
        row.addWidget(self.mute_box)
        row.addWidget(self.auto_mute_box)
        row.addWidget(self.wake_box)
        row.addWidget(self.helper_box)
        lay.addLayout(row)
        self.voice_log = QTextBrowser()
        self.voice_log.setOpenExternalLinks(True)
        lay.addWidget(self.voice_log, 1)
        typed = QHBoxLayout()
        self.voice_input = QLineEdit()
        self.voice_input.setPlaceholderText("Type to Jarvis during a voice session...")
        self.voice_input.returnPressed.connect(self._voice_type)
        typed.addWidget(self.voice_input)
        lay.addLayout(typed)
        self.voice.state.connect(self._on_voice_state)
        self.voice.transcript.connect(self._on_voice_transcript)
        self.voice.tool_used.connect(lambda n, r: self.voice_log.append(f"<i style='color:#90cdf4'>[{n}]</i>"))
        self.voice.level.connect(lambda v: self.mic_level.setValue(int(v * 100)))
        self._voice_line = {"user": "", "jarvis": ""}
        return w

    def _make_live_session(self, **callbacks) -> LiveSession:
        engine = self.studio.engine
        if engine is None:
            raise RuntimeError("Add your Gemini API key in Settings first")
        model = engine.live_model()
        if not model:
            raise RuntimeError("Your Gemini key has no live voice model available")
        profile = engine.profile(model)
        books = self.studio.library.list_books()
        system = prompts.ASSISTANT + "\n\nYou are speaking out loud. Keep answers to a few sentences. To read " \
            "a book aloud use play_audiobook (character voices); if you quote a line yourself, say it exactly as " \
            "written.\nBooks: " + \
            ", ".join(f"'{b.title}'" for b in books[:30]) + "\n" + now_line()
        system += self._voice_memory(("chat", "voice"), self.studio.tools.current_book_id)
        note = self.studio.tools.relay_note()
        if note:
            system += "\n\n" + note
        return LiveSession(self.studio.client.live_url, self.studio.client.live_headers(), model, system,
                           self.studio.tools.declarations(),
                           lambda name, args: self.studio.tools.call(name, args, source="voice"),
                           voice=self.studio.settings()["jarvis_voice"],
                           context_tokens=profile.context_window if profile else None, **callbacks)

    def _voice_memory(self, channels: tuple, book_id, per_book: bool = False) -> str:
        """What a new voice conversation starts with: the recent conversation and long-term memory."""
        recent = self.studio.library.recent_messages(channels, 16, book_id=book_id if per_book else None)
        text = ("\nThe conversation so far (text and voice):\n" + "\n".join(
            f"{m.role}: {m.text[:600]}" for m in recent)) if recent else ""
        remembered = self.studio.memory.prompt("", book_id)
        return text + ("\n\n" + remembered if remembered else "")

    def _toggle_talk(self) -> None:
        if self.voice.active:
            self.voice.stop()
            self.talk_btn.setText("Talk to Jarvis")
            self.studio.memory.schedule("voice", force=True)
            return
        if self.war_voice.active:
            self._war_toggle_talk()
        self.talk_btn.setEnabled(False)
        self.voice_state.setText("Connecting...")
        try:
            self.voice.start()
            self.talk_btn.setText("Stop talking")
        except Exception as exc:
            self.voice_state.setText(f"Voice error: {exc}")
        finally:
            self.talk_btn.setEnabled(True)

    def _mute_toggled(self, on: bool) -> None:
        """One mic switch: the Jarvis and War Room boxes, both voice chats and the tray always agree."""
        for box in (self.mute_box, self.war_mute):
            box.setChecked(on)
        self.voice.muted = self.war_voice.muted = on
        if self.tray is not None:
            self.tray.show_muted(on)

    def set_muted(self, on: bool) -> None:
        """The tray's Mute mic switch: the same as the window's boxes."""
        for box in (self.mute_box, self.war_mute):
            box.setChecked(on)

    def _toggle_auto_mute(self, on: bool) -> None:
        self.studio.set_setting("auto_mute", "1" if on else "0")
        for bridge in (getattr(self, "voice", None), getattr(self, "war_voice", None)):
            if bridge is not None:
                bridge.auto_mute = on

    def _toggle_wake(self, on: bool) -> None:
        self.studio.set_setting("wake_word", "1" if on else "0")
        if on and not self.voice.enable_wake_word(True):
            self.voice_state.setText(f"Wake word unavailable ({self.voice.wake_error}). Use the Talk button.")
            self.wake_box.blockSignals(True)
            self.wake_box.setChecked(False)
            self.wake_box.blockSignals(False)
        elif not on:
            self.voice.enable_wake_word(False)

    def _toggle_helper(self, on: bool) -> None:
        self.studio.set_setting("voice_helper", "1" if on else "0")
        if self.autostart_sync is not None:
            self.autostart_sync(on)
        if not on and self.tray is not None and not self.isVisible() and not self._closed:
            QTimer.singleShot(2500, self.close)  # off while hidden: Jarvis stops once he has said so

    # ---- Jarvis Voice: the same Jarvis with the window closed -------------------------------
    def attach_tray(self, tray) -> None:
        self.tray = tray
        self.voice.state.connect(lambda s: tray.set_state(s) if self.tray is tray else None)
        tray.show_listening(self.voice.wake is not None)
        tray.show_muted(self.mute_box.isChecked())

    def keeps_running(self) -> bool:
        """Closing the window leaves Jarvis Voice running instead of quitting."""
        return (self.tray is not None and not self._quitting and not self._closed
                and self.studio.settings()["voice_helper"] == "1")

    def to_background(self) -> None:
        """Hide the window; Jarvis keeps listening for "Hey Jarvis" and any voice chat carries on."""
        if self._closed:
            return
        self._save_editor()
        if self.war_voice.active:  # the War Room chat belongs to its tab; only Jarvis's own voice goes on
            self._war_toggle_talk()
        self.hide()
        self._background_voice(True)
        if self.tray is not None and not self._told_background:
            self._told_background = True
            self.tray.notify("Jarvis Voice", "Jarvis is still here. Say \"Hey Jarvis\", or click his icon by the "
                                             "clock to open the window.")

    def show_from_background(self) -> None:
        """The window takes over: the same voice and session, the wake word back to the window's own switch."""
        if self._closed:
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._background_voice(False)

    def set_listening(self, on: bool) -> bool:
        """The tray's listen switch while the window is hidden."""
        if self._closed:
            return False
        if on != (self.voice.wake is not None):
            self.voice.enable_wake_word(on)
        return self.voice.wake is not None

    def _background_voice(self, hidden: bool) -> None:
        if self._closed:
            return
        listening = self.set_listening(hidden or self.wake_box.isChecked())
        if self.tray is not None:
            self.tray.show_listening(listening)
            if hidden and not listening:
                self.tray.set_state(f"can't listen ({self.voice.wake_error or 'no microphone'})")

    def quit_app(self) -> None:
        """Really quit: the window and Jarvis Voice both stop."""
        self._quitting = True
        if self.tray is not None:
            self.tray.hide()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _voice_type(self) -> None:
        text = self.voice_input.text().strip()
        if text and self.voice.active:
            self.studio.gate.hear(text)
            self.voice.send_text(text)
            self.voice_log.append(f"<b>You:</b> {linkify(text)}")
            self.voice_input.clear()

    def _on_voice_state(self, state: str) -> None:
        self.voice_state.setText(state.capitalize())
        colors = {"listening": "#22543d", "speaking": "#2b6cb0", "working": "#744210", "connecting": "#4a5568"}
        self.orb.setStyleSheet(f"background:{colors.get(state, '#1e3a5f')}")
        self.orb.setText({"listening": "Listening", "speaking": "Speaking", "working": "Working"}.get(state, "Jarvis"))
        if state in ("idle", "offline"):
            self.talk_btn.setText("Talk to Jarvis")
            if self.voice.session is not None and state == "offline":
                self.voice.stop()
                self.studio.memory.schedule("voice", force=True)

    def _on_voice_transcript(self, role: str, text: str) -> None:
        self._hear_voice(role, text)
        if role == "turn":
            for who, label, stored in (("user", "You", "user"), ("jarvis", "Jarvis", "assistant")):
                line = self._voice_line[who].strip()
                if line:
                    self.voice_log.append(f"<b>{label}:</b> {linkify(line)}")
                    # saved, so Chat, the next voice chat and long-term memory all pick up from it
                    self.studio.library.add_message("voice", stored, line, self.studio.tools.current_book_id)
                self._voice_line[who] = ""
            return
        self._voice_line[role] = self._voice_line.get(role, "") + text

    # ---- yes/no permissions ----------------------------------------------------------------
    def _approval_bar(self) -> ApprovalBar:
        bar = ApprovalBar(lambda yes, rid, session: self.studio.gate.answer(yes, rid, allow_session=session))
        self.approval_bars.append(bar)
        return bar

    def _hear_voice(self, role: str, text: str) -> None:
        """The author's spoken words can answer Jarvis's yes/no question; it opens once he has finished asking."""
        if role == "user":
            self.studio.gate.hear(text)
        elif role == "turn":
            self.studio.gate.arm()

    def _on_permission(self, event: str, info: dict) -> None:
        if self._closed:
            return
        if event == "asking":
            for bar in self.approval_bars:
                bar.ask(info["request"])
            if self.tray is not None and not self.isVisible():
                self.tray.notify("Jarvis needs a yes or no", f"{info['request'].summary}. Say yes or no.")
            return
        for bar in self.approval_bars:
            if bar.request_id == info["request"].id:
                bar.close_request()
        if info["status"] == "replaced":
            return
        note = outcome_note(info)
        word = {"approved": "Approved", "denied": "Declined", "expired": "No answer, skipped"}[info["status"]]
        line = f"<i style='color:#fbd38d'>[{word}: {html.escape(info['request'].summary)}]</i>"
        for view in (self.voice_log, self.chat_view, self.war_view):
            view.append(line)
        for bridge in (self.voice, self.war_voice):
            if bridge.active:
                bridge.send_text(note + " Tell the author briefly.")
        self._refresh_permissions()

    # ---- app control by Jarvis --------------------------------------------------------------
    def _on_ui(self, fn, timeout_s: float = 5.0) -> dict:
        """Run fn on the UI thread (Jarvis's tools run on worker threads) and wait briefly for its answer."""
        if self._closed:
            return {"error": "the app window is closing"}
        if QThread.currentThread() is self.thread():
            return fn()
        box: dict = {}
        done = threading.Event()
        self._ui_call.emit((fn, box, done))
        if not done.wait(timeout_s):
            return {"error": "the app is busy right now; try again"}
        return box["result"]

    def _run_ui_call(self, item) -> None:
        fn, box, done = item
        try:
            box["result"] = {"error": "the app window is closing"} if self._closed else fn()
        except Exception as exc:
            log.exception("app control failed")
            box["result"] = {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            done.set()

    def _app_tool(self, action: str, args: dict) -> dict:
        return self._on_ui(lambda: self._app_do(action, args))

    def _app_do(self, action: str, args: dict) -> dict:
        if action == "status":
            book_id = getattr(self.player, "book_id", None)
            playing = None
            if book_id and self.player.playing:
                playing = self.studio.library.get_book(book_id).title
            return {"tab": self.tabs.tabText(self.tabs.currentIndex()),
                    "voice_chat": "war room" if self.war_voice.active else ("jarvis" if self.voice.active else "off"),
                    "mic_muted": self.mute_box.isChecked() or self.war_mute.isChecked(),
                    "audiobook_playing": playing}
        if action == "tab":
            names = [self.tabs.tabText(i).lower() for i in range(self.tabs.count())]
            args = {**args, "tab": {"game": "games"}.get(args["tab"], args["tab"])}  # the Game tab became Games
            if args["tab"] not in names:
                return {"error": f"no tab called {args['tab']}"}
            if not self.isVisible():
                self.show_from_background()
            self.tabs.setCurrentIndex(names.index(args["tab"]))
            if args.get("book_id"):
                for name in ("write_book", "listen_book", "war_book", "pub_book"):
                    combo = getattr(self, name, None)
                    if combo is not None and combo.findData(args["book_id"]) >= 0:
                        combo.setCurrentIndex(combo.findData(args["book_id"]))
            return {"ok": True, "tab": args["tab"]}
        if action == "setting":
            self._show_setting(args["key"], args["value"])
            return {"ok": True}
        if action == "action":
            what = args["action"]
            if what in ("mute_mic", "unmute_mic"):
                for box in (self.mute_box, self.war_mute):
                    box.setChecked(what == "mute_mic")
            elif what == "end_voice":
                QTimer.singleShot(2500, self._end_voice)  # let Jarvis finish saying goodbye
            elif what == "show_window":
                self.show_from_background()
            elif what == "hide_window":
                if self.tray is None:
                    return {"error": "Jarvis Voice isn't running, so closing the window would quit Jarvis"}
                QTimer.singleShot(2500, self.to_background)  # let Jarvis finish saying so
            elif what == "open_book_folder":
                folder = self.studio.mirror.folder_for(args["book_id"])
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
                return {"ok": True, "folder": str(folder)}
            return {"ok": True, "action": what}
        if action == "restart":
            QTimer.singleShot(4000, self._restart)  # time for Jarvis to say it is restarting
            return {"ok": True, "restarting_in_s": 4}
        return {"error": f"unknown app action {action}"}

    def _restart(self) -> None:
        if self._closed:
            return
        self._quitting = True
        if self.tray is not None:
            self.tray.hide()
        self.close()
        relaunch()

    def _end_voice(self) -> None:
        if self._closed:
            return
        if self.voice.active:
            self._toggle_talk()
        if self.war_voice.active:
            self._war_toggle_talk()

    def _show_setting(self, key: str, value: str) -> None:
        """Keep the Settings widgets in step when Jarvis changes a setting (their own handlers apply it)."""
        if key == "author":
            self.author_edit.setText(value)
        elif key in ("voice", "edge_voice", "jarvis_voice"):
            {"voice": self.narrator_voice, "edge_voice": self.edge_voice,
             "jarvis_voice": self.jarvis_voice}[key].setCurrentText(value)
        elif key == "auto_mute":
            self.auto_mute_box.setChecked(value == "1")
        elif key == "memory":
            self.memory_box.setChecked(value == "1")
        elif key == "wake_word":
            self.wake_box.setChecked(value == "1")
        elif key == "voice_helper":
            self.helper_box.setChecked(value == "1")
        elif key == "dialogue_tags":
            self.tag_limit.setValue(int(value))
        elif key == "narration_speed":
            rate = float(value)
            if self.speed.findData(rate) < 0:
                self.speed.addItem(f"{rate:g}x", rate)
            self.speed.setCurrentIndex(self.speed.findData(rate))

    def _refresh_permissions(self) -> None:
        if not hasattr(self, "perm_list"):
            return
        self.perm_list.clear()
        words = {"approved": "Yes", "denied": "No", "expired": "Timed out", "replaced": "Replaced",
                 "auto": "Allowed (session)", "pending": "Waiting"}
        for r in self.studio.library.list_permissions(40):
            self.perm_list.addItem(f"{words.get(r['status'], r['status'])} - {r['summary']} "
                                   f"[{LEVEL_LABELS.get(r['level'], r['level'])}]")

    # ---- Chat -----------------------------------------------------------------------------
    def _chat_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(True)
        lay.addWidget(self.chat_view, 1)
        lay.addWidget(self._approval_bar())
        row = QHBoxLayout()
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("Ask Jarvis to plan, write, revise, read or brainstorm...")
        self.chat_input.returnPressed.connect(self._send_chat)
        self.chat_send = QPushButton("Send")
        self.chat_send.clicked.connect(self._send_chat)
        row.addWidget(self.chat_input, 1)
        row.addWidget(self.chat_send)
        lay.addLayout(row)
        for m in self.studio.library.recent_messages("chat", 40):
            self._chat_append("You" if m.role == "user" else "Jarvis", m.text)
        return w

    def _chat_append(self, who: str, text: str) -> None:
        color = "#90cdf4" if who == "Jarvis" else "#fbd38d"
        self.chat_view.append(f"<p><b style='color:{color}'>{who}:</b> {linkify(text)}</p>")

    def _send_chat(self) -> None:
        text = self.chat_input.text().strip()
        if not text:
            return
        if not self.studio.brain.ready():
            QMessageBox.warning(self, "Jarvis", NO_BRAIN)
            return
        self.chat_input.clear()
        self._chat_submit(text)

    def _chat_submit(self, text: str, for_jarvis: bool = False) -> None:
        self._chat_append("You", text)
        self.chat_send.setEnabled(False)
        self._chat_mark = self._chat_end()
        self.chat_view.append("<i style='color:#718096'>Jarvis is thinking...</i>")

        def done(reply):
            self.chat_send.setEnabled(True)
            self._chat_tail("Jarvis", reply or "(done)")
            self._chat_mark = None

        def fail(err):
            self.chat_send.setEnabled(True)
            self._chat_tail("Jarvis", f"Sorry, that failed: {err}")
            self._chat_mark = None
        extra = {"for_jarvis": True} if for_jarvis else {}
        run_async(lambda: self.studio.assistant.send(text, on_text=self.chat_partial.emit, **extra), done, fail)

    def _chat_end(self) -> int:
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        return cursor.position()

    def _chat_tail(self, who: str, text: str) -> None:
        """Replace everything after the author's last message (the thinking line or the reply so far)."""
        mark = getattr(self, "_chat_mark", None)
        if mark is not None:
            cursor = self.chat_view.textCursor()
            cursor.setPosition(min(mark, self._chat_end()))
            cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
        self._chat_append(who, text)

    def _chat_streamed(self, text: str) -> None:
        if getattr(self, "_chat_mark", None) is not None and text.strip():
            self._chat_tail("Jarvis", text)
            self.chat_view.verticalScrollBar().setValue(self.chat_view.verticalScrollBar().maximum())

    # ---- War Room -----------------------------------------------------------------------------
    WAR_LABELS = {"proposed": "Jarvis's idea", "accepted": "Canon", "rejected": "Rejected", "undone": "Undone"}

    def _war_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Book:"))
        self.war_book = QComboBox()
        self.war_book.currentIndexChanged.connect(self._war_book_changed)
        top.addWidget(self.war_book, 1)
        for label, slot in (("Fill me in", self._war_briefing), ("Find gaps", self._war_gaps),
                            ("End session + recap", self._war_end)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            top.addWidget(b)
        self.war_talk = QPushButton("Talk to Jarvis")
        self.war_talk.clicked.connect(self._war_toggle_talk)
        self.war_mute = QCheckBox("Mute mic")
        self.war_mute.toggled.connect(self._mute_toggled)
        self.war_voice.muted_changed.connect(self.war_mute.setChecked)
        top.addWidget(self.war_talk)
        top.addWidget(self.war_mute)
        lay.addLayout(top)
        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        self.war_state = QLabel("Talk or text with Jarvis about this book. Ideas stay ideas until you accept them.")
        ll.addWidget(self.war_state)
        self.war_view = QTextBrowser()
        self.war_view.setOpenExternalLinks(True)
        ll.addWidget(self.war_view, 1)
        ll.addWidget(self._approval_bar())
        row = QHBoxLayout()
        self.war_input = QLineEdit()
        self.war_input.setPlaceholderText("Ask about any detail, pitch a twist, or say 'fill me in'...")
        self.war_input.returnPressed.connect(self._war_send)
        self.war_send_btn = QPushButton("Send")
        self.war_send_btn.clicked.connect(self._war_send)
        row.addWidget(self.war_input, 1)
        row.addWidget(self.war_send_btn)
        ll.addLayout(row)
        right = QWidget()
        rl = QVBoxLayout(right)
        head = QHBoxLayout()
        head.addWidget(QLabel("<b>Ideas and decisions</b>"))
        self.war_filter = QComboBox()
        for label, status in (("Waiting for you", "proposed"), ("Canon", "accepted"), ("All", "")):
            self.war_filter.addItem(label, status)
        self.war_filter.currentIndexChanged.connect(self._war_refresh_props)
        head.addWidget(self.war_filter)
        rl.addLayout(head)
        self.war_props = QListWidget()
        self.war_props.currentRowChanged.connect(self._war_show_prop)
        rl.addWidget(self.war_props, 1)
        self.war_detail = QTextBrowser()
        rl.addWidget(self.war_detail, 1)
        btns = QHBoxLayout()
        for label, action in (("Accept", "accept"), ("Edit + accept", "edit"), ("Reject", "reject"), ("Undo", "undo")):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, a=action: self._war_decide(a))
            btns.addWidget(b)
        rl.addLayout(btns)
        rl.addWidget(QLabel("<b>Last session</b>"))
        self.war_recap = QTextBrowser()
        self.war_recap.setMaximumHeight(170)
        rl.addWidget(self.war_recap)
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([760, 480])
        lay.addWidget(split, 1)
        self.war_voice.state.connect(self._on_war_state)
        self.war_voice.transcript.connect(self._on_war_transcript)
        self.war_voice.tool_used.connect(lambda n, r: self.war_view.append(f"<i style='color:#90cdf4'>[{n}]</i>"))
        self._war_line = {"user": "", "jarvis": ""}
        return w

    def _war_book_id(self) -> Optional[str]:
        return self.war_book.currentData() if hasattr(self, "war_book") else None

    def _war_append(self, who: str, text: str) -> None:
        color = "#90cdf4" if who == "Jarvis" else "#fbd38d"
        self.war_view.append(f"<p><b style='color:{color}'>{who}:</b> {linkify(text)}</p>")

    def _war_book_changed(self) -> None:
        bid = self._war_book_id()
        if self._closed or bid == self._war_loaded:
            return
        if self.war_voice.active:
            self._war_toggle_talk()
        self._war_loaded = bid
        tools = self.studio.war_tools
        tools.current_book_id = bid
        tools.war_session_id = None
        self.war_view.clear()
        if bid:
            for m in self.studio.library.recent_messages("warroom", 60, book_id=bid):
                self._war_append("You" if m.role == "user" else "Jarvis", m.text)
        self._war_refresh_props()
        self._war_show_recap()

    def _war_session(self) -> Optional[int]:
        """The open War Room session for the selected book, started on first use."""
        bid = self._war_book_id()
        tools = self.studio.war_tools
        if bid and tools.war_session_id is None:
            tools.war_session_id = self.studio.library.start_war_session(bid).id
        return tools.war_session_id

    def _war_ready(self) -> bool:
        if not self.studio.brain.ready():
            QMessageBox.warning(self, "Jarvis", NO_BRAIN)
            return False
        if not self._war_book_id():
            QMessageBox.information(self, "War Room", "Create or pick a book first.")
            return False
        self._war_session()
        return True

    def _war_send(self) -> None:
        text = self.war_input.text().strip()
        if not text or not self._war_ready():
            return
        self.war_input.clear()
        self._war_append("You", text)
        if self.war_voice.active:  # keep one conversation: typed lines go into the live voice session
            self.studio.library.add_message("warroom", "user", text, self._war_book_id())
            self.studio.gate.hear(text)
            self.war_voice.send_text(text)
            return
        self.war_send_btn.setEnabled(False)

        def done(reply):
            self.war_send_btn.setEnabled(True)
            self._war_append("Jarvis", reply or "(done)")

        def fail(err):
            self.war_send_btn.setEnabled(True)
            self._war_append("Jarvis", f"Sorry, that failed: {err}")
        run_async(lambda: self.studio.war_assistant.send(text), done, fail)

    def _war_run(self, label: str, fn) -> None:
        """Run a War Room analysis in the background and post the result into the shared conversation."""
        if not self._war_ready():
            return
        bid = self._war_book_id()
        self.war_state.setText(f"{label}...")

        def work():
            text = fn(bid)
            self.studio.library.add_message("warroom", "assistant", text, bid)
            return text

        def done(text):
            self.war_state.setText("Ready.")
            self._war_append("Jarvis", text)
            if self.war_voice.active:
                self.war_voice.send_text(f"(System note: this was just shown to the author, summarize it aloud: "
                                         f"{text[:3000]})")

        run_async(work, done, lambda err: self.war_state.setText(f"{label} failed: {err}"))

    def _war_briefing(self) -> None:
        self._war_run("Getting you up to speed", lambda bid: self.studio.warroom.briefing(bid)["briefing"])

    def _war_gaps(self) -> None:
        def gaps(bid):
            found = self.studio.warroom.find_gaps(bid)
            if not found:
                return "I couldn't find anything undecided."
            return "Still undecided:\n" + "\n".join(
                f"{i}. {g['question']} ({g['why_it_matters']})\n   Options: " + " / ".join(g.get("options", []))
                for i, g in enumerate(found, 1))
        self._war_run("Looking for gaps", gaps)

    def _war_end(self) -> None:
        sid = self.studio.war_tools.war_session_id
        if sid is None or not self.studio.brain.ready():
            self.war_state.setText("No session to wrap up yet.")
            return
        if self.war_voice.active:
            self._war_toggle_talk()
        bid = self._war_book_id()
        started = self.studio.library.get_war_session(sid).started_at
        lines = [f"{m.role}: {m.text}" for m in self.studio.library.recent_messages("warroom", 200, book_id=bid)
                 if m.created_at >= started]
        self.studio.war_tools.war_session_id = None
        self.war_state.setText("Writing the session recap...")
        run_async(lambda: self.studio.warroom.recap(sid, "\n".join(lines)),
                  lambda s: (self.war_state.setText("Session saved."), self._war_show_recap()),
                  lambda err: self.war_state.setText(f"Recap failed: {err}"))

    def _war_refresh_props(self) -> None:
        if self._closed:
            return
        bid = self._war_book_id()
        keep = self.war_props.currentItem().data(Qt.ItemDataRole.UserRole) if self.war_props.currentItem() else None
        self.war_props.blockSignals(True)
        self.war_props.clear()
        if bid:
            for p in self.studio.library.list_proposals(bid, self.war_filter.currentData() or None):
                where = f" -> {p.target}" if p.target else ""
                item = QListWidgetItem(f"[{self.WAR_LABELS[p.status]}] {p.title}{where}")
                item.setData(Qt.ItemDataRole.UserRole, p.id)
                self.war_props.addItem(item)
                if p.id == keep:
                    self.war_props.setCurrentItem(item)
        self.war_props.blockSignals(False)
        self._war_show_prop()

    def _war_current(self):
        item = self.war_props.currentItem()
        return self.studio.library.get_proposal(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _war_show_prop(self, *_):
        p = self._war_current()
        if p is None:
            self.war_detail.setHtml("<i>Pick an idea to see it in full.</i>")
            return
        kind = {"bible": "Story bible", "outline": "Outline", "note": "Notebook"}[p.kind]
        self.war_detail.setHtml(
            f"<h3>{html.escape(p.title)}</h3><p><b>{self.WAR_LABELS[p.status]}</b> - {kind} "
            f"{html.escape(p.target)}</p><p>{html.escape(p.content).replace(chr(10), '<br>')}</p>"
            + (f"<p><i>Why: {html.escape(p.rationale)}</i></p>" if p.rationale else ""))

    def _war_decide(self, action: str) -> None:
        p = self._war_current()
        if p is None:
            return
        wr = self.studio.warroom
        try:
            if action == "edit":
                text, ok = QInputDialog.getMultiLineText(self, "Edit before accepting", p.title, p.content)
                if not ok or not text.strip():
                    return
                result = wr.accept(p.id, text)
            else:
                result = {"accept": wr.accept, "reject": wr.reject, "undo": wr.undo}[action](p.id)
        except JarvisError as exc:
            QMessageBox.information(self, "War Room", str(exc))
            return
        note = f"(I {'accepted' if result.status == 'accepted' else result.status} the idea #{p.id}: {p.title})"
        self.studio.library.add_message("warroom", "user", note, p.book_id)
        self._war_append("You", note)
        if self.war_voice.active:
            self.war_voice.send_text(f"(System note: {note[1:-1]})")
        self._war_refresh_props()

    def _war_show_recap(self) -> None:
        bid = self._war_book_id()
        last = next((s for s in self.studio.library.war_sessions(bid, 10) if s.ended_at), None) if bid else None
        if last is None:
            self.war_recap.setHtml("<i>No sessions yet. Press End session + recap when you finish.</i>")
            return

        def items(title, xs):
            return f"<b>{title}</b><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in xs) + "</ul>" if xs else ""
        self.war_recap.setHtml(f"<p>{html.escape(last.summary)}</p>" + items("Decided", last.decisions)
                               + items("Open questions", last.open_questions) + items("Next", last.next_steps))

    def _make_war_live_session(self, **callbacks) -> LiveSession:
        engine = self.studio.engine
        if engine is None:
            raise RuntimeError("Add your Gemini API key in Settings first")
        model = engine.live_model()
        if not model:
            raise RuntimeError("Your Gemini key has no live voice model available")
        bid = self._war_book_id()
        if not bid:
            raise RuntimeError("Pick a book first")
        self._war_session()
        book = self.studio.library.get_book(bid)
        system = (prompts.ASSISTANT + "\n\n" + WAR_ROOM_GUIDE + "\n\nYou are speaking out loud; keep it "
                  "conversational and short unless asked for detail.\nThe book on the table: '" + book.title + "'."
                  + self._voice_memory(("warroom",), bid, per_book=True))
        tools = self.studio.war_tools
        profile = engine.profile(model)
        return LiveSession(self.studio.client.live_url, self.studio.client.live_headers(), model, system,
                           tools.declarations(), lambda name, args: tools.call(name, args, source="voice"),
                           voice=self.studio.settings()["jarvis_voice"],
                           context_tokens=profile.context_window if profile else None, **callbacks)

    def _war_toggle_talk(self) -> None:
        if self.war_voice.active:
            self.war_voice.stop()
            self._war_save_lines()  # a turn cut off by stopping still belongs to this book, not the next turn
            if self._war_book_id():
                self.studio.memory.schedule("warroom", self._war_book_id(), force=True)
            self.war_talk.setText("Talk to Jarvis")
            if self.wake_box.isChecked():
                self.voice.enable_wake_word(True)
            return
        if self.voice.active:  # one microphone conversation at a time
            self.voice.stop()
            self.talk_btn.setText("Talk to Jarvis")
        self.voice.enable_wake_word(False)
        self.war_state.setText("Connecting...")
        try:
            self.war_voice.start()
            self.war_talk.setText("Stop talking")
        except Exception as exc:
            self.war_state.setText(f"Voice error: {exc}")
            if self.wake_box.isChecked():
                self.voice.enable_wake_word(True)

    def _on_war_state(self, state: str) -> None:
        self.war_state.setText(state.capitalize())
        if state in ("idle", "offline"):
            self.war_talk.setText("Talk to Jarvis")
            if self.war_voice.session is not None and state == "offline":
                self.war_voice.stop()

    def _on_war_transcript(self, role: str, text: str) -> None:
        self._hear_voice(role, text)
        if role != "turn":
            self._war_line[role] = self._war_line.get(role, "") + text
            return
        self._war_save_lines()

    def _war_save_lines(self) -> None:
        bid = self._war_book_id()
        for who, label, stored in (("user", "You", "user"), ("jarvis", "Jarvis", "assistant")):
            line = self._war_line.get(who, "").strip()
            if line:
                self._war_append(label, line)
                if bid:  # voice turns join the same War Room conversation the text chat reads
                    self.studio.library.add_message("warroom", stored, line, bid)
            self._war_line[who] = ""

    # ---- Publish ---------------------------------------------------------------------------
    def _publish_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QWidget()
        form_lay = QVBoxLayout(left)
        acct = QHBoxLayout()
        self.pub_account = QLabel()
        self.pub_client_btn = QPushButton("Load Google client file...")
        self.pub_client_btn.clicked.connect(self._pub_load_client)
        self.pub_connect_btn = QPushButton("Connect YouTube")
        self.pub_connect_btn.clicked.connect(self._pub_connect)
        acct.addWidget(self.pub_account, 1)
        acct.addWidget(self.pub_client_btn)
        acct.addWidget(self.pub_connect_btn)
        form_lay.addLayout(acct)
        form = QFormLayout()
        self.pub_book = QComboBox()
        self.pub_book.currentIndexChanged.connect(self._pub_book_changed)
        self.pub_chapters = QLineEdit()
        self.pub_chapters.setPlaceholderText("All written chapters (or e.g. 1-3, 5)")
        self.pub_title = QLineEdit()
        self.pub_title.setPlaceholderText("Book title")
        self.pub_desc = QPlainTextEdit()
        self.pub_desc.setMaximumHeight(110)
        self.pub_tags = QLineEdit()
        self.pub_tags.setPlaceholderText("audiobook, fantasy, ...")
        self.pub_privacy = QComboBox()
        for label, value in (("Private", "private"), ("Unlisted", "unlisted"), ("Public", "public")):
            self.pub_privacy.addItem(label, value)
        self.pub_schedule = QLineEdit()
        self.pub_schedule.setPlaceholderText("Optional, e.g. 2026-12-01T18:00:00Z (goes public then)")
        self.pub_per_chapter = QCheckBox("One video per chapter")
        self.pub_playlist = QCheckBox("Add to the book's playlist")
        self.pub_playlist.setChecked(True)
        self.pub_cover = QLineEdit()
        self.pub_cover.setPlaceholderText("Optional cover image (PNG/JPG)")
        for label, widget in (("Book", self.pub_book), ("Chapters", self.pub_chapters), ("Title", self.pub_title),
                              ("Description", self.pub_desc), ("Tags", self.pub_tags), ("Privacy", self.pub_privacy),
                              ("Schedule", self.pub_schedule), ("", self.pub_per_chapter), ("", self.pub_playlist),
                              ("Cover", self.pub_cover)):
            form.addRow(label, widget)
        form_lay.addLayout(form)
        self.pub_post_btn = QPushButton("Post to YouTube")
        self.pub_post_btn.setMinimumHeight(40)
        self.pub_post_btn.clicked.connect(self._pub_post)
        form_lay.addWidget(self.pub_post_btn)
        form_lay.addWidget(QLabel("<small>Facebook Pages, Instagram, TikTok and Snapchat are coming next. "
                                  "Videos are marked as AI-narrated, as YouTube requires.</small>"))
        form_lay.addStretch()
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.addWidget(QLabel("<b>Posts</b>"))
        self.pub_posts = QListWidget()
        rl.addWidget(self.pub_posts, 1)
        row = QHBoxLayout()
        for label, slot in (("Open link", self._pub_open), ("Retry", self._pub_retry)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        rl.addLayout(row)
        lay.addWidget(left, 3)
        lay.addWidget(right, 2)
        self._pub_refresh_account()
        return w

    def _pub_book_changed(self) -> None:
        self._pub_refresh_posts()

    def _pub_refresh_account(self) -> None:
        pub = self.studio.publisher
        yt = pub.connected().get("youtube")
        if yt:
            self.pub_account.setText(f"YouTube: <b>{html.escape(yt['account'])}</b>")
            self.pub_connect_btn.setText("Disconnect YouTube")
        else:
            self.pub_account.setText("YouTube: not connected")
            self.pub_connect_btn.setText("Connect YouTube")
        self.pub_connect_btn.setEnabled(True)

    def _pub_load_client(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Google OAuth client (Desktop app)", "", "JSON (*.json)")
        if not path:
            return
        try:
            self.studio.publisher.import_google_client(path)
        except JarvisError as exc:
            QMessageBox.warning(self, "Publish", str(exc))
        self._pub_refresh_account()

    def _pub_connect(self) -> None:
        pub = self.studio.publisher
        if pub.connected().get("youtube"):
            pub.disconnect("youtube")
            self._pub_refresh_account()
            return
        self.pub_connect_btn.setEnabled(False)
        self.pub_account.setText("Sign in to YouTube in the Edge window that opened, then close that window..."
                                 if pub.studio_mode() else "Finish signing in in your browser...")
        run_async(pub.connect_youtube, lambda name: self._pub_refresh_account(),
                  lambda err: (QMessageBox.warning(self, "YouTube", str(err)), self._pub_refresh_account()))

    @staticmethod
    def _parse_chapters(text: str) -> list[int]:
        out: list[int] = []
        for part in filter(None, (x.strip() for x in text.split(","))):
            lo, _, hi = part.partition("-")
            out += list(range(int(lo), int(hi or lo) + 1))
        return out

    def _pub_post(self) -> None:
        bid = self.pub_book.currentData()
        if not bid:
            return
        try:
            chapters = self._parse_chapters(self.pub_chapters.text())
        except ValueError:
            QMessageBox.warning(self, "Publish", "Chapters should look like 1-3, 5")
            return
        try:
            posts = self.studio.publisher.publish_youtube(
                bid, chapters or None, self.pub_title.text().strip(), self.pub_desc.toPlainText().strip(),
                tuple(t.strip() for t in self.pub_tags.text().split(",") if t.strip()), self.pub_privacy.currentData(),
                self.pub_schedule.text().strip(), self.pub_per_chapter.isChecked(), self.pub_playlist.isChecked(),
                self.pub_cover.text().strip())
        except JarvisError as exc:
            QMessageBox.warning(self, "Publish", str(exc))
            return
        self.statusBar().showMessage(f"Posting {len(posts)} video(s) to YouTube in the background", 8000)
        self._pub_refresh_posts()

    def _pub_refresh_posts(self) -> None:
        if self._closed or not hasattr(self, "pub_posts"):
            return
        pub = self.studio.publisher
        keep = self.pub_posts.currentRow()
        self.pub_posts.clear()
        for post in self.studio.library.list_posts(self.pub_book.currentData()):
            state = post.status + (f" {round(post.progress * 100)}%" if post.status == "uploading" else "")
            stale = " - chapter edited since" if post.status == "published" and pub.is_stale(post) else ""
            note = f"\n   {post.error}" if post.error else ""
            item = QListWidgetItem(f"{post.title} [{post.privacy}] - {state}{stale}\n   {post.url or ''}{note}")
            item.setData(Qt.ItemDataRole.UserRole, post.id)
            self.pub_posts.addItem(item)
        if 0 <= keep < self.pub_posts.count():
            self.pub_posts.setCurrentRow(keep)

    def _pub_selected(self):
        item = self.pub_posts.currentItem()
        return self.studio.library.get_post(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _pub_open(self) -> None:
        post = self._pub_selected()
        if post and post.url:
            import webbrowser
            webbrowser.open(post.url)

    def _pub_retry(self) -> None:
        post = self._pub_selected()
        if post is None:
            return
        try:
            self.studio.publisher.retry(post.id)
        except JarvisError as exc:
            QMessageBox.information(self, "Publish", str(exc))

    # ---- Library ----------------------------------------------------------------------------
    def _library_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        self.book_list = QListWidget()
        self.book_list.currentItemChanged.connect(lambda *_: self._show_book())
        new_btn = QPushButton("New book")
        new_btn.clicked.connect(self._new_book)
        left.addWidget(new_btn)
        left.addWidget(self.book_list, 1)
        self.storage_label = QLabel()
        self.storage_label.setWordWrap(True)
        left.addWidget(self.storage_label)
        lay.addLayout(left, 1)
        right = QVBoxLayout()
        self.book_info = QTextBrowser()
        right.addWidget(self.book_info, 1)
        row = QHBoxLayout()
        for label, slot in (("Write next chapter", lambda: self._write_next(1)),
                            ("Write next 3", lambda: self._write_next(3)),
                            ("Write to the end", lambda: self._write_next(0)),
                            ("Open in editor", self._open_in_editor), ("Listen", self._listen_selected)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        right.addLayout(row)
        row2 = QHBoxLayout()
        for fmt in ("docx", "epub", "markdown", "m4b", "mp3"):
            b = QPushButton(f"Export {fmt.upper()}")
            b.clicked.connect(lambda _, f=fmt: self._export(f))
            row2.addWidget(b)
        arch = QPushButton("Archive")
        arch.setObjectName("danger")
        arch.clicked.connect(self._archive)
        row2.addWidget(arch)
        right.addLayout(row2)
        lay.addLayout(right, 2)
        return w

    def selected_book_id(self) -> Optional[str]:
        item = self.book_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _game_news(self, text: str, call: dict) -> None:
        """A call came in at the game office: show it, and have Jarvis say it if he's on a voice call."""
        self.statusBar().showMessage(f"Game: {text}", 15000)
        ask = " Ask what they want to do." if call.get("kind") in ("offer", "buyer") else ""
        self._alarm_to_jarvis(f"(Game news for the author, tell them briefly in your own words.{ask}) {text}")

    def _insaneprime_to_jarvis(self, note: str) -> None:
        """The author told Jarvis something in a Tell Jarvis panel (a game's or his own): a voice call hears it,
        otherwise the chat does."""
        for bridge in (self.voice, self.war_voice):
            if bridge.active:
                bridge.send_text(note)
                return
        if not self.studio.brain.ready():
            self.statusBar().showMessage("Saved in the queue; Jarvis will see it when a brain is set up", 15000)
            return
        self._chat_submit(note, for_jarvis=True)  # Jarvis runs his queues even while Agent S has the chat

    def _alarm_to_jarvis(self, note: str) -> None:
        for bridge in (self.voice, self.war_voice):
            if bridge.active:
                bridge.send_text(note)

    def refresh_books(self) -> None:
        if self._closed:
            return
        if getattr(self, "planner_tab", None) is not None:
            self.planner_tab.refresh_books()
        current = self.selected_book_id()
        books = self.studio.library.list_books()
        for combo in (getattr(self, "write_book", None), getattr(self, "listen_book", None),
                      getattr(self, "war_book", None), getattr(self, "pub_book", None)):
            if combo is None:
                continue
            keep = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for b in books:
                combo.addItem(b.title, b.id)
            idx = combo.findData(keep)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.blockSignals(False)
        self._war_book_changed()
        self.book_list.blockSignals(True)
        self.book_list.clear()
        for b in books:
            stats = self.studio.library.book_stats(b.id)
            item = QListWidgetItem(f"{b.title}\n   {b.genre} - {stats.get('words', 0):,} words - {b.status}")
            item.setData(Qt.ItemDataRole.UserRole, b.id)
            self.book_list.addItem(item)
            if b.id == current:
                self.book_list.setCurrentItem(item)
        self.book_list.blockSignals(False)
        if self.book_list.currentItem() is None and self.book_list.count():
            self.book_list.setCurrentRow(0)
        self._show_book()
        try:
            self.storage_label.setText(self.studio.capacity.report().describe())
        except Exception:
            pass

    def _show_book(self) -> None:
        book_id = self.selected_book_id()
        if not book_id:
            self.book_info.setHtml("<h2>No books yet</h2><p>Click <b>New book</b>, or tell Jarvis your idea.</p>")
            return
        b = self.studio.library.get_book(book_id)
        self.studio.tools.current_book_id = b.id
        digest = self.studio.library.chapter_digest(b.id)
        planned = self.studio.writer.planned_chapters(b.id)
        rows = "".join(f"<tr><td>{c['number']}</td><td>{html.escape(c['title'])}</td><td>{c['status']}</td>"
                       f"<td align='right'>{c['word_count']:,}</td></tr>" for c in digest[:BOOK_ROWS])
        if len(digest) > BOOK_ROWS:
            rows += f"<tr><td></td><td colspan=3><i>...and {len(digest) - BOOK_ROWS:,} more outlined chapters</i></td></tr>"
        if planned > len(digest):
            rows += (f"<tr><td></td><td colspan=3><i>{planned - len(digest):,} more chapters planned; they are "
                     f"outlined as the writing reaches them</i></td></tr>")
        chars = ", ".join(html.escape(e.name) for e in self.studio.library.list_bible(b.id, "character")[:12])
        self.book_info.setHtml(
            f"<h2>{html.escape(b.title)}</h2><p><i>{html.escape(b.logline or b.premise)}</i></p>"
            f"<p>{html.escape(b.genre)} - {html.escape(b.pov)}, {html.escape(b.tense)} tense - target "
            f"{b.target_words:,} words</p><p><b>Characters:</b> {chars or '-'}</p>"
            f"<table width='100%' cellspacing=4><tr><th>#</th><th>Chapter</th><th>Status</th><th>Words</th></tr>"
            f"{rows}</table>")

    def _new_book(self) -> None:
        dlg = NewBookDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.idea.toPlainText().strip():
            return
        result = self.studio.tools.run("create_book", {"idea": dlg.idea.toPlainText().strip(),
                                                        "title": dlg.title.text().strip(),
                                                        "genre": dlg.genre.currentData() or "",
                                                        "chapters": dlg.chapters.value()})
        self._report(result)

    def _write_next(self, count: int) -> None:
        book_id = self.selected_book_id()
        if book_id:
            self._report(self.studio.tools.run("write_chapters", {"book": book_id, "count": count}))

    def _open_in_editor(self) -> None:
        book_id = self.selected_book_id()
        if book_id:
            self.write_book.setCurrentIndex(self.write_book.findData(book_id))
            self.tabs.setCurrentIndex(3)

    def _export(self, fmt: str) -> None:
        book_id = self.selected_book_id()
        if not book_id:
            return
        try:
            result = self.studio.export(book_id, fmt)
        except Exception as exc:
            result = {"error": str(exc)}
        if result.get("saved"):
            QMessageBox.information(self, "Exported", f"Saved to:\n{result['saved']}")
            if sys.platform == "win32":
                os.startfile(os.path.dirname(result["saved"]))  # type: ignore[attr-defined]
        else:
            self._report(result)

    def _archive(self) -> None:
        book_id = self.selected_book_id()
        if book_id and QMessageBox.question(self, "Archive", "Hide this book from the library? (Nothing is "
                                            "deleted; its files stay in OneDrive.)") == QMessageBox.StandardButton.Yes:
            self.studio.library.update_book(book_id, status="archived")

    def _report(self, result: dict) -> None:
        if result.get("error"):
            QMessageBox.warning(self, "Jarvis", result["error"])
        elif result.get("started"):
            self.statusBar().showMessage("Started in the background - you can keep working.", 5000)

    # ---- Write --------------------------------------------------------------------------------
    def _write_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        self.write_book = QComboBox()
        self.write_book.currentIndexChanged.connect(lambda *_: self._load_chapters())
        self.chapter_list = QListWidget()
        self.chapter_list.currentItemChanged.connect(lambda *_: self._load_chapter())
        add = QPushButton("Add chapter")
        add.clicked.connect(self._add_chapter)
        ll.addWidget(self.write_book)
        ll.addWidget(self.chapter_list, 1)
        ll.addWidget(add)
        split.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        self.outline_edit = QPlainTextEdit()
        self.outline_edit.setMaximumHeight(90)
        self.outline_edit.setPlaceholderText("Chapter outline")
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("editor")
        self.editor.textChanged.connect(self._editor_changed)
        self.outline_edit.textChanged.connect(self._editor_changed)
        self.editor_status = QLabel()
        rl.addWidget(self.outline_edit)
        rl.addWidget(self.editor, 1)
        row = QHBoxLayout()
        for label, slot in (("AI: write this chapter", self._ai_write), ("AI: revise...", self._ai_revise),
                            ("Accept chapter", self._accept), ("History", self._history),
                            ("Read it to me", self._listen_chapter)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        rl.addLayout(row)
        rl.addWidget(self.editor_status)
        split.addWidget(right)
        split.setSizes([280, 1000])
        lay.addWidget(split)
        return w

    def _load_chapters(self) -> None:
        if self._closed:
            return
        self._save_editor()
        book_id = self.write_book.currentData()
        keep = self.current_chapter_id
        self.chapter_list.blockSignals(True)
        self.chapter_list.clear()
        if book_id:
            for c in self.studio.library.list_chapters(book_id):
                item = QListWidgetItem(f"{c.number}. {c.title or 'Untitled'}  [{c.status}, {c.word_count:,}]")
                item.setData(Qt.ItemDataRole.UserRole, c.id)
                self.chapter_list.addItem(item)
                if c.id == keep:
                    self.chapter_list.setCurrentItem(item)
        self.chapter_list.blockSignals(False)
        if self.chapter_list.currentItem() is None and self.chapter_list.count():
            self.chapter_list.setCurrentRow(0)
        self._load_chapter()

    def _load_chapter(self) -> None:
        item = self.chapter_list.currentItem()
        new_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if new_id != self.current_chapter_id:
            self._save_editor()
        self.current_chapter_id = new_id
        self._loading_editor = True
        if new_id:
            ch = self.studio.library.get_chapter_by_id(new_id)
            if self.editor.toPlainText() != ch.text:
                self.editor.setPlainText(ch.text)
            if self.outline_edit.toPlainText() != ch.outline:
                self.outline_edit.setPlainText(ch.outline)
            self.editor_status.setText(f"{ch.heading} - {ch.word_count:,} / ~{ch.target_words:,} words - {ch.status}")
        else:
            self.editor.clear()
            self.outline_edit.clear()
        self._loading_editor = False

    def _editor_changed(self) -> None:
        if not self._loading_editor and self.current_chapter_id:
            self.editor_status.setText(f"{word_count(self.editor.toPlainText()):,} words - editing...")
            self._autosave.start()

    def _save_editor(self) -> None:
        if not self.current_chapter_id or self._loading_editor:
            return
        self._autosave.stop()
        ch = self.studio.library.get_chapter_by_id(self.current_chapter_id)
        text, outline = self.editor.toPlainText(), self.outline_edit.toPlainText()
        if outline != ch.outline:
            self.studio.library.update_chapter(ch.id, outline=outline)
        if text != ch.text:
            self.studio.library.save_chapter_text(ch.id, text, source="user")
            self.editor_status.setText(f"Saved - {word_count(text):,} words")

    def _chapter(self):
        self._save_editor()
        return self.studio.library.get_chapter_by_id(self.current_chapter_id) if self.current_chapter_id else None

    def _add_chapter(self) -> None:
        book_id = self.write_book.currentData()
        if book_id:
            title, ok = QInputDialog.getText(self, "Add chapter", "Chapter title")
            if ok:
                self.studio.tools.run("change_outline", {"book": book_id, "chapter": 0, "title": title})

    def _ai_write(self) -> None:
        ch = self._chapter()
        if not ch:
            return
        if ch.text.strip() and QMessageBox.question(self, "Rewrite", "Replace this chapter with a new AI draft? "
                                                    "(The current text stays in History.)") != QMessageBox.StandardButton.Yes:
            return
        guide, _ = QInputDialog.getText(self, "Write chapter", "Any direction for this chapter? (optional)")
        job = self.studio.jobs.submit("write", f"Writing {ch.heading}", lambda p, c: self.studio.writer.write_chapter(
            ch.book_id, ch.number, guide, progress=p, cancel=c).number, book_id=ch.book_id)
        self.statusBar().showMessage(f"Writing {ch.heading} in the background (job {job.id})", 5000)

    def _ai_revise(self) -> None:
        ch = self._chapter()
        if not ch:
            return
        notes, ok = QInputDialog.getMultiLineText(self, "Revise", "What should change? (e.g. more tension, "
                                                  "cut the flashback, write it my way: ...)")
        if ok and notes.strip():
            self._report(self.studio.tools.run("rewrite_chapter", {"book": ch.book_id, "chapter": ch.number,
                                                                    "instructions": notes}))

    def _accept(self) -> None:
        ch = self._chapter()
        if ch and ch.text.strip():
            self.studio.jobs.submit("accept", f"Updating the story bible from {ch.heading}",
                                    lambda p, c: self.studio.writer.accept_chapter(ch.book_id, ch.number).number,
                                    book_id=ch.book_id)

    def _history(self) -> None:
        ch = self._chapter()
        if not ch:
            return
        revs = self.studio.library.revisions(ch.id)
        if not revs:
            QMessageBox.information(self, "History", "No earlier versions yet.")
            return
        import time as _t
        labels = [f"{_t.strftime('%b %d %H:%M', _t.localtime(r.created_at))} - {r.source} - {r.word_count:,} words"
                  for r in revs]
        choice, ok = QInputDialog.getItem(self, "Restore a version", "Versions (newest first):", labels, 0, False)
        if ok:
            rev = revs[labels.index(choice)]
            self.studio.library.restore_revision(rev.id)
            self.current_chapter_id = None
            self._load_chapters()

    # ---- Listen ---------------------------------------------------------------------------------
    def _listen_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.listen_book = QComboBox()
        lay.addWidget(self.listen_book)
        self.now_playing = QLabel("Pick a book and press Play. Unfinished books play everything written so far.")
        self.now_playing.setWordWrap(True)
        self.now_playing.setFont(QFont("Georgia", 15))
        lay.addWidget(self.now_playing)
        self.listen_progress = QProgressBar()
        lay.addWidget(self.listen_progress)
        row = QHBoxLayout()
        for label, slot in (("<< Chapter", lambda: self.player.jump_chapter(-1)), ("< Back", lambda: self.player.skip(-1)),
                            ("Play", self._play), ("Pause", self.player.pause), ("Next >", lambda: self.player.skip(1)),
                            ("Chapter >>", lambda: self.player.jump_chapter(1))):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Speed"))
        self.slower_btn = QPushButton("Slower")
        self.slower_btn.clicked.connect(lambda: self._step_speed(-1))
        row2.addWidget(self.slower_btn)
        self.speed = QComboBox()
        for rate in SPEEDS:
            self.speed.addItem(f"{rate:g}x", rate)
        current = float(self.studio.settings()["narration_speed"])
        if self.speed.findData(current) < 0:
            self.speed.addItem(f"{current:g}x", current)
        self.speed.setCurrentIndex(self.speed.findData(current))
        self.speed.currentIndexChanged.connect(self._speed_changed)
        row2.addWidget(self.speed)
        self.faster_btn = QPushButton("Faster")
        self.faster_btn.clicked.connect(lambda: self._step_speed(1))
        row2.addWidget(self.faster_btn)
        row2.addWidget(QLabel("Volume"))
        vol = QSlider(Qt.Orientation.Horizontal)
        vol.setRange(0, 100)
        vol.setValue(80)
        vol.valueChanged.connect(lambda v: self.player.set_volume(v / 100))
        self.player.set_volume(0.8)
        row2.addWidget(vol, 1)
        lay.addLayout(row2)
        trow = QHBoxLayout()
        trow.addWidget(QLabel("Read \u201csaid Tom\u201d up to"))
        self.tag_limit = QSpinBox()
        self.tag_limit.setRange(0, 99)
        self.tag_limit.setValue(int(self.studio.settings()["dialogue_tags"]))
        self.tag_limit.setSpecialValueText("never")
        self.tag_limit.valueChanged.connect(lambda v: self.studio.set_setting("dialogue_tags", str(v)))
        trow.addWidget(self.tag_limit)
        trow.addWidget(QLabel("times per character per chapter, then let the voices show who is talking"), 1)
        lay.addLayout(trow)
        vrow = QHBoxLayout()
        vrow.addWidget(QLabel("<b>Voices</b> (the narrator reads the story, each character speaks their own lines)"), 1)
        self.cast_button = QPushButton("Find characters and give them voices")
        self.cast_button.clicked.connect(self._cast_voices)
        vrow.addWidget(self.cast_button)
        lay.addLayout(vrow)
        self.cast_table = QTableWidget(0, 4)
        self.cast_table.setHorizontalHeaderLabels(["Character", "Who", "Voice", "Backup voice"])
        self.cast_table.horizontalHeader().setStretchLastSection(True)
        self.cast_table.verticalHeader().setVisible(False)
        self.cast_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.cast_table, 1)
        self.listen_book.currentIndexChanged.connect(lambda _i: self._refresh_cast())
        self.player.position_changed.connect(self._on_play_position)
        self.player.state_changed.connect(lambda s: self.statusBar().showMessage(f"Audiobook: {s}", 4000))
        self.player.error.connect(self._on_player_error)
        return w

    WHO_CHOICES = (("Man", "male", "adult"), ("Woman", "female", "adult"), ("Boy", "male", "child"),
                   ("Girl", "female", "child"), ("Teen boy", "male", "teen"), ("Teen girl", "female", "teen"),
                   ("Older man", "male", "elder"), ("Older woman", "female", "elder"))

    def _refresh_cast(self) -> None:
        if self._closed:  # a late refresh (e.g. the 200 ms one after a cast change) must not touch closed storage
            return
        book_id = self.listen_book.currentData()
        self.cast_table.setRowCount(0)
        if not book_id or getattr(self.studio, "director", None) is None:
            return
        try:
            cast = self.studio.director.cast(book_id)
        except JarvisError as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self.cast_table.setRowCount(len(cast))
        for row, m in enumerate(cast):
            name_item = QTableWidgetItem(m["name"] + (" (your pick)" if m["locked"] else ""))
            name_item.setData(Qt.ItemDataRole.UserRole, m["name"])
            self.cast_table.setItem(row, 0, name_item)
            if m["name"] == NARRATOR:
                self.cast_table.setItem(row, 1, QTableWidgetItem("Narrator"))
            else:
                who_box = QComboBox()
                for label, gender, age in self.WHO_CHOICES:
                    who_box.addItem(label, (gender, age))
                current = who(m["gender"], m["age"])
                if who_box.findText(current) < 0:
                    who_box.addItem(current, (m["gender"], m["age"]))
                who_box.setCurrentText(current)
                who_box.currentIndexChanged.connect(
                    lambda _i, box=who_box, name=m["name"]: self._set_voice(name, gender=box.currentData()[0],
                                                                         age=box.currentData()[1]))
                self.cast_table.setCellWidget(row, 1, who_box)
            voice_box = QComboBox()
            for v in GEMINI_CATALOG:
                voice_box.addItem(describe_voice(v), v)
            voice_box.setCurrentIndex(max(0, voice_box.findData(m["voice"])))
            voice_box.currentIndexChanged.connect(
                lambda _i, box=voice_box, name=m["name"]: self._set_voice(name, voice=box.currentData()))
            self.cast_table.setCellWidget(row, 2, voice_box)
            self.cast_table.setItem(row, 3, QTableWidgetItem(m["edge_voice"].replace("Neural", "")))
        self.cast_table.resizeColumnsToContents()

    def _set_voice(self, name: str, **change) -> None:
        book_id = self.listen_book.currentData()
        if not book_id:
            return
        book = self.studio.library.get_book(book_id)
        result = self.studio.tools.run("set_voice", {"book": book.title, "character": name, **change})
        if "error" in result:
            self.statusBar().showMessage(result["error"], 6000)
            return
        self._update_cast_row(book_id, name)

    def _update_cast_row(self, book_id, name: str) -> None:
        if self._closed:
            return
        # Updated in place: rebuilding the table from a combo box's own signal deletes that box mid-signal, which
        # crashes Qt on Windows.
        member = self.studio.library.get_cast_member(book_id, name)
        if member is None:
            return
        for row in range(self.cast_table.rowCount()):
            item = self.cast_table.item(row, 0)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != name:
                continue
            item.setText(name + (" (your pick)" if member["locked"] else ""))
            for col, key in ((1, None), (2, "voice")):
                box = self.cast_table.cellWidget(row, col)
                if not isinstance(box, QComboBox):
                    continue
                want = (member["gender"], member["age"]) if key is None else member[key]
                at = box.findData(want)
                if at >= 0 and at != box.currentIndex():
                    box.blockSignals(True)
                    box.setCurrentIndex(at)
                    box.blockSignals(False)
            self.cast_table.setItem(row, 3, QTableWidgetItem(member["edge_voice"].replace("Neural", "")))
            return

    def _cast_voices(self) -> None:
        book_id = self.listen_book.currentData()
        if not book_id:
            return
        title = self.studio.library.get_book(book_id).title
        self.cast_button.setEnabled(False)
        self.studio.jobs.submit("cast", f"Giving the characters of {title} their voices",
                                lambda p, c: self.studio.tools.run("cast_voices", {"book": title}), book_id=book_id)

    def _step_speed(self, steps: int) -> None:
        rate = step_speed(self.speed.currentData(), steps)
        if self.speed.findData(rate) < 0:
            self.speed.addItem(f"{rate:g}x", rate)
        self.speed.setCurrentIndex(self.speed.findData(rate))

    def _speed_changed(self) -> None:
        rate = self.speed.currentData()
        self.player.set_speed(rate)
        self.studio.set_setting("narration_speed", str(rate))

    def _play(self) -> None:
        book_id = self.listen_book.currentData()
        if not book_id:
            return
        if self.player.book_id != book_id:
            self.player.load(book_id)
        else:
            self.player.refresh()
        self.player.set_speed(self.speed.currentData())
        self.player.play()

    def _on_play_position(self, chapter: int, index: int, total: int) -> None:
        book = self.studio.library.get_book(self.player.book_id)
        ch = self.studio.library.get_chapter(book.id, chapter)
        self.now_playing.setText(f"{book.title}\n{ch.heading}")
        self.listen_progress.setRange(0, max(1, total))
        self.listen_progress.setValue(index + 1)

    def _listen_selected(self) -> None:
        book_id = self.selected_book_id()
        if book_id:
            self.listen_book.setCurrentIndex(self.listen_book.findData(book_id))
            self.tabs.setCurrentIndex(4)
            self._play()

    def _listen_chapter(self) -> None:
        ch = self._chapter()
        if ch:
            self.listen_book.setCurrentIndex(self.listen_book.findData(ch.book_id))
            self.tabs.setCurrentIndex(4)
            self.player.load(ch.book_id, ch.number)
            self.player.play()

    def _audio_tool(self, action: str, args: dict) -> dict:
        """Called by Jarvis tools from a worker thread: runs on the UI thread and reports what really happened."""
        return self._on_ui(lambda: self._audio_do(action, args))

    def _audio_do(self, action: str, args: dict) -> dict:
        if action == "recast":
            return {"ok": True, "recording_ahead": self.player.record_ahead(args["book_id"])}
        if action == "preview":
            self.player.play_file(args["path"])
            return {"ok": True, "playing_sample": True, "note": "The audiobook is paused while the sample plays; "
                    "play_audiobook carries on from the same spot."}
        if action != "play":
            self.player.pause()
            return {"ok": True, "action": action}
        i = self.listen_book.findData(args["book_id"])
        if i >= 0:
            self.listen_book.setCurrentIndex(i)
        if not self.player.load(args["book_id"], args.get("chapter") or 0):
            return {"ok": False, "playing": False,
                    "error": "This book has no written chapters yet, so there is nothing to read aloud."}
        self.player.set_speed(self.speed.currentData())
        self.player.play()
        seg = self.player.segments[self.player.index]
        result = {"ok": True, "chapter": seg.chapter_number}
        if args.get("chapter") and seg.chapter_number != int(args["chapter"]):
            result["note"] = f"Chapter {args['chapter']} isn't written yet, so it starts at chapter {seg.chapter_number}."
        if self.player._waiting:
            result.update(playing=False, recording=True, say="The first passage is being recorded; it starts in "
                          "a few seconds. If it can't be recorded you'll get a system note.")
        else:
            result["playing"] = True
        return result

    def _on_player_error(self, message: str) -> None:
        self.now_playing.setText(message)
        for bridge in (self.voice, self.war_voice):
            if bridge.active:
                bridge.send_text(f"(System note: the audiobook stopped, it is not playing: {message} "
                                 f"Tell the author briefly and truthfully.)")

    # ---- Settings ---------------------------------------------------------------------------------
    def _settings_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Gemini API key (saved encrypted on this laptop)")
        save_key = QPushButton("Save key")
        save_key.clicked.connect(self._save_key)
        krow = QHBoxLayout()
        krow.addWidget(self.key_edit, 1)
        krow.addWidget(save_key)
        form.addRow("Gemini key", krow)
        self.groq_edit = QLineEdit()
        self.groq_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.groq_edit.setPlaceholderText("Groq API key, free at console.groq.com (saved encrypted on this laptop)")
        save_groq = QPushButton("Save key")
        save_groq.clicked.connect(self._save_groq_key)
        grow = QHBoxLayout()
        grow.addWidget(self.groq_edit, 1)
        grow.addWidget(save_groq)
        form.addRow("Groq key (free backup)", grow)
        self.ergo_edit = QLineEdit()
        self.ergo_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.ergo_edit.setPlaceholderText("Amazon Bedrock API key for Ergo 1.0 (paid; saved encrypted on this laptop)")
        save_ergo = QPushButton("Save key")
        save_ergo.clicked.connect(self._save_ergo_key)
        ergo_row = QHBoxLayout()
        ergo_row.addWidget(self.ergo_edit, 1)
        ergo_row.addWidget(save_ergo)
        form.addRow("Ergo 1.0 key (Amazon)", ergo_row)
        self.extra_service = QComboBox()
        for pid, info in PROVIDERS.items():
            self.extra_service.addItem(info["label"], pid)
        self.extra_key = QLineEdit()
        self.extra_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.extra_key.setPlaceholderText("API key (saved encrypted on this laptop, never shown again)")
        self.extra_account = QLineEdit()
        self.extra_account.setPlaceholderText("account (keys on one account share its limit)")
        add_extra = QPushButton("Add key")
        add_extra.clicked.connect(self._add_extra_key)
        erow = QHBoxLayout()
        for wid, stretch in ((self.extra_service, 0), (self.extra_key, 2), (self.extra_account, 1), (add_extra, 0)):
            erow.addWidget(wid, stretch)
        form.addRow("Extra brains (automatic key switcher)", erow)
        self.extra_list = QListWidget()
        self.extra_list.setMaximumHeight(110)
        remove_extra = QPushButton("Remove selected key")
        remove_extra.clicked.connect(self._remove_extra_key)
        xrow = QVBoxLayout()
        xrow.addWidget(self.extra_list)
        xrow.addWidget(remove_extra)
        form.addRow("Saved extra keys", xrow)
        self.telegram_edit = QLineEdit()
        self.telegram_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.telegram_edit.setPlaceholderText("Bot key from @BotFather in Telegram (saved encrypted on this laptop)")
        save_telegram = QPushButton("Save key")
        save_telegram.clicked.connect(self._save_telegram_key)
        trow = QHBoxLayout()
        trow.addWidget(self.telegram_edit, 1)
        trow.addWidget(save_telegram)
        form.addRow("Telegram bot", trow)
        self.telegram_state = QLabel()
        self.telegram_state.setWordWrap(True)
        self.telegram_state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", self.telegram_state)
        self.phone_state = QLabel()
        self.phone_state.setWordWrap(True)
        self.phone_state.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.phone_state.setOpenExternalLinks(True)
        form.addRow("Phone app", self.phone_state)
        self.api_name_edit = QLineEdit()
        self.api_name_edit.setPlaceholderText("name, e.g. openweather")
        self.api_value_edit = QLineEdit()
        self.api_value_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_value_edit.setPlaceholderText("the key (saved encrypted; Jarvis never sees it)")
        save_api = QPushButton("Save API key")
        save_api.clicked.connect(self._save_api_key)
        remove_api = QPushButton("Remove")
        remove_api.clicked.connect(self._remove_api_key)
        arow = QHBoxLayout()
        arow.addWidget(self.api_name_edit)
        arow.addWidget(self.api_value_edit, 1)
        arow.addWidget(save_api)
        arow.addWidget(remove_api)
        self.api_keys_label = QLabel()
        self.api_keys_label.setWordWrap(True)
        acol = QVBoxLayout()
        acol.addLayout(arow)
        acol.addWidget(self.api_keys_label)
        form.addRow("API keys", acol)
        self._refresh_api_keys()
        s = self.studio.settings()
        self.author_edit = QLineEdit(s["author"])
        self.author_edit.editingFinished.connect(lambda: self.studio.set_setting("author", self.author_edit.text()))
        form.addRow("Author name", self.author_edit)
        self.narrator_voice = QComboBox()
        self.narrator_voice.addItems(GEMINI_VOICES)
        self.narrator_voice.setCurrentText(s["voice"])
        self.narrator_voice.currentTextChanged.connect(lambda v: self.studio.set_setting("voice", v))
        form.addRow("Audiobook narrator", self.narrator_voice)
        self.edge_voice = QComboBox()
        self.edge_voice.addItems(EDGE_VOICES)
        self.edge_voice.setCurrentText(s["edge_voice"])
        self.edge_voice.currentTextChanged.connect(lambda v: self.studio.set_setting("edge_voice", v))
        form.addRow("Backup narrator (when Gemini speech quota is used up)", self.edge_voice)
        self.jarvis_voice = QComboBox()
        self.jarvis_voice.addItems(GEMINI_VOICES)
        self.jarvis_voice.setCurrentText(s["jarvis_voice"])
        self.jarvis_voice.currentTextChanged.connect(lambda v: self.studio.set_setting("jarvis_voice", v))
        form.addRow("Jarvis voice", self.jarvis_voice)
        lay.addLayout(form)
        lay.addWidget(QLabel(f"<b>Jarvis's brain</b> (Gemini online, Groq's free plan online, or {LABEL} running on "
                             f"this computer)"))
        brow = QHBoxLayout()
        self.brain_choice = QComboBox()
        self.brain_choice.addItem("Gemini (online, best writing)", "gemini")
        self.brain_choice.addItem("Groq (online, free, about 1,000 requests a day)", "groq")
        self.brain_choice.addItem("Amazon Ergo 1.0 (online, paid per use)", "ergo")
        self.brain_choice.addItem(f"{LABEL} (this computer, works offline)", "local")
        self.brain_choice.setCurrentIndex(max(0, self.brain_choice.findData(s["brain"])))
        self.brain_choice.currentIndexChanged.connect(
            lambda _: (self.studio.set_setting("brain", self.brain_choice.currentData()), self._refresh_brain()))
        self.brain_auto = QCheckBox("Switch automatically when one isn't working")
        self.brain_auto.setChecked(s["brain_auto"] == "1")
        self.brain_auto.toggled.connect(
            lambda on: (self.studio.set_setting("brain_auto", "1" if on else "0"), self._refresh_brain()))
        self.brain_download = QPushButton(f"Download {LABEL}")
        self.brain_download.clicked.connect(self._download_local)
        brow.addWidget(self.brain_choice)
        brow.addWidget(self.brain_auto)
        brow.addWidget(self.brain_download)
        lay.addLayout(brow)
        self.brain_state = QLabel()
        self.brain_state.setWordWrap(True)
        lay.addWidget(self.brain_state)
        self.full_control = QCheckBox("Full control: Jarvis changes files, runs commands, downloads and uses "
                                      "the mouse and keyboard without asking yes or no first")
        self.full_control.setToolTip("Commands that could wipe a drive or break Windows, and password and key "
                                     "files, stay blocked. Replacing the app's own code still asks.")
        self.full_control.setChecked(s["full_control"] == "1")
        self.full_control.toggled.connect(lambda on: self.studio.set_setting("full_control", "1" if on else "0"))
        lay.addWidget(self.full_control)
        self.terminal_watchdog = QCheckBox("Hide terminal windows that keep popping up and closing")
        self.terminal_watchdog.setToolTip("Jarvis watches for short-lived background consoles (for example git or "
                                          "PowerShell probes) and hides only those windows. It never stops the "
                                          "program and never hides a terminal you opened or Windows Terminal.")
        self.terminal_watchdog.setChecked(s["terminal_watchdog"] == "1")
        self.terminal_watchdog.toggled.connect(self._toggle_terminal_watchdog)
        lay.addWidget(self.terminal_watchdog)
        self.terminal_watchdog_state = QLabel("")
        self.terminal_watchdog_state.setWordWrap(True)
        lay.addWidget(self.terminal_watchdog_state)
        lay.addWidget(QLabel("<b>Adaptive Gemini engine</b>"))
        self.engine_view = QTextBrowser()
        lay.addWidget(self.engine_view, 1)
        row = QHBoxLayout()
        self.adaptive_box = QCheckBox("Automatic tuning")
        self.adaptive_box.setChecked(True)
        self.adaptive_box.toggled.connect(self._toggle_adaptive)
        rb = QPushButton("Roll back last change")
        rb.clicked.connect(self._rollback)
        ref = QPushButton("Refresh")
        ref.clicked.connect(self._refresh_settings)
        row.addWidget(self.adaptive_box)
        row.addWidget(rb)
        row.addWidget(ref)
        lay.addLayout(row)
        lay.addWidget(QLabel("<b>What Jarvis asked to do</b> (changes wait for your yes)"))
        self.perm_list = QListWidget()
        self.perm_list.setMaximumHeight(160)
        lay.addWidget(self.perm_list)
        forget = QPushButton("Ask me again for everything")
        forget.setToolTip("Clears every 'Don't ask again this session' choice")
        forget.clicked.connect(self.studio.gate.forget_allowances)
        lay.addWidget(forget)
        self._refresh_permissions()
        lay.addWidget(QLabel("<b>What Jarvis remembers</b> (long-term memory from Chat, voice and the War Room; "
                             "it stays on this laptop)"))
        self.memory_box = QCheckBox("Learn from our conversations")
        self.memory_box.setChecked(s["memory"] == "1")
        self.memory_box.toggled.connect(lambda on: self.studio.set_setting("memory", "1" if on else "0"))
        lay.addWidget(self.memory_box)
        self.memory_list = QListWidget()
        self.memory_list.setMaximumHeight(160)
        lay.addWidget(self.memory_list)
        mrow = QHBoxLayout()
        self.memory_buttons = {}
        for label, fn in (("Add...", self._memory_add), ("Edit...", self._memory_edit),
                          ("Pin / unpin", self._memory_pin), ("Forget", self._memory_forget),
                          ("Reflect now", self._memory_reflect), ("Refresh", self._refresh_memories)):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, f=fn: f())
            mrow.addWidget(b)
            self.memory_buttons[label] = b
        lay.addLayout(mrow)
        self.memory_detail = QLabel("Pick a memory to see why Jarvis believes it.")
        self.memory_detail.setWordWrap(True)
        self.memory_list.currentItemChanged.connect(lambda *_: self._show_memory_detail())
        lay.addWidget(self.memory_detail)
        lay.addWidget(QLabel("Retired memories (merged, out of date or faded; nothing is lost):"))
        self.memory_archive = QListWidget()
        self.memory_archive.setMaximumHeight(100)
        lay.addWidget(self.memory_archive)
        back = QPushButton("Bring back")
        back.clicked.connect(lambda: self._memory_bring_back())
        self.memory_buttons["Bring back"] = back
        lay.addWidget(back)
        lay.addWidget(QLabel("What Jarvis learned lately:"))
        self.learning_log_list = QListWidget()
        self.learning_log_list.setMaximumHeight(100)
        lay.addWidget(self.learning_log_list)
        self._refresh_memories()
        lay.addWidget(QLabel("<b>App upgrades</b> (ask Jarvis, e.g. \"add a word-count goal\"; each is built "
                             "and tested on a copy first)"))
        self.upgrade_list = QListWidget()
        self.upgrade_list.setMaximumHeight(120)
        lay.addWidget(self.upgrade_list)
        urow = QHBoxLayout()
        for label, fn in (("Show changes", self._upgrade_show), ("Install", self._upgrade_install),
                          ("Undo last upgrade", self._upgrade_undo)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            urow.addWidget(b)
        urow.addStretch(1)
        lay.addLayout(urow)
        self._refresh_upgrades()
        return w

    def _refresh_upgrades(self) -> None:
        self.upgrade_list.clear()
        for u in self.studio.library.list_upgrades(20):
            item = QListWidgetItem(f"[{u['status']}] {describe_upgrade(u)}")
            item.setData(Qt.ItemDataRole.UserRole, u["id"])
            self.upgrade_list.addItem(item)

    def _selected_upgrade(self) -> Optional[dict]:
        item = self.upgrade_list.currentItem()
        return self.studio.library.get_upgrade(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _upgrade_show(self) -> None:
        up = self._selected_upgrade()
        if up is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle(f"Upgrade #{up['id']}")
        box.setText(f"You asked: {up['request']}\n\n{up['summary']}\n\nStatus: {up['status']}")
        box.setDetailedText(up["diff"] + "\n\n--- tests ---\n" + up["test_output"][-3000:])
        box.exec()

    def _upgrade_install(self) -> None:
        up = self._selected_upgrade()
        if up is None or QMessageBox.question(self, "Install upgrade",
                                              f"Install upgrade {describe_upgrade(up)}? The app restarts.") \
                != QMessageBox.StandardButton.Yes:
            return
        self._report(self.studio.tools.run("install_upgrade", {"upgrade_id": up["id"]}))
        self._refresh_upgrades()

    def _upgrade_undo(self) -> None:
        if QMessageBox.question(self, "Undo upgrade", "Put the app back the way it was before the last upgrade? "
                                "The app restarts.") != QMessageBox.StandardButton.Yes:
            return
        self._report(self.studio.tools.run("undo_upgrade", {}))
        self._refresh_upgrades()

    def _refresh_api_keys(self) -> None:
        names = self.studio.api_keys.names()
        self.api_keys_label.setText("Saved: " + ", ".join(names) + ". Jarvis uses them as {key:NAME}." if names else
                                    "No API keys saved. Jarvis can still call APIs that don't need one.")

    def _save_api_key(self) -> None:
        name, value = self.api_name_edit.text().strip(), self.api_value_edit.text().strip()
        try:
            self.studio.api_keys.save(name, value)
        except ValueError as exc:
            QMessageBox.warning(self, "API key", str(exc))
            return
        self.api_value_edit.clear()
        self.api_name_edit.clear()
        self._refresh_api_keys()
        self.statusBar().showMessage(f"Saved the API key {name}")

    def _remove_api_key(self) -> None:
        name = self.api_name_edit.text().strip()
        if self.studio.api_keys.remove(name):
            self.api_name_edit.clear()
            self.statusBar().showMessage(f"Removed the API key {name}")
        else:
            self.statusBar().showMessage("Type the name of a saved key to remove it")
        self._refresh_api_keys()

    def _save_key(self) -> None:
        key = self.key_edit.text().strip()
        if not key:
            return
        self.key_edit.clear()
        self.statusBar().showMessage("Checking the key with Gemini...")
        run_async(lambda: self.studio.set_api_key(key), lambda _: self._on_started(None),
                  lambda e: QMessageBox.warning(self, "Gemini key", f"That key did not work: {e}"))

    def _refresh_extra_keys(self) -> None:
        self.extra_list.clear()
        for k in self.studio.keypool.listing():
            left = f", {k['left']} left today" if k["left"] is not None else ""
            item = QListWidgetItem(f"{k['service']} · {k['account']} · {k['key']} · {k['model']} · {k['status']}{left}")
            item.setData(Qt.ItemDataRole.UserRole, k["id"])
            self.extra_list.addItem(item)

    def _add_extra_key(self) -> None:
        key = self.extra_key.text().strip()
        if not key:
            return
        self.extra_key.clear()
        try:
            out = self.studio.add_llm_key(self.extra_service.currentData(), key, account=self.extra_account.text())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Extra key", f"Could not save the key: {exc}")
            return
        note = f" It didn't pass its test: {out['problem']}" if out.get("problem") else f" Model: {out['model']}."
        self.statusBar().showMessage(f"{out['service']} key saved.{note}", 10000)
        self._refresh_extra_keys()
        self._refresh_brain()
        self._refresh_extra_keys()

    def _remove_extra_key(self) -> None:
        item = self.extra_list.currentItem()
        if item is not None and self.studio.keypool.remove(item.data(Qt.ItemDataRole.UserRole)):
            self._refresh_extra_keys()
            self._refresh_brain()

    def _save_groq_key(self) -> None:
        key = self.groq_edit.text().strip()
        if not key:
            return
        self.groq_edit.clear()
        try:
            self.studio.set_groq_key(key)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Groq key", f"Could not save the key: {exc}")
            return
        self.statusBar().showMessage("Groq key saved. Jarvis uses Groq when Gemini can't answer.", 8000)
        self._refresh_brain()

    def _save_ergo_key(self) -> None:
        key = self.ergo_edit.text().strip()
        if not key:
            return
        self.ergo_edit.clear()
        try:
            self.studio.set_ergo_key(key)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Ergo 1.0 key", f"Could not save the key: {exc}")
            return
        self.statusBar().showMessage("Ergo 1.0 key saved. 2 a Million thinks with Ergo now; pick it above to make it "
                                     "Jarvis's brain too.", 8000)
        self._refresh_brain()

    def _save_telegram_key(self) -> None:
        key = self.telegram_edit.text().strip()
        if not key:
            return
        self.telegram_edit.clear()
        try:
            self.studio.set_telegram_key(key)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Telegram bot", f"Could not save the key: {exc}")
            return
        self.statusBar().showMessage("Telegram bot key saved. Jarvis is connecting to Telegram.", 8000)
        self._refresh_telegram()

    def _refresh_telegram(self) -> None:
        if self._closed or not hasattr(self, "telegram_state"):
            return
        self.telegram_state.setText(telegram_line(self.studio.telegram.status()))
        info = self.studio.phone_info(new_code=False)
        self.phone_state.setText(html.escape(info["line"]) if not info["link"] else
                                 f'<a href="{html.escape(info["link"])}">Phone app link</a>: open it on your phone '
                                 "(ask Jarvis \"phone link\" for one with a pairing code), then Add to Home Screen.")

    def _refresh_brain(self) -> None:
        st = self.studio.brain.status()
        lfm = st["lfm3"] or {}
        if lfm.get("ready"):
            local = (f"{LABEL} ready: {lfm['context']:,} token memory, reads about {lfm['reads_tokens_per_s']:.0f} "
                     f"and writes about {lfm['writes_tokens_per_s']:.0f} tokens a second here")
        else:
            local = lfm.get("problem") or f"{LABEL} is not ready"
        now = st["answering_now"] or st["first_choice"]
        self.brain_state.setText(f"Answering now: {now}. Gemini: {st['gemini']}. Groq: {st['groq']}. Ergo 1.0: {st['ergo']}. Extra keys: {st['extra_keys']}. {local}. "
                                 f"Voice chat and "
                                 f"audiobook voices always use Gemini.")
        self.brain_download.setVisible(not lfm.get("ready"))
        for box, value in ((self.brain_choice, self.brain_choice.findData(self.studio.settings()["brain"])),):
            if box.currentIndex() != value:
                box.blockSignals(True)
                box.setCurrentIndex(value)
                box.blockSignals(False)
        full = self.studio.settings()["full_control"] == "1"
        if self.full_control.isChecked() != full:
            self.full_control.blockSignals(True)
            self.full_control.setChecked(full)
            self.full_control.blockSignals(False)
        auto = self.studio.brain.automatic()
        if self.brain_auto.isChecked() != auto:
            self.brain_auto.blockSignals(True)
            self.brain_auto.setChecked(auto)
            self.brain_auto.blockSignals(False)

    def _download_local(self) -> None:
        self.brain_download.setEnabled(False)
        try:
            self.studio.download_local()
        except Exception as exc:
            QMessageBox.warning(self, LABEL, str(exc))
        finally:
            self.brain_download.setEnabled(True)

    def _on_brain_switch(self, new: str, old: str, why: str) -> None:
        if self._closed:
            return
        if new == "local":
            msg = f"Gemini isn't working right now ({why[:120]}), so Jarvis switched to {LABEL} on this computer."
        elif old == "local" and self.studio.settings()["brain"] == "gemini":
            msg = "Gemini is working again, so Jarvis switched back to it."
        else:
            msg = f"{LABEL} isn't working ({why[:120]}), so Jarvis is using Gemini."
        self.statusBar().showMessage(msg, 15000)
        self.chat_view.append(f"<i style='color:#718096'>{html.escape(msg)}</i>")
        self._refresh_brain()

    def _toggle_adaptive(self, on: bool) -> None:
        if self.studio.engine is not None:
            self.studio.engine.set_adaptive(on)
            self._refresh_settings()

    def _rollback(self) -> None:
        if self.studio.engine is None:
            return
        try:
            self.studio.engine.rollback(reason="user rollback from Settings")
        except Exception as exc:
            QMessageBox.information(self, "Rollback", str(exc))
        self._refresh_settings()

    # ---- long-term memory panel ----------------------------------------------------------------
    def _refresh_memories(self) -> None:
        current = self._selected_memory()
        self.memory_list.clear()
        for m in self.studio.memory.all():
            item = QListWidgetItem(("[pinned] " if m["pinned"] else "") + ("[lesson] " if m["kind"] == "lesson" else "")
                                   + f"[{m['scope']}] {m['text']}")
            item.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.memory_list.addItem(item)
            if m["id"] == current:
                self.memory_list.setCurrentItem(item)
        self.memory_archive.clear()
        for m in self.studio.memory.archived():
            item = QListWidgetItem(f"[{m['scope']}] {m['text']}  ({m['why']})")
            item.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.memory_archive.addItem(item)
        self.learning_log_list.clear()
        for e in self.studio.memory.log(50):
            when = time.strftime("%b %d %H:%M", time.localtime(e["created_at"]))
            self.learning_log_list.addItem(f"{when}  {e['action']}: {e['detail']}")
        self._show_memory_detail()

    def _show_memory_detail(self) -> None:
        # Also fires while Qt tears the list down; an exception escaping a slot aborts the whole app.
        if getattr(self, "_closed", False) or not hasattr(self, "memory_detail"):
            return
        try:
            mid = self._selected_memory()
            if mid is None:
                self.memory_detail.setText("Pick a memory to see why Jarvis believes it.")
                return
            m = self.studio.memory.explain(mid)
            lines = [f"Strength {m['strength']:.2f}, used {m['uses']} times, from {m['source']}."]
            if m["evidence"]:
                lines.append("Because: " + " | ".join(e["text"][:160] for e in m["evidence"][:6]))
            self.memory_detail.setText("\n".join(lines))
        except Exception:
            log.debug("memory detail unavailable", exc_info=True)

    def _memory_reflect(self) -> None:
        self.studio.memory.reflect_now()
        self._refresh_memories()

    def _memory_bring_back(self) -> None:
        item = self.memory_archive.currentItem()
        if item is not None:
            self.studio.memory.bring_back(item.data(Qt.ItemDataRole.UserRole))
            self._refresh_memories()

    def _selected_memory(self):
        item = self.memory_list.currentItem() if hasattr(self, "memory_list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _memory_add(self, text=None) -> None:
        if text is None:
            text, ok = QInputDialog.getText(self, "Remember", "What should Jarvis remember?")
            if not ok:
                return
        if text.strip():
            self.studio.memory.remember(text)
            self._refresh_memories()

    def _memory_edit(self, text=None) -> None:
        mid = self._selected_memory()
        if mid is None:
            return
        if text is None:
            old = self.studio.library.get_memory(mid)["text"]
            text, ok = QInputDialog.getText(self, "Edit memory", "Jarvis remembers:", text=old)
            if not ok:
                return
        if text.strip():
            self.studio.memory.edit(mid, text)
            self._refresh_memories()

    def _memory_pin(self) -> None:
        mid = self._selected_memory()
        if mid is not None:
            self.studio.memory.toggle_pin(mid)
            self._refresh_memories()

    def _memory_forget(self) -> None:
        mid = self._selected_memory()
        if mid is not None:
            self.studio.memory.forget(mid)
            self._refresh_memories()

    def _toggle_terminal_watchdog(self, on: bool) -> None:
        self.studio.set_setting("terminal_watchdog", "1" if on else "0")
        self._refresh_terminal_watchdog()

    def _refresh_terminal_watchdog(self) -> None:
        wd = getattr(self.studio, "terminal_watchdog", None)
        if wd is None:
            self.terminal_watchdog_state.setText("Terminal watchdog isn't available here.")
            return
        s = wd.status()
        if s.get("error"):
            self.terminal_watchdog_state.setText("Watchdog problem: " + s["error"])
        elif not s.get("running"):
            self.terminal_watchdog_state.setText("Terminal watchdog is off.")
        else:
            self.terminal_watchdog_state.setText(
                f"Watching for pop-up terminals. Hidden so far: {s['hidden_total']} "
                f"({s['watching']} kind(s) seen).")

    def _refresh_settings(self) -> None:
        self._refresh_brain()
        self._refresh_terminal_watchdog()
        engine = self.studio.engine
        if engine is None or engine._config is None:
            self.engine_view.setHtml(f"<p>{html.escape(self.studio.start_error or 'Not connected yet.')}</p>")
            return
        st = engine.status()
        routes = "".join(f"<tr><td>{r}</td><td>{', '.join(v[:2])}</td></tr>" for r, v in st["routes"].items() if v)
        quota = "".join(f"<tr><td>{m}</td><td>{q['used_today']}/{q['daily_limit'] or '?'} today</td>"
                        f"<td>{html.escape(q['blocked'] or 'ok')}</td></tr>" for m, q in list(st["quota"].items())[:10])
        warn = "".join(f"<li>{html.escape(x)}</li>" for x in st["warnings"])
        self.engine_view.setHtml(
            f"<p>Config v{st['version']} ({html.escape(st['reason'])}). Writes up to {st['words_per_call']:,} "
            f"words per request, story memory {st['memory_budget_tokens']:,} tokens, {st['concurrency']} parallel "
            f"jobs. Recent: {html.escape(st['stats'])}</p><table cellspacing=6>{routes}</table>"
            f"<p><b>Quota</b></p><table cellspacing=6>{quota}</table>" + (f"<ul>{warn}</ul>" if warn else ""))
        self.adaptive_box.blockSignals(True)
        self.adaptive_box.setChecked(st["adaptive"])
        self.adaptive_box.blockSignals(False)

    # ---- events -------------------------------------------------------------------------------------
    def _on_library_changed(self, event: str, book_id: str) -> None:
        self._refresh_timer.start()
        if event == "post":
            self._pub_refresh_posts()
        if event == "cast" and book_id == self.listen_book.currentData():
            self.cast_button.setEnabled(True)
            QTimer.singleShot(200, self._refresh_cast)
        if event in ("proposal", "war_session") and book_id == self._war_book_id():
            self._war_refresh_props()
            self._war_show_recap()
        if event in ("chapter_text", "chapter", "outline") and book_id == self.write_book.currentData() \
                and not self.editor.hasFocus():
            QTimer.singleShot(450, self._load_chapters)

    def _on_job(self, job) -> None:
        active = self.studio.jobs.active()
        if active:
            j = active[0]
            self.job_bar.show()
            self.job_bar.setValue(int(j.progress * 100))
            self.job_bar.setFormat(f"{j.message[:60]} %p%")
        else:
            self.job_bar.hide()
        if job.status in ("done", "failed", "cancelled") and job.kind in ("upgrade", "selftest"):
            self._refresh_upgrades()
        if job.status in ("done", "failed", "cancelled") and job.kind == "download":
            self._refresh_brain()
            if job.status == "failed":
                self.statusBar().showMessage(f"{LABEL} download failed: {job.message}", 15000)
        if job.status in ("done", "failed", "cancelled") and job.kind == "cast":
            self.cast_button.setEnabled(True)
            self._refresh_cast()
        if job.status in ("done", "failed", "cancelled"):
            msg = {"done": f"Finished: {job.title}", "failed": f"Failed: {job.title} - {job.error}",
                   "cancelled": f"Stopped: {job.title}"}[job.status]
            self.statusBar().showMessage(msg, 10000)
            if job.status == "failed":
                QMessageBox.warning(self, "Background job", msg)
            if job.kind == "audiobook" and job.status == "done" and job.result and sys.platform == "win32":
                os.startfile(os.path.dirname(str(job.result)))  # type: ignore[attr-defined]
            if self.voice.active and job.status == "done":
                self.voice.send_text(f"(System note: the background job '{job.title}' just finished. "
                                     "Tell the user briefly.)")

    def closeEvent(self, event) -> None:
        if self.keeps_running():
            event.ignore()
            self.to_background()
            return
        # Closing waits for storage and background work; that is not a freeze, and nobody should watch a
        # window that is going away sit there as "Not Responding".
        if self.watchdog is not None:
            self.watchdog.stop()
        self.hide()
        self._autosave.stop()
        self._expire_timer.stop()
        self._refresh_timer.stop()
        self._save_editor()
        self._closed = True
        try:
            self.memory_list.currentItemChanged.disconnect()
        except (AttributeError, TypeError):
            pass
        self.player.stop()
        self.voice.enable_wake_word(False)
        self.voice.stop()
        self.war_voice.stop()
        self.workshop.shutdown()
        self.planner_tab.shutdown()
        self.research_tab.shutdown()
        self.nexus_tab.shutdown()
        self.game_tab.shutdown()
        self.games_tab.shutdown()
        self.insaneprime_tab.shutdown()
        self.sports_tab.shutdown()
        self.work_timer.stop()
        self.alarms.shutdown()
        wait_for_tasks()
        self.studio.close()
        super().closeEvent(event)
        if self.tray is not None:  # the app doesn't quit by itself while it has a tray icon
            self.tray.hide()
            QApplication.quit()
