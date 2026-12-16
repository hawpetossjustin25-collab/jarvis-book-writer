# Deep doc: OpenClaw makes games through Jarvis (laptop chat, voice and Telegram)

## What Justin asked

> "do we neeed to add agent s to it aswell too an once we get all the game making things set up can we use openclaw
> to create games openclaw well navagate all the setings an fuctions each game making programes have an use all them
> togeathere to make games deep dive what we have an what where missing an make sure i can have openclaw to make games
> by talking to openclaw eathere on my laptop ot tellagram to make games"

Goal: Justin says "OpenClaw, make me a game about ..." (typed or spoken on the laptop, or on Telegram) and OpenClaw,
thinking only with Ergo 1.0, uses Godot, Blender, Krita, Material Maker and Horde3D together, through Jarvis's tools
and yes/no gate, to build a real game that opens and passes its checks.

## What we have (checked in the code on main, 87031ae, and on the laptop)

| Piece | What exists | Where |
|---|---|---|
| OpenClaw | Runs on Ergo 1.0 only, reaches every Jarvis tool except its own through the bridge | `openclaw/`, PR #32 |
| Telegram | "OpenClaw ..." messages and replies go to OpenClaw; answers come back labelled | `telegram_relay.py` |
| Laptop chat | OpenClaw tab (typed); Jarvis can hand jobs over with `openclaw_task` | `ui/openclaw_tab.py`, `assistant/openclaw_tools.py` |
| Godot | Headless GDScript, scripts with rollback, new scenes, project settings get/set, import, tests, export, file list | `studio_apps/godot.py` |
| Blender | Any bpy code, scene info, add objects with materials, .glb export | `studio_apps/blender.py` |
| Krita | `.kra` -> PNG export only | `studio_apps/paint.py` |
| Material Maker | `.ptex` -> Godot texture maps export only (needs a GPU) | `studio_apps/paint.py` |
| Horde3D | Model checker (PR #33, waiting for merge); kit copied to the laptop | `studio_apps/horde3d.py` |
| Game workspaces | `insaneprime_new/open/run/check/...`: design, assets and a Godot 4.8 project from a template | `insaneprime/` |
| Guides | 199 lines for the 4 apps (overview, a few topics each) | `studio_apps/guides/*.md` |
| Agent S | Installed on the laptop (`gui_agents`), reachable by OpenClaw as `agent_s_task` | `agent_s/` |
| Laptop apps | Godot 4.7.2 and 4.8-beta5, Blender 5.3.0, Krita 6.0.5, Material Maker 1.8 | `GameDev\Tools` |

## What's missing

1. **One game at a time, and the wrong one.** Every Godot/Blender/Krita/Material Maker tool works on
   `GameStudioFoundation` only (`locate.find_project`). A new InsanePrime game can't be built with them.
2. **Godot 4.8 stable isn't on the laptop.** Godot 4.8 stable came out 2026-12-10; the laptop has 4.8-beta5, and the
   template targets 4.8.
3. **Krita and Material Maker are export-only.** OpenClaw can't make a picture or a material, only export one a
   person made. Krita has a Python scripting API that can run without a window; Material Maker has no scripting API,
   but its `.ptex` files are JSON graphs.
4. **"Every setting and function."** Godot project settings can be read and changed, and Blender takes any bpy code,
   but the guides are short and there's no searchable list of settings (Godot's `ProjectSettings` and class list,
   Blender's operators and export options, Krita's export options).
5. **No game recipe for OpenClaw.** Its guide doesn't say how to make a game, so it spends Ergo tokens finding the
   steps every time.
6. **Long jobs.** A game takes longer than one OpenClaw turn's 30-minute limit, and Telegram hears nothing until the
   end. No progress messages, no stages.
7. **Talking on the laptop.** Typed chat in the OpenClaw tab works; speaking to OpenClaw goes through Jarvis's
   `openclaw_task`. There's no "switch to OpenClaw" for the laptop's voice chat as there is for Agent S.
8. **Agent S can't think with Ergo.** Agent S needs to see the screen. A real Ergo call with a picture answered
   `400 Model does not support Image modality`. Agent S uses OpenRouter models, and no OpenRouter key is saved.
9. **Seeing the game.** Checks are headless; there's no screenshot of the running game for OpenClaw to judge.
10. **Stopping a running OpenClaw job** finishes the current step (the known gap from PR #32).

## To do

### Stage 1: work on any game
- [x] `studio_apps`: every call on a game's files takes an optional `game` (an InsanePrime game's name or folder,
      or a folder with project.godot); without it they keep using GameStudioFoundation.
