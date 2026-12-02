"""Jarvis's tools for The Matter Compiler and the games' test suite (typed, voice, phone and Telegram all use
these). Every number comes from jarvis_books.matter or jarvis_books.quality, never from the brain."""
from __future__ import annotations

from typing import Optional

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.matter import data as D
from jarvis_books.quality import SCOPES

S = {"type": "STRING"}
INT = {"type": "INTEGER"}
N = {"type": "NUMBER"}
B = {"type": "BOOLEAN"}
EXACT = " Read the numbers exactly as given; they come from the simulation."


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


MATTER_DECLARATIONS = [
    _decl("matter_start", "Start (or resume) The Matter Compiler game: the player owns the international Matter "
          "Compiler company that gives every person on Earth a free compiler. 40 seconds of real time is one game "
          "day, and the world keeps going while the player is away." + EXACT),
    _decl("matter_new_game", "Erase The Matter Compiler world and start again from distribution day."),
    _decl("matter_status", "The Matter Compiler world now: date, population, world GDP, share with compilers, "
          "unemployment, tallest building, and the player's company (cash, lines, shipping, research)." + EXACT),
    _decl("matter_briefing", "What happened in The Matter Compiler world since the player last asked (the return "
          "briefing after time away): changed numbers and the biggest events." + EXACT),
    _decl("matter_regions", "Every country and region: population, households, GDP, jobs, prices, currency, "
          "wages, trade, government debt, buildings, roads and bridges." + EXACT),
    _decl("matter_businesses", "The biggest businesses people have started with their compilers.", {"limit": INT}),
    _decl("matter_inventions", "The newest inventions and creations in the world.", {"limit": INT}),
    _decl("matter_leaderboard", "The worldwide invention leaderboard. category: " + ", ".join(D.LEADERBOARD)
          + " (blank = all).", {"category": S}),
    _decl("matter_submit", "Submit the player's (or Jarvis's) own creation to the worldwide leaderboard. category: "
          + ", ".join(D.LEADERBOARD) + ". by: you or jarvis.",
          {"name": S, "category": S, "description": S, "by": S}, ["name", "category"]),
    _decl("matter_research", "Research labs' work, including medicine and biotechnology, with each one's evidence "
          "stage (hypothesis ... approved application). status: active, approved or failed.", {"status": S}),
    _decl("matter_people", "The people who earned a name. Everyone in the world is a permanent number like "
          "#0042117; making something innovative earns a name and a place in the Collective. region: blank = all.",
          {"limit": INT, "region": S}),
    _decl("matter_person", "Look up one person by number (#0042117) or by name, alive or not.", {"who": S}, ["who"]),
    _decl("matter_collective", "The Collective: every named person working together on one project, its progress "
          "and the projects it has finished.", {"limit": INT}),
    _decl("matter_knowledge", "The compiler's Manufacturing Knowledge Memory: improvements made standard, failed "
          "experiments kept, and the improvement projects under way."),
    _decl("matter_improve", "Ask the compiler to improve how an industry is made (research, reverse engineering, "
          "design, simulation, validation, incorporation). sector: " + ", ".join(D.GOODS) + ". process optional: "
          + ", ".join(D.PROCESSES) + ".", {"sector": S, "process": S}, ["sector"]),
    _decl("matter_build_lines", "Build compiler production lines (1-500) in a region so free compilers ship faster. "
          "regions: " + ", ".join(D.REGION_ORDER) + ".", {"region": S, "lines": INT}, ["region", "lines"]),
    _decl("matter_company", "Change the company: research budget in dollars a day, self_evolution on/off (the "
          "compiler improving production by itself), or a new company name.",
          {"rd_budget": N, "self_evolution": B, "name": S}),
    _decl("matter_acceleration", "The Real-World Acceleration Program: projects ranked by feasibility, cost, impact, "
          "development time and evidence. A simulated result is never a proven invention."),
    _decl("matter_investigate", "Open a Real-World Acceleration project for an invention (I...) or a knowledge "
          "entry (K...).", {"source": S}, ["source"]),
    _decl("matter_simulate", "Move a Real-World Acceleration project from theoretical to simulated once the game "
          "has explored it for 30 game days.", {"project": INT}, ["project"]),
    _decl("matter_record_evidence", "Record REAL evidence for a Real-World Acceleration project, only when the player "
          "says a real prototype was built and tested (prototype-tested) or independently validated. notes: what was "
          "built and tested, and by whom.", {"project": INT, "level": S, "notes": S}, ["project", "level", "notes"]),
    _decl("matter_lookup", "Look up something in The Matter Compiler's world model by id (like reg-000003 or "
          "bld-000120) or name: its type, parent, size in meters, connections and edit history." + EXACT,
          {"key": S}, ["key"]),
    _decl("matter_design_building", "Design a building in The Matter Compiler from real parts (footings, columns, "
          "beams, slabs, walls, doors, windows, stairs, roof) and save it if its geometry is valid. Sizes need units "
          "('20 m', '60 ft'). Optional: width, depth, storeys, storey_height, bays_x, bays_y, frame, walls.",
          {"region": S, "name": S, "width": S, "depth": S, "storeys": INT, "storey_height": S, "bays_x": INT,
           "bays_y": INT, "frame": S, "walls": S}, ["region", "name"]),
    _decl("matter_design_bridge", "Design a bridge (abutments, piers, bearings, girders, deck, railings) connected "
          "to a road at each end, saved if its geometry is valid. Optional: length, width, spans, clearance, "
          "material.", {"region": S, "name": S, "length": S, "width": S, "spans": INT, "clearance": S,
                        "material": S}, ["region", "name"]),
    _decl("matter_structures", "List the buildings and bridges in The Matter Compiler's world model."),
    _decl("matter_check_structure", "Check a building or bridge's geometry (by id): collisions, openings, load "
          "path, spans, stairs, clearance, road links. Geometry valid is never a safety approval.", {"id": S},
          ["id"]),
    _decl("matter_export_structure", "Export a building or bridge (by id) as IFC 4.3 (ifc) or a glTF mesh for "
          "Godot (gltf).", {"id": S, "format": S}, ["id"]),
    _decl("matter_backup", "Make a full backup of The Matter Compiler save now."),
    _decl("matter_backups", "List The Matter Compiler's backups, newest first (Jarvis also makes one each time the "
          "world resumes)."),
    _decl("matter_restore_backup", "Replace The Matter Compiler world with one of its backups (by file name). The "
          "file is checked first; the world carries on from the backup's day.", {"name": S}, ["name"]),
    _decl("game_tests_run", "Run the games' test suite. scope: " + ", ".join(SCOPES) + ". \"test everything we "
          "created today\" is today; \"check whether the upgrade broke anything\" is software. It repairs what it "
          "safely can. The studio app tests (apps) aren't run here: use game_tests_run_apps.", {"scope": S, "repair": B}),
    _decl("game_tests_run_apps", "Run the studio app tests: Blender, Godot 4.8, Krita, Material Maker and Horde3D each "
          "really run in the background and make a test file, and a model goes from Blender into Godot."),
    _decl("game_tests_report", "The test suite's report: objects tested, how many in each state, what needs "
          "attention. Never call it complete when anything failed or waits for review."),
    _decl("game_tests_failures", "What failed in the games' test suite: each test, what was expected and found."),
    _decl("game_tests_review", "What still needs a person's review or approval in the games' test suite."),
    _decl("game_tests_rsi", "Dark RSI's latest repairs in the games' test suite: each failure's root cause, every "
          "pipeline stage (checkpoint, isolated repair, retests, compare, keep or roll back) and the outcome, plus "
          "the open follow-up tasks it couldn't fix."),
    _decl("game_tests_library", "The permanent test library: every registered test with its category, owner, "
          "preconditions, expected result, runs, defects caught, repairs and whether it is a protected regression "
          "test."),
    _decl("game_tests_drill", "Run a Dark RSI drill: a controlled failure on a throwaway copy of the world (a column "
          "moved so it floats), then diagnosis, isolated repair and retest. The player's world is never touched."),
]
MATTER_WORDS = ("matter", "compiler", "civilization", "civilisation", "leaderboard", "invention", "invent",
                "collective", "named people", "inventor", "innovator", "person number",
                "world economy", "gdp", "factory", "factories", "production line", "acceleration", "prototype",
                "knowledge memory", "while i was away", "while i was gone", "briefing", "test everything",
                "test suite", "what failed", "human approval", "needs review", "test the", "check all",
                "broke anything", "repair everything", "game tests", "world model", "backup", "look up",
                "building", "bridge", "structure", "storey", "ifc", "gltf", "bld-", "brg-", "dark rsi", "rsi",
                "drill", "test library", "follow-up", "regression")


