# Jarvis Book Writer: brief for coding agents

Read this before changing anything. It says what the app is, how it is built, how to test and install it, and
what is unfinished. The owner is Justin (GitHub `hawpetossjustin25-collab`). He is not a programmer: explain
results in plain words and do the setup yourself instead of asking him to.

## What it is

One Windows desktop app (PyQt6, Python 3.12) where Jarvis, a voice and chat assistant, writes and manages
books and also runs Justin's computer, the web, research and tax-sale deal finding. **Every new feature goes into
this app, never a separate one** ("keep evrything with jarvis").

## Where things are

| What | Where |
|---|---|
| Code (GitHub) | https://github.com/hawpetossjustin25-collab/jarvis-book-writer, branch `main` |
| Installed app on the laptop | `%LOCALAPPDATA%\JarvisBookWriter\app` (replaced by every install; don't edit it in place) |
| Books, settings, keys | `%LOCALAPPDATA%\JarvisBooks` (`library.db` SQLite WAL, DPAPI-sealed `gemini.key` and `groq.key`) |
| Readable Markdown copies | `OneDrive\Documents\Jarvis Books` (`_Research` holds the researcher's notebooks) |
| Install, check scripts, logs | `%LOCALAPPDATA%\DevinConnect` (`jb_res_install.ps1` pins a commit in `$sha`; logs `install.log` (UTF-16), `res_install.log`, `res_check.out`) |
| Python | `%LOCALAPPDATA%\Programs\Python\Python312\python.exe` |
| Local models | Ollama on `localhost:11434`: `qwen3:4b-instruct-2507-q4_K_M`, `hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M` (send `"think": false`) |

The laptop is an Intel i3-7100U with 2 cores, 16 GB RAM and no GPU, so local models are slow (about 4 tokens a second).

## Layout

```
jarvis_books/
  studio.py     wires everything together (engines, brain, researcher, upgrader, planner)
  llm/          adaptive engine: gemini.py, groq.py, local.py (Ollama), brain.py (fallback between them),
                discovery, capabilities, sizing, quotas, monitor, versioned config with rollback
  assistant/    tool declarations + permissions.py (yes/no gate in code), computer/desktop/planner/research tools
  computer/     files, terminal, web.py (search, read pages, downloads, GitHub), desktop control, OCR,
                taxliens.py (DeKalb, Fulton, Maricopa, Hennepin), online_sales.py, deal_scan.py
  nexus/        NEXUS OS1 (web explorer + searchable page graph, nexus.db, self-improvement), OS2 (sourced
                facts), OS3 (tool registry), the local NEXUS API and the Collective (coordinator,
                task queue, scheduler, workers; collective.db), Model Hub + DeepRAM (models.db) and the
                Release Center (releases.db, app\version.json), see jarvis_books/nexus/README.md
  matter/       The Matter Compiler game (Games tab): world.py daily simulation (2 work days a calendar
                day, births/deaths on the calendar, 3x population), game.py save + real-clock
                pace (40 s a game day) + Real-World Acceleration, store.py matter.db, people.py
                (everyone a permanent number; an invention rated 60+ earns a name and a place in the Collective)
  quality/      the games' test suite (UQIE): profiles by object type, 9 states, checks, repair, quality.db;
                assets.py (glTF/GLB, PNG, .kra, .ptex, Godot scene refs), apps.py (Blender/Godot/Krita/MM
                adapters, Blender->Godot transfer test), schedule.py QualityClock (setting game_tests)
  research.py   24/7 background researcher (topics, interest detection, sourced findings, ResearchClock)
  upgrade.py    self-upgrade: edits a copy, runs the full test suite, retries until it passes
  writer/ craft/ memory/ storage/ audio/ voice/ publish/ export/ ui/   books, memory, narration, UI tabs
tests/          pytest suite (fake Gemini in tests/fakes.py, runs offline)
```

## Rules for changes

- Production quality only: real structure, no stubs or scaffolding, and tests that prove it works.
- Run the whole suite before saying anything works: `QT_QPA_PLATFORM=offscreen python -m pytest -q`
  (on Windows leave `QT_QPA_PLATFORM` unset). Add tests for every change.
- Any LLM work follows the adaptive engine: detect the model, size prompts to its real limits, fall back, and
  never hardcode budgets.
- Never commit, print or log keys. They live sealed in `%LOCALAPPDATA%\JarvisBooks`.
- Keep the permission gate: Change, Outside world and System tools wait for Justin's yes unless he turned on
  Full control. Catastrophic actions stay blocked even then.
- Tax-sale amounts: keep exact amounts (DeKalb tax due, GovEase starting bids) separate from estimates
  (Fulton and Maricopa yearly tax from assessed value). Never make up prices or coverage.
- Only report what you actually saw in test output or logs.

## Brains

- **Gemini** (free key) is the main brain for chat, voice (Gemini Live), writing, TTS and upgrades. The free daily
  quota runs out.
- **Groq** (free key, `openai/gpt-oss-120b` for chat, `openai/gpt-oss-20b` for research): about 8,000 tokens a
  minute. That's fine for chat and research but too small for upgrades.
- **Qwen3-4B** on the laptop: the researcher's default brain, and it writes upgrades after Gemini has been out for
  2 hours (`FALLBACK_AFTER_S` in `upgrade.py`).
- **LFM3** on the laptop: last-resort backup.
- **Amazon Ergo 1.0** (`llm/ergo.py`, paid per token, Justin's Bedrock API key sealed as `ergo.key`, or
  `AWS_BEARER_TOKEN_BEDROCK`): Bedrock's OpenAI-style endpoint in **us-east-2 only** (his AWS organization's policy
  refuses bearer keys in other regions), model `us.amazon.ergo-1.0`, tools and JSON work, `/models` is 404. Context is
  at least 1M tokens; requests use a fifth and halve on "context window". It answers only when picked (brain `ergo`,
  research_brain `ergo`) and then alone: it is never anyone's automatic stand-in and nothing stands in for it (Justin:
  no automatic fallback). 2 a Million thinks with only Ergo whenever the key is saved (`Researcher.think_ergo_first`);
  a round Ergo can't answer fails and is retried later. Tests: tests/test_ergo.py.

## Done and tested on the laptop

Long books (thousands of chapters), long-term memory and recursive learning, reading speed, character voices
stages 1 and 2, computer control with a Full control switch, web search, downloads and GitHub, the planner,
reminders and alarm, self-upgrades that keep fixing until the tests pass, tax sales (Atlanta/DeKalb and Fulton,
Phoenix/Maricopa, Minneapolis/Hennepin, any state, online auctions), the nationwide best-deals scan, clickable
links, the researcher's interest detection, and Groq chat with Gemini taking over.

