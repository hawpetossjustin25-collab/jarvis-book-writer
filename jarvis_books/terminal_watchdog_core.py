"""Data and pure detection logic for the terminal-flash watchdog (no Windows calls)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Optional

DEFAULT_WINDOW_S = 300.0
DEFAULT_SHORT_S = 10.0
REPEAT_AFTER = 2

CONSOLE_NAMES = frozenset({"cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "sh.exe", "wsl.exe",
                           "git.exe", "tasklist.exe", "python.exe", "pythonw.exe", "node.exe", "npm.cmd",
                           "npx.cmd", "conhost.exe", "openconsole.exe", "wscript.exe", "cscript.exe"})
SHELL_NAMES = frozenset({"cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "sh.exe"})
HOST_NAMES = frozenset({"conhost.exe", "openconsole.exe", "windowsterminal.exe", "code.exe"})
# Terminal hosts and Explorer launch real interactive consoles; an editor (Code.exe) launches background
# probes, so it is deliberately NOT here.
INTERACTIVE_PARENTS = frozenset({"windowsterminal.exe", "openconsole.exe", "explorer.exe"})
# Commands known to be background probes, not the author's own terminal work. They are hidden on the first
# sighting because their parent is a GUI app, which proves there is no interactive shell.
PROBE_PATTERNS = (
    re.compile(r"wsl(?:\.exe)?\s+-l\s+-q\b", re.I),
    re.compile(r"\[System\.Environment\]::GetFolderPath\(", re.I),
    re.compile(r"shellIntegration\.ps1", re.I),
)
_WS = re.compile(r"\s+")
_HEX = re.compile(r"0x[0-9a-f]+", re.I)


@dataclass
class ProcessEvent:
    pid: int
    name: str = ""
    command: str = ""
    exe: str = ""
    parent_pid: int = 0
    parent_name: str = ""
    parent_command: str = ""
    at: float = 0.0

    def signature(self) -> str:
        """The same background job keeps the same signature even though its PIDs change."""
        cmd = _HEX.sub("0x#", _WS.sub(" ", (self.command or self.name).strip().lower()))
        return f"{self.name.lower()}|{self.parent_name.lower()}|{cmd[:400]}"


@dataclass
class Flash:
    signature: str
    name: str
    parent: str
    command: str
    count: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    hidden: int = 0
    action: str = "watching"
    last_pid: int = 0


@dataclass
class LiveProcess:
    event: ProcessEvent
    started: float
    console: bool = False
    host_pid: int = 0
    hidden: bool = False


class FlashDetector:
    """Learns which console processes are short-lived repeaters. Pure logic: no Windows calls."""

    def __init__(self, window_s: float = DEFAULT_WINDOW_S, short_s: float = DEFAULT_SHORT_S,
                 repeat_after: int = REPEAT_AFTER, clock: Callable[[], float] = time.time):
        self.window_s, self.short_s, self.repeat_after, self.clock = window_s, short_s, repeat_after, clock
        self.live: dict[int, LiveProcess] = {}
        self.flashes: dict[str, Flash] = {}
        self.hidden_signatures: set[str] = set()

    def start(self, event: ProcessEvent, console: bool = False, host_pid: int = 0) -> Optional[Flash]:
        """A process started. Returns the flash if it is already a known repeater."""
        now = event.at or self.clock()
        self.live[event.pid] = LiveProcess(event, now, console=console, host_pid=host_pid)
        return self.flashes.get(event.signature())

    def stop(self, pid: int, at: float = 0.0) -> Optional[Flash]:
        """A process exited. Record it if it was a console process that lived a short time."""
        live = self.live.pop(pid, None)
        if live is None:
            return None
        now = at or self.clock()
        lived = max(0.0, now - live.started)
        if not live.console or lived > self.short_s:
            return None
        event = live.event
        sig = event.signature()
        flash = self.flashes.get(sig)
        if flash is None:
            flash = Flash(sig, event.name, event.parent_name or str(event.parent_pid), event.command,
                          first_seen=now, last_seen=now)
            self.flashes[sig] = flash
        flash.count += 1
        flash.last_seen = now
        flash.last_pid = pid
        return flash

    def is_repeat(self, flash: Optional[Flash], now: Optional[float] = None) -> bool:
        """A confirmed repeater: this many completed short runs inside the window."""
        if flash is None or flash.count < self.repeat_after:
            return False
        now = self.clock() if now is None else now
        return now - flash.first_seen <= self.window_s

    def should_hide_again(self, flash: Optional[Flash], now: Optional[float] = None) -> bool:
        """At a new start: hide once the same thing has already flashed and exited at least once.

        The current occurrence has not completed yet, so it needs `repeat_after - 1` prior completed runs.
        """
        if flash is None or flash.count < 1 or flash.count + 1 < self.repeat_after:
            return False
        now = self.clock() if now is None else now
        return now - flash.first_seen <= self.window_s

    def is_known_probe(self, event: ProcessEvent) -> bool:
        return any(p.search(event.command or "") for p in PROBE_PATTERNS)

    def mark_hidden(self, flash: Flash) -> None:
        flash.hidden += 1
        flash.action = "hidden"
        self.hidden_signatures.add(flash.signature)

    def prune(self, now: Optional[float] = None) -> None:
        now = self.clock() if now is None else now
        for sig, flash in list(self.flashes.items()):
            if now - flash.last_seen > self.window_s and flash.action == "watching":
                del self.flashes[sig]
        self.hidden_signatures &= set(self.flashes)

    def report(self) -> list[dict]:
        return [dict(signature=f.signature, name=f.name, parent=f.parent, command=f.command,
                     count=f.count, first_seen=f.first_seen, last_seen=f.last_seen,
                     hidden=f.hidden, action=f.action, last_pid=f.last_pid)
                for f in sorted(self.flashes.values(), key=lambda f: (-f.count, -f.last_seen))]