class MatterTools:
    matter = None  # set by the Studio
    quality = None

    def _mgame(self):
        if self.matter is None:
            raise NotFound("The Matter Compiler isn't running")
        return self.matter

    def _mq(self):
        if self.quality is None:
            raise NotFound("the games' test suite isn't running")
        return self.quality

    def _t_matter_start(self) -> dict:
        return self._mgame().start()

    def _t_matter_new_game(self) -> dict:
        return self._mgame().start(reset=True)

    def _t_matter_status(self) -> dict:
        g = self._mgame()
        if not g.started:
            return {"started": False, "why": "no game yet; start The Matter Compiler first"}
        g.catch_up()
        return g.status()

    def _t_matter_briefing(self) -> dict:
        g = self._mgame()
        g.catch_up()  # the world is brought up to the real clock before Jarvis says what happened
        return g.briefing()

    def _t_matter_regions(self) -> dict:
        return {"regions": self._mgame().regions()}

    def _t_matter_businesses(self, limit: int = 15) -> dict:
        return {"businesses": self._mgame().businesses(max(1, min(int(limit or 15), 100)))}

    def _t_matter_inventions(self, limit: int = 15) -> dict:
        return {"inventions": self._mgame().inventions(max(1, min(int(limit or 15), 100)))}

    def _t_matter_leaderboard(self, category: str = "") -> dict:
        return self._mgame().leaderboard(category)

    def _t_matter_submit(self, name: str, category: str, description: str = "", by: str = "you") -> dict:
        return self._mgame().submit(name, category, description, by)

    def _t_matter_research(self, status: str = "active") -> dict:
        status = (status or "active").strip().lower()
        if status not in ("active", "approved", "failed"):
            raise ValidationError("status is active, approved or failed")
        return {"research": self._mgame().research(status)}

    def _t_matter_people(self, limit: int = 15, region: str = "") -> dict:
        return self._mgame().people(max(1, min(int(limit or 15), 100)), region or "")

    def _t_matter_person(self, who: str) -> dict:
        return self._mgame().person(str(who))

    def _t_matter_collective(self, limit: int = 10) -> dict:
        return self._mgame().collective(max(1, min(int(limit or 10), 50)))

    def _t_matter_knowledge(self) -> dict:
        return self._mgame().knowledge()

    def _t_matter_improve(self, sector: str, process: str = "") -> dict:
        return self._mgame().improve(sector, process)

    def _t_matter_build_lines(self, region: str, lines: int) -> dict:
        return self._mgame().build_lines(region, lines)

    def _t_matter_company(self, rd_budget: Optional[float] = None, self_evolution: Optional[bool] = None,
                          name: str = "") -> dict:
        return self._mgame().configure(rd_budget, self_evolution, name)

    def _t_matter_acceleration(self) -> dict:
        return self._mgame().acceleration()

    def _t_matter_investigate(self, source: str) -> dict:
        return self._mgame().investigate(source)

    def _t_matter_simulate(self, project: int) -> dict:
        return self._mgame().simulate(project)

    def _t_matter_record_evidence(self, project: int, level: str, notes: str) -> dict:
        return self._mgame().set_evidence(project, level, notes)

    def _t_matter_lookup(self, key: str) -> dict:
        return self._mgame().model.lookup(key)

    def _t_matter_design_building(self, region: str, name: str, **spec) -> dict:
        return self._mgame().design_building(region, name, actor="Jarvis", **spec)

    def _t_matter_design_bridge(self, region: str, name: str, **spec) -> dict:
        return self._mgame().design_bridge(region, name, actor="Jarvis", **spec)

    def _t_matter_structures(self) -> dict:
        return {"structures": self._mgame().structures()}

    def _t_matter_check_structure(self, id: str) -> dict:
        return self._mgame().check_structure(id)

    def _t_matter_export_structure(self, id: str, format: str = "ifc") -> dict:
        return self._mgame().export_structure(id, format or "ifc")

    def _t_matter_backup(self) -> dict:
        return self._mgame().backup()

    def _t_matter_backups(self) -> dict:
        return {"backups": self._mgame().backups()}

    def _t_matter_restore_backup(self, name: str) -> dict:
        return self._mgame().restore_backup(name)

    def _t_game_tests_run(self, scope: str = "everything", repair: bool = True) -> dict:
        if (scope or "").strip().lower() == "apps":
            raise ValidationError("the studio app tests start Blender and Godot, so they use game_tests_run_apps")
        return self._mq().run(scope or "everything", bool(repair), apps=False)

    def _t_game_tests_run_apps(self) -> dict:
        return self._mq().run("apps")

    def _t_game_tests_report(self) -> dict:
        return self._mq().report()

    def _t_game_tests_failures(self) -> dict:
        return {"failures": self._mq().failures()}

    def _t_game_tests_review(self) -> dict:
        return {"needs_review": self._mq().human_review()}

    def _t_game_tests_rsi(self) -> dict:
        q = self._mq()
        return {"repairs": q.rsi_history(), "open_follow_ups": q.followups()}

    def _t_game_tests_library(self) -> dict:
        return {"tests": self._mq().library()}

    def _t_game_tests_drill(self) -> dict:
        return self._mq().drill()