## Jarvis Voice (window closed)

Closing the window doesn't quit Jarvis when the "Jarvis Voice when closed" switch (setting `voice_helper`, on by
default) is on: the same process hides the window, keeps listening for "Hey Jarvis" and shows an icon by the clock
(`ui/background.py` `VoiceTray`; Open, Listen, Quit Jarvis). It's the same Studio, voice bridge, tools, memory and
yes/no gate, so the window opening is the hand-off: the voice chat carries on and the wake word goes back to the
window's own switch. Yes/no questions also pop up by the clock while hidden. Voice can open the window
(`app_action show_window`, or any `open_tab`) and hide it (`hide_window`). Only one Jarvis runs per Windows user
(`SingleInstance`, a QLocalServer): the desktop icon tells the running one to show its window; restarts pass
`--replace` so the fresh copy takes over. `autostart.py` writes the per-user Run key (`JarvisVoice`): pythonw runs `jarvis_books_voice.pyw` in the app
folder, which starts `--background` (no admin; a file keeps the entry under Windows' 260-character limit). Only the
real app changes it, never tests. Install scripts stop Jarvis by matching `*jarvis_books*`. Tests: tests/test_voice_helper.py.

Freezes on the laptop: every Ollama call goes through `OllamaClient` (`llm/local.py`). It refuses to load a model
that doesn't fit in the RAM and commit (RAM + page file) free right now plus `LOAD_HEADROOM` (kind `unavailable`;
a model already in memory keeps answering), and `RunnerPriority` puts Ollama's server and runners below normal
priority (Jarvis also starts Ollama that way): on the 2-core laptop a runner at normal priority paging memory
stalled the whole computer for 25-60 s. `watchdog.py` says when all of Jarvis was paused, not just the window,
and logs slow Python garbage collections. The mic watchdog reads sound waiting unread, ignores checks that ran
late and backs off on a quiet mic instead of reopening it every few seconds. Tests: tests/test_ollama_memory.py,
tests/test_watchdog.py.

## InsanePrime (game studio tab)

`jarvis_books/insaneprime/` (spec: Justin's `INSANEPRIME_IDE_SPEC.md`, built inside Jarvis, not as a separate app).
`workspace.py` makes and opens game workspaces (design/, assets/source and assets/export, a Godot 4.8 project from
`template/`, notes/tasks.json and notes/activity.jsonl, `insaneprime.project.json` with relative paths, schema 1),
keeps recent games and chosen app paths in `JarvisBooks\insaneprime.json`, and starts Godot, Blender, Krita and
Material Maker with argument lists only. Games go in `OneDrive\Documents\InsanePrime Games` by default.
`drafts.py` is reviewed changes: a diff first, saved only after a yes, refused when the file changed since (sha256),
old file kept in notes/backups. `guides/game_making.md` holds the lessons. Tools: `assistant/insaneprime_tools.py`
(`insaneprime_*`), tab: `ui/insaneprime_tab.py`. `plan.py` reads the next steps (design, art, godot, test) from what is still a placeholder in
the workspace. Draft paths are judged after resolving `..` and links, and everything under notes/ must stay inside
the game. `insaneprime_check` is Outside world because Godot's import runs project code. Justin plays with an Xbox controller (REMATCH Advanced): the template binds every action to the Xbox layout as well as keys (left stick moves at the speed of its tilt, right stick or arrow keys turn and tilt the camera, A jumps), and Zubzero's rules (`takeover.RULES`, `guide.py`) require that in every game. Tests: tests/test_insaneprime.py (real Godot checks skip without it).

## Tell Jarvis queue and plan gate

Background jobs (`jobs.py` `JobManager`) share 2 slots, except upgrade builds (`UPGRADE_KINDS`):
they take turns in their own line, so they never hold up a game build or a chapter.
Tests: tests/test_jobs.py.


All of Jarvis's bigger jobs (books, upgrades, research, computer jobs) go through one persistent queue: the
InsanePrime engine (`insaneprime/work.py`) on a `Desk` rooted at `JarvisBooks` (state in `JarvisBooks\jarvis`),
tools `jarvis_tell/queue/work/checkpoint/work_plan/work_review` (`assistant/work_tools.py`) and the Tell Jarvis
tab (`ui/tell_panel.py`, shared with the InsanePrime tab). While a task is active, `ToolBox.call` refuses every
Change/Outside/System tool until its plan and second review are saved; the yes/no gate still runs after that.
Tests: tests/test_jarvis_work.py.

## Phone app

`jarvis_books/phone.py` + `jarvis_books/phone_app/` (PWA). `PhoneServer` listens on 127.0.0.1:8765 and runs phone
messages through `Studio.phone_assistant` (same tools, memory and yes/no gate; channel "phone"). `Tunnel` runs
Cloudflare's free quick tunnel (cloudflared, downloaded to `JarvisBooks\bin`), so no router ports are opened. The
link is `https://<random>.trycloudflare.com/#c=<8-digit one-time code>`. cloudflared runs detached and outlives
Jarvis (`JarvisBooks\bin\cloudflared.json` records pid, port, host): a restarted or reinstalled Jarvis on the same
port takes it back after checking `/api/hello` through it, so the link and the home-screen app keep working. Turning
the phone setting off ends it. The link only changes when cloudflared dies (e.g. a reboot); Jarvis then sends the
new link on Telegram. Ask Jarvis "phone link" (tool `phone_link`) or see Settings. Only
token hashes are stored (meta `phone.devices`). Tests: tests/test_phone.py (PHONE_AUTOSTART is off in tests).

Hands-free (the header button) works like the desktop's live voice: the app listens with the phone's speech
recognition, sends what was said, plays the reply from `POST /api/speech` (MP3 in the Settings Edge voice, made once
per turn by `Studio.voice_notes`; the phone's own voice if that fails) and listens again. Spoken yes/no answers an
open gate question; "stop listening" ends it. It only listens while the app is on screen (browsers stop the
microphone when hidden or locked), and it doesn't listen while Jarvis talks, so tap Interrupt to cut him off.
Browser tests: tests/test_phone_voice.py (Playwright, fake microphone and speaker).

## Android phone control

`jarvis_books/phone_agent/` is a helper that runs in Termux on Justin's Android (stdlib Python). It pairs with
the phone server as an `agent` device and long-polls `/api/agent/next` through the same Cloudflare link; the laptop
side is `phone_device.py` (`DeviceLink`) and the tools are `assistant/phone_device_tools.py` (texts, calls,
contacts, notifications, Termux terminal, open apps/links, read the screen, tap, type, keys/swipes). Screen control
uses adb over Android's wireless debugging to the same phone. `phone_setup` gives the one-line Termux command.
After a laptop reboot the link changes; Jarvis sends `jarvis-link <host>` on Telegram for Termux.

## Agent S

`jarvis_books/agent_s/` runs Agent S3 (simular-ai/Agent-S, the `gui-agents` package, installed with
`requirements-agent-s.txt`) inside Jarvis. "Switch to Agent S" / "back to Jarvis" (typed or spoken; tool
`switch_assistant`, meta `assistant.active`) hands the chat to it; voice keeps Jarvis's voice because Agent S has
none. Each task (`agent_s_task`, System level) waits for one yes unless Full control is on; Jarvis's refusal list
(`computer/terminal.assess`) still stops drive wipes. `windows.py` replaces what Agent S lacks on Windows: its
/bin/bash code runner (Git Bash, else PowerShell), its Mac/Linux-only yes/no dialog, and the Win+D app switch.
It uses the first OpenRouter key in the key switcher (main model `openai/gpt-4.1-mini`, grounding
`bytedance/ui-tars-1.5-7b`; settings `agent_s_model`, `agent_s_ground_model`). Tests: tests/test_agent_s.py.
`switch_assistant` also takes `openclaw`: the chat then goes to `OpenClawManager.ask` (one session per chat channel)
and voice is told to use `openclaw_task` (`OPENCLAW_NOTE`), until "back to Jarvis". Agent S can't think with Ergo:
Ergo 1.0 answers `Model does not support Image modality` to a picture.

## Agent S, the Game Studio apps and self-fixing

- **Agent S** (`jarvis_books/agent_s/`, tools in `assistant/agent_s_tools.py`): Simular's computer-use agent,
  pinned in `requirements-agent-s.txt`. "switch to Agent S" / "back to Jarvis" (typed or spoken) changes who
  answers; Agent S speaks with Jarvis's voice. Its code runs through `WindowsController` (Git Bash, else
  PowerShell on Windows) and Jarvis's terminal block list; each task is one System yes/no. Tests: tests/test_agent_s.py.
- **Game Studio apps** (`jarvis_books/studio_apps/`, tools in `assistant/studio_app_tools.py`): one API for
  Godot 4.8 (headless GDScript, scripts with rollback, scenes, project settings, import, tests, export), Blender
  (background bpy, primitives with materials, .glb export), Krita (.kra export), Material Maker (.ptex to Godot
  maps), the game's art sync, and finished books to games (Worldcraft `book read/design/build/rights`). Guides
  per app and topic are in `studio_apps/guides/*.md`; `agent_s_context(task)` puts the API and guide in front of
  Agent S tasks that name an app. Command line: `python -m jarvis_books.studio_apps <call> '<json args>'`.
  Apps are found via `JARVIS_GODOT`/`JARVIS_BLENDER`/`JARVIS_KRITA`/`JARVIS_MATERIAL_MAKER`, PATH, then
  `GameDev\Tools`; the project via `JARVIS_GAME_PROJECT` or `GameDev\GameStudioFoundation`. Every call on a game's files (`GAME_CALLS`: godot_*, blender_*, krita_export,
  material_maker_export, studio_open) also takes `game`: an InsanePrime game's name (through `StudioHub.find_project`)
  or folder, or any folder with project.godot; relative paths are then inside that game's Godot project. Reads are free,
  changes need a yes, running code inside Godot or Blender is System. Material Maker needs a GPU (Vulkan or
  OpenGL 3); on a headless machine its export fails and says so. Tests: tests/test_studio_apps.py (real Godot
  and Blender runs where installed).
