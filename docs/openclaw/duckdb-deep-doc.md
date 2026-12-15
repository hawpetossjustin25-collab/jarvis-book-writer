# DuckDB for Zubzero Studio: deep doc

Question from Justin: would something like DuckDB make making games a lot easier and better?

**Answer: yes, as Zubzero Studio's game-data notebook inside Jarvis. Not inside the games you sell (yet).**

## What DuckDB is

- An **embedded analytical SQL database**: a library loaded into a program, like SQLite, with no server to install
  or keep running. One file (`game.duckdb`) holds the tables, or it reads files directly.
- **Analytical** means it is built for questions over many rows ("where do players die most in level 3?"), not for
  many small writes at once. It reads **JSON, CSV and Parquet files directly** with SQL, and writes Parquet
  (a compressed column file format).
- **Licence:** MIT (free, can be shipped and sold with). **Python:** `pip install duckdb`, a 16 MB wheel for Windows
  x64 / Python 3.12 (version 2.0.1, published 2026-11-20). JSON and Parquet support are built in; with automatic
  extension downloads turned off they still loaded here, so it works offline.
- **Limits (DuckDB's docs):** one process may write a database file at a time (many threads inside it are fine);
  other processes can only open it read-only. Memory: about 125 MB per thread minimum, `memory_limit` defaults to
  80% of RAM and can be capped.

## Measured on my machine (2 CPU threads, like your laptop)

1,000,000 play-test events (session, time, event, level, x, z), 101 MB of JSON lines:

| Job | Time |
|---|---|
| Count deaths per level straight from the JSON file | 0.23 s |
| Turn it into Parquet (16 MB, 6x smaller) | 0.27 s |
| Same question on the Parquet file | 0.01 s |
| Death heatmap (deaths per 10 m square of the map) | 0.009 s |
| Peak memory | about 200 MB |

## How it makes games easier and better

| Use | Today | With DuckDB |
|---|---|---|
| **Play-test results** | auto-play and Godot checks give pass/fail and a log | every run writes events (deaths, pickups, stuck spots, frame times); Zubzero asks "which level is too hard?" and gets numbers, not guesses |
| **Balance** | Zubzero tweaks speeds and damage by feel | compare runs before/after a change: time to finish, deaths, coins per minute per level |
| **Heatmaps** | none | where players die, get stuck or never go, per 10 m square, drawn as a picture over the map |
| **Asset catalog** | files in folders plus `ai_assets.jsonl` | one table of every model, texture and land piece: size, faces, which prompt made it, which levels use it; "find unused models", "biggest models", "everything AI-made" for Valve's AI question |
| **Performance** | Godot check opens or doesn't | frame time per level and per asset across builds; spot the build where it got slow |
| **Builds and Steam** | build number in a Telegram message | table of builds: date, size, test results, Steam build ID, branch; a CSV export from Steamworks (sales, wishlists) can be queried the same way |
| **Fewer Ergo tokens** | Zubzero reads raw logs into Ergo | DuckDB boils a million rows down to a 10-line table first, so Ergo reads the answer, not the log |

## What it should not do

- **Game saves and live game state:** Godot's own files (or SQLite) fit better; DuckDB is for questions over many
  rows, not thousands of small writes per second.
- **Inside the shipped game:** the Godot wrapper (`mrjsj/godot-duckdb`, MIT, last release v0.7.4 for Godot 4.2+,
  2026-05-23) needs a native library in every game you sell. I couldn't load its Linux build here (it needs a newer
  system than my VM), Windows is untested, and your laptop already blocked one unsigned downloaded program
  (WinError 4551). The game only needs to write plain JSON-lines event files; Jarvis does the database part.

## What was built

`jarvis_books/gamedata/store.py`, tests in `tests/test_gamedata.py` (real DuckDB, and a real headless Godot 4.8
play-test when Godot is installed).

- **One DuckDB file per game:** `notes/game.duckdb` in an InsanePrime workspace, else `<project>/.jarvis/game.duckdb`
  (with `.gdignore` so Godot skips it). DuckDB runs with 2 threads and at most 1 GB, and no extension downloads.
- **Events:** the `EventLog` autoload (`res://addons/zubzero/event_log.gd`, in the game template, so every new game
  has it; `game_events_install` adds it to older games) writes one JSON line per event: `start`, `frame` (fps and ms
  every second), `end`, plus whatever the game's scripts send (`death`, `win`, `lose`, `pickup`). The player's
  position is added when a Node3D is in the `player` group; the template player records `death` when it falls.
  Jarvis's play-tests write to `notes/playtests/`, real play to Godot's user folder for the game
  (`user://playtests/`). Both are read.
- **Refresh:** a file is read again only when its size or time changed, and its old rows are replaced, so running it
  twice adds nothing. Broken lines are skipped and counted. One writer at a time (a lock per database file).
- **Assets:** every model, picture and sound in the project (not `.godot/`), its size, faces (from the `.glb`
  header), whether a scene, script or resource names it, and its AI provenance from `ai_assets.jsonl`.
- **Reports** (`game_report`): `summary`, `difficulty` (hardest level first: deaths per play-test, then wins),
  `heatmap` (counts per square of the map plus a PNG in `notes/reports/`), `performance` (fps per level from real
  play; headless runs have no drawing so they're left out), `assets` (biggest, most faces, unused, AI-made).
- **Questions** (`game_data_query`): one SELECT only (checked by DuckDB's own parser), on a read-only connection with
  file access off and settings locked, at most 1000 rows (default 200), stopped after 20 s.
- **Play-test** (`game_playtest`): imports, then runs the game headless at a fixed 60 frames a second for the asked
  number of seconds of game time, and returns the events, deaths and where, the last position and script errors.

Tool levels: `game_report` and `game_data_query` Read; `game_data_refresh` and `game_playtest` Safe;
`game_events_install` Change. Nothing here calls a model, so Ergo 1.0 stays the only brain.

**Not built:** build and Steam history tables (no build log exists yet to read), and DuckDB inside shipped games.
