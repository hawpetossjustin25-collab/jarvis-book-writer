"""Windows access for the terminal-flash watchdog: process table and console windows."""
from __future__ import annotations

import json
import subprocess
import sys
import time

from jarvis_books.proc import quiet_kwargs
from jarvis_books.terminal_watchdog_core import ProcessEvent


class WindowController:
    """Hide console windows. The real one is Win32; tests use a fake."""

    def hide(self, pid: int) -> bool:
        raise NotImplementedError

    def is_foreground(self, pid: int) -> bool:
        raise NotImplementedError


class NullWindowController(WindowController):
    def hide(self, pid: int) -> bool:
        return False

    def is_foreground(self, pid: int) -> bool:
        return False


class Win32WindowController(WindowController):
    """Hide a visible classic ConsoleWindowClass window owned by the given conhost/console process."""

    def __init__(self):
        import ctypes
        self.ctypes = ctypes
        self.user32 = ctypes.windll.user32
        self._enum_proc = None

    def _windows(self) -> list[tuple[int, int, bool]]:
        import ctypes
        from ctypes import wintypes
        user32 = self.user32
        found: list[tuple[int, int, bool]] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if cls.value == "ConsoleWindowClass":
                found.append((int(hwnd), int(pid.value), bool(user32.IsWindowVisible(hwnd))))
            return True

        self._enum_proc = cb
        user32.EnumWindows(cb, 0)
        return found

    def hide(self, pid: int) -> bool:
        hidden = False
        for hwnd, win_pid, visible in self._windows():
            if win_pid == pid and visible:
                hidden = bool(self.user32.ShowWindow(hwnd, 0)) or hidden
        return hidden

    def is_foreground(self, pid: int) -> bool:
        from ctypes import wintypes
        hwnd = self.user32.GetForegroundWindow()
        if not hwnd:
            return False
        out = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(out))
        return int(out.value) == int(pid)


class ProcessScanner:
    """Read the live process table once. Uses psutil when present, otherwise PowerShell/WMI.

    ``can_poll`` is true only when psutil is available: a polling loop must never start a new PowerShell
    every second (that would be a terminal flasher itself). The one-shot PowerShell snapshot is for the
    manual ``terminal_watchdog_scan`` tool.
    """

    def __init__(self, platform: str = sys.platform):
        self.platform = platform
        try:
            import psutil  # noqa: F401
            self.can_poll = platform == "win32"
        except ImportError:
            self.can_poll = False

    def snapshot(self, force: bool = False) -> list[ProcessEvent]:
        """A cheap process-table snapshot: names, pids and parents, not every command line."""
        if self.platform != "win32":
            return []
        if not self.can_poll:
            return self._powershell_snapshot()
        try:
            import psutil
        except ImportError:
            return self._powershell_snapshot()
        out = []
        for p in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
            try:
                out.append(ProcessEvent(pid=int(p.info["pid"]), name=p.info.get("name") or "",
                                        parent_pid=int(p.info.get("ppid") or 0),
                                        at=float(p.info.get("create_time") or time.time())))
            except (psutil.Error, OSError, ValueError, TypeError):
                continue
        self.link_parents(out)
        return out

    @staticmethod
    def enrich(event: ProcessEvent) -> ProcessEvent:
        """Fill in a new process's command line (and its parent's) after it has been noticed cheaply."""
        try:
            import psutil
            proc = psutil.Process(event.pid)
            event.command = " ".join(proc.cmdline())
            event.exe = proc.exe() or event.exe
            if event.parent_pid:
                try:
                    parent = psutil.Process(event.parent_pid)
                    event.parent_name = parent.name() or event.parent_name
                    event.parent_command = " ".join(parent.cmdline())
                except (psutil.Error, OSError):
                    pass
        except (psutil.Error, OSError, ValueError):
            pass
        return event

    @staticmethod
    def link_parents(events: list[ProcessEvent]) -> None:
        by_pid = {e.pid: e for e in events}
        for event in events:
            parent = by_pid.get(event.parent_pid)
            if parent:
                event.parent_name = parent.name
                event.parent_command = parent.command

    def _powershell_snapshot(self) -> list[ProcessEvent]:
        script = ("Get-CimInstance Win32_Process | ForEach-Object { "
                  "[pscustomobject]@{pid=$_.ProcessId;ppid=$_.ParentProcessId;name=$_.Name;"
                  "cmd=$_.CommandLine;exe=$_.ExecutablePath} } | ConvertTo-Json -Compress -Depth 3")
        try:
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                  capture_output=True, text=True, timeout=20,
                                  encoding="utf-8", errors="replace", **quiet_kwargs(self.platform))
            data = json.loads(done.stdout or "[]")
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
        rows = data if isinstance(data, list) else [data]
        events = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                events.append(ProcessEvent(pid=int(row.get("pid") or 0), name=row.get("name") or "",
                                           command=row.get("cmd") or "", exe=row.get("exe") or "",
                                           parent_pid=int(row.get("ppid") or 0), at=time.time()))
            except (TypeError, ValueError):
                continue
        self.link_parents(events)
        return events