- **Horde3D model checker** (`studio_apps/horde3d.py`, tools `horde3d_check` (Safe) and `horde3d_install`
  (System)): the official Horde3D v2.1.0 engine as an extra check next to Godot. A .glb is written as COLLADA,
  converted by Horde3D's ColladaConv and drawn by `h3dcheck` (built by InsanePrime's `horde3d/build_kit.py`; CI
  there keeps the Windows kit as the `horde3d-kit-win-x64` artifact). The kit is shared with InsanePrime in
  `%LOCALAPPDATA%\InsanePrimeStudio\horde3d` (or `JARVIS_HORDE3D`). Game Tests' Horde3D adapter draws a 2 x 4 x 1 m
  box and passes only when it loads cleanly, is drawn lit and has that size. A kit with `h3dkit` (both programs as one
  library) runs them inside Python through `studio_apps/horde3d_run.py`, because Windows Smart App Control blocks the
  unsigned programs but lets Python load the library. Tests: tests/test_horde3d.py.
- **Self-fixing** (`assistant/self_fix.py`): an "I can't" answer from Jarvis or a failed Agent S task starts an
  upgrade (upgrade.py) that finds the missing code and builds it until the full suite passes; a limit that stops
  Justin twice starts an upgrade that removes or loosens it. Counts are in meta `self_fix.blocks`; one upgrade
  per limit per 6 hours; setting `self_fix` false turns it off. Catastrophic-command refusals are counted but
  never loosened, and installing still waits for a yes. Tests: tests/test_self_fix.py.

## GitHub scout and parts catalog

`jarvis_books/scout/` + `assistant/scout_tools.py`. `ScoutClock` searches GitHub once a day (setting `scout`) for
the author's watched topics only (the limits `SelfFixer` counted come from his own requests, so they are searched
only when he starts a scan himself), ranks projects (`score_repo`: stars, recent work,
licence, fit) and sends new copyable finds on Telegram. `take_part` (CHANGE, a background job) checks the licence
is in `PERMISSIVE`, sparse-clones the exact commit (ZIP fallback), copies only the asked files plus the LICENSE/NOTICE
into `JarvisBooks\parts\store\<id>` (`parts.db` records repo, commit, licence, files, SHA-256), and always deletes
the download. Symlinked files are never kept. `use_part` (SYSTEM) turns a stored part
into a normal self-upgrade request with whole files (a big part is built a few `files` at a time) and asks for the
licence as a header comment in the new .py files, since the builder only edits .py. Tests: tests/test_scout.py.

## Sports Betting

