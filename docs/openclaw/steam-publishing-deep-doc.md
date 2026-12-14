# Deep doc: OpenClaw puts Justin's games on Steam

## What Justin asked

> "i want to make games for a living an want to sell my games on steam so opeclaw needs a way to upload my games i
> make on to the steam platform so plus deep dive on how its done"

Goal: a game OpenClaw makes in Jarvis (see `game-making-deep-doc.md`) can be exported, uploaded to Steam and made
ready for sale from the laptop chat or Telegram, inside Jarvis. Sources are Valve's Steamworks documentation
(partner.steamgames.com/doc), read 2026-12-14.

## How a game gets onto Steam (Valve's process)

1. **Steamworks partner account** (gettingstarted/onboarding): legal name, bank (account holder name must match),
   tax forms and identity verification. Only Justin can do this; it can't be automated.
2. **Steam Direct fee** (gettingstarted/appfee): $100 USD per game, not refundable, recouped after the game earns
   $1,000 adjusted gross revenue. Paying gives an app credit; creating the app gives an **App ID** and **Depot IDs**.
3. **Build account** (sdk/uploading): Valve recommends a separate Steam account with only "Edit App Metadata" and
   "Publish App Changes To Steam". It logs in to SteamCMD; Steam Guard asks for a code on the first login, then a
   saved login token (`config/config.vdf`) is reused without the password.
4. **Upload with SteamPipe** (sdk/uploading): `steamcmd +login <account> +run_app_build <app_build_<AppID>.vdf>`.
   The app build script names `AppID`, `ContentRoot` (the exported game folder), `BuildOutput`, the depots and their
   `FileMapping`, and `SetLive` (a **beta branch** only: "the 'default' branch can not be set live automatically").
5. **Store page** (store/assets): description, price, tags, at least 5 screenshots of 1920x1080 or larger (16:9),
   header capsule 920x430, small capsule 462x174, main capsule 1232x706, vertical capsule 748x896, library capsule
   600x900, library hero 3840x1240, library logo, shortcut icon 256x256, app icon 184x184.
6. **Content survey** (gettingstarted/contentsurvey): must describe AI-made content that ships with the game
   ("pre-generated"). Games OpenClaw makes are AI-made, so this is always filled in honestly.
7. **Review** (store/releasing, store/review_process): store page review takes 3-5 business days (submit at least
   7 days ahead), then the build review. The page must show "coming soon" for at least 2 weeks.
8. **Release**: only the green "Release App" button in Steamworks; approved games don't release by themselves.

## What Jarvis has today

- Godot export (`godot_export`) exists, but the laptop has **no Godot 4.8 export templates**, so a Windows .exe
  can't be exported yet.
- No SteamCMD, no Steam build scripts, no Steam settings, no store art.

## To-do list

### Stage A: export a real Windows game
- [x] Official Godot 4.8 stable export templates downloaded and SHA-512 checked; the Windows ones (SHA-256
      67d07f4b...) copied to the laptop. Installing them there waits for Justin's OK on the laptop prompt.
- [x] `godot_export` adds a missing "Windows Desktop" or "Linux" preset, makes the folder, and says when the export
      templates are missing.
- [x] Test: a real Godot 4.8 Linux export of the InsanePrime template, and the exported game runs.

### Stage B: Steam settings and the build script (no upload)
- [x] `jarvis_books/steam/build.py` `SteamApp` per game in `notes/steam.json`: App ID, depot ID, build account
      name, beta branch (never `default`).
- [x] `app_build_<AppID>.vdf` from the exported folder (Valve's format, quoted and escaped), checked by tests.
- [x] Refuse an export with no .exe or a link leading outside it.

### Stage C: SteamCMD on the laptop
- [x] `steam/steamcmd.py`: Valve's `steamcmd.zip` into `JarvisBooks\steamcmd`, Valve's Authenticode signature
      checked on Windows, a bad download keeps the old copy, the saved sign-in survives a reinstall, first run
      updates itself. Real check on Linux: installed from Valve, updated, and an unknown account reported
      "Cached credentials not found".
- [x] `steam_signin` opens SteamCMD's own window; Justin types the password and Steam Guard code there.

### Stage D: upload
- [x] `steam_upload` (Outside world: needs Justin's yes): export, write the script, run
      `steamcmd +login <account> +run_app_build <script> +quit`, read the BuildID from the log, set it live on the
      beta branch only. Telegram gets the result. Never the default branch (Valve forbids it; Justin does it in
      Steamworks).
- [x] Tests with a fake steamcmd: arguments, log parsing, failures, no password anywhere (tests/test_steam.py).

### Stage E: store art and text
- [ ] Capture 1920x1080 screenshots from the running game (needs Stage 7 of the game deep doc).
- [ ] Make every capsule at Valve's exact sizes from Blender renders; draft the description; fill a checklist.
- [ ] Draft the content-survey AI answers for Justin to paste.

### Stage F: OpenClaw recipe
- [ ] "OpenClaw put Cube Run on Steam" runs Stages A-E as one job with a message per stage.

## Whole-plan review

- The account, fee, bank/tax/identity, store review submission and the Release button stay Justin's: they are legal
  or money steps and Valve requires them in Steamworks.
- Upload goes to a beta branch only, so nothing reaches buyers without Justin's click.
- Keys: no Steam password is stored; SteamCMD's own token file stays in `JarvisBooks\steam`.

## Results

(filled in as stages are built)
