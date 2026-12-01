# Matter Compiler: repository audit and gap report (Deep Doc 2, phase 1)

Audited commit: `c75a23d` on `main` (PR #10 merged). Everything here was read in the code or measured; nothing
planned is described as done.

## 1. Baseline

- Language/framework: Python 3.12, PyQt6 desktop app (Jarvis Book Writer). No 3D engine inside Jarvis; Godot 4.8,
  Blender, Krita and Material Maker are installed on the laptop and driven by the InsanePrime/Worldcraft tools.
- Entry points: `jarvis_books/studio.py` builds `MatterGame`, `MatterClock`, `QualityEngine`; UI in
  `jarvis_books/ui/games_tab.py`; Jarvis tools in `jarvis_books/assistant/matter_tools.py`.
- Tests: full suite 1,533 passed, 3 skipped (Linux, PR #10 head); GitHub Windows suite passed. Matter: 32 tests in
  `tests/test_matter.py`, Game Tests: 13 in `tests/test_quality.py`, Games tab tests in `tests/test_gui.py`.
- Persistence: SQLite `JarvisBooks/game/matter.db` (world JSON + events, inventions, businesses, research,
  knowledge, acceleration, snapshots), `game/quality.db` for test evidence.

## 2. Module inventory

| File | Lines | Responsibility |
|---|---|---|
| `matter/data.py` | 134 | constants: 15 regions, sectors, research fields/stages, evidence levels, leaderboard, pacing |
| `matter/world.py` | 522 | `new_state`, `World.step()` (one deterministic day: people, economy, trade, businesses, inventions, research, construction, company, compiler improvements) |
| `matter/game.py` | 452 | `MatterGame` (start/resume, real clock 40 s a day, catch-up in 50-day batches, snapshots, briefing, company moves, leaderboard, Real-World Acceleration), `MatterClock` |
| `matter/store.py` | 167 | `MatterStore`: transactional save, snapshots, rollback (`forget_after`), pruning |
| `quality/*.py` | 589 | UQIE step 1: 9 states, profiles by object type, checks, repair (rollback, self-upgrade, human review), evidence DB |
| `assistant/matter_tools.py` | 167 | `matter_*` and `game_tests_*` tools, permission levels READ/SAFE/CHANGE |
| `ui/games_tab.py` | 328 | Games tab: Atlanta Real Estate, Matter Compiler, Game Tests pages |

## 3. Measured performance (this VM; laptop numbers come from the install check)

| Measure | Result |
|---|---|
| New world | 0.07 ms, 26.6 KB state |
| One game day (`World.step`) | 1.0 ms in year 1; about 2.3 ms average over a 600-year run |
| Python memory growth over a game year | 0.3 MB peak (tracemalloc); process max RSS 27.6 MB |
| Catch-up of 10 game years (3,650 days, with saves and snapshots) | 6.5 s |
| Save / load | 10.3 ms / 2.8 ms (state 312 KB after 10 years) |
| Database size | 10.9 MB after 10 years; 44.7 MB after 600 years with pruning |
| Population scaling | cost does not depend on head count: people are counted per region, not simulated one by one |

## 4. Gap report against Deep Doc 2

| Section | Today | Gap |
|---|---|---|
| 2.1 Free compiler for everyone | the game gives every simulated person a free compiler; Jarvis installs from GitHub releases | no standalone free distribution, licensing, sharing or cost model |
| 2.2 Population x3 | 8.1 billion counted by region | no individual people; x3 not applied (decision needed, see 6) |
| 2.3 / 11 Time | 1 game day = 40 s, online and offline, one central constant `REAL_SECONDS_PER_DAY` | no day/night presentation, no activity scheduler with 2 activity days per cycle, no separate aging clock, no schedule validation |
| 5 Canonical world model | one JSON state with stable ids for businesses, inventions, research, projects, factories; transactional saves, snapshots, rollback, pruning | no generic entity schema (type, schema version, position, dimensions, units, parent/child, connections, history, validation status); no unit service; no schema migrations |
| 6 Building compiler | `matter/construct.py`: parametric buildings from footings, ground slab, columns, beams, floor slabs, roof, walls, doors, windows and stairs, each a `component` entity with material, storey and function; collisions, openings inside walls, load path to the ground, beam and slab spans, doors and stairs checked; regeneration after a settings change | no elevators, partitions layout, utility/mechanical/electrical spaces or curved/rotated parts yet |
| 7 Bridges and infrastructure | abutments, piers, bearings, girders, deck and railings; span limits per material, clearance, deck and girder continuity, explicit `road_link` records at both ends (approach roads made if none given) | no cables, towers, expansion joints, intersections, tunnels, rail or utility corridors yet |
| 8 Geometry compiler | `matter/geometry.py`: exact axis-aligned solids behind a `Backend` interface, sweep-based intersection search, degenerate checks; authoritative parts kept separate from display meshes; IFC 4.3 (IFC4X3_ADD2) export validated against the schema by IfcOpenShell in the tests; glTF 2.0 display meshes merged per material for Godot | Open CASCADE (LGPL 2.1 + exception, conda-only Python bindings) and CGAL (GPL/commercial) evaluated but not adopted: neither installs with pip on the laptop's Python 3.12; curved and boolean solids wait for one of them |
| 9 World/environment, regions, navigation | 15 economic regions | no terrain, water, caves, tiles, streaming or navigation graph |
| 10 NPCs | none (aggregate people) | no persistent people, homes, jobs, schedules, needs, relationships or simulation levels |
| 12 Businesses and economy | businesses with capital, cash, revenue, costs, employees, closures; GDP = C+I+G+X-M with world exports = imports; price anchoring | no per-business inventory, suppliers, customers or transaction ledger |
| 13 Machines and manufacturing | company production lines, unit/line cost, Manufacturing Knowledge Memory with bounded gains | no machines with inputs/outputs/power/maintenance, no production workflows or product histories |
| 14 Research and biotech | research programs move through stages; evidence kept separate; medicine is game-level only | no experiments, observations, resource inputs, dependencies or uncertainty records |
| 15 Shared knowledge | knowledge memory for compiler improvements | no knowledge items with evidence, dependencies, contributors, search |
| 16 Jarvis | tools for status, briefing, regions, businesses, inventions, leaderboard, research, knowledge, company, acceleration, Game Tests; permission gate | no construction, navigation or NPC commands (those systems don't exist yet) |
| 17 Offline progression | deterministic catch-up from the saved clock, batching, snapshots, duplicate-event protection, rollback | no maximum offline interval setting, no audit log of offline runs |
| 18 Leaderboard and sharing | leaderboard by category with player submissions | no versioned submissions, licenses, dependency manifests, import validation or anti-manipulation rules |
| 19 Low-end hardware | runs in about 28 MB; Game Tests serialized for 2 cores | no quality settings, no level of detail (no rendering yet) |
| 20 Security | permission gate, transactional saves | no import/export validation (nothing is imported yet) |
| 26 Deep Compiler | leaderboard and player submissions | no in-game repositories, manifests, versions, forks, proposals, reviews, search or Top 50 lists |
| 21 Tests | 45 Matter/Game Tests tests plus UQIE checks at 1 day to 100 years | geometry, building, bridge, NPC, schedule, aging and distribution tests don't exist yet |

## 5. Known defects and risks

- `studio.py` still says "4 min 30 s a game day" in a comment; the code uses 40 s.
- The aggregate population model and per-person NPCs must share one source of truth, or people will be counted twice.
- Geometry libraries need a license and Windows wheel check before adoption: Open CASCADE (pythonocc-core, LGPL,
  mostly conda builds), CGAL (GPL/LGPL, heavy native build), IfcOpenShell (LGPL, pip wheels) for IFC 4.3, trimesh (MIT)
  for mesh checks and glTF.
- The laptop has 2 cores: geometry compilation and NPC updates must run in one bounded background worker.
- The Deep Doc lists 32 GB of RAM; the laptop audit in earlier sessions read 16 GB. The install check re-reads it.

## 6. Decisions

- Decided: the calendar advances 1 day per 40-second cycle; people get 2 activity days of work in that time, and
  aging follows the calendar.
- Decided: Deep Compiler (section 26) is an in-game platform inside the Games section, not a real internet service.
- Open: population x3 (recommended: 24.3 billion counted by region plus a detailed town of numbered people 3x the
  planned size, one source of truth).
- Decided: people are shown by permanent number only (e.g. #0042117); a person who invents or innovates something
  earns a permanent name, shown with the number, and joins the Collective: all named inventors work together on
  one shared project at a time to build something better than any of them could alone.

## 7. Recommended order

Phase 2 is built: `matter/units.py` (explicit units), `matter/model.py` (entities, connections, all-or-nothing
edits, history, rollback), backups with checks before restore, and the `model.integrity` Game Test.

Phase 3 is built: `matter/geometry.py`, `matter/construct.py` and `matter/export.py`, the `structure.geometry`
Game Test for every saved building and bridge, and Jarvis tools to design, list, check and export structures.
"Geometry valid" is all it ever claims; it is never a structural safety approval.

Next is Deep Compiler stage 1 (in-game repositories on top of the world model), then phases 4-10 as in Deep Doc 2 section 22, each with tests and a phase report.
