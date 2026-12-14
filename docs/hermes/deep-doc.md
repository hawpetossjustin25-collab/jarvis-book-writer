# Deep doc: Hermes Agent inside Jarvis Book Writer

## 1. What Justin asked for

> "add a new catagory for hermes agent in the jarvis book writer an after you add hermes agent you have to make
> sure it can use tellagram an we can add our ergo for heremes agent to run on an let hermes agent have full
> controle of jarvis the book writer an find a smart way for hermes to use jarvis feature"

Telegram choice (Justin picked it): use the existing Jarvis bot; messages that start with "Hermes" go to Hermes, all
in one chat. Standing rules: Ergo 1.0 only with no automatic fallback, everything stays inside Jarvis, production
code with tests, keep fixing until the full suite passes, catastrophic actions stay blocked.

## 2. What Hermes Agent is (v1.0.3, Nous Research, MIT)

- A self-improving agent with its own tools (terminal, files, web, browser, memory, skills, cron, delegation), a
  messaging gateway and an OpenAI-style local API server (`/v1/chat/completions`, `/health`) on 127.0.0.1:8642,
  guarded by `API_SERVER_KEY` (16+ characters).
- Native Windows install: `install.ps1` (supports `-NonInteractive` and `-HermesHome`); code in
  `%LOCALAPPDATA%\hermes\hermes-agent`, launcher in `%LOCALAPPDATA%\hermes\bin`. `HERMES_HOME` selects its data.
- Model: `provider: custom` + `base_url` + `key_env` + `model.default`. A `bedrock-runtime.*.amazonaws.com` URL is
  auto-detected as Bedrock Converse (needs boto3/SigV4), so `api_mode: chat_completions` must be set to use the
  OpenAI-style endpoint Ergo answers on. Verified on this VM: Hermes v1.0.3 gateway + this config answered a real
  request through Ergo (`OK`, about 10,200 prompt tokens for one tiny message).
- Fallback: `fallback_providers` / `fallback_model` swap models on errors. Auxiliary tasks with provider `auto` use
  the main model. Ergo-only means: no fallback keys, every auxiliary/delegation provider left on `auto`/`main`.
- MCP client: `mcp_servers.<name>.url` + `headers` (with `${VAR}` filled from the environment), `timeout`,
  `connect_timeout`; Streamable HTTP transport.
- Telegram: Hermes' own gateway would long-poll the bot, and Telegram allows one poller per bot, so Hermes must never
  be given the Jarvis bot key.
- Dangerous shell commands on the API server surface follow `approvals.unattended_mode` (default `deny`).

## 3. How it fits into Jarvis (code structure)

```
jarvis_books/hermes/
  __init__.py
  bridge.py     JarvisBridge: a small MCP server (Streamable HTTP, JSON-RPC 2.0, stdlib http.server) on
                127.0.0.1:8771/mcp, bearer token sealed in JarvisBooks\hermes_bridge.key
  manager.py    HermesManager: find/install Hermes, write its config (Ergo only), start/stop/adopt the gateway,
                ask it things through its API server; HermesClient (the HTTP calls)
  guide.py      the Jarvis skill (SKILL.md) and MCP instructions that teach Hermes how to use Jarvis
jarvis_books/assistant/hermes_tools.py   hermes_status (read), hermes_task (system), hermes_setup (system)
jarvis_books/ui/hermes_tab.py            the "Hermes" category
telegram_relay.py / telegram.py          "Hermes ..." routing in the one bot
assistant/permissions.py                 the gate knows Hermes' full-control switch
studio.py / ui/main_window.py            wiring, settings, shutdown
```

### The smart way for Hermes to use Jarvis

Jarvis has 363 tools, about 33,000 tokens of schemas. Giving all of them to Hermes would add that to every Ergo
request Hermes makes. Instead the bridge offers four tools:

| MCP tool | What it does |
|---|---|
| `jarvis_overview` | Jarvis's feature areas, how many tools each has, and whether Hermes has full control |
| `jarvis_find_tools` | search the catalog by words; returns the matching tools with their JSON schemas and permission level |
| `jarvis_use` | run one Jarvis tool with arguments, through `ToolBox.call` (validation, plan gate, yes/no gate, audit log) |
| `jarvis_answer` | not offered: Hermes can't answer Jarvis's own yes/no questions |

`initialize` returns instructions, and a `jarvis` skill in Hermes' home explains the workflow (overview, find,
use; long jobs through the Tell Jarvis queue; books, research, 2 a Million, NEXUS, games, computer control).

### Full control and safety

- `PermissionGate.decide(tool, source)`: a call whose source is `hermes` is auto-approved when the setting
  `hermes_full_control` is on (default on, per Justin), exactly like Jarvis's Full control switch.
- Still protected: `ALWAYS_ASK` tools (installing/undoing an upgrade, release decisions) still ask Justin; the
  catastrophic-command refusal (`computer/terminal.assess`) runs inside the tools; the Tell Jarvis plan gate still
  applies; the `hermes_*` tools are hidden from the bridge so Hermes can't call itself in a loop; the War Room
  restrictions apply through `declarations()`.
- Every call is logged by the gate with source `hermes`.
- The bridge only answers 127.0.0.1 with a local `Host` header, refuses browser `Origin`s, needs the bearer token
  (compared in constant time) and limits the body size.

### Ergo, keys and the Hermes process

- Hermes gets its own data folder `JarvisBooks\hermes` (`HERMES_HOME`), so Jarvis owns its config and never touches
  another Hermes setup.
- `config.yaml` (merged, Jarvis-owned keys only): `model` = custom Ergo endpoint, `api_mode: chat_completions`,
  `context_length: 1000000`; `fallback_providers` and `fallback_model` removed; auxiliary and delegation providers
  that name another provider are reset to `auto` (= Ergo); `mcp_servers.jarvis` with
  `Authorization: Bearer ${JARVIS_BRIDGE_TOKEN}`; `approvals.unattended_mode: deny` kept for Hermes' own shell.
- No secret is written to Hermes' files. When Jarvis starts the gateway it passes `ERGO_API_KEY` (Jarvis's sealed
  Ergo key), `API_SERVER_KEY` (sealed in `hermes_api.key`), `JARVIS_BRIDGE_TOKEN` and the API host/port in the
  process environment, and removes every Telegram/other-model key from that environment.
- No Ergo key: Hermes doesn't start and says why. Ergo errors are shown as errors; nothing switches model.
- The gateway runs hidden at below-normal priority (the laptop froze when big jobs ran at normal priority). A
  gateway left by a crashed Jarvis is adopted when `/health` answers and the saved pid is alive; otherwise a fresh one
  starts. Jarvis stops it when it quits.

### Telegram

- `TelegramRelay` gets a fourth name, `hermes` ("Hermes ...", "Hermes: ...", "switch to Hermes", replies to a Hermes
  message). Hermes has no inbox: `TelegramBridge` hands the text to `HermesManager.ask` on a worker thread (the poll
  loop never waits), shows typing, and sends `[Hermes] answer` split to Telegram's size; the message ids are recorded
  so replying to one goes back to Hermes. Voice notes that start with "Hermes" go the same way.
- Owner pairing and the private-chat check run first, as now. Hermes not installed/turned off: one clear line.

### Jarvis hands work to Hermes

- `hermes_task(task)` (System): starts a background job that asks Hermes and puts the answer in the job result and
  on Telegram; Jarvis says "Hermes is on it".
- `hermes_status` (Read) and `hermes_setup(action)` (System: install, start, stop, restart).

### The Hermes tab

Status (installed, version, running, Ergo key, bridge, full control), buttons Install / Start / Stop, switches
"Start Hermes with Jarvis" (setting `hermes`) and "Hermes has full control of Jarvis" (setting
`hermes_full_control`), and a chat with Hermes (runs off the window thread).

## 4. To-do list

