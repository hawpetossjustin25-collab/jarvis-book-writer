"""The Matter Compiler game: owns the save, keeps the world moving at 40 s of real time per simulated day
(the world is caught up from the real clock whenever Jarvis runs, so it keeps its pace while he is closed), and
answers everything the tab and Jarvis ask. Every number comes from the simulation, never from a language model."""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import random
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.matter import construct as K
from jarvis_books.matter import data as D
from jarvis_books.matter import people as P
from jarvis_books.matter.export import to_gltf, to_ifc
from jarvis_books.matter.model import WorldModel
from jarvis_books.matter.store import MatterStore
from jarvis_books.matter.world import WORK_YEAR, World, date_of, lines_ready, new_state, world_adoption

log = logging.getLogger(__name__)
BATCH_DAYS = 50  # saved after this many days, so a long catch-up never loses much and the UI sees progress
SNAPSHOT_EVERY = 30  # simulated days between rollback snapshots
EVIDENCE_WEIGHT = {"theoretical": 0.5, "simulated": 1.0, "prototype-tested": 2.0, "independently validated": 3.0}
SIMULATE_DAYS = 30
KEEP_BACKUPS = 5  # automatic backups made each time a saved world resumes


def usd(x: float) -> str:
    a = abs(x)
    for unit, size in (("trillion", 1e12), ("billion", 1e9), ("million", 1e6)):
        if a >= size:
            return f"{'-' if x < 0 else ''}${a / size:,.2f} {unit}"
    return f"{'-' if x < 0 else ''}${a:,.0f}"