- [x] Relative paths are inside that game's Godot project (absolute paths work as before).
- [x] The yes/no question names the game.
- [x] Tests: the same call on GameStudioFoundation, a workspace, a name and a plain folder; unknown games say so;
      OpenClaw lists a game's scenes by name through the bridge.

### Stage 2: Godot 4.8 stable on the laptop
- [x] Download the official 4.8-stable win64 zip, check its SHA-512 from the release's checksum file, unpack it
      into `GameDev\Tools\Godot\versions\4.8-stable` (done on the laptop 2026-12-14: SHA-512 OK, `--version`
      says `4.8.stable.official.6b1d9928d`).
- [x] `locate.find_app` already picks the newest folder by name, and stable sorts above rc and beta. Tested.

### Stage 3: Krita and Material Maker can make things
- [ ] `krita_run_code`: Krita Python run headless (System level, the same refusal list as Blender's code).
- [ ] `material_maker_new`: a `.ptex` from a vetted starter graph (colour, noise, bricks, wood) with parameters,
      then the existing export.
- [ ] Tests with real Krita where installed; graph JSON checked offline.

### Stage 4: settings and functions catalog
- [ ] `studio_find`: search Godot's own class and `ProjectSettings` list (dumped by Godot headless and cached),
      Blender's operators (dumped by bpy and cached), and the guides.
- [ ] Longer guides: a full game recipe, cameras, input maps, UI, audio, export presets.
- [ ] Tests on the dumps' format and the search.

### Stage 5: the game recipe and stages
- [x] OpenClaw's workspace guide says every studio tool takes `game`, where models, scenes and scripts go, and to
      read `studio_guide` before an unknown setting.
- [x] `openclaw/games.py` `GameBuild`: Jarvis makes the InsanePrime workspace, then 4 OpenClaw turns in one session
      per game (design, 3D models, colours and pictures, scenes and scripts), a Telegram message after each, then
      Jarvis opens the game in headless Godot (`StudioHub.check_game`) and hands failures back up to 5 times.
- [x] Tool `openclaw_make_game` (System, hidden from OpenClaw itself), started from Jarvis's chat, the laptop chat
      while talking to OpenClaw ("make me a ... game") and Telegram ("OpenClaw make me a ... game").
- [x] Tests: stage order and session, messages, fix rounds until it opens (no limit; cancelling stops it), a failed stage, a real Godot check
      that sends a broken script back and opens after the fix, the three ways to start.

### Stage 6: talk to OpenClaw on the laptop
- [x] `switch_assistant` accepts `openclaw`: typed chat goes to OpenClaw (its own session per chat) until "back to
      Jarvis"; a voice chat is told to pass the author's words to `openclaw_task`.
- [x] Tests: switch and back, kept across a restart, OpenClaw problems said in the chat, yes/no answers.

### Stage 7: see the game
- [ ] A screenshot of the running game after N seconds, plus the Horde3D check on every model.

### Stage 8: Agent S (Justin's choice)
- [ ] Depends on the answer below.

### Stage 9: laptop proof
- [ ] On the laptop, "OpenClaw, make a small game ..." on Telegram builds a game that opens and passes its checks.

## Whole-plan review

- Ergo only is kept: nothing here adds another brain for OpenClaw. Agent S is the only part that needs a model that
  can see, so it's Justin's choice.
- The yes/no gate stays: new code tools are System level and go through `ToolBox.call`.
- Stage 1 comes first because every later stage builds a game other than GameStudioFoundation.
- Material Maker export still needs a GPU; the laptop has none, so its maps may fail there. The plan says so
  instead of hiding it.

## How it's built in code

- Stage 1: `StudioApps.project()` takes a `game` that is resolved through `insaneprime.workspace` (name or folder,
  must hold `project.godot`); `CALLS` passes `game` through; tool declarations get the optional argument.
- Stage 5: a `GameBuild` that writes the stages into the Tell Jarvis desk and calls `OpenClawManager.ask` once per
  stage; the Telegram relay sends `[OpenClaw] Stage n/m: ...` after each.
- Stage 6: `switch_assistant` gets a third name; the chat router sends turns to `OpenClawManager.ask` with the
  laptop channel.

## Results

(Filled in as stages ship.)
