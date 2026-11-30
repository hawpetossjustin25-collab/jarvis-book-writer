"""The Tell Jarvis panel: what Jarvis is working on, his queue in order, and buttons to tell him a message, task
or suggestion with a priority, pause, resume and cancel. One panel class serves a game's queue (the InsanePrime
tab) and Jarvis's own queue for everything else (the Tell Jarvis tab)."""
from __future__ import annotations

import html
from typing import Callable, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                             QPlainTextEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget)

from jarvis_books.insaneprime import work
from jarvis_books.insaneprime.workspace import InsanePrimeError

ROLE = Qt.ItemDataRole.UserRole
PRIORITY_CHOICES = (("Normal", "normal"), ("High", "high"), ("Do first", "do_first"))
STATUS_WORDS = {"queued": "waiting", "paused": "paused", "active": "working", "needs_user": "needs you",
                "needs_resume": "needs resume"}


class TellPanel(QWidget):
    told = pyqtSignal(str)  # a note for Jarvis's chat: the author told him something here

    def __init__(self, desk: Callable[[], Optional[object]], context: Callable[[object], str], placeholder: str,
                 changed: Optional[Callable[[], None]] = None, error: Optional[Callable[[str], None]] = None,
                 ask: Optional[Callable[[str, str], bool]] = None, empty: str = "nothing", parent=None):
        super().__init__(parent)
        self.desk = desk
        self.context = context  # e.g. "InsanePrime, game 'Zombie Mall'"
        self.changed = changed or self.refresh
        self.error = error or (lambda text: self.jarvis_log.setHtml(f"<p style='color:#b00020'>{html.escape(text)}</p>"))
        self.ask = ask or (lambda title, text: QMessageBox.question(self, title, text) ==
                           QMessageBox.StandardButton.Yes)
        self.empty = empty
        lay = QVBoxLayout(self)
        self.working = QLabel("Currently working on: nothing")
        self.working.setWordWrap(True)
        self.working.setStyleSheet("border: 1px solid #888; padding: 6px;")
        lay.addWidget(self.working)
        row = QHBoxLayout()
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self.pause_work)
        self.resume_btn = QPushButton("Resume")
        self.resume_btn.clicked.connect(self.resume_work)
        self.cancel_btn = QPushButton("Cancel selected")
        self.cancel_btn.clicked.connect(self.cancel_work)
        for b in (self.pause_btn, self.resume_btn, self.cancel_btn):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.queue_list = QListWidget()
        self.queue_list.setMaximumHeight(120)
        lay.addWidget(self.queue_list)
        self.tell_text = QPlainTextEdit()
        self.tell_text.setPlaceholderText(placeholder)
        self.tell_text.setMaximumHeight(70)
        lay.addWidget(self.tell_text)
        row = QHBoxLayout()
        self.priority = QComboBox()
        for label, value in PRIORITY_CHOICES:
            self.priority.addItem(label, value)
        row.addWidget(QLabel("Priority"))
        row.addWidget(self.priority)
        self.tell_buttons: dict[str, QPushButton] = {}
        for kind, label in (("message", "Send message"), ("task", "Add task"), ("suggestion", "Add suggestion")):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=kind: self.tell(k))
            row.addWidget(b)
            self.tell_buttons[kind] = b
        lay.addLayout(row)
        self.jarvis_log = QTextBrowser()
        lay.addWidget(self.jarvis_log, 1)

    def _tools(self, d) -> str:
        return getattr(d, "tools", "insaneprime")

    # ---- reading
    def refresh(self) -> Optional[dict]:
        """Read the queue now (a small file) and show it; returns it."""
        d = self.desk()
        try:
            q, events = (work.queue(d), work.events(d, 20)) if d is not None else (None, [])
        except InsanePrimeError as exc:
            self.error(str(exc))
            return None
        self.show_queue(q, events)
        return q

    def show_queue(self, q: Optional[dict], events: list[dict]) -> None:
        has = self.desk() is not None
        for b in self.tell_buttons.values():
            b.setEnabled(has)
        keep = self.queue_list.currentItem().data(ROLE) if self.queue_list.currentItem() else None
        self.queue_list.clear()
        if q is None:
            self.working.setText(f"Currently working on: {self.empty}")
            for b in (self.pause_btn, self.resume_btn, self.cancel_btn):
                b.setEnabled(False)
            self.jarvis_log.clear()
            return
        active = q["active"]
        if active:
            cp = active.get("checkpoint") or {}
            step = f" - step {cp.get('next_step', 0) + 1} of {len(cp['steps'])}" if cp.get("steps") else ""
            phase = f" ({active['phase']})" if active.get("phase") else ""
            self.working.setText(f"<b>Currently working on:</b> {html.escape(active['title'])}{phase}{step}")
        else:
            self.working.setText("Currently working on: nothing")
        rows = q["needs_resume"] + q["needs_user"] + q["waiting"]
        for it in rows:
            label = f"[{STATUS_WORDS.get(it['status'], it['status'])}] {it['priority_label'].replace('_', ' ')} " \
                    f"{it['kind']}: {it['title']}"
            item = QListWidgetItem(label)
            item.setData(ROLE, it["id"])
            item.setToolTip(it["text"][:500])
            self.queue_list.addItem(item)
            if it["id"] == keep:
                self.queue_list.setCurrentItem(item)
        self.pause_btn.setEnabled(active is not None)
        self.resume_btn.setEnabled(active is None and any(i["status"] in ("paused", "needs_resume", "needs_user")
                                                          for i in rows))
        self.cancel_btn.setEnabled(bool(rows))
        self.jarvis_log.setHtml("".join(
            f"<p><span style='color:#718096'>{html.escape(e['at'])}</span> <b>{html.escape(e['event'])}</b> "
            f"{html.escape(str(e.get('title') or e.get('detail') or ''))}</p>" for e in reversed(events)))

    # ---- telling and moving work
    def tell(self, kind: str, text: str = "") -> bool:
        text = (text or self.tell_text.toPlainText()).strip()
        d = self.desk()
        if d is None or not text:
            return False
        try:
            out = work.enqueue(d, kind, text, priority=self.priority.currentData())
        except InsanePrimeError as exc:
            self.error(str(exc))
            return False
        self.tell_text.clear()
        it = out["item"]
        paused = f" It paused work item {out['paused']} at its checkpoint." if out["paused"] else ""
        self.told.emit(f"({self.context(d)}: the author added {it['kind']} {it['id']} with priority "
                       f"{it['priority_label']}; it's already in the queue, don't add it again.{paused} "
                       f"Acknowledge it in a sentence, then work through {self._tools(d)}_queue.) {text}")
        self.changed()
        return True

    def _picked(self) -> str:
        item = self.queue_list.currentItem()
        return item.data(ROLE) if item is not None else ""

    def pause_work(self) -> bool:
        return self._work(lambda d: work.pause(d))

    def resume_work(self) -> bool:
        def go(d):
            q = work.queue(d)
            pick = self._picked() or next((i["id"] for i in q["needs_resume"] + q["needs_user"] + q["waiting"]
                                           if i["status"] != "queued"), "")
            out = work.start(d, pick)
            it = out["item"]
            self.told.emit(f"({self.context(d)}: the author pressed Resume on work item {it['id']}, "
                           f"'{it['title']}', and it's active again. Carry on with it now: "
                           f"{out.get('next') or 'continue from its checkpoint'}.)")
            return out
        return self._work(go)

    def cancel_work(self) -> bool:
        pick = self._picked()
        if not pick or not self.ask("Cancel this?", "Cancel the selected request? Jarvis keeps a note of any "
                                    "partial work."):
            return False
        return self._work(lambda d: work.finish(d, pick, "cancelled", "cancelled by the author in the Tell Jarvis panel"))

    def _work(self, change) -> bool:
        d = self.desk()
        if d is None:
            return False
        try:
            change(d)
        except InsanePrimeError as exc:
            self.error(str(exc))
            return False
        self.changed()
        return True