class MatterGame:
    def __init__(self, path: Path | str, clock: Callable[[], float] = time.time, seed: Optional[int] = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.seed = seed
        self.store = MatterStore(self.path)
        self.model = WorldModel(self.store.db)
        self.backup_dir = self.path.parent / "matter_backups"
        self.lock = threading.RLock()
        self._resumed = False
        self.state: Optional[dict] = self.store.load()
        self.listeners: list[Callable[[list], None]] = []

    def close(self) -> None:
        with self.lock:  # waits for a Dark RSI repair being applied to the world to be kept or undone
            self.store.close()

    # ---- life of a game ----------------------------------------------------------------------------
    @property
    def started(self) -> bool:
        return self.state is not None

    def _need(self) -> dict:
        if self.state is None:
            raise ValidationError("The Matter Compiler hasn't started yet: start a game first")
        if "people" not in self.state:  # a save or backup from before named people
            P.migrate(self.state)
        return self.state

    def start(self, reset: bool = False) -> dict:
        if self.state is not None and not reset:
            self.resume()
            self.catch_up()  # takes the lock a batch at a time, so the window can read the world meanwhile
            return {"started": False, "resumed": True, **self.status()}
        with self.lock:
            seed = self.seed if self.seed is not None else random.SystemRandom().randrange(1, 2 ** 31)
            now = self.clock()
            self.store.reset()
            self.state = new_state(seed, dt.date.fromtimestamp(now), now)
            self.store.save(self.state, [], now)
            self._ensure_regions()
            self._resumed = True
            self.store.snapshot(self.state, now)
            self.store.set_setting("seen_day", 0)
            self.store.set_setting("seen", json.dumps(self._marks()))
            return {"started": True, **self.status()}

    def resume(self) -> None:
        """Once per run, before the time away is applied: an automatic backup of the save as it was, and region
        entities for worlds saved before the world model. The background clock and start() both come here."""
        with self.lock:
            if self._resumed or self.state is None:
                return
            try:
                self.backup(auto=True)
            except (OSError, sqlite3.Error):  # a full disk or locked folder must not stop the world's clock
                log.warning("Matter Compiler: the automatic backup before catching up failed", exc_info=True)
            self._ensure_regions()
            self._resumed = True

    def _ensure_regions(self) -> None:
        have = {e["attrs"].get("key") for e in self.model.find(type="region", limit=1000)}
        missing = [r for r in self.state["regions"] if r not in have]
        if missing:
            with self.model.edit(self.state["day"], "world") as ed:
                for r in missing:
                    ed.create("region", r, attrs={"key": r})

    def region_entity(self, region: str) -> str:
        for e in self.model.find(type="region", limit=1000):
            if e["attrs"].get("key", "").lower() == region.strip().lower():
                return e["id"]
        raise NotFound(f"no region {region!r}")

    # ---- construction -------------------------------------------------------------------------------------
    def design_building(self, region: str, name: str, actor: str = "you", **spec) -> dict:
        """Compile a building from its settings and save it only if its geometry is valid."""
        d = K.compile_building(K.BuildingSpec.of(spec))
        with self.lock:
            return K.save(self.model, self._need()["day"], actor, self.region_entity(region), name, d)

    def design_bridge(self, region: str, name: str, roads: tuple[str, ...] = (), actor: str = "you", **spec) -> dict:
        """Compile a bridge and connect it to `roads`; without roads it gets an approach road at each end. Nothing
        is saved, roads included, unless the bridge's geometry is valid."""
        if roads and len(roads) < 2:
            raise ValidationError("a bridge needs a road at each end")
        d = K.compile_bridge(K.BridgeSpec.of(spec))
        with self.lock:
            return K.save(self.model, self._need()["day"], actor, self.region_entity(region), name, d,
                          roads=tuple(roads), approaches=not roads)

    def redesign(self, sid: str, actor: str = "you", **changes) -> dict:
        """Regenerate a saved structure's parts after its settings change (new parts get new ids)."""
        with self.lock:
            e = self.model.get(sid)
            if e is None or e["type"] not in ("building", "bridge"):
                raise NotFound(f"no building or bridge {sid!r}")
            spec = {**e["attrs"].get("spec", {}), **changes}
            d = K.compile_building(K.BuildingSpec.of(spec)) if e["type"] == "building" \
                else K.compile_bridge(K.BridgeSpec.of(spec))
            return K.save(self.model, self._need()["day"], actor, e["parent"], e["name"], d, replace=sid)

    def structures(self) -> list[dict]:
        out = []
        for kind in ("building", "bridge"):
            for e in self.model.find(type=kind, limit=10_000):
                out.append({"id": e["id"], "kind": kind, "name": e["name"], "size_m": e["size"],
                            "parts": len(self.model.children_ids(e["id"]))})
        return out

    def check_structure(self, sid: str) -> dict:
        return K.check_saved(self.model, sid)

    def export_structure(self, sid: str, fmt: str = "ifc") -> dict:
        """Write the structure to exports/ as IFC 4.3 (.ifc) or a glTF display mesh for Godot (.gltf)."""
        fmt = fmt.strip().lower().lstrip(".")
        if fmt not in ("ifc", "gltf"):
            raise ValidationError("export formats: ifc, gltf")
        d = K.load(self.model, sid)
        name = self.model.get(sid)["name"]
        world = f"world-{int(self._need()['start_real'])}"  # ids restart in a new world; its exports don't clash
        target = self.path.parent / "exports" / world / f"{sid}.{fmt}"
        (to_ifc if fmt == "ifc" else to_gltf)(d, name, sid, target)
        return {"file": str(target), "bytes": target.stat().st_size, "format": fmt, "parts": len(d.parts)}

    # ---- backups -------------------------------------------------------------------------------------
    def backup(self, auto: bool = False, label: str = "matter") -> dict:
        """A full copy of the save in matter_backups/. Automatic ones, and Dark RSI's checkpoints (label 'rsi'),
        keep the newest KEEP_BACKUPS each."""
        kind = "auto" if auto else label
        if not kind.isalnum():
            raise ValidationError("a backup label is letters and digits")
        with self.lock:
            s = self._need()
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = dt.datetime.fromtimestamp(self.clock()).strftime("%Y%m%d-%H%M%S")
            # Dark RSI's checkpoints can come several a second, and pruning frees old names: each gets its own
            target = self.backup_dir / (f"{kind}-day{s['day']}-{stamp}-{uuid.uuid4().hex[:6]}.db" if kind == "rsi"
                                        else f"{kind}-day{s['day']}-{stamp}.db")
            while target.exists():
                target = self.backup_dir / f"{kind}-day{s['day']}-{stamp}-{uuid.uuid4().hex[:6]}.db"
            self.store.backup(target)
        if kind in ("auto", "rsi"):
            for old in sorted(self.backup_dir.glob(f"{kind}-*.db"), key=lambda f: f.stat().st_mtime_ns
                              )[:-KEEP_BACKUPS]:
                old.unlink(missing_ok=True)
        return {"backup": target.name, "day": s["day"], "bytes": target.stat().st_size}

    def backups(self) -> list[dict]:
        files = sorted(self.backup_dir.glob("*.db"), key=lambda f: f.stat().st_mtime, reverse=True) \
            if self.backup_dir.is_dir() else []
        return [{"backup": f.name, "bytes": f.stat().st_size,
                 "saved": dt.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")} for f in files]

    def restore_backup(self, name: str) -> dict:
        """Replace the world with a backup from matter_backups/ after proving the file is a whole save. The
        world carries on from the backup's day."""
        path = (self.backup_dir / Path(name).name).resolve()
        if path.parent != self.backup_dir.resolve():
            raise ValidationError("backups can only come from the matter_backups folder")
        with self.lock:
            info = self.store.restore_from(path)
            state = self.store.load()
            state["start_real"] = self.clock() - state["day"] * D.REAL_SECONDS_PER_DAY
            self.state = state
            self.store.save(state, [], self.clock())
            self._ensure_regions()  # a backup from before the world model
            problems = self.model.audit()
            return {"restored": path.name, "day": info["day"], "date": date_of(state).isoformat(),
                    "world_model_problems": problems[:10]}

    def due_day(self, now: Optional[float] = None) -> int:
        s = self._need()
        return max(0, int(((self.clock() if now is None else now) - s["start_real"]) // D.REAL_SECONDS_PER_DAY))

    def catch_up(self, until_day: Optional[int] = None, stop: Optional[threading.Event] = None,
                 pause: Callable[[], None] = lambda: None) -> dict:
        """Steps the world to the real clock (or `until_day`), saving every batch. Returns how far it went."""
        with self.lock:
            s = self._need()
            target = self.due_day() if until_day is None else until_day
            start = s["day"]
            first = s
        moved = 0
        while True:
            with self.lock:
                s = self._need()
                if s is not first:  # a new world or a rollback replaced this one: its target no longer applies
                    break
                if s["day"] >= target or (stop is not None and stop.is_set()):
                    break
                world, records, before = World(s), [], s["day"]
                try:
                    for _ in range(min(BATCH_DAYS, target - s["day"])):
                        records += world.step()
                        if s["day"] % SNAPSHOT_EVERY == 0:
                            self.store.save(s, records, self.clock())
                            self.store.snapshot(s, self.clock())
                            records = []
                    self.store.save(s, records, self.clock())
                except BaseException:
                    # days stepped in memory but not saved (a full disk): go back to the last save, so the
                    # next try replays those days and their events instead of skipping them
                    self.state = self.store.load()
                    raise
                if s["day"] // D.PRUNE_EVERY != before // D.PRUNE_EVERY:
                    self.store.prune(s["day"], [i["id"] for i in s["inventions"]])
                moved = s["day"] - start
            for fn in list(self.listeners):
                try:
                    fn(records)
                except Exception:  # noqa: BLE001 - a listener must not stop the world
                    log.exception("matter listener failed")
            pause()
        return {"from_day": start, "to_day": start + moved, "days": moved}

    def restore(self, day: int) -> dict:
        """Roll the world back to a saved snapshot (used by the repair loop when a check fails)."""
        with self.lock:
            state = self.store.snapshot_state(day)
            if state is None:
                raise NotFound(f"no saved snapshot for day {day}")
            self.store.forget_after(day)
            # the real clock keeps running: restart it from the snapshot's day so the world doesn't skip ahead
            state["start_real"] = self.clock() - day * D.REAL_SECONDS_PER_DAY
            self.state = state
            self.store.save(state, [], self.clock())
            return {"restored_day": day, "date": date_of(state).isoformat()}

    # ---- what the world looks like -----------------------------------------------------------------------
    def _marks(self) -> dict:
        s = self._need()
        r = s["regions"].values()
        return {"day": s["day"], "gdp": sum(x["nominal_gdp"] for x in r) * 365, "pop": sum(x["pop"] for x in r),
                "compilers": sum(x["compilers"] for x in r), "cash": s["company"]["cash"],
                "inventions": s["totals"]["inventions"], "approved": s["totals"]["approved"],
                "businesses": s["totals"]["businesses_founded"], "improvements": s["totals"]["improvements"]}

    def status(self) -> dict:
        with self.lock:
            s = self._need()
            c, m = s["company"], self._marks()
            regions = s["regions"].values()
            lf = sum(x["labour_force"] for x in regions)
            unemployed = sum(x["labour_force"] - x["employed"] for x in regions)
            elapsed = self.clock() - s["start_real"] - s["day"] * D.REAL_SECONDS_PER_DAY
            return {
                "day": s["day"], "date": date_of(s).isoformat(), "start_date": s["start_date"],
                "seconds_per_day": D.REAL_SECONDS_PER_DAY, "work_days_per_day": D.WORK_DAYS_PER_DAY,
                "work_days": s.get("work_days", s["day"]),
                "next_day_in_s": max(0, round(D.REAL_SECONDS_PER_DAY - elapsed)),
                "days_behind": max(0, self.due_day() - s["day"]),
                "world": {"population": m["pop"], "gdp_per_year": round(m["gdp"], 2),
                          "gdp_text": usd(m["gdp"]) + " a year",
                          "with_compilers": m["compilers"], "share_with_compilers": round(world_adoption(s), 4),
                          "unemployment": round(unemployed / lf, 4) if lf else 0.0,
                          "tallest_building_m": s["tallest_m"], "businesses_now": len(s["businesses"]),
                          "research_now": len(s["research"]), "health_factor": round(s["health"], 4)},
                "company": {"name": c["name"], "cash": round(c["cash"], 2), "cash_text": usd(c["cash"]),
                            "lines_running": lines_ready(c, s["day"]),
                            "lines_building": sum(f["lines"] for f in c["factories"] if f["ready_day"] > s["day"]),
                            "ships_per_day": lines_ready(c, s["day"]) * D.LINE_CAPACITY * D.WORK_DAYS_PER_DAY,
                            "shipped_total": c["shipped_total"], "compiler_cost": round(c["unit_cost"], 2),
                            "line_cost": round(c["line_cost"], 2), "rd_budget_per_day": c["rd_budget"],
                            "self_evolution": c["self_evolution"], "paused": c["paused"],
                            "improvement_projects": len(s["projects"]), "queued": len(c["queue"]),
                            "known_processes": sum(len(v) for v in c["knowledge"].values())},
                "totals": dict(s["totals"]),
                "tech": {k: round(v, 4) for k, v in s["tech"].items()},
                "people": self._people_summary(s),
            }

    @staticmethod
    def _people_summary(s: dict) -> dict:
        ppl, c = s["people"], s["people"]["collective"]
        p = c["project"]
        return {"numbered": ppl["issued"], "named_alive": len(ppl["named"]), "named_ever": ppl["names_given"],
                "collective_members": len(ppl["named"]),
                "collective_project": p["name"] if p else "",
                "collective_progress": round(min(1.0, p["done"] / p["need"]), 4) if p and p["need"] else 0.0,
                "collective_finished": c["finished"]}

    def _person(self, p: dict) -> dict:
        s = self._need()
        out = {"number": P.tag(p["number"]), "name": p["name"], "region": p["region"], "status": p["status"],
               "age": P.age_years(p, p["died"] or s["day"]), "named_on": date_of(s, p["named_day"]).isoformat(),
               "named_for": p["named_for"], "inventions": len(p["inventions"]), "best_rating": p["best"],
               "skill": p["skill"], "collective_projects": p["projects"]}
        if p["died"] is not None:
            out["died_on"] = date_of(s, p["died"]).isoformat()
        return out

    def people(self, limit: int = 20, region: str = "") -> dict:
        """Everyone has a number; these are the people who earned a name, newest first."""
        region = region.strip()
        if region and region not in D.REGIONS:
            raise ValidationError(f"region is one of: {', '.join(D.REGION_ORDER)}")
        with self.lock:
            s = self._need()
            rows = [p for p in s["people"]["named"].values() if not region or p["region"] == region]
            rows.sort(key=lambda p: (-p["named_day"], p["number"]))
            return {"rule": f"everyone is a number; making something rated {D.INNOVATION_RATING:.0f}+ earns a "
                            "permanent name and a place in the Collective",
                    **self._people_summary(s), "people": [self._person(p) for p in rows[:max(1, limit)]]}

    def person(self, who: str) -> dict:
        """One person by number (#0042117) or by name, alive or not."""
        who = who.strip()
        if not who:
            raise ValidationError("say a person's number, like #0042117, or their name")
        with self.lock:
            s = self._need()
            number = P.parse_number(who)
            if number:
                if not 1 <= number <= s["people"]["issued"]:
                    raise ValidationError(f"no one has number {P.tag(number)} yet: numbers run from "
                                          f"{P.tag(1)} to {P.tag(s['people']['issued'])}")
                p = s["people"]["named"].get(str(number))
                row = None if p else next(iter(self.store.query(
                    "SELECT data FROM people WHERE number=?", (number,))), None)
            else:
                p = next((x for x in s["people"]["named"].values() if x["name"].lower() == who.lower()), None)
                row = None if p else next(iter(self.store.query(
                    "SELECT data FROM people WHERE name=? COLLATE NOCASE", (who,))), None)
                if not p and not row:
                    raise NotFound(f"no one is named {who}; only people who made something innovative have names")
            if p is None and row is None:
                return {"number": P.tag(number), "name": "", "status": "numbered",
                        "note": "an ordinary person: known by number until they make something innovative"}
            return self._person(p if p is not None else json.loads(row["data"]))

    def collective(self, limit: int = 10) -> dict:
        """The Collective: every named person working on one project together, and what it has made."""
        with self.lock:
            s = self._need()
            self.store.save(s, [], self.clock())
            c, named = s["people"]["collective"], s["people"]["named"]
            p = c["project"]
            project = None
            if p:
                rate = c["skill"]
                project = {"id": p["id"], "name": p["name"], "category": p["category"],
                           "started": date_of(s, p["started"]).isoformat(),
                           "progress": round(min(1.0, p["done"] / p["need"]), 4) if p["need"] else 0.0,
                           "days_left": (math.ceil(max(0.0, p["need"] - p["done"]) / rate / D.WORK_DAYS_PER_DAY)
                                         if rate > 0 else None)}
            members = sorted(named.values(), key=lambda m: (-m["best"], m["number"]))
            done = [json.loads(r["data"]) for r in self.store.query(
                "SELECT data FROM collective_projects ORDER BY finished DESC LIMIT ?", (max(1, limit),))]
            return {"members": len(named), "needed_to_start": D.COLLECTIVE_MIN, "project": project,
                    "finished": c["finished"],
                    "top_members": [self._person(m) for m in members[:max(1, limit)]],
                    "made": [{"id": d["id"], "name": d["name"], "category": d["category"],
                              "finished": date_of(s, d["finished"]).isoformat(), "members": d["members"],
                              "rating": d["performance"], "invention": d["invention"],
                              "top_contributors": [f"{t['name']} ({P.tag(t['number'])}) {t['share']:.0%}"
                                                   for t in d["top"][:5]]} for d in done]}

    def regions(self) -> list[dict]:
        with self.lock:
            s = self._need()
            us = s["regions"]["United States"]["price"]
            return [{"region": n, "population": r["pop"], "households": r["households"],
                     "with_compilers": r["compilers"], "share_with_compilers": round(r["compilers"] / r["pop"], 4),
                     "gdp_per_year": round(r["nominal_gdp"] * 365, 2), "gdp_text": usd(r["nominal_gdp"] * 365),
                     "unemployment": round(r["u"], 4), "price_index": round(r["price"], 4),
                     "currency_vs_us": round(us / r["price"], 4), "wage_per_year": round(r["wage"] * 365, 2),
                     "exports_per_year": round(r["X"] * 365, 2), "imports_per_year": round(r["M"] * 365, 2),
                     "government_debt": round(r["gov_debt"], 2), "buildings_built": r["buildings"],
                     "roads_km": round(r["roads_km"], 1), "bridges_built": r["bridges"]}
                    for n, r in s["regions"].items()]

    def events(self, since_day: int = 0, min_importance: int = 1, limit: int = 50) -> list[dict]:
        return self.store.query("SELECT * FROM events WHERE day > ? AND importance >= ? ORDER BY importance DESC, "
                                "day DESC LIMIT ?", (since_day, min_importance, limit))

    def briefing(self, mark_seen: bool = True) -> dict:
        """What happened since the player last asked: the numbers that changed and the biggest events."""
        with self.lock:
            s = self._need()
            seen = json.loads(self.store.setting("seen", "{}") or "{}") or self._marks()
            now = self._marks()
            top = self.events(seen["day"], 3, 12)
            out = {"from_day": seen["day"], "to_day": s["day"], "days": s["day"] - seen["day"],
                   "from_date": date_of(s, seen["day"]).isoformat(), "to_date": date_of(s).isoformat(),
                   "changes": {k: {"was": seen.get(k, 0), "now": v} for k, v in now.items() if k != "day"},
                   "events": [{"day": e["day"], "date": date_of(s, e["day"]).isoformat(), "text": e["text"]}
                              for e in sorted(top, key=lambda e: e["day"])],
                   "note": "Read these numbers and events exactly as given; they come from the simulation."}
            if mark_seen:
                self.store.set_setting("seen", json.dumps(now))
            return out

    def businesses(self, limit: int = 20) -> list[dict]:
        with self.lock:
            s = self._need()
            rows = sorted(s["businesses"], key=lambda b: -b["revenue"])[:limit]
            return [{"id": b["id"], "name": b["name"], "region": b["region"], "sector": b["sector"],
                     "founded": date_of(s, b["founded"]).isoformat(),
                     "sales_per_year": round(b["revenue"] * WORK_YEAR, 2),
                     "employees": b["employees"], "cash": round(b["cash"], 2)} for b in rows]

    def inventions(self, limit: int = 20) -> list[dict]:
        with self.lock:
            s = self._need()
            return [self._inv(i) for i in sorted(s["inventions"], key=lambda i: -i["day"])[:limit]]

    def _inv(self, i: dict) -> dict:
        s = self._need()
        return {"id": i["id"], "name": i["name"], "category": i["category"], "inventor": i["inventor"],
                "region": i["region"], "date": date_of(s, i["day"]).isoformat(), "performance": i["performance"],
                "share_using": round(i["adoption"], 4), "score": i["score"], "evidence": i["evidence"],
                "submitted_by": i["submitted_by"], "person": P.tag(i["person"]) if i.get("person") else "",
                "collective": i.get("collective", "")}

    def leaderboard(self, category: str = "", limit: int = 10) -> dict:
        category = category.strip().lower()
        if category and category not in D.LEADERBOARD:
            raise ValidationError(f"no leaderboard called {category}; choose from {', '.join(D.LEADERBOARD)}")
        with self.lock:
            s = self._need()
            self.store.save(s, [], self.clock())  # the live inventions' latest scores
            cats = [category] if category else list(D.LEADERBOARD)
            board = {c: [self._inv(json.loads(r["data"])) for r in self.store.query(
                "SELECT data FROM inventions WHERE category=? ORDER BY score DESC, day LIMIT ?", (c, limit))]
                for c in cats}
            return {"scoring": "score = performance (1-100) x (1 + 9 x share of the world using it)",
                    "leaderboard": board}

    def research(self, status: str = "active", limit: int = 30) -> list[dict]:
        with self.lock:
            s = self._need()
            if status == "active":
                rows = s["research"]
            else:
                rows = [json.loads(r["data"]) for r in self.store.query(
                    "SELECT data FROM research WHERE status=? ORDER BY ended DESC LIMIT ?", (status, limit))]
            return [{"id": p["id"], "field": p["field"], "aim": p["aim"], "org": p["org"], "region": p["region"],
                     "stage": D.STAGES[p["stage"]], "status": p["status"],
                     "history": [[date_of(s, d).isoformat(), st] for d, st in p["history"]]} for p in rows[:limit]]

    def knowledge(self, limit: int = 30) -> dict:
        with self.lock:
            s = self._need()
            rows = self.store.query("SELECT * FROM knowledge ORDER BY day DESC LIMIT ?", (limit,))
            return {"known": {k: dict(v) for k, v in s["company"]["knowledge"].items()},
                    "entries": [{**r, "date": date_of(s, r["day"]).isoformat(), "asked": bool(r["asked"])}
                                for r in rows],
                    "projects": [{"id": p["id"], "sector": p["sector"], "process": p["process"],
                                  "generation": p["level"], "step": D.IMPROVEMENT_STEPS[p["step"]],
                                  "asked_by_you": p["asked"]} for p in s["projects"]]}

    # ---- the player's moves -------------------------------------------------------------------------------
    def improve(self, sector: str, process: str = "") -> dict:
        sector, process = sector.strip().lower(), process.strip().lower()
        if sector not in D.GOODS:
            raise ValidationError(f"the compiler can improve: {', '.join(D.GOODS)}")
        if process and process not in D.PROCESSES:
            raise ValidationError(f"processes: {', '.join(D.PROCESSES)}")
        with self.lock:
            c = self._need()["company"]
            c["queue"].append({"sector": sector, "process": process})
            self.store.save(self.state, [], self.clock())
            return {"queued": True, "sector": sector, "process": process or World(self.state).next_process(sector),
                    "position": len(c["queue"]), "steps": list(D.IMPROVEMENT_STEPS)}

    def build_lines(self, region: str, lines: int) -> dict:
        lines = int(lines)
        region = {n.lower(): n for n in D.REGION_ORDER}.get(str(region).strip().lower(), "")
        if not region:
            raise ValidationError(f"regions: {', '.join(D.REGION_ORDER)}")
        if not 1 <= lines <= 500:
            raise ValidationError("build between 1 and 500 production lines at a time")
        with self.lock:
            s = self._need()
            c = s["company"]
            total = sum(f["lines"] for f in c["factories"])
            if total + lines > 5000:
                raise ValidationError(f"the company can run at most 5,000 lines; it has {total}")
            cost = c["line_cost"] * lines
            if c["cash"] - cost < -D.COMPANY_CREDIT:
                raise ValidationError(f"that costs {usd(cost)}, more than the company's cash and credit")
            build_days = max(5, round(30 / min(D.TECH_CAP, s["tech"]["robotics"])))
            c["cash"] -= cost
            c["cost_total"] += cost
            c["factories"].append({"region": region, "lines": lines, "ready_day": s["day"] + build_days})
            self.store.save(s, [], self.clock())
            return {"built": True, "region": region, "lines": lines, "cost": round(cost, 2), "cost_text": usd(cost),
                    "ready": date_of(s, s["day"] + build_days).isoformat(), "cash_text": usd(c["cash"])}

    def configure(self, rd_budget: Optional[float] = None, self_evolution: Optional[bool] = None,
                  name: str = "") -> dict:
        with self.lock:
            c = self._need()["company"]
            if rd_budget is not None:
                if not 0 <= float(rd_budget) <= 1e10:
                    raise ValidationError("the research budget is between $0 and $10 billion a day")
                c["rd_budget"] = float(rd_budget)
            if self_evolution is not None:
                c["self_evolution"] = bool(self_evolution)
            if name.strip():
                c["name"] = name.strip()[:80]
            self.store.save(self.state, [], self.clock())
            return {"name": c["name"], "rd_budget_per_day": c["rd_budget"], "self_evolution": c["self_evolution"]}

    def submit(self, name: str, category: str, description: str = "", by: str = "you") -> dict:
        category = category.strip().lower()
        if category not in D.LEADERBOARD:
            raise ValidationError(f"categories: {', '.join(D.LEADERBOARD)}")
        if not name.strip():
            raise ValidationError("give the creation a name")
        with self.lock:
            s = self._need()
            rng = random.Random(f"{s['seed']}:submit:{s['day']}:{name.strip().lower()}")
            inv = World(s).invent(rng, [], category, name.strip()[:80], s["company"]["name"],
                                  max(s["company"]["factories"], key=lambda f: f["lines"])["region"],
                                  description.strip()[:500], "Jarvis" if by.strip().lower() == "jarvis" else "you")
            self.store.save(s, [], self.clock())
            return {"submitted": True, **self._inv(inv),
                    "note": "Its rank grows as people adopt it; ask for the leaderboard later."}

    # ---- the Real-World Acceleration Program -------------------------------------------------------------
    def _source(self, source: str) -> dict:
        s = self._need()
        for i in s["inventions"]:
            if i["id"] == source:
                return {"name": i["name"], "performance": i["performance"], "adoption": i["adoption"],
                        "sector": i["sector"]}
        row = self.store.query("SELECT data FROM inventions WHERE id=?", (source,))
        if row:
            i = json.loads(row[0]["data"])
            return {"name": i["name"], "performance": i["performance"], "adoption": i["adoption"],
                    "sector": i["sector"]}
        row = self.store.query("SELECT * FROM knowledge WHERE id=? AND result='incorporated'", (source,))
        if row:
            k = row[0]
            return {"name": f"{k['process']} for {k['sector']} (generation {k['level']})",
                    "performance": min(100.0, 40 + k["gain"] * 2000), "adoption": 1.0, "sector": k["sector"]}
        raise NotFound(f"no invention or knowledge entry {source}")

    @staticmethod
    def _scores(src: dict) -> dict:
        perf, a = src["performance"], src["adoption"]
        return {"feasibility": round(10 * perf / 100 * (0.5 + 0.5 * a), 1),
                "impact": round(min(10.0, 2 + 6 * a ** 0.5 + perf / 50), 1),
                "cost_musd": round(5 + (100 - perf) * 2 + D.SECTORS[src["sector"]][1] * 50, 1),
                "dev_months": round(6 + (100 - perf) / 4),
                "basis": "game estimates from the simulation, not real engineering data"}

    def _project(self, row: dict) -> dict:
        scores = json.loads(row["scores"])
        rank = (scores["feasibility"] * scores["impact"] * EVIDENCE_WEIGHT[row["evidence"]]
                / (1 + scores["cost_musd"] / 200 + scores["dev_months"] / 24))
        return {"id": row["id"], "source": row["source"], "name": row["name"], "evidence": row["evidence"],
                "scores": scores, "rank_score": round(rank, 2), "history": json.loads(row["history"]),
                "proven": row["evidence"] == "independently validated"}

    def acceleration(self) -> dict:
        rows = [self._project(r) for r in self.store.query("SELECT * FROM acceleration")]
        return {"projects": sorted(rows, key=lambda p: -p["rank_score"]),
                "levels": list(D.EVIDENCE),
                "rule": "A simulated result is never a proven invention. Only real prototype tests and independent "
                        "validation, recorded by you, move a project past 'simulated'."}

    def investigate(self, source: str) -> dict:
        with self.lock:
            s = self._need()
            src = self._source(source.strip())
            day = s["day"]
            self.store.db.execute("INSERT OR IGNORE INTO acceleration(source, name, created_day, evidence, scores, "
                                  "history) VALUES (?, ?, ?, 'theoretical', ?, ?)",
                                  (source.strip(), src["name"], day, json.dumps(self._scores(src)),
                                   json.dumps([[date_of(s).isoformat(), "theoretical", "investigation opened"]])))
            row = self.store.query("SELECT * FROM acceleration WHERE source=?", (source.strip(),))[0]
            return self._project(row)

    def simulate(self, project_id: int) -> dict:
        """Explore the project in the game world: after SIMULATE_DAYS simulated days it is 'simulated'."""
        with self.lock:
            s = self._need()
            row = self._row(project_id)
            if row["evidence"] != "theoretical":
                return {**self._project(row), "note": "already past the theoretical stage"}
            if s["day"] - row["created_day"] < SIMULATE_DAYS:
                left = SIMULATE_DAYS - (s["day"] - row["created_day"])
                return {**self._project(row), "note": f"the simulation needs {left} more game days "
                        f"(about {left * D.REAL_SECONDS_PER_DAY // 60} minutes)"}
            return self._move(row, "simulated", f"explored in the game for {SIMULATE_DAYS} days")

    def set_evidence(self, project_id: int, level: str, notes: str) -> dict:
        """Only Justin can record real-world evidence, one level at a time, with what was actually tested."""
        level = level.strip().lower()
        if level not in ("prototype-tested", "independently validated"):
            raise ValidationError("you can record 'prototype-tested' or 'independently validated'")
        if len(notes.strip()) < 15:
            raise ValidationError("say what was built and tested, and by whom (at least a sentence)")
        with self.lock:
            row = self._row(project_id)
            need = D.EVIDENCE[D.EVIDENCE.index(level) - 1]
            if row["evidence"] != need:
                raise ValidationError(f"this project is {row['evidence']}; it must be {need} first")
            return self._move(row, level, notes.strip()[:1000])

    def _row(self, project_id: int) -> dict:
        rows = self.store.query("SELECT * FROM acceleration WHERE id=?", (int(project_id),))
        if not rows:
            raise NotFound(f"no Real-World Acceleration project {project_id}")
        return rows[0]

    def _move(self, row: dict, level: str, why: str) -> dict:
        history = json.loads(row["history"]) + [[date_of(self._need()).isoformat(), level, why]]
        self.store.db.execute("UPDATE acceleration SET evidence=?, history=? WHERE id=?",
                              (level, json.dumps(history), row["id"]))
        return self._project(self._row(row["id"]))


class MatterClock:
    """Keeps the world at the real clock's pace in the background, a batch at a time."""

    def __init__(self, game: MatterGame, enabled: Callable[[], bool] = lambda: True, check_every: float = 30.0,
                 notify: Callable[[str], object] = lambda t: None):
        self.game, self.enabled, self.check_every, self.notify = game, enabled, check_every, notify
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="matter-compiler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> Optional[dict]:
        if not self.enabled() or not self.game.started:
            return None
        self.game.resume()
        return self.game.catch_up(stop=self._stop, pause=lambda: time.sleep(0.05))

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - one bad batch must not stop the world clock
                log.exception("Matter Compiler world step failed")
            if self._stop.wait(self.check_every):
                return
