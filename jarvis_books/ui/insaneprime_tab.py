"""The InsanePrime tab: make or open a 3D game, open and run it in Godot 4.8, open its art in Blender, Krita and
Material Maker, review Jarvis's proposed changes, tell Jarvis what to do next (a queue he works through and
resumes), check for preview updates, and see what happened. Everything slow (Godot checks, reading
the game) runs on a worker thread; the window never waits for an app."""
from __future__ import annotations

import html
import logging
import threading
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
                             QSplitter, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from jarvis_books.insaneprime import drafts, plan, updates, work
from jarvis_books.insaneprime.workspace import PROJECT_FILE, InsanePrimeError, StudioHub
from jarvis_books.studio_apps.locate import APPS, LABELS

log = logging.getLogger(__name__)
POLL_MS = 1000
ROLE = Qt.ItemDataRole.UserRole


class _Relay(QObject):
    done = pyqtSignal(str, object)  # what finished, its result (or an Exception)


class NewGameDialog(QDialog):
    def __init__(self, folder: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New 3D Game")
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Zombie Mall")
        self.idea = QPlainTextEdit()
        self.idea.setPlaceholderText("What's the game? Who do you play, what do you do, where is it?")
        self.idea.setMaximumHeight(110)
        self.folder = QLineEdit(str(folder))
        pick = QPushButton("Choose...")
        pick.clicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(pick)
        form.addRow("Name", self.name)
        form.addRow("Idea", self.idea)
        form.addRow("Folder", row)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _pick(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Where should the game folder go?", self.folder.text())
        if d:
            self.folder.setText(d)


PRIORITY_CHOICES = (("Normal", "normal"), ("High", "high"), ("Do first", "do_first"))
STATUS_WORDS = {"queued": "waiting", "paused": "paused", "active": "working", "needs_user": "needs you",
                "needs_resume": "needs resume"}


class InsanePrimeTab(QWidget):
    told = pyqtSignal(str)  # a note for Jarvis's chat: the author told him something in the Tell Jarvis panel

    def __init__(self, hub: StudioHub, parent=None, ask: Optional[Callable[[str, str], bool]] = None):
        super().__init__(parent)
        self.hub = hub
        self.project = None
        self._plan = None
        self._shown_draft: Optional[str] = None
        self._closed = False
        self._busy: set[str] = set()
        self._refresh_again = False
        self.ask = ask or (lambda title, text: QMessageBox.question(self, title, text) ==
                           QMessageBox.StandardButton.Yes)
        self.relay = _Relay(self)
        self.relay.done.connect(self._finished)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        title = QLabel("InsanePrime: make a 3D game with Godot 4.8, Blender, Krita and Material Maker")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top.addWidget(title, 1)
        self.new_btn = QPushButton("New 3D Game")
        self.new_btn.clicked.connect(self.new_game)
        self.open_btn = QPushButton("Open Game...")
        self.open_btn.clicked.connect(self.open_game)
        top.addWidget(self.new_btn)
        top.addWidget(self.open_btn)
        lay.addLayout(top)
        split = QSplitter()
        lay.addWidget(split, 1)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.addWidget(QLabel("Recent games"))
        self.recent = QListWidget()
        self.recent.itemActivated.connect(lambda item: self.load(item.data(ROLE)))
        self.recent.itemClicked.connect(lambda item: self.load(item.data(ROLE)))
        ll.addWidget(self.recent, 1)
        apps = QGroupBox("Apps")
        grid = QGridLayout(apps)
        self.app_labels: dict[str, QLabel] = {}
        for i, a in enumerate(APPS):
            lab = QLabel()
            lab.setWordWrap(True)
            self.app_labels[a] = lab
            choose = QPushButton("Choose...")
            choose.clicked.connect(lambda _=False, a=a: self.choose_app(a))
            grid.addWidget(lab, i, 0)
            grid.addWidget(choose, i, 1)
        ll.addWidget(apps)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        self.header = QLabel("Make a new game or pick one on the left.")
        self.header.setWordWrap(True)
        rl.addWidget(self.header)
        actions = QHBoxLayout()
        self.buttons: dict[str, QPushButton] = {}
        for key, label in (("godot", "Open in Godot"), ("run", "Run Game"), ("check", "Check Game"),
                           ("blender", "Blender"), ("krita", "Krita"), ("material_maker", "Material Maker"),
                           ("folder", "Open Folder")):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=key: self.act(k))
            actions.addWidget(b)
            self.buttons[key] = b
        rl.addLayout(actions)
        rl.addWidget(QLabel("Changes Jarvis proposed (click one to see it)"))
        self.changes = QListWidget()
        self.changes.setMaximumHeight(110)
        self.changes.itemClicked.connect(lambda item: self.show_change(item.data(ROLE)))
        rl.addWidget(self.changes)
        ch = QHBoxLayout()
        self.apply_btn = QPushButton("Save change")
        self.apply_btn.clicked.connect(lambda: self.decide(True))
        self.reject_btn = QPushButton("Throw away")
        self.reject_btn.clicked.connect(lambda: self.decide(False))
        ch.addWidget(self.apply_btn)
        ch.addWidget(self.reject_btn)
        ch.addStretch(1)
        rl.addLayout(ch)
        self.view = QTextBrowser()
        rl.addWidget(self.view, 2)
        self.panels = QTabWidget()
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(2000)
        self.panels.addTab(self.output, "Game output")
        self.panels.addTab(self._tell_panel(), "Tell Jarvis")
        self.panels.addTab(self._updates_panel(), "Updates")
        rl.addWidget(self.panels, 1)
        split.addWidget(right)
        split.setSizes([300, 800])

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll_run)
        self.refresh()

    def _tell_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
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
        self.tell_text.setPlaceholderText("Tell Jarvis something about this game: a message, a task or a suggestion")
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
        return w

    def _updates_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.update_view = QLabel()
        self.update_view.setWordWrap(True)
        self.update_view.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.update_view)
        row = QHBoxLayout()
        self.update_btn = QPushButton("Check for updates")
        self.update_btn.clicked.connect(self.check_updates)
        self.release_btn = QPushButton("Open release page")
        self.release_btn.setEnabled(False)
        self.release_btn.clicked.connect(self.open_release)
        row.addWidget(self.update_btn)
        row.addWidget(self.release_btn)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        self._release_page: Optional[str] = None
        last = updates.last_check(self.hub.home)
        self._show_updates({"ok": True, **last} if last else None)
        return w

    def showEvent(self, event) -> None:
        super().showEvent(event)
        current = getattr(self.hub, "last_project", None)
        if current is not None and (self.project is None or self.project.root != current.root):
            self.project = current
            self.view.setProperty("activity", True)
            self.view.clear()
        self.refresh()

    # ---- background work
    def _background(self, what: str, work: Callable[[], object]) -> bool:
        if self._closed:
            return False
        if what in self._busy:
            if what == "refresh":  # a refresh asked for mid-refresh (say, a game just opened) runs right after
                self._refresh_again = True
            return False
        self._busy.add(what)

        def run() -> None:
            try:
                result = work()
            except Exception as exc:  # shown to the author, not raised on a worker thread
                if not isinstance(exc, (InsanePrimeError, OSError)):
                    log.exception("insaneprime %s failed", what)
                result = exc
            if not self._closed:
                self.relay.done.emit(what, result)
        threading.Thread(target=run, name=f"insaneprime-{what}", daemon=True).start()
        return True

    def _finished(self, what: str, result) -> None:
        self._busy.discard(what)
        if self._closed:
            return
        if isinstance(result, Exception):
            if what == "updates":
                self.update_btn.setEnabled(True)
            self.view.setHtml(f"<p style='color:#b00020'><b>{html.escape(what)}:</b> {html.escape(str(result))}</p>")
            return
        if what == "refresh":
            self._show_refresh(result)
            if self._refresh_again:
                self._refresh_again = False
                self.refresh()
        elif what == "updates":
            self.update_btn.setEnabled(True)
            self._show_updates(result)
        elif what == "check":
            nodes = ", ".join(result.get("nodes", [])[:20])
            verdict = "The game loads in Godot." if result.get("ok") else "The game has problems:"
            problems = list(result.get("errors", [])) + ([result["error"]] if result.get("error") else [])
            errors = "".join(f"<li>{html.escape(e)}</li>" for e in problems)
            self.view.setHtml(f"<p><b>{verdict}</b></p><p>{html.escape(result.get('scene', ''))}: "
                              f"{html.escape(nodes)}</p><ul>{errors}</ul>")
            self.refresh()
        else:
            self.refresh()

    # ---- reading
    def refresh(self) -> bool:
        project = self.project
        return self._background("refresh", lambda: {
            "recent": self.hub.recent(), "tools": self.hub.tools(),
            "status": self.hub.status(project) if project else None,
            "changes": drafts.pending(project) if project else [], "tasks": drafts.tasks(project) if project else [],
            "plan": plan.plan(project) if project else None,
            "queue": work.queue(project) if project else None, "events": work.events(project, 20) if project else []})

    def _show_refresh(self, data: dict) -> None:
        self.recent.clear()
        for g in data["recent"]:
            item = QListWidgetItem(g["name"] if "missing" not in g else f"(missing) {g['folder']}")
            item.setData(ROLE, g["folder"])
            item.setToolTip(g.get("missing") or g["folder"])
            self.recent.addItem(item)
        for a, info in data["tools"].items():
            self.app_labels[a].setText(f"<b>{LABELS[a]}</b>: " + (html.escape(info["path"]) if info["ready"] else
                                       f"<span style='color:#a15c00'>not found ({html.escape(info['note'])})</span>"))
        has = self.project is not None
        for k, b in self.buttons.items():
            b.setEnabled(has and (k in ("folder",) or data["tools"].get("godot" if k in ("run", "check") else k,
                                                                         {"ready": True})["ready"]))
        keep = self._selected()
        self.changes.clear()
        for c in data["changes"]:
            item = QListWidgetItem(f"{c['file']}: {c['summary'] or 'change'}")
            item.setData(ROLE, c["id"])
            self.changes.addItem(item)
            if c["id"] == keep:
                self.changes.setCurrentItem(item)
        self.apply_btn.setEnabled(bool(data["changes"]))
        self.reject_btn.setEnabled(bool(data["changes"]))
        self._plan = data.get("plan")
        self._show_queue(data.get("queue"), data.get("events", []))
        st = data["status"]
        if st is None:
            return
        f = st["files"]
        self.header.setText(f"<b>{html.escape(st['name'])}</b> &nbsp; {html.escape(st['folder'])}<br>"
                            f"{f['design']} design files, {f['source_art']} source art, {f['exports']} exports, "
                            f"{len(data['tasks'])} tasks" + (" &nbsp; <b>running</b>" if st["running"] else ""))
        if not self.view.toPlainText() or self.view.property("activity"):
            self._show_activity(st["activity"])

    def _show_activity(self, items: list[dict]) -> None:
        steps = (self._plan or {}).get("steps", [])[:8]
        todo = "".join(f"<li><b>{html.escape(s['stage'])}</b>: {html.escape(s['title'])} "
                       f"<i>({html.escape(s['found'])})</i></li>" for s in steps)
        rows = "".join(f"<tr><td>{html.escape(e['at'])}</td><td>{'ok' if e['ok'] else '<b>failed</b>'}</td>"
                       f"<td>{html.escape(e['action'])}</td><td>{html.escape(e.get('detail', ''))}</td></tr>"
                       for e in reversed(items))
        nxt = f"<p><b>Next steps</b></p><ol>{todo}</ol>" if todo else ""
        self.view.setHtml(f"{nxt}<p><b>What happened</b></p><table cellpadding=3>{rows}</table>")
        self.view.setProperty("activity", True)

    def _show_queue(self, q: Optional[dict], events: list[dict]) -> None:
        has = self.project is not None
        for b in self.tell_buttons.values():
            b.setEnabled(has)
        keep = self.queue_list.currentItem().data(ROLE) if self.queue_list.currentItem() else None
        self.queue_list.clear()
        if q is None:
            self.working.setText("Currently working on: nothing (open a game first)")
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

    def _show_updates(self, r: Optional[dict]) -> None:
        if not r:
            self.update_view.setText("Press <b>Check for updates</b> to look for a new InsanePrime preview on GitHub. "
                                     "Nothing is ever installed by itself.")
            return
        installed = r.get("installed")
        lines = [f"<b>Installed:</b> {html.escape(installed[:12]) if installed else 'unknown'}"]
        if not r.get("ok"):
            lines.append(f"<span style='color:#b00020'>Couldn't check: {html.escape(r.get('error', ''))}</span>")
            r = r.get("last_check") or {}
            if r.get("checked"):
                lines.append(f"Last successful check {html.escape(r['checked'])}:")
        latest = r.get("latest")
        if latest:
            verdict = ("<b>A newer preview is ready.</b>" if r.get("update_available") else
                       "You have this preview." if r.get("relation") == "identical" else
                       "What's installed is newer." if r.get("relation") == "behind" else
                       html.escape(r.get("note") or ""))
            lines.append(f"<b>Newest preview:</b> {html.escape(latest['version'] or latest['tag'])}, built "
                         f"{html.escape(latest.get('built') or '?')}. {verdict}")
            self._release_page = latest["page"]
        elif r.get("note"):
            lines.append(html.escape(r["note"]))
        if r.get("checked") and r.get("ok", True):
            lines.append(f"Checked {html.escape(r['checked'])}")
        self.release_btn.setEnabled(bool(self._release_page))
        self.update_view.setText("<br>".join(lines))

    # ---- Tell Jarvis
    def tell(self, kind: str, text: str = "") -> bool:
        text = (text or self.tell_text.toPlainText()).strip()
        if self.project is None or not text:
            return False
        try:
            out = work.enqueue(self.project, kind, text, priority=self.priority.currentData())
        except InsanePrimeError as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return False
        self.tell_text.clear()
        it = out["item"]
        paused = f" It paused work item {out['paused']} at its checkpoint." if out["paused"] else ""
        self.told.emit(f"(InsanePrime, game '{self.project.name}': the author added {it['kind']} {it['id']} with "
                       f"priority {it['priority_label']}; it's already in the queue, don't add it again.{paused} "
                       f"Acknowledge it in a sentence, then work through insaneprime_queue.) {text}")
        self.refresh()
        return True

    def _picked_work(self) -> str:
        item = self.queue_list.currentItem()
        return item.data(ROLE) if item is not None else ""

    def pause_work(self) -> bool:
        return self._work(lambda p: work.pause(p))

    def resume_work(self) -> bool:
        def go(p):
            q = work.queue(p)
            pick = self._picked_work() or next((i["id"] for i in q["needs_resume"] + q["needs_user"] + q["waiting"]
                                                if i["status"] != "queued"), "")
            out = work.start(p, pick)
            it = out["item"]
            self.told.emit(f"(InsanePrime, game '{p.name}': the author pressed Resume on work item {it['id']}, "
                           f"'{it['title']}', and it's active again. Carry on with it now: "
                           f"{out.get('next') or 'continue from its checkpoint'}.)")
            return out
        return self._work(go)

    def cancel_work(self) -> bool:
        pick = self._picked_work()
        if not pick or not self.ask("Cancel this?", "Cancel the selected request? Jarvis keeps a note of any "
                                    "partial work."):
            return False
        return self._work(lambda p: work.finish(p, pick, "cancelled", "cancelled by the author in the Tell Jarvis panel"))

    def _work(self, change) -> bool:
        if self.project is None:
            return False
        try:
            change(self.project)
        except InsanePrimeError as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return False
        self.refresh()
        return True

    # ---- updates
    def check_updates(self) -> bool:
        self.update_btn.setEnabled(False)
        self.update_view.setText("Looking at GitHub...")
        return self._background("updates", self.hub.check_updates)

    def open_release(self) -> bool:
        if not self._release_page:
            return False
        return QDesktopServices.openUrl(QUrl(self._release_page))

    # ---- actions
    def load(self, folder: str) -> bool:
        try:
            self.project = self.hub.open(folder)
        except InsanePrimeError as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return False
        self.output.clear()
        self.view.setProperty("activity", True)
        self.view.clear()
        self.refresh()
        return True

    def new_game(self, name: str = "", idea: str = "", folder: str = "") -> bool:
        if not name:
            dlg = NewGameDialog(self.hub.projects_folder(), self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            name, idea, folder = dlg.name.text(), dlg.idea.toPlainText(), dlg.folder.text()
        try:
            self.project = self.hub.create(name, idea, folder)
        except InsanePrimeError as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return False
        self.output.clear()
        self.view.setProperty("activity", True)
        self.refresh()
        return True

    def open_game(self) -> bool:
        f, _ = QFileDialog.getOpenFileName(self, "Open an InsanePrime game", str(self.hub.projects_folder()),
                                           f"InsanePrime game ({PROJECT_FILE})")
        return self.load(str(Path(f).parent)) if f else False

    def choose_app(self, app: str, path: str = "") -> bool:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, f"Where is {LABELS[app]}?")
            if not path:
                return False
        try:
            self.hub.set_app_path(app, path)
        except InsanePrimeError as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return False
        self.refresh()
        return True

    def act(self, key: str) -> bool:
        p = self.project
        if p is None:
            return False
        try:
            if key == "godot":
                self.hub.open_godot(p)
            elif key == "run":
                self.output.clear()
                self.hub.run_game(p)
                self._timer.start()
            elif key == "check":
                self.view.setProperty("activity", False)
                self.view.setHtml("<p>Godot is loading the game without a window...</p>")
                return self._background("check", lambda: self.hub.check_game(p))
            elif key == "folder":
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.root)))
            else:
                self.hub.open_app(p, key)
        except (InsanePrimeError, OSError) as exc:  # OSError: the chosen app file can't be started
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return False
        self.refresh()
        return True

    def _poll_run(self) -> None:
        if self._closed or self.project is None:
            self._timer.stop()
            return
        out = self.hub.run_output(self.project, 2000)
        text = "\n".join(out["output"])
        if text != self.output.toPlainText():
            self.output.setPlainText(text)
            self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())
        if not out["running"]:
            self._timer.stop()
            self.output.appendPlainText(f"[game closed, exit code {out['exit']}]")
            self.refresh()

    def _selected(self) -> Optional[str]:
        """The draft the author picked or is looking at; with none picked, only a lone draft counts."""
        item = self.changes.currentItem()
        if item is not None:
            return item.data(ROLE)
        ids = [self.changes.item(i).data(ROLE) for i in range(self.changes.count())]
        if self._shown_draft in ids:
            return self._shown_draft
        return ids[0] if len(ids) == 1 else None

    def show_change(self, draft_id: str) -> None:
        if self.project is None:
            return
        try:
            d = drafts.load(self.project, draft_id)
            old = (self.project.root / d["file"])
            preview = drafts.propose_preview(old, d["content"], d["file"])
        except (InsanePrimeError, OSError, ValueError) as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            return
        self.view.setProperty("activity", False)
        self._shown_draft = draft_id
        lines = []
        for ln in preview.splitlines():
            colour = "#1b7f3b" if ln.startswith("+") else "#b00020" if ln.startswith("-") else "#444"
            lines.append(f"<span style='color:{colour}'>{html.escape(ln)}</span>")
        self.view.setHtml(f"<p><b>{html.escape(d['file'])}</b>: {html.escape(d['summary'])}</p>"
                          f"<pre>{'<br>'.join(lines)}</pre>")

    def decide(self, save: bool) -> bool:
        draft_id = self._selected()
        if self.project is None or not draft_id:
            return False
        try:
            if save:
                d = drafts.load(self.project, draft_id)
                if not self.ask("Save this change?", f"Save Jarvis's change to {d['file']}? The old file is backed up."):
                    return False
                drafts.apply(self.project, draft_id)
            else:
                drafts.reject(self.project, draft_id)
        except InsanePrimeError as exc:
            self.view.setHtml(f"<p style='color:#b00020'>{html.escape(str(exc))}</p>")
            self.refresh()
            return False
        self.view.setProperty("activity", True)
        self.refresh()
        return True

    def shutdown(self) -> None:
        self._closed = True
        self._timer.stop()
