# Deep doc: auto-detect and stop terminal windows that pop up and close

## What Justin asked

> "terminls keep poping up an disapearing so we need to build a auto deteacter that catchis any terminals that keep poping up an closing an fix them"

Plain words: windows for cmd/PowerShell/terminals keep flashing on screen and vanishing. Jarvis should notice them automatically, work out what launches them, and stop them without breaking real terminal work.

## What it is

A terminal-flash watchdog inside Jarvis. It watches process starts and console-window creation, identifies console programs that repeatedly start and exit in a few seconds, records their command line and parent, and stops the flash. For Jarvis's own processes, the fix is at the source: every background child is launched without a console. For other programs' repeated background probes, Jarvis hides only the console window while letting the process run, learns the signature, and reports what it did. Interactive terminals are left alone.

What Justin sees when done: no more brief terminal flashes from Jarvis's background work, a report of external flashers and actions taken, and no change to a terminal he opens on purpose.

## What needs to be done

- Confirm the known sources: Jarvis background tests launching `git` without a window flag, the Devin AutoConnect scheduled task, and VS Code extension probes (`wsl.exe -l -q`, PowerShell `GetFolderPath(MyDocuments)`).
- Add one Windows process helper (`CREATE_NO_WINDOW`) and use it in Jarvis's remaining background launches (`upgrade.py` test runner and `tests/test_game_slots.py` git calls).
- Add `jarvis_books/terminal_watchdog.py`: process start/stop events, console-window hooking, short-lived repeat detection, signatures, safe auto-hide, and a JSONL report.
- Keep it cheap: one hidden persistent watcher process at most, no PowerShell spawned per poll, no LLM calls.
- Integrate with `Studio`: setting `terminal_watchdog` on by default, start with Jarvis, stop on close, status/report/scan tools behind the permission gate.
- Surface findings through `terminal_watchdog` status and `JarvisBooks\terminal_watchdog`. At most one Telegram note per new recurring external source, never a stream.
- Tests: fake event source and fake window controller prove detection, repeat threshold, parent/command classification, hiding only non-interactive short-lived console windows, no hiding for Windows Terminal/foreground/interactive shells, restart and persistence.
- Run the whole suite and record results. Install through the normal installer only after it passes.

## Code structure

- `jarvis_books/proc.py` (new): `NO_WINDOW`, `creation_flags()`, `popen_kwargs()` — one place for Windows child-process flags.
- `jarvis_books/upgrade.py`: `_pytest` uses the helper so upgrade test runs never create console windows.
- `tests/test_game_slots.py`: a `git()` helper uses the helper so game-slot tests don't flash.
- `jarvis_books/terminal_watchdog.py` (new):
  - `ProcessEvent`: pid, parent_pid, name, command, exe, parent_name, parent_command, started, ended.
  - `ProcessSource`: `start(on_start, on_stop)`, `stop()`. `PowerShellEventSource` uses one hidden PowerShell with `Register-CimIndicationEvent` for `Win32_ProcessStartTrace`/`Win32_ProcessStopTrace`; enrich starts via `Win32_Process`.
  - `WindowController`: `hide_console_windows(pids)`. `Win32WindowController` finds `ConsoleWindowClass` windows and hides only allowed ones.
  - `FlashDetector`: live PIDs, lifetime, signature (`name + parent + normalized command`), repeats in a window, and whether a console window was seen.
  - `TerminalWatchdog`: events, safe policy, `events.jsonl`, `status()`, `report()`, `scan_now()`.
  - `TerminalWatchdogClock`: start/stop thread wrapper used by Studio.
- `jarvis_books/studio.py`: `self.terminal_watchdog`, setting `terminal_watchdog`, lifecycle, `self.tools.terminal_watchdog`.
- `jarvis_books/assistant/terminal_watchdog_tools.py` (new): `terminal_watchdog_status`, `terminal_watchdog_scan`, `terminal_watchdog_hide`.
- `jarvis_books/assistant/permissions.py`: register the new tool levels.
- `tests/test_terminal_watchdog.py` (new): detector/policy tests with fakes; `tests/test_proc.py` for flags.

