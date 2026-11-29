"""Starts Jarvis Voice (Jarvis with no window, listening for "Hey Jarvis") when the author signs in to Windows.

Uses the per-user Run key, so no admin rights are needed. The command runs the installed app folder with
pythonw (no console window) and `--background`.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

from jarvis_books.lifecycle import app_root

log = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "JarvisVoice"


def command(python: Optional[str] = None, root: Optional[Path] = None) -> str:
    """The sign-in command: start the app from its own folder with no window."""
    exe = Path(python or sys.executable)
    quiet = exe.with_name("pythonw.exe")
    if exe.name.lower() == "python.exe" and quiet.is_file():
        exe = quiet
    folder = str(root or app_root())
    code = (f"import sys,runpy;sys.path.insert(0,{folder!r});sys.argv=['jarvis_books','--background'];"
            "runpy.run_module('jarvis_books',run_name='__main__')")
    return f'"{exe}" -c "{code}"'


class WindowsRun:
    """The HKCU Run key."""

    def __init__(self):
        import winreg
        self._w = winreg

    def get(self, name: str) -> Optional[str]:
        try:
            with self._w.OpenKey(self._w.HKEY_CURRENT_USER, RUN_KEY) as k:
                return self._w.QueryValueEx(k, name)[0]
        except OSError:
            return None

    def set(self, name: str, value: str) -> None:
        with self._w.CreateKey(self._w.HKEY_CURRENT_USER, RUN_KEY) as k:
            self._w.SetValueEx(k, name, 0, self._w.REG_SZ, value)

    def delete(self, name: str) -> None:
        with self._w.OpenKey(self._w.HKEY_CURRENT_USER, RUN_KEY, 0, self._w.KEY_SET_VALUE) as k:
            self._w.DeleteValue(k, name)


def sync(enabled: bool, run=None, platform: str = sys.platform, cmd: Optional[str] = None) -> bool:
    """Make the sign-in entry match the setting. Returns whether Jarvis Voice starts with Windows now."""
    if platform != "win32":
        return False
    try:
        run = run or WindowsRun()
        want = cmd or command()
        have = run.get(VALUE)
        if enabled and have != want:
            run.set(VALUE, want)
        elif not enabled and have is not None:
            run.delete(VALUE)
        return enabled
    except OSError:
        log.exception("could not change the Windows sign-in entry for Jarvis Voice")
        return False