`jarvis_books/betting/` + `ui/sports_tab.py` (tab "Sports Betting") + `assistant/betting_tools.py` (`sports_*`,
`kalshi_*`). Its own `JarvisBooks\betting.db`. Play money and public read-only data only: there is no account,
order or real-money code anywhere, and every number comes from code (no LLM).
- MLB Betting Simulator (`simulator.py`): $6,000.00, replay from today minus 5 years through real MLB game days
  (MLB Stats API, free), then live. Forecast `forecast.py` (`mlb-elo-v1`) uses only games final before the game's
  day. Odds come only from The Odds API (key saved as `the-odds-api` in Settings > API keys or the tab); past
  odds need its paid history plan. No key = no new prices (already-saved real prices stay usable), never made-up odds.
- Kalshi RSI Scanner (`tracker.py`, from Justin's sports_bet_learning_tracker.py): daily (`TrackerClock`) saves
  every open Kalshi market in every category (resumes a partial scan from its cursor), grades after settlement
  (catch-up from the oldest unsettled quote), ranks with a Wilson lower bound from earlier settled results only.
  Kalshi ranking needs Justin's fee estimate (`kalshi_settings`); Kalshi's fee formula isn't in its API docs.
- Tests: tests/test_betting.py (fake feeds, offline).

## AI Tutor / Teacher and the category rows

`jarvis_books/tutor/` (`store.py` TutorStore in `JarvisBooks\tutor.db`: courses, lessons, quizzes, answers,
sources; `teacher.py` Teacher), tab `ui/tutor.py` ("AI Tutor"), tools `assistant/tutor_tools.py` (`tutor_*`;
only `tutor_delete` and `tutor_reteach`, which erase saved answers, need a yes). A course starts with research through the same `Web` and `Researcher` as the
Research tab: pages read on the web plus the researcher's notes become the course's numbered sources, and the
subject becomes a researcher topic so its notes keep growing. Lessons, quizzes and answers come from the Brain
(roles planner/writer/summarizer/chat) with JSON schemas, the sources as numbered prompt sections the engine trims last-first; a cited source number that isn't in the list is dropped,
and with no sources the prompt says it's general knowledge. A lesson is mastered when every quiz question was last
answered right. The window's categories are `ui/category_bar.py` CategoryBar: buttons on at least two rows that
wrap further when narrow, driving the QTabWidget whose own one-line bar is hidden. Tests: tests/test_tutor.py,
tests/test_gui.py.

## 2 a Million

`jarvis_books/million/` + `ui/million_tab.py` (tab "2 a Million") + `assistant/million_tools.py` (`million_*`; the
NEXUS bot on Telegram, voice and the phone use the same tools). Its own `JarvisBooks\million.db`. `MillionClock`
(setting `million`, minutes `million_pace`) runs a round every few minutes forever and waits while the researcher
would (voice, Brain Lab) or is mid-round; it thinks with the researcher's brain (`Researcher._think`) and reads
pages with `Web.research` plus the researcher's saved notes. Rounds take turns: discover ways to $1 million
(countries x angles, or what Justin asked it to learn), verify a way (a case counts only if its page says a
million; 3 cases on different websites = proven, the catalog), write a plan into a free slot, or work a plan.
Each money tier has its own 8 plan slots (tier 1: 1-8, tier 2: 9-16, tier 3: 17-24; `store.tier_of`), filled tier 1
first; each tier picks ways on its own (the same way can run in all 3) and its money goes only to its own plans
(ledger column `tier`, a pool per tier, `_share_pool` per tier), so each tier's results stand alone. A plan is
judged (retire after 30 days, idle 45) only from when its tier first gave it money (`funded_at`), and only plans with
cash or goods get work turns. `leaderboard()` (Leaderboard page, `million_leaderboard`) ranks the tiers and every plan
by money made with all details and time lengths (`span`).
Practice money only, with real-money rules in code: tier 1 is $5,000 seed at the start and each calendar month
for 4 months (ledger kind `grant`); tier 2 is $2,000 every 14 days forever from the end of tier 1 (`grant2`,
`tier2_due`); tier 3 is $10,000 every 6 calendar months forever from the end of tier 1 (`grant3`, `tier3_due`);
missed payments after a sleep are paid at once in one message; buys and sales only at a US-dollar price written on a page read that round (sales only from a
page saying "sold"); every fee/shipping/tax an amount or percent on its page; goods arrive after 2+ days, sale money
after 2+ days; plans losing half after 30 days or idle 45 days are retired with a lesson; $1M in cash records a win
and starts a new run. Ways needing what Justin lacks (profile limits: no GED, no driver's license) are set aside.
Justin's own ideas (`OWNER_IDEAS`: oil and gold bought abroad and sold in the USA; `million_idea` adds more) get
plan slots and verify turns before researched ways. The "compare" turn prices goods bought abroad and sold in the
USA (`goods` table; shipped in, or 1-2 pieces carried back on a trip, which must include a sourced flight), with
both prices, every import and selling cost from the pages read, and ranks them by profit (`million_imports`, the
Imports page); the top ones go into new plans' prompts. Best US states (`US_STATES`, `_states`): verify and
price answers name states with why and a source; a state is kept only if it's real and its page names it. Ways
collect them, a plan runs in the ones it picks (else its way's first 3), goods keep the best states to sell in.
New countries: a discovered way's country that its page names and isn't in `COUNTRIES` joins `countries_found`
and `country_queue` gets one discover round per angle there next; the catalog counts proven ways `by_country`.
Updates go through `TelegramBridge.notify`.
GitHub copy (keeps going with the laptop off): `million/sync.py` + `million/cloud.py` +
`.github/workflows/two-a-million.yml`. The database travels, compressed and locked with the owner's sync key
(Fernet; `million_sync.key` DPAPI-sealed, the `MILLION_SYNC_KEY` secret) because the repo is public, on the
`million-state` branch: one commit (state.json + million.db.enc) replaced on every save with `--force-with-lease`,
so nobody overwrites work they didn't read. Jarvis (`MillionSyncClock`, autostart `MILLION_SYNC_AUTOSTART`) reads
it at start (rounds wait for that), saves every 30 minutes as holder "laptop", and lets go ("none") at shutdown; a
turned-off 2 a Million is saved as paused. The hourly job runs up to 4 rounds only when the laptop's heartbeat is
older than 75 minutes, thinks with Ergo 1.0 alone when `AWS_BEARER_TOKEN_BEDROCK` is set, else Gemini (`MILLION_GEMINI_KEY` first) then Groq, texts through Telegram secrets or leaves an outbox Jarvis sends,
and its log shows counts only. If both sides did rounds, the copy with more rounds wins and the other is kept in
`JarvisBooks\million_sync`. One-time setup on the laptop (needs a GitHub login in Git Credential Manager and `gh`):
`python -m jarvis_books.million.sync setup` sets the secrets. Tests: tests/test_million.py,
tests/test_million_sync.py (a local bare git repo), tests/test_gui.py.

## VS Code: the Ergo chat opens at start

`vscode/jarvis-ergo-chat/` is a small VS Code extension (plain JavaScript, no dependencies) that opens Cline's chat,
set up to use only Amazon Ergo 1.0, with the cursor in its message box every time VS Code starts
(`onStartupFinished`; `claude-dev.SidebarProvider.focus`, then `cline.focusChatInput`, tried again while the
webview isn't ready). "Jarvis: Open Ergo chat" opens it again; setting `jarvisErgoChat.openOnStartup` turns it off.
It writes to the "Jarvis Ergo chat" output channel. Build: `npx @vscode/vsce package --no-dependencies` in that
folder; install: `code --install-extension <vsix> --force`. Tests: `node --test` there, run by
tests/test_vscode_ergo_chat.py (skips without Node.js).

## OpenClaw

Justin calls it **Zubzero Studio**, the game maker of his business **Zubzero Games** (`openclaw.NAME`, `openclaw.BUSINESS`):
every message, the tab, the chat switch and Telegram ("Zubzero ...", "OpenClaw ..." still works) use that name;
the code, the installed program and its settings keep the name OpenClaw.

`jarvis_books/openclaw/` runs OpenClaw (v2026.12.11, MIT) inside Jarvis (deep doc: `docs/openclaw/deep-doc.md`). It
replaced Hermes Agent because it used about a third fewer Ergo tokens on the same jobs (measured: 7,020 vs 10,800
for "say hello", 41,979 vs 61,977 for list-books-and-note). Its gateway uses about 1.5 GB of memory (Hermes: 330 MB).
- **Bridge** (`bridge.py`): an MCP server (Streamable HTTP, JSON-RPC) on 127.0.0.1:8771/mcp, bearer token sealed in
  `JarvisBooks\openclaw_bridge.key`, local `Host`/`Origin` only, exclusive port on Windows. Three tools instead of all
  ~360 schemas: `jarvis_overview`, `jarvis_find_tools`, `jarvis_use` (runs `ToolBox.call(..., source="openclaw")`, so
  validation, the plan gate, the yes/no gate and the catastrophic refusals stay). `openclaw_*` tools are hidden from it.
- **Full control**: setting `openclaw_full_control` (default on) makes `PermissionGate.decide` auto-approve calls whose
  source is `openclaw`; `ALWAYS_ASK` tools still ask.
- **Manager** (`manager.py`): everything is in `JarvisBooks\openclaw` (`OPENCLAW_HOME`, `OPENCLAW_STATE_DIR`,
  `OPENCLAW_CONFIG_PATH` = `openclaw.json`). `configure()` rewrites at every start: the `ergo` provider (Ergo's
  OpenAI-style endpoint, `openai-completions`, key `${ERGO_API_KEY}`) as the only provider, `fallbacks: []`, the gateway
  on loopback port 18799 with token auth and `chatCompletions` on, the `jarvis` MCP server, `skipBootstrap`, memory
  dreaming off, Telegram channel removed, and OpenClaw's own tools denied (`tools.exec.mode: deny`, `tools.deny`:
  runtime, fs, automation incl. its self-settings tool, ui, nodes, github, messaging, media), so it acts only through
  Jarvis. The workspace `AGENTS.md` is the guide (`guide.py`). Keys go only in the gateway's environment
  (`ERGO_API_KEY`, `OPENCLAW_GATEWAY_TOKEN` sealed in `openclaw_gateway.key`, `JARVIS_BRIDGE_TOKEN`); Telegram, other
  model keys and other `OPENCLAW_*` settings are removed. The gateway (`openclaw gateway run`) runs hidden at
  below-normal priority, only a gateway Jarvis started (its pid) gets the token, and it stops with Jarvis. Install
  (Windows): Node.js 24.24.0 zip checked against nodejs.org's SHASUMS256 into `openclaw\node`, then
  `npm install --global --prefix openclaw\npm openclaw@2026.12.11`; Jarvis runs `node.exe ...\openclaw.mjs`.
  `JARVIS_OPENCLAW` overrides. Setting `openclaw` (default on) starts it with Jarvis (`OPENCLAW_AUTOSTART`, off in tests).
  Chat: `POST /v1/chat/completions`, model `openclaw/default`, `user` = `jarvis-<channel>` keeps each conversation.
- **Telegram**: "OpenClaw ..." (or "open claw ..."), "switch to OpenClaw" or a reply to an [OpenClaw] message go to it
  in the same bot chat (`telegram_relay.OPENCLAW`); the answer comes from a worker thread, split to Telegram's size.
- **Jarvis to OpenClaw**: tools `openclaw_status` (Read), `openclaw_task` (System, a background job whose answer also
  goes on Telegram) and `openclaw_setup` (System). Tab "OpenClaw" (`ui/openclaw_tab.py`). Tests: tests/test_openclaw.py.
- **RSI**: `manager.py` and `bridge.py` are protected in `.rsi.json`; a goal asks the RSI to make OpenClaw use Jarvis
  in fewer steps and tokens.

## OpenClaw makes games

`openclaw/games.py` (deep doc `docs/openclaw/game-making-deep-doc.md`): "make me a ... game" (`is_new_game`) to
OpenClaw in the laptop chat or on Telegram, or Jarvis's tool `openclaw_make_game` (System), starts `GameBuild` as a
job: a new InsanePrime workspace named from the idea (`game_name`), then one OpenClaw turn per stage (`STAGES`:
design, assets, models, art, scenes; every game is 3D) in the session `game-<id>`, a Telegram message after each, then `StudioHub.check_game`
(headless Godot) and fix turns until it opens: no round limit (Justin's rule), a "same problem" turn asks for
the real cause and a different fix, every `STILL_FIXING_EVERY` rounds Justin is told, and cancelling the job stops it.
Justin's coding rules are in the workspace AGENTS.md (`openclaw/guide.py` `WORKSPACE_GUIDE`), rewritten by `configure()`.
In the assets stage Zubzero only answers with the asset plan (`plan_from`; Jarvis saves it as `design/assets.json`) (style, terrain,
sky, textures, objects; `asset_jobs` reads it, at most `MAX_TEXTURES`/`MAX_OBJECTS`); Jarvis then makes each asset
with one StudioApps call outside OpenClaw's turns (a model takes minutes on the laptop, more than a turn's 30 minutes
allows for a whole game), and the models stage is told what was made and what wasn't, for Blender. A change to a game ("make the snails faster") stays one normal
turn. Tests: tests/test_openclaw_games.py (one real Godot check).

Taking over a started game (`openclaw/takeover.py`): "pick up the work" / "take over the game" (`wants_takeover`) in
the laptop chat or on Telegram, or `openclaw_take_over_game` (System; `game` is a name, folder or sentence, empty picks
the game whose `HANDOFF.md` changed last), runs `GameTakeover` as a job of kind `openclaw_takeover`, which has its own
one-at-a-time line (`LONG_KINDS` in `jobs.py`). It reads the numbered items under the plan's "Next steps" heading
(`plan_steps`, items marked "(done)" skipped) and gives Zubzero one step at a time in the session
`takeover-<name>`. After every turn Jarvis runs the game's whole suite itself (`run_game_tests`: import, then
`tests/test_runner.tscn` headless at 60 fps; ok needs a RESULT line with passes, 0 failed, exit 0 and no script
errors). A step is done only when the answer's last line is STEP DONE and the suite passes; failures go back with no
round limit. Then `refine_rounds` (default 10) refinement rounds; one still failing after `REFINE_FIXES` fixes is
undone with git. Progress is saved after every turn in `JarvisBooks\openclaw_takeovers\*.json`; when Jarvis closes it
stays unfinished and `Studio._start_openclaw` starts it again (`resume_takeovers`); only cancelling ends it. Commits
go in the game's own repository and are never pushed. Tests: tests/test_openclaw_takeover.py (real Godot runs).

## Asset repository and the five game slots

`jarvis_books/assetrepo/`: one asset repository for every game (`JarvisBooks\asset_repository`): SQLite catalog
(`catalog.db`, WAL, FTS5 search) with the files on disk (`files/<id>/<version>/`) and a JSON manifest per asset
(`manifests/`), so `rebuild()` brings back a lost catalog. Permanent ids (`ZG-3D-WEAPONS-000001`), every version kept
(restore makes a new one), sha256 exact duplicates refused, look-alikes flagged. Licences are never guessed:
anything but original, cc0, cc-by or public-domain is `license_review_required`, and release use (`use(...,
release=True)`) refuses it and failed checks. `use()` copies into `assets/library/<id>/` of the game and records it in
`library.json`. Requests queue in the catalog; `factory.py` `AssetFactory.tick()` fills one: reuses an approved asset
that fits, otherwise the free makers (`AssetKit.image`/`model`), checks it (`quality/assets.py`), stores it as
original and puts it in the game; 3 real tries, waiting for uninstalled makers doesn't count.
Tools `asset_repo_*` (`assistant/asset_repo_tools.py`).

`openclaw/slots.py`: five game slots (`JarvisBooks\game_slots\slots.json`). `game_slot_assign` (System) puts a game in
a slot and starts the never-ending `game_slots` job (its own pool in `jobs.py`): `SlotRunner` visits each unpaused slot
in turn (queued task first, otherwise world, assets, gameplay, quality, builds), runs the game's tests, gives 3 fix
turns, keeps the change (local commit, next development version) only when every test passes, otherwise undoes it with
git and keeps the task first; a game whose tests fail even undone gets a repair task. The asset factory fills one
request between visits. A game under an unfinished takeover waits. `game_slot_promote` sets the stable version (local
tag `stable-<version>`); it never moves by itself. `run_game_tests` holds `TEST_LOCK` (one Godot run at a time). When
Jarvis closes the slots stay marked running and `Studio._start_openclaw` resumes them (`resume_game_slots`);
cancelling the job stops them. Never pushed. Tests: tests/test_asset_repo.py, tests/test_game_slots.py.

Other projects use the repository too: `use()` and `asset_repo_request`/`asset_repo_use` take `project` (a full folder
path, e.g. an AceBot Films film) instead of a game, and the factory delivers there (`_delivery_folder`). Kind `video`
holds film clips.

**Menu & Interface Studio** (`assetrepo/menus.py`): menus, HUDs and settings screens are kind `menu` assets (`.zmenu`,
a zip with `menu.json`; category `MENU-<type>`), so they get ids, versions, licence and usage like the rest, plus the
working folder `asset_repository\Menu_Interface_Studio`. `check_menu` / `check_setting` / `check_theme` validate a
menu: type, layout, buttons with real actions (start_game, open_menu, main_menu, resume, close, restart,
reset_settings, quit, signal), what B does, settings (bool, int, float, choice, text, color; limits, step, default,
`runtime_binding` only where the game can really do it: `audio_bus:`, `window:fullscreen|vsync|max_fps`,
`group:<group>.<property>`; server-scope settings refused) and `PRESETS`. `MenuStudio.install` rebuilds a menu in a
game: `menu_runtime/menu.gd` builds real controls in containers from `ui/zubzero_menus/menus/<slug>/menu.json`
(themed from the game's shared `theme.json` plus the menu's `theme_overrides`; first control focused; D-pad, left
stick, A and B work it), `menu_runtime/settings.gd` is the `GameSettings` autoload (ConfigFile `user://settings.cfg`,
validated values, defaults, migration, a broken file kept as `.bad`, runtime bindings). Install adapts the title,
theme and Start's scene, merges settings into `settings_schema.json` (players keep their values) and holds a per-game
lock. `MenuStudio.check` opens the menu in real Godot (focus, D-pad moves focus, buttons match, every setting saves and
loads back); passing marks that version approved, and `finished()` lists approved menus for the next game. Tools
`menu_create`, `menu_revise`, `menu_show`, `menu_finished`, `menu_install`, `menu_check` (Outside world, holds
`TEST_LOCK`), `menu_concept` (an asset-factory picture request). The slots' builds focus and Zubzero's rules say to
reuse finished menus first. Not built yet: reading a layout out of a generated picture, menu animations and sounds,
key/controller rebinding controls. Tests: tests/test_menu_studio.py.

**Universal Creative Component Engine** (`assetrepo/components.py`, with `gdscript.py`, `tscn.py`, `gltf_parts.py`):
reusable parts found inside games, repository assets, menus and story documents, in the same `assets.db`
(`components`, `component_versions`, `component_dependencies`, `component_relationships`, `component_provenance`,
`component_usage`, `component_validations`, `component_scans`, `component_jobs`, FTS5 `component_search`; meta
`component_schema`). Ids look like `ZG-UCC-<CATEGORY>-000001` (CODE, MECHANIC, ADAPTER, SCENE, MESH, IMAGE, MENU,
STORY, ASSEMBLY); files go under `asset_repository\components\files`, manifests under `components\manifests`. Nothing
is executed to find parts: GDScript is read statically (members, the closure a mechanic needs, input actions, node
paths, `class_name` classes and autoloads it uses; files that look like they hold a key are skipped), text scenes
are split into branches with only the resources they use, glTF/GLB models into single meshes. A part keeps copies
of the project files it needs under `deps/` at their original `res://` paths. The same content is kept once (sha256
over the files), unchanged files are skipped on rescans, and parts with an unknown licence never go into release
builds (`use(..., release=True)`). `check` runs a part in a throw-away Godot project (its autoloads, input actions and
classes declared); code with `OS.execute` and similar calls is never run. Compile errors fail; errors from running
outside its own game are warnings. `compose_code` (renames clashes, chains `_ready`/`_physics_process`),
`adapter`, `variation`, `compose_scene`, `compose_menu` (through the Menu & Interface Studio) and `compose_story`
(Ergo 1.0 only, `allow_fallback=False`, and every given story part must be used) save new components only after
their checks, with `built_from` links; parts are never changed. `use` copies a part into a game's
`res://components/<id>/`, reusing the game's own classes and autoloads. Work queue: `component_jobs`
(`scan_asset`, `scan_project` in batches, `check`), a crash puts `working` jobs back in line; `AssetFactory.tick`
runs one component job when no asset request is waiting (unscanned assets; found code is never run in the
background, checks only run when asked through `component_check`), and a
slot change that's kept lines up a scan of that game (`AssetFactory.learn`). Tools: `component_scan` (Change),
`component_search`/`show`/`compatible`/`plan`/`jobs` (Read), `component_check`/`combine`/`variation` (Outside
world: they run found code in Godot), `component_use`/`component_license` (Change). Zubzero's rules tell it to look
in the catalog before writing systems from scratch. Not built yet: cutting objects out of generated 2D pictures
(it needs a segmentation model), binary `.scn` scenes and skinned/animated meshes as separate parts.
Tests: tests/test_components.py.

## AceBot Films and the five film slots

`jarvis_books/films/`: a movie or TV series is a Godot 4.8 project in `Documents\AceBot Films\<title>`
(`create_film`): `film.json` (title, form movie/series, fps 24, 1280x720, `shots` with scene and seconds), story/,
storyboard/, shots/ (one scene per shot), assets/library/, renders/, and a test suite (`tests/test_runner.tscn`: every
shot loads and has a camera, every listed shot exists, plus `tests/checks/*.gd` with `check() -> String`).
`render.py` renders each shot with Godot's movie recorder (`--write-movie`, `--fixed-fps`, `--quit-after`, opengl3,
xvfb-run on a screenless Linux) and joins them with FFmpeg into `renders/<title>.mp4`. Five film slots are
`GameSlots(kind="film")` in `JarvisBooks\film_slots`, worked by the same `game_slots` job after the game slots, with
their own focus (story, look, shots, render, edit) and prompt. Tools: `film_slot_new` (System), `film_slots_status`,
`film_slot_control`, `film_slot_task`, `film_render` (Outside world, holds `TEST_LOCK`). Zubzero reaches all of them
and `asset_repo_*` through the bridge (area "Asset repository and factory..."). Tests: tests/test_films.py.

## Free pictures and 3D assets

`jarvis_books/assets3d/` (deep doc `docs/openclaw/asset-making-deep-doc.md`): `AssetKit` installs into
`JarvisBooks\assets3d` SDXS-512 DreamShaper (diffusers layout, in `assets3d\sdxs`) for pictures and TripoSR (code,
weights and DINO's config), all pinned with SHA-256 in `pins.py`, in its own venv with CPU PyTorch and diffusers.
`worker.py` runs in that venv (SDXS picture in one step, with every convolution wrapped round the edges for tiling
textures and skies; TripoSR -> Y-up .glb with vertex colours; heightmap + texture -> terrain .glb); it replaces torchmcubes with
scikit-image and rembg with a plain-background flood fill. Studio calls `assets_status` (Read), `assets_install`
(System), `image_make`/`model_from_image`/`asset_make`/`terrain_make` (Change, take `game`); every made file is
logged in `ai_assets.jsonl` in the Godot project for Valve's AI question. GameBuild's stage "assets" uses them by
itself. `JARVIS_ASSETS_PYTHON` points at another Python with the packages. No downloaded .exe: on the laptop a Windows
Application Control policy (WinError 4551) blocked stable-diffusion.cpp's unsigned sd-cli.exe, so the first kit's
`sd\` and `models\` folders are removed by the next install. Tests: tests/test_assets3d.py (real tests run with
`JARVIS_TEST_SDXS` (the SDXS folder), `JARVIS_TEST_TRIPOSR` (src/ + weights/), `JARVIS_ASSETS_PYTHON`).

More detail (deep doc `docs/openclaw/detailed-assets-deep-doc.md`): setting `asset_detail` (`kit.DETAIL`: normal,
high (default), max; Zubzero Studio tab, `change_setting`, or `detail=` per call). The studio calls take an asset brief
(`prompt` subject, `details`, `style`; `terrain_make` also `ground`); `prompts.build` puts the kind's framing first and
drops quality words, framing repeats and (heightmaps) colours, and the worker's `fit_prompt` cuts whole details from
the end to CLIP's 77 word pieces. At high the worker draws 3 seeds and keeps the best (`texture_score`, `object_score`,
...), Real-ESRGAN x4 (`pins.UPSCALER`, wrapped by 34 px so tiling survives) makes textures 2048 with
`_normal.png`/`_rough.png` maps, models are welded, cut to 20,000 faces (fast-simplification) and get a baked 1024
texture (xatlas + the worker's own rasterizer, no OpenGL; on failure per-corner colours and a `note`), land is
192 squares a side with the ground's normal map. `tsr_marching_cubes()` keeps TripoSR's faces pointing out;
per-corner colours are converted to linear. An older kit shows `detail_tools: not installed` until the next install
(a game build does it). Tests: tests/test_asset_detail.py (real ones need `JARVIS_TEST_UPSCALER` too).

## Steam

`jarvis_books/steam/` + `assistant/steam_tools.py` (deep doc `docs/openclaw/steam-publishing-deep-doc.md`).
`steam_setup` saves a game's App ID, Windows depot, build account name and beta branch in `notes/steam.json` (no
password). `steam_install` puts Valve's SteamCMD in `JarvisBooks\steamcmd` (Valve signature checked on Windows);
`steam_signin` opens its window so Justin types the password and Steam Guard code himself; `steam_upload` (Outside
world) exports `exports/steam/windows/<Game>.exe`, writes `app_build_<AppID>.vdf` and runs
`+run_app_build`, live on the beta branch only (Valve forbids setting the default branch live from a script).
The Steamworks account, the $100 fee, store review and the Release button are Justin's. Tests: tests/test_steam.py.

## Game data (DuckDB)

`jarvis_books/gamedata/` (deep doc `docs/openclaw/duckdb-deep-doc.md`): one DuckDB file per game
(`notes/game.duckdb`, or `<project>/.jarvis/` for a bare project) with play-test events and assets. Games record
events through the `EventLog` autoload in the template (`addons/zubzero/event_log.gd`; `game_events_install` for old
games); Jarvis's headless runs go to `notes/playtests/`, real play to Godot's `user://playtests/`. Calls:
`game_data_refresh` (Safe), `game_report` (Read: summary, difficulty, heatmap + PNG, performance, assets),
`game_data_query` (Read: one SELECT, read-only connection, file access off, row and time caps), `game_playtest`
(Safe: headless at a fixed 60 fps). DuckDB: 2 threads, 1 GB, no extension downloads, one writer per file. Tests:
tests/test_gamedata.py (the real Godot test needs Godot 4.8).

## Unfinished

- NEXUS: OS1 (web observation, graph, search, self-improvement with rollback), OS2 (facts with sources,
  contradictions), OS3 (strict tool registry and audited execution) and the NEXUS API (127.0.0.1:8770, REST, SSE,
  WebSocket, tokens with roles) are built and tested. Still to check on the laptop: real self-improvement rounds
  on Justin's own index.

- Researcher: the laptop's internet address is treated as a robot by DuckDuckGo (202 robot check), Bing
  (results for the first word only), Google, Startpage and Mojeek, so web search falls back to Groq's
  browser_search tool (GroqSearch in llm/groq.py) and rests Bing after junk. Notes on the laptop still need checking.
- Sites that turn plain requests away (Reddit's 403 and JavaScript check, rate limits 401/403/429/503, or an HTML
  page with almost no text) are opened in a real hidden browser: `computer/browser_read.py` `BrowserReader`
  (Playwright driving the installed Edge on Windows, no download, so Smart App Control allows it; the browser's only
  way out is `Gate`, a 127.0.0.1 proxy that connects only to `public_addresses` hosts, redirects and frames included). `Web.read_page` (and so `research_web` and Zubzero's reads) falls back to it, and
  `Web.search` tries DuckDuckGo, Startpage, then Bing in that browser before Groq (on the laptop Bing asks it for a robot check). Reddit `.json` links are read as their pages. One browser at a
  time. Tests: tests/test_browser_read.py (real browser, skips without one), tests/test_computer.py.
- Character voices stage 3 is done and checked on the laptop with real Gemini speech (recast, swap, samples),
  and in the real app window: a recast while the audiobook plays carries on, and later passages use the new
  voices (Gemini or the Edge backup; a recast changes both). Laptop check: DevinConnect\jb_recast_play.py.
- YouTube upload works through the Studio website (jarvis_books/publish/studio.py, Edge profile
  JarvisBooks\youtube_browser) since Google Cloud needs 2-step, which Justin won't use. Private test upload passed
  on the laptop (DevinConnect\jb_yt_check.py). The API route still works if a Google client file is loaded.
- Web limits: DuckDuckGo blocks quick searches, Bid4Assets answers 403, and Zeus and RealAuction don't publish
  parcel prices.
- The Groq key was pasted in a chat, so it should be rotated.

## InsanePrime work queue, plan gate and preview updates

- `insaneprime/work.py`: the Tell Jarvis queue in each game's `jarvis/` folder (`state.json` written atomically,
  `events.jsonl`, `plans/<item>/request.md, plan.md, review.md, status.json`). The author's requests outrank
  Jarvis's own (`jarvis_plan`) items, a new request pauses the current work at its checkpoint, and work that was
  active when Jarvis closed becomes `needs_resume`. A task can't propose file changes (`drafts.propose` calls
  `work.require_build`) until its plan and second-pass review (headings Missed, Additions, Deferred, Final plan,
  every planned document reread) are saved.
- `insaneprime/updates.py` + `scripts/package_release.py` + `.github/workflows/insaneprime-updates.yml`: four-hourly
  immutable prereleases tagged `insaneprime-<12-char commit>` and a check that never installs. Self-upgrades can't
  edit `.github/` (it isn't in `upgrade.COPY_ITEMS`).

## RSI on GitHub and suggestions

- **RSI** (`rsi/`, settings `.rsi.json`, workflow `.github/workflows/jarvis-rsi.yml`): the same engine as InsanePrime's
  (keep the two copies in step). Every 4 hours on Saturday and Sunday (America/Chicago; InsanePrime has the Gemini keys
  on weekdays) it picks one improvement (a failing suite first, then Justin's open issues labelled `rsi`, then
  `.rsi.json` goals, then ideas from GitHub projects), writes a deep doc first (stages with to-do lists; the whole
  plan is reviewed and rewritten until it's ready, and before coding a stage the model explains how it's built in
  code, saved in the doc), builds it, runs the full Windows suite
  and repairs until it passes, gates it (protected files, no tests removed, a new test, secrets) and has a second
  review. `improve` has read access only; `verify` reruns the suite with no secrets; `ship` pushes the one commit if
  main hasn't moved and starts `insaneprime-updates.yml`, which publishes the preview update. Code is copied only
  from permissive licences, with notices. Writes with Amazon Ergo 1.0 (`rsi.llm.Ergo`) when the
  `AWS_BEARER_TOKEN_BEDROCK` secret is set, never falling back to Gemini; otherwise needs `GEMINI_API_KEY` (and `GEMINI_API_KEY_2`). Tests: tests/test_rsi.py.
- **Suggestions** (`suggestions.py`, tools `rsi_suggest` (Outside world, waits for a yes), `rsi_suggestions`,
  `rsi_sign_in` in `assistant/suggestion_tools.py`): "suggest to your self-improver: ..." files an `rsi` issue as
  Justin through Git Credential Manager; offline ones are kept in `JarvisBooks\suggestions.json` and sent later.
  Tests: tests/test_suggestions.py.
