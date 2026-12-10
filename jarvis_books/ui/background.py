"""Jarvis Voice: the same Jarvis with no window open.

One Jarvis runs at a time (`SingleInstance`): opening the desktop icon while Jarvis Voice is running brings the
window up in that same process instead of starting a second Jarvis, so the voice, tools, memory and yes/no gate
are always the same ones and two copies never listen at once. `VoiceTray` is the icon by the clock.
"""
from __future__ import annotations

import getpass
import re
import time
from typing import Callable, Optional

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

MESSAGES = ("show", "background", "quit")


def instance_name(user: str = "") -> str:
    who = re.sub(r"[^A-Za-z0-9_.-]", "_", user or getpass.getuser() or "user")
    return f"jarvis-book-writer-{who}"


class SingleInstance(QObject):
    """The first Jarvis claims the name; a later one hands its message ("show") to it and stops."""

    message = pyqtSignal(str)

    def __init__(self, name: str = "", parent=None):
        super().__init__(parent)
        self.name = name or instance_name()
        self.server: QLocalServer | None = None
        self._socks: set[QLocalSocket] = set()

    def claim(self, message: str = "show", wait_ms: int = 1500, replace_s: float = 0.0) -> bool:
        """replace_s: this is a restart, so ask the old Jarvis to quit, wait that long for it, then take over."""
        deadline = time.monotonic() + replace_s
        asked = False
        while True:
            sock = QLocalSocket()
            sock.connectToServer(self.name)
            if not sock.waitForConnected(wait_ms):
                break
            if replace_s <= 0:
                self._say(sock, message, wait_ms)
                sock.disconnectFromServer()
                return False
            if not asked:  # a restart from outside: two Jarvis copies must never run at once
                asked = self._say(sock, "quit", wait_ms)  # unanswered (a busy window can lose it): ask again
            sock.abort()
            if time.monotonic() >= deadline:
                break  # the old one is stuck closing; it ends itself shortly, so take over anyway
            time.sleep(0.25)
        QLocalServer.removeServer(self.name)  # left behind by a Jarvis that crashed
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self._accept)
        if not self.server.listen(self.name):
            raise RuntimeError(f"couldn't claim {self.name}: {self.server.errorString()}")
        return True

    @staticmethod
    def _say(sock: QLocalSocket, message: str, wait_ms: int) -> bool:
        sock.write((message + "\n").encode())
        sock.flush()
        sock.waitForBytesWritten(wait_ms)
        # Windows pipes drop what the first Jarvis hasn't read yet once this end closes: wait for its "ok".
        deadline_ack = time.monotonic() + wait_ms / 1000
        while b"ok" not in bytes(sock.peek(64)) and time.monotonic() < deadline_ack:
            sock.waitForReadyRead(100)
        return b"ok" in bytes(sock.peek(64))

    def _accept(self) -> None:
        while self.server is not None and self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            if sock is None:
                break
            self._socks.add(sock)
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(lambda s=sock: self._drop(s))
            if sock.bytesAvailable():
                self._read(sock)

    def _read(self, sock: QLocalSocket) -> None:
        # Qt slots must never raise: PyQt ends the whole app on an exception here (0xC0000409 on Windows), and a
        # socket can already be gone when its last signal arrives during shutdown.
        try:
            data = bytes(sock.readAll())
            connected = sock.state() == QLocalSocket.LocalSocketState.ConnectedState
        except RuntimeError:
            self._socks.discard(sock)
            return
        for line in data.decode(errors="replace").splitlines():
            if line.strip() in MESSAGES:
                if connected:
                    try:
                        sock.write(b"ok\n")
                        sock.flush()
                    except RuntimeError:
                        pass
                self.message.emit(line.strip())

    def _drop(self, sock: QLocalSocket) -> None:
        self._read(sock)
        if sock in self._socks:
            self._socks.discard(sock)
            try:
                sock.deleteLater()
            except RuntimeError:
                pass

    def close(self) -> None:
        for sock in list(self._socks):
            try:
                sock.readyRead.disconnect()
                sock.disconnected.disconnect()
                sock.abort()
                sock.deleteLater()
            except (RuntimeError, TypeError):
                pass
        self._socks.clear()
        if self.server is not None:
            self.server.close()
            self.server = None


class VoiceTray(QObject):
    """The Jarvis Voice icon by the clock: open the window, listen on/off, mute the mic, quit Jarvis."""

    def __init__(self, open_window: Callable[[], None], quit_app: Callable[[], None],
                 set_listening: Callable[[bool], bool], parent=None,
                 set_muted: Optional[Callable[[bool], None]] = None):
        super().__init__(parent)
        self.icon = QSystemTrayIcon(QApplication.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume), self)
        self._set_listening = set_listening
        menu = QMenu()
        self.open_action = QAction("Open Jarvis Book Writer", menu)
        self.open_action.triggered.connect(open_window)
        self.listen_action = QAction("Listen for \"Hey Jarvis\"", menu, checkable=True)
        self.listen_action.toggled.connect(self._toggle)
        self._set_muted = set_muted
        self.muted = False
        self.mute_action = QAction("Mute mic", menu, checkable=True)
        self.mute_action.toggled.connect(self._toggle_mute)
        self.quit_action = QAction("Quit Jarvis", menu)
        self.quit_action.triggered.connect(quit_app)
        actions = [self.open_action, self.listen_action, self.quit_action]
        if set_muted is not None:
            actions.insert(2, self.mute_action)
        for a in actions:
            menu.addAction(a)
        self.menu = menu
        self.icon.setContextMenu(menu)
        self.icon.activated.connect(
            lambda why: open_window() if why in (QSystemTrayIcon.ActivationReason.Trigger,
                                                 QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.state = ""
        self.set_state("starting")
        self.icon.show()

    @staticmethod
    def available() -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def set_state(self, state: str) -> None:
        self.state = state
        muted = " (mic muted: say \"Hey Jarvis\" or right-click to unmute)" if self.muted else ""
        self.icon.setToolTip(f"Jarvis Voice: {state}"[:120 - len(muted)] + muted)

    def show_muted(self, on: bool) -> None:
        self.muted = on
        self.mute_action.blockSignals(True)
        self.mute_action.setChecked(on)
        self.mute_action.blockSignals(False)
        self.set_state(self.state)

    def _toggle_mute(self, on: bool) -> None:
        if self._set_muted is not None:
            self._set_muted(on)
        self.show_muted(on)

    def show_listening(self, on: bool) -> None:
        self.listen_action.blockSignals(True)
        self.listen_action.setChecked(on)
        self.listen_action.blockSignals(False)

    def _toggle(self, on: bool) -> None:
        self.show_listening(self._set_listening(on))

    def notify(self, title: str, text: str) -> None:
        self.icon.showMessage(title, text[:250], QSystemTrayIcon.MessageIcon.Information, 8000)

    def hide(self) -> None:
        self.icon.hide()
