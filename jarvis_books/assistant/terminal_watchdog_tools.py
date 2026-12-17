"""Terminal-flash watchdog tools: see what keeps flashing, scan now, or hide one by its report signature."""
from __future__ import annotations

from typing import Optional

S = {"type": "STRING"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


TERMINAL_WATCHDOG_DECLARATIONS = [
    _decl("terminal_watchdog_status", "The terminal-flash watchdog: whether it is running, how many background "
          "console windows it has hidden, and the programs it has caught, with the command and parent that "
          "launched each one."),
    _decl("terminal_watchdog_scan", "Scan the computer's running programs now for terminal windows that keep "
          "popping up and closing. It never stops a program; it hides only safe background consoles."),
    _decl("terminal_watchdog_hide", "Hide a known background flasher by the signature shown in "
          "terminal_watchdog_status. Use it after checking what the program is.",
          {"signature": S}, ["signature"]),
]
TERMINAL_WATCHDOG_WORDS = ("terminal", "terminals", "console", "consoles", "popup", "popups", "pop-up", "flash",
                           "flashing", "window", "windows", "cmd", "powershell", "conhost", "wsl")


class TerminalWatchdogTools:
    terminal_watchdog = None  # set by the Studio

    def _watchdog(self):
        if self.terminal_watchdog is None:
            raise ValueError("the terminal watchdog isn't running")
        return self.terminal_watchdog

    def _t_terminal_watchdog_status(self) -> dict:
        return self._watchdog().status()

    def _t_terminal_watchdog_scan(self) -> dict:
        return self._watchdog().scan_once(force=True)

    def _t_terminal_watchdog_hide(self, signature: str) -> dict:
        wd = self._watchdog()
        sig = (signature or "").strip()
        flash = wd.detector.flashes.get(sig)
        if flash is None:
            return {"error": "no terminal flasher with that signature; check terminal_watchdog_status"}
        wd.detector.hidden_signatures.add(sig)
        flash.action = "hidden"
        wd._append({"at": wd.clock(), "event": "manual_hide", "signature": sig, "command": flash.command})
        return {"hidden": True, "signature": sig, "command": flash.command}