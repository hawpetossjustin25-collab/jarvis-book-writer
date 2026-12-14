# Deep doc: OpenClaw inside Jarvis Book Writer (replacing Hermes Agent)

## 1. What Justin asked

> "your going to have to add a new catagory for hermes agent in the jarvis book writer an after you add hermes agent
> you have to make sure it can use tellagram an we can add our ergo for heremes agent to run on an let hermes agent
> have full controle of jarvis the book writer an find a smart way for hermes to use jarvis feature"

Telegram choice: "Use my Jarvis bot: messages starting with "Hermes" go to Hermes, all in one chat".

Then: "would open claw be better", and after the comparison: "yes an what ever one is better for token usage we will
keep". Standing rules: Ergo 1.0 only, no automatic fallback; everything stays in Jarvis; tests for every change.

## 2. The measurement that picked OpenClaw

Both agents ran on this VM against the same fake Jarvis (two books) through the real Jarvis bridge, with Ergo 1.0 and
a pass-through proxy that recorded Ergo's own `usage` numbers (no keys logged).

| Same job | Hermes v1.0.3 | OpenClaw v2026.12.11 |
|---|---|---|
| "Say hello" | 10,800 tokens, 2 calls | 7,020 tokens, 1 call |
| List the books and save a note | 61,977 tokens, 6 calls | 41,979 tokens, 5 calls |
| Same job, OpenClaw's own tools off | | 36,621 tokens |

Hermes sent about 35,000 characters of tool descriptions per call and an extra call to title each chat; OpenClaw
about 18,600 (fewer with its own tools denied). Trade-off: OpenClaw's gateway used about 1.5 GB of memory, Hermes
about 330 MB; Justin was told and kept the token winner.

## 3. What OpenClaw is

OpenClaw (github.com/openclaw/openclaw, MIT, TypeScript, needs Node.js >= 24.16) is an agent with a local
**gateway**: one long-running process that holds sessions, models, tools, MCP servers and chat channels. Facts used
here, from its docs at the tag:
- Config: one JSON file (`OPENCLAW_CONFIG_PATH`), state in `OPENCLAW_STATE_DIR`, home in `OPENCLAW_HOME`.
- `openclaw gateway run --port N --bind loopback --auth token` with the token in `OPENCLAW_GATEWAY_TOKEN`;
  `gateway.mode: "local"` is required to start.
- `POST /v1/chat/completions` (enabled by `gateway.http.endpoints.chatCompletions.enabled`), `model` is an agent
  target (`openclaw/default`), the `user` field keeps a stable session. `/healthz` is the liveness check; `/v1/models`
  needs the token.
- Custom providers: `models.providers.<id>` with `baseUrl`, `apiKey` (`${ENV}` allowed), `api: "openai-completions"`,
  `models[]`. Model choice: `agents.defaults.model = {primary, fallbacks}`; `fallbacks: []` means strict.
- MCP: `mcp.servers.<name> = {url, transport: "streamable-http", headers}`.
- Tool policy: `tools.exec.mode: "deny"`, `tools.deny` with groups (`group:runtime`, `group:fs`,
  `group:automation`, ...). `group:plugins` holds the MCP tools, so it stays allowed.
- Memory dreaming (background model calls) off: `plugins.entries.memory-core.config.dreaming.enabled: false`.

## 4. Design

The Hermes design stays; only the agent behind it changes.

- **Bridge** (`openclaw/bridge.py`, unchanged design): MCP server on 127.0.0.1:8771/mcp with `jarvis_overview`,
  `jarvis_find_tools`, `jarvis_use`. Calls run `ToolBox.call(..., source="openclaw")`. Sealed bearer token, local
  Host/Origin only, exclusive port on Windows. `openclaw_*` tools hidden.
- **Full control**: setting `openclaw_full_control` (default on) auto-approves calls with source `openclaw`;
  `ALWAYS_ASK` tools still ask; catastrophic refusals stay inside the tools.
