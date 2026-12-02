"""Jarvis's side of the InsanePrime program (github.com/hawpetossjustin25-collab/insaneprime), the game studio that
runs in its own window. InsanePrime writes its port and a fresh key to %LOCALAPPDATA%\\InsanePrime\\control.json
(this Windows user only) each time it starts; this reads it and calls InsanePrime's control API on 127.0.0.1.
When InsanePrime isn't running, it starts the installed program (%LOCALAPPDATA%\\InsanePrimeStudio\\app) hidden and
waits for it. The InsanePrime tab inside Jarvis is separate and keeps working without the program."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

import requests

CONTROL_FILE = "control.json"
WAIT_START_S = 30
LONG_CALLS = {"playtest": 1200, "check_game": 600, "run_game": 60}


class ProgramError(RuntimeError):
    pass


def _local() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")


def program_home() -> Path:
    override = os.environ.get("INSANEPRIME_HOME")
    return Path(override) if override else _local() / "InsanePrime"


def program_app() -> Path:
    override = os.environ.get("INSANEPRIME_APP")
    return Path(override) if override else _local() / "InsanePrimeStudio" / "app"


class InsanePrimeProgram:
    def __init__(self, home: Optional[Path] = None, app: Optional[Path] = None, post: Optional[Callable] = None,
                 get: Optional[Callable] = None, launch: Optional[Callable] = None, python: Optional[str] = None,
                 wait_s: float = WAIT_START_S):
        self.home = Path(home) if home else None
        self.app = Path(app) if app else None
        self._post = post or requests.post
        self._get = get or requests.get
        self._launch = launch or self._popen
        self.python = python
        self.wait_s = wait_s

    @property
    def control_file(self) -> Path:
        return (self.home or program_home()) / CONTROL_FILE

    @property
    def app_dir(self) -> Path:
        return self.app or program_app()

    def installed(self) -> bool:
        return (self.app_dir / "insaneprime" / "__main__.py").is_file()

    def _endpoint(self) -> Optional[dict]:
        try:
            data = json.loads(self.control_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("port"), int) or not data.get("token"):
            return None
        try:
            r = self._get(f"http://127.0.0.1:{data['port']}/v1/health", timeout=3)
            if r.status_code != 200 or r.json().get("app") != "insaneprime":
                return None
        except (requests.RequestException, ValueError):
            return None
        return data

    def running(self) -> bool:
        return self._endpoint() is not None

    def status(self) -> dict:
        if not self.running():
            return {"running": False, "installed": self.installed(), "app": str(self.app_dir),
                    "next": "insaneprime_app_show starts it" if self.installed() else
                    "InsanePrime isn't installed; its installer is scripts\\install_windows.ps1 in its GitHub project"}
        return {"running": True, **self.call("status")}

    def _pythonw(self) -> str:
        exe = Path(self.python or sys.executable)
        if sys.platform.startswith("win") and exe.name.lower() == "python.exe":
            w = exe.with_name("pythonw.exe")
            if w.is_file():
                return str(w)
        return str(exe)

    def _popen(self, cmd: list[str], cwd: Path) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0) \
            if sys.platform.startswith("win") else 0
        subprocess.Popen(cmd, cwd=str(cwd), creationflags=flags, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)

    def start(self, show: bool = False) -> dict:
        """Starts the installed program (hidden unless `show`) and waits until its control API answers."""
        if self.running():
            return {"started": False, "running": True}
        if not self.installed():
            raise ProgramError("the InsanePrime program isn't installed on this computer (expected in "
                               f"{self.app_dir})")
        cmd = [self._pythonw(), "-m", "insaneprime"] + ([] if show else ["--background"])
        self._launch(cmd, self.app_dir)
        end = time.monotonic() + self.wait_s
        while time.monotonic() < end:
            if self.running():
                return {"started": True, "running": True}
            time.sleep(0.25)
        raise ProgramError(f"InsanePrime didn't start within {self.wait_s:g} seconds")

    def call(self, name: str, args: Optional[dict] = None, start: bool = True) -> dict:
        end = self._endpoint()
        if end is None:
            if not start:
                raise ProgramError("the InsanePrime program isn't running")
            self.start()
            end = self._endpoint()
            if end is None:
                raise ProgramError("InsanePrime started but its control API isn't answering")
        try:
            r = self._post(f"http://127.0.0.1:{end['port']}/v1/call", json={"call": name, "args": args or {}},
                           timeout=LONG_CALLS.get(name, 60), headers={"Authorization": f"Bearer {end['token']}"})
        except requests.RequestException as exc:
            raise ProgramError(f"InsanePrime didn't answer: {exc.__class__.__name__}") from exc
        if r.status_code == 401:
            raise ProgramError("InsanePrime refused Jarvis's key (it was restarted; try again)")
        try:
            out = r.json()
        except ValueError as exc:
            raise ProgramError(f"InsanePrime answered with something that isn't JSON ({r.status_code})") from exc
        if r.status_code != 200 or (isinstance(out, dict) and out.get("ok") is False):
            raise ProgramError(out.get("error") if isinstance(out, dict) else f"InsanePrime said {r.status_code}")
        return out
