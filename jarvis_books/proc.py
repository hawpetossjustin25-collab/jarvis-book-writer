"""Starting child programs without a console window.

Windows gives a console program its own console window unless the parent asks for ``CREATE_NO_WINDOW``. A
background child (tests, ffmpeg, git, a local model) has no use for one: the flash steals focus for a moment
and then disappears. Everything Jarvis starts in the background goes through these helpers.
"""
from __future__ import annotations

import subprocess
import sys

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def creation_flags(platform: str | None = None) -> int:
    """The creation flags for a background child on this platform (0 elsewhere, so tests stay portable)."""
    return NO_WINDOW if (platform or sys.platform) == "win32" else 0


def quiet_kwargs(platform: str | None = None) -> dict:
    """Keyword arguments that keep a background child's console window from appearing."""
    return {"creationflags": creation_flags(platform)}


def quiet_popen(argv, **kwargs):
    """Popen for a background child. Explicit creationflags in kwargs win."""
    kwargs.setdefault("creationflags", creation_flags())
    return subprocess.Popen(argv, **kwargs)


def quiet_run(argv, **kwargs):
    """subprocess.run for a background child. Explicit creationflags in kwargs win."""
    kwargs.setdefault("creationflags", creation_flags())
    return subprocess.run(argv, **kwargs)