- **Manager** (`openclaw/manager.py`):
  - Folder `JarvisBooks\openclaw` (config `openclaw.json`, `state\`, `workspace\`, `node\`, `npm\`).
  - Install (Windows, no admin): Node.js 24.24.0 win-x64 zip, SHA-256 checked against nodejs.org's SHASUMS256.txt,
    zip entries checked to stay in the folder; then `npm install --global --prefix openclaw\npm openclaw@2026.12.11`.
    Run as `node.exe <prefix>\node_modules\openclaw\openclaw.mjs`, so the gateway's pid is node itself.
  - `configure()` at every start: Ergo as the only provider, `fallbacks: []`, per-agent models forced to Ergo,
    image/PDF model overrides removed, gateway local/loopback/token/port 18799 (not 18789, so a separate OpenClaw
    keeps its port), chat endpoint on, `jarvis` MCP server, `skipBootstrap`, dreaming off, Telegram channel removed,
    `tools.exec.mode: deny` and `tools.deny` += runtime, fs, automation (incl. its self-settings tool, which could
    add a model), ui, nodes, github, messaging, media. Other settings kept; an unreadable file is replaced and kept
    as `.bak`. Workspace `AGENTS.md` = Jarvis guide (short, it is sent with every call).
  - Secrets only in the gateway environment: `ERGO_API_KEY`, `OPENCLAW_GATEWAY_TOKEN` (sealed in
    `openclaw_gateway.key`), `JARVIS_BRIDGE_TOKEN`. Removed: Telegram, other model keys, other `OPENCLAW_*`,
    Discord/Slack.
  - Ownership: the token and prompts only go to the gateway Jarvis started (this run's process or the pid in
    `jarvis-gateway.json` when it is alive and accepts the token). Something else on the port: refuse.
  - Hidden, below-normal priority; stops with Jarvis.
- **Telegram**: "OpenClaw ...", "open claw ...", "switch to OpenClaw", replies to `[OpenClaw]` messages; answers
  from a worker thread, split to Telegram's size; approval questions with Yes/No buttons or a short typed yes/no.
- **Jarvis to OpenClaw**: `openclaw_status` (Read), `openclaw_task` (System, background job, answer also on
  Telegram), `openclaw_setup` (System: install, start, stop, restart, configure).
- **Tab** "OpenClaw": status, Install/Start/Stop, "Start OpenClaw with Jarvis", "OpenClaw has full control of
  Jarvis", chat.
- **RSI**: `manager.py` and `bridge.py` protected in `.rsi.json` (Ergo-only, keys, auth); a goal to make OpenClaw
  use Jarvis in fewer steps and tokens through the guide, tools, tab and routing.

## 5. To-do list

1. [x] Rename the Hermes package, tools, tab, settings, Telegram target and tests to OpenClaw.
2. [x] manager.py: Node.js + npm install with checksum, JSON config merge (Ergo only, tools denied, MCP), env,
       command, gateway start/adopt/stop, client (`openclaw/default`, `user` session, `/healthz`, `/v1/models`).
3. [x] guide.py: workspace AGENTS.md instead of a Hermes skill.
4. [x] telegram_relay.py: "open claw" spelling.
5. [x] .rsi.json: protect manager.py and bridge.py; OpenClaw goal.
6. [x] Tests: config, env, install (checksum, bad zip, offline, npm failure, timeout), find, start command, client.
7. [x] Real check on the VM: Jarvis's OpenClawManager starts the pinned OpenClaw on Ergo; it lists the books and
       saves a note through the bridge; the key is in no file; the gateway ends with Jarvis.
8. [ ] AGENTS.md section, PyYAML removed, full suite until it passes, PR #32 updated, CI, review.

## 6. Whole-plan review

- Ergo only holds three ways: the only provider is Ergo, `fallbacks: []`, and no other model key is in the
  environment; OpenClaw's self-settings tool is denied so it can't change that, and Jarvis rewrites it at start.
- Telegram: OpenClaw never gets the bot token and its Telegram channel is removed, so Jarvis stays the only reader.
- OpenClaw's shell and file tools are off, so all its power goes through Jarvis's gate and refusal list.
- Memory: 1.5 GB on a 16 GB laptop; it only runs when installed and turned on, at below-normal priority.
- npm downloads the package and its dependencies from the npm registry over HTTPS with npm's integrity checks; the
  version is pinned. Node.js is checked against nodejs.org's published SHA-256.
- Cancelling an `openclaw_task` mid-run marks the job cancelled but the gateway finishes its turn (as with Hermes);
  left for a separate change.

## 7. How it is coded

- `find_openclaw(home)` returns a command list: `JARVIS_OPENCLAW`, then Jarvis's node + `openclaw.mjs`, then PATH.
- `ergo_only(cfg, bridge_url, workspace, port)` deep-copies and sets each section with `_section()` (replaces
  non-dict values), so odd user configs can't crash it.
- `install()` uses an injectable `http` (requests) and `run`; the zip is streamed while hashing, then extracted to
  `node.tmp` and moved into place only after the hash and paths check out.
- `start()`: `[*cmd, "gateway", "run", "--port", PORT, "--bind", "loopback", "--auth", "token"]`, log in
  `jarvis-gateway.log`, pid in `jarvis-gateway.json`, ready when `/healthz` and `/v1/models` (with the token) answer.

## 8. Results

- Unit and integration tests: tests/test_openclaw.py (config, env, install with checksum and bad downloads, find,
  gateway start/adopt/stop/timeouts, ownership, client, Telegram text and voice routing, approvals, tools, tab).
- Real check on the VM: Jarvis's OpenClawManager started OpenClaw 2026.12.11 on Ergo 1.0 in 6 s (config: provider
  `ergo` only, `fallbacks: []`). Asked to list the books and add a note, it made 2 bridge calls (`list_books`,
  `add_note`), named both books and saved the note. After `Studio.close()` the gateway was gone. The Ergo key was in
  no file under the Jarvis or OpenClaw folders.
- Not checked yet: the Windows install on the laptop and a real Telegram message.
