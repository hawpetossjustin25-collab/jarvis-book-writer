"""What Agent S needs to work on Windows, without editing the installed gui-agents package.

Agent S's own code (gui_agents/s3) assumes a Mac or Linux in a few places:
- its code runner calls /bin/bash, which Windows doesn't have;
- its yes/no dialog before an action only exists for macOS (osascript) and Linux (zenity), and on Windows
  returns "no" (the command-line app never even calls it before exec);
- switch_applications on Windows presses Win+D (show desktop) before typing, which hides every window instead of
  searching for the app.
This module supplies a code runner that uses Git Bash or PowerShell, keeps Jarvis's refusal list for commands that
could wipe a drive or break Windows, and replaces the Windows app switch with the Start-menu search Agent S already
uses for opening apps. Jarvis's yes/no gate replaces the missing dialog (see session.py)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

from jarvis_books.computer.terminal import assess

BASH_TIMEOUT_S = 120
PYTHON_TIMEOUT_S = 300
MAX_OUTPUT = 12_000
GIT_BASH = (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe")


def _clip(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT else text[: MAX_OUTPUT // 2] + "\n...\n" + text[-MAX_OUTPUT // 2:]


def find_bash(platform: str = sys.platform) -> Optional[str]:
    """Bash for Agent S's bash blocks: /bin/bash on Mac/Linux, Git Bash on Windows, or None (PowerShell)."""
    if not platform.startswith("win"):
        return "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
    local = os.environ.get("LOCALAPPDATA", "")
    for p in GIT_BASH + ((str(Path(local) / "Programs" / "Git" / "bin" / "bash.exe"),) if local else ()):
        if Path(p).exists():
            return p
    return None


class WindowsController:
    """The `env.controller` Agent S's code agent runs code through (run_bash_script / run_python_script).
    Commands Jarvis refuses outright (formatting drives, deleting Windows, ...) are refused here too."""

    def __init__(self, work_dir: Path, platform: str = sys.platform, bash: Optional[str] = "auto",
                 python: str = sys.executable):
        self.work_dir = Path(work_dir)
        self.platform = platform
        self.bash = find_bash(platform) if bash == "auto" else bash
        self.python = python
        self.log: list[dict] = []
        self.cancel = threading.Event()

    def shell_argv(self, code: str) -> list[str]:
        if self.bash:
            return [self.bash, "-lc", code]
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", code]

    def _refused(self, code: str) -> Optional[dict]:
        if self.cancel.is_set():
            r = {"status": "error", "returncode": -1, "output": "", "error": "the task was stopped"}
            self.log.append({"kind": "stopped", "code": code, **r})
            return r
        why, _ = assess(code)
        if why:
            r = {"status": "error", "returncode": -1, "output": "", "error": f"Jarvis won't run that: it {why}"}
            self.log.append({"kind": "refused", "code": code, **r})
            return r
        return None

    def _run(self, kind: str, argv: list[str], code: str, timeout: int) -> dict:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if self.platform.startswith("win") else 0
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=str(self.work_dir),
                                  creationflags=flags, encoding="utf-8", errors="replace")
            r = {"status": "ok" if proc.returncode == 0 else "error", "returncode": proc.returncode,
                 "output": _clip(proc.stdout or ""), "error": _clip(proc.stderr or "")}
        except subprocess.TimeoutExpired as exc:
            r = {"status": "error", "returncode": -1, "output": _clip(str(exc.stdout or "")),
                 "error": f"stopped after {timeout} seconds"}
        except OSError as exc:
            r = {"status": "error", "returncode": -1, "output": "", "error": str(exc)}
        self.log.append({"kind": kind, "code": code, **r})
        return r

    def run_bash_script(self, code: str, timeout: int = BASH_TIMEOUT_S) -> dict:
        return self._refused(code) or self._run("shell", self.shell_argv(code), code, max(int(timeout), BASH_TIMEOUT_S))

    def run_python_script(self, code: str) -> dict:
        return self._refused(code) or self._run("python", [self.python, "-c", code], code, PYTHON_TIMEOUT_S)


class LocalEnv:
    """Agent S's LocalEnv shape: an object with a .controller."""

    def __init__(self, controller: WindowsController):
        self.controller = controller


def windows_switch_code(app_code: str) -> str:
    """Switch to an open app on Windows through Start-menu search (no Win+D, which hides every window)."""
    return ("import pyautogui; import time; pyautogui.press('win'); time.sleep(0.6); "
            f"pyautogui.write({app_code!r}); time.sleep(1.0); pyautogui.press('enter'); time.sleep(1.0)")


def fix_for_windows(aci) -> None:
    """Patches one OSWorldACI instance (not the package) so its Windows app switch works."""
    if getattr(aci, "platform", "") != "windows":
        return
    original = type(aci).switch_applications

    def switch_applications(app_code):
        return windows_switch_code(app_code)

    switch_applications.__doc__ = original.__doc__
    for attr in ("is_agent_action", "_is_agent_action"):
        if hasattr(original, attr):
            setattr(switch_applications, attr, getattr(original, attr))
    aci.switch_applications = switch_applications