1. [x] permissions: `decide(tool, source)` + `hermes_control` callable; ToolBox.call passes the source.
2. [x] bridge.py: MCP server (initialize, ping, tools/list, tools/call, notifications), auth/host/origin checks,
       overview/find/use, hides `hermes_*`.
3. [x] guide.py: skill text + MCP instructions.
4. [x] manager.py: find, install (PowerShell, non-interactive, background job), config merge (Ergo only), keys,
       start/adopt/stop with clean env + below-normal priority, status, ask (HermesClient), version.
5. [x] telegram_relay.py + telegram.py: hermes target, worker thread, labelled split replies, voice notes.
6. [x] hermes_tools.py: status/task/setup + permission levels + words.
7. [x] hermes_tab.py + main_window.py + studio.py wiring, settings, close(); PyYAML in requirements.txt.
8. [x] Tests (fake HTTP, no secrets in env): gate, bridge (real HTTP on a free port), config (Ergo only, no
       fallback, no secrets written), manager start env, client errors, relay/telegram routing, tools, tab.
9. [x] Real check on this VM: Hermes v1.0.3 + Ergo + the bridge: Hermes lists and calls a Jarvis tool.
10. [x] AGENTS.md section, full suite until it passes, PR.

## 5. Whole-plan review

- Cost: every Hermes message is ~10k+ Ergo tokens before tools; the catalog design keeps the tool cost small. Told
  to Justin.
- RAM: Hermes is another Python process (a few hundred MB) on a 16 GB laptop; only started when installed and on.
- Hermes' own terminal stays under Hermes' approvals (`deny` on the unattended API surface), so Hermes' power over
  the computer goes through Jarvis's tools, where Jarvis's safety lists apply.
- Thread safety: bridge calls run on HTTP threads, like Telegram and the phone; ToolBox is already used that way.
- The MCP protocol version: the server answers with the version the client asked for (the methods used are the same
  in every version) and Streamable HTTP's optional GET stream gets 405, which the spec allows.

## 6. How it is coded (per item)

1. `decide(self, tool, source="ai")`: after the existing full-control check, `source == "hermes" and
   self._hermes_control()` returns "auto" unless the tool is in `ALWAYS_ASK`. `call()` passes `source`.
2. `JarvisBridge(tools, token_loader, hermes_control)`: ThreadingHTTPServer like `NexusServer`; POST `/mcp` reads one
   JSON-RPC message (or a batch), answers JSON; notifications get 202. `tools/call` returns
   `{"content":[{"type":"text","text":json}], "isError": bool}`.
3. `find` scores each declaration by word hits in name (x3) and description; returns the top `limit` (default 8,
   max 20) with `to_json_schema` parameters.
4. Config merge with PyYAML `safe_load`/`safe_dump` into `JarvisBooks\hermes\config.yaml`, backup kept as
   `config.yaml.bak`. Start: `subprocess.Popen([hermes, "gateway", "run"], env=clean_env, creationflags=
   CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS)`, stdout to `hermes\jarvis-gateway.log`, pid in
   `hermes\jarvis-gateway.json`; ready when `/health` answers within 90 s.
5. Relay `route()` returns `"hermes"`; the bridge thread calls `hermes.ask(text, "telegram")`.
6. Tools follow `million_tools.py`'s pattern (`_decl`, mixin, levels in `TOOL_LEVELS`).
7. Tab follows `million_tab.py` with `run_async`.

## 7. Results

- Unit and integration tests: tests/test_hermes.py (39 tests: gate, bridge over real HTTP, Ergo-only config, no
  secrets in files, gateway start/adopt/stop/timeouts, client errors, Telegram text and voice routing, tools, tab).
- Real check on the VM: Jarvis's HermesManager started Hermes v1.0.3 (local source) on Ergo 1.0 in 4 s; asked to list
  the books and add a note, Hermes made 2 bridge calls (`list_books`, `add_note`), named both books and the note was
  in Jarvis's database. After `Studio.close()` the gateway was gone. The Ergo key was in no file under the Jarvis or
  Hermes data folders.
- Not checked yet: the Windows installer on the laptop and a real Telegram message.
