## Whole-plan review

First plan was to make a worktree and restart the orphan immediately. Justin asked for a deep dive first. Re-evaluated choice: **adopt** the proven-own gateway rather than kill/restart it, because long-running game takeovers/slots may be active. Do not stop it until current work is checked.

2026-12-16 implementation review against current `origin/main` (commit `db5990d`):

- `OpenClawManager.start()` already calls `self.adopt()` first, and `adopt()` already validates a healthy listener with the saved gateway token. The missing piece is that `running()` / `_saved_pid()` require a saved PID, so a gateway whose state file names a dead PID can never be adopted by `running()`.
- The failure is reproduced with existing test fakes: gateway healthy, Jarvis's token accepted, but `jarvis-gateway.json` names a dead PID. `start()` says `another program is using OpenClaw's port 18799`.
- The safe fix is therefore to repair ownership state before start/stop: if the state PID is dead or missing, look for a process that is provably Jarvis's own gateway, then write its PID to state. Ownership proof is two-factor: (1) the process command line is Jarvis's own `node.exe ... openclaw.mjs gateway run --port 18799 --bind loopback --auth token` under `JARVIS_BOOKS_HOME\openclaw`, and (2) the gateway accepts the sealed Jarvis gateway token (`client.ours()`).
- Only a proven-own process may be killed. A foreign process that merely holds the port is never killed, never sent Jarvis's token, and still gets the plain "another program is using the port" message.
- This keeps long-running Zubzero takeovers/slots alive rather than restarting them.

## How it's built in code

`jarvis_books/openclaw/manager.py`:

- Add `PROCESS_SCAN_TIMEOUT_S = 20`.
- `_gateway_cmd(self) -> list[str]`: the exact command Jarvis starts (node + entry + `gateway run --port 18799 --bind loopback --auth token`).
- `_same_gateway_command(self, cmdline: list[str]) -> bool`: normalized comparison against `_gateway_cmd()`.
- `_listener_pids(self, port: int = PORT) -> list[int]`: Windows only. Use `Get-NetTCPConnection -LocalPort <port> -State Listen`, run through `subprocess.run(..., creationflags=quiet flags)`, return candidate owning PIDs. This is a bounded one-shot query, not a loop.
- `_process_cmdline(self, pid: int) -> list[str]`: Windows only. Use `Get-CimInstance Win32_Process -Filter "ProcessId=<pid>" | Select-Object -ExpandProperty CommandLine`, split the Windows command line with `subprocess.list2cmdline` inverse via `CommandLineToArgvW` (ctypes) or a safe `shlex` fallback, and return `[]` on any error.
- `_matches_own_gateway(self, pid: int) -> bool`: `_process_cmdline(pid)` and `_same_gateway_command(...)`.
- `_adopt_orphan(self) -> bool`:
  1. Read saved state. If it has a live PID (`_saved_pid()`), do nothing and return False.
  2. Build a candidate list: saved pid (even if dead, skip), listening PIDs for `PORT`.
  3. For each candidate, require `_matches_own_gateway(pid)` and a `client.ours()` proof with the saved gateway token. The token is only ever sent to a candidate whose command line matches Jarvis's own gateway under Jarvis's own folder.
  4. On the first proven candidate, write `{"pid": pid, "port": PORT, "started": ...}` to `STATE_FILE` atomically and log adoption. Return True.
  5. Never kill anything here. If no candidate is proven, return False; `start()` then emits its existing foreign-port message.
- `running()`: keep the existing semantics, but first call `self._adopt_orphan()` so a stale-PID own gateway is seen as running without caller changes. This also lets Telegram/NEXUS queries work.
- `start()`: calls `adopt()` first (which now repairs stale state) and then `running()`; unchanged otherwise.
- `stop()`: if `running()` returns false, call `_adopt_orphan()` and stop the adopted PID only if it is proven own; otherwise leave foreign listeners alone. The existing `if not pid and pid_alive` path remains safe.

Safety:

- Token proof uses the existing `self.client.ours(self.gateway_token(), self.port)`.
- We never send the token to a process whose command line doesn't match Jarvis's own gateway path/port.
- We never kill a process just because it holds the port.
- Process queries are bounded (timeouts) and only on Windows; non-Windows returns no candidates.

Tests (`tests/test_openclaw.py`):

- Extend `FakeClient` with configurable `cmdline` (already has `ours`).
- Add a fake process table on the manager (`manager.listener_pids = lambda: [..]`, `manager.process_cmdline = lambda pid: [...]`) via monkeypatching the two new helpers so tests never call real Windows APIs.
- `test_orphan_gateway_is_adopted_when_state_pid_is_dead`: stale state PID + own cmdline + `ours=True` → `start()` succeeds, state PID repaired, `running()` true, no stop called.
- `test_stale_state_does_not_adopt_foreign_listener`: foreign cmdline + `healthy=True`, `ours=True` → start still raises "another program", state not rewritten, token not sent to the fake client.
- `test_missing_state_adopts_own_gateway`: no state file + own listener → `running()` true and state written.
- `test_stop_ends_proven_own_orphan_but_not_foreign`: own orphan stopped and state removed; foreign listener never stopped.

## Test results

- `python -m pytest -q tests/test_openclaw.py`: **93 passed in 243.76s** (2026-12-16). Includes new orphan-adoption tests, exact command matching, quoted Windows command-line parsing, and the existing foreign-listener security test. The first run found a real Windows `CommandLineToArgvW` ctypes access violation; the parser was replaced with a pure-Python implementation and retested.
- Full suite: running.