## How the code is written

- Production quality, real code and tests. No keys in code, logs, tests, or docs.
- No AI/LLM calls: this is deterministic process monitoring. Adaptive LLM rules do not apply.
- No blind killing. A process is never killed just for having a console. Killing would break tests, builds, Devin, or VS Code. The fix is window suppression plus source fixes.
- Safety: hide only a console window when (a) its process is a known console host/shell, (b) its parent is not an interactive terminal host (`WindowsTerminal.exe`, foreground shell), (c) the signature has repeated and had a short lifetime, or (d) it matches a known non-interactive background probe. Never hide Jarvis's own UI, a foreground window, Windows Terminal, or a process the author just started.
- Keep the permission gate: changing watchdog settings is a Change action; reading status is Read.
- Fail safe: if the event source cannot start, Jarvis logs it and keeps running.
- Windows-only functionality is a no-op on other platforms so tests stay portable.
- Tests never need admin rights and never hide real windows: the window controller is injected.

## To-do list

- [x] `tests/test_proc.py::test_windows_background_children_get_no_window`: proves `CREATE_NO_WINDOW` on win32 and 0 elsewhere.
- [x] `test_pytest_launches_are_quiet` proves `_pytest` receives `CREATE_NO_WINDOW`; `tests/test_game_slots.py` uses the quiet git helper.
- [x] `test_detector_records_short_lived_console_processes`: fake start/stop events produce a flash record with command and parent.
- [x] `test_repeated_signature_is_recognized`: two identical short console runs in the window are "recurring" despite different PIDs.
- [x] `test_interactive_terminals_are_never_hidden`: Windows Terminal, a foreground console, and a one-off long-running shell are not hidden.
- [x] `test_recurring_background_console_window_is_hidden`: after the repeat threshold, only the console window is hidden; the process is not killed.
- [x] `test_known_background_probe_is_hidden_once_seen`: repeated `wsl.exe -l -q` / `GetFolderPath(MyDocuments)` probes are suppressed without touching unrelated commands.
- [x] `test_report_persists_and_status_is_plain`: JSONL survives restart, status names source, command, count and action, with no secrets.
- [x] `test_watchdog_starts_and_stops_with_studio`: setting on starts it; off does not; close stops it.
- [x] Run `python -m pytest -q tests/test_terminal_watchdog.py tests/test_proc.py`; fix until green.
- [x] Add psutil to `requirements.txt`; it was installed on the laptop but missing from the declared dependencies.
- [ ] Run the whole `python -m pytest -q`; record real result. Install only after green, verify the flashes are gone, and write the shared note.

## Whole-plan review

Initial idea was a blind terminal killer. Rejected: it would break Jarvis's own test/build subprocesses, Devin, and VS Code. Revised design detects and suppresses only the window, and fixes Jarvis launch flags at source. Also rejected per-poll PowerShell WMI queries: the watcher itself would be a flasher. One hidden persistent event source avoids that.

Risks to check before coding: whether `Win32_ProcessStartTrace` works without admin on this laptop, whether hiding a `ConsoleWindowClass` window lets the child finish normally, and whether a foreground/interactive shell can be reliably excluded. If hiding breaks a process, fall back to detect/report only for that signature and keep source fixes.

## How it's built in code

(Filled in after the proof tests below.)

## Test results

- `python -m pytest -q tests/test_terminal_watchdog.py tests/test_proc.py`: **24 passed in 9.11s** (2026-12-16). Covers repeat detection, safe hiding (never Windows Terminal, foreground, or long-running shells), psutil polling event source, no PowerShell spawn when psutil is unavailable, Studio lifecycle, tools, and quiet child-process flags.
- `python -m pytest -q tests/test_game_slots.py`: **27 passed**.
- Added `psutil>=5.9` to `requirements.txt`: the watcher imports it for polling, it was present on the laptop but not declared, so a clean install would have silently disabled monitoring.
- Earlier full-suite attempt: stopped at 33% when a 30-minute runner limit killed it (no failures shown). Isolated rerun with a 3-hour limit: in progress.