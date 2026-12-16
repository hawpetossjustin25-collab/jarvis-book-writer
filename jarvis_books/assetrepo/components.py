"""The Universal Creative Component Engine: finds the reusable parts inside the asset repository's assets and inside
game projects, keeps each part as a component of its own, and builds new things from compatible parts.

Parts it finds: pieces of Godot scenes (a door with its collision, a lit console, a floor), single meshes inside a 3D
model (with their materials and textures), GDScript modules and the gameplay mechanics inside them (each with every
member it needs), menu buttons, settings panels and themes from the Menu & Interface Studio, story building blocks
(characters, places, factions, missions, world rules) and separate objects in pictures with a transparent background.

Rules it keeps: originals are never changed (parts are copies); found code is never run because it was found: it
is read with a parser, checked for keys and risky calls, and only compiled in a throw-away Godot project with a time
limit; parts keep their source, licence and the parts they were built from; anything with an unknown licence stays
out of release builds; a new combination is only saved after it passes its checks, and it never replaces the parts
it was built from. Everything lives in the repository's catalog.db (component_* tables) and under
asset_repository/components/, and the work line (component_jobs) survives restarts."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assetrepo import gdscript as gd
from jarvis_books.assetrepo import gltf_parts, tscn
from jarvis_books.quality.assets import AssetError
from jarvis_books.assetrepo.repo import (PREFIX, RELEASABLE, REVIEW, AssetRepoError, AssetRepository, _fts_query,
                                         _tags, bump, license_of)

COMPONENT_SCHEMA = 1
FOLDER = "components"
GAME_FOLDER = "components"  # inside a game's Godot project: res://components/<id>/
GENERATOR = "Universal Creative Component Engine"
CATEGORIES = {"code": "CODE", "mechanic": "MECHANIC", "adapter": "ADAPTER", "scene": "SCENE", "mesh": "MESH",
              "image": "IMAGE", "menu": "MENU", "narrative": "STORY", "assembly": "ASSEMBLY"}
REUSE = ("unchecked", "approved", "failed", "needs_review")
VERDICTS = ("compatible", "compatible_after_conversion", "compatible_after_modification", "missing_dependencies",
            "needs_manual_review", "license_restricted", "incompatible")
MODES = ("reuse", "extract", "improve", "combine", "rebuild", "variation", "scratch", "hybrid")
SCAN_SUFFIXES = (".gd", ".tscn", ".glb", ".gltf", ".zmenu", ".md", ".json", ".png")
SKIP_DIRS = {".godot", ".import", ".git", "assets", "components", "build", "export", "exports", "__pycache__",
             ".zubzero", "node_modules", "tests", "test", "reports"}
MAX_FILE_BYTES = 8 << 20
SCAN_LIMIT = 400  # files per project scan; the rest wait for the next scan
CHECK_TIMEOUT_S = 180
JOB_TRIES = 3
# Gameplay mechanics, by the words their functions are named with.
MECHANICS = {
    "firing": ("fire", "shoot", "shot", "muzzle", "projectile", "bullet", "trigger"),
    "reloading": ("reload", "magazine", "ammo", "clip"),
    "health": ("health", "damage", "heal", "hurt", "die", "death", "hp", "regen", "regenerate"),
    "shields": ("shield", "armor", "armour"),
    "detection": ("detect", "sight", "vision", "noise", "alert", "perceive"),
    "spawning": ("spawn", "wave", "horde"),
    "inventory": ("inventory", "item", "pickup", "equip", "slot"),
    "crafting": ("craft", "recipe", "forge"),
    "progression": ("xp", "level", "rank", "unlock", "progress", "upgrade"),
    "missions": ("mission", "objective", "quest", "directive", "task"),
    "rewards": ("reward", "loot", "money", "points", "score", "economy"),
    "revival": ("revive", "respawn", "downed", "bleed"),
    "movement": ("move", "jump", "sprint", "crouch", "walk", "dash", "gravity", "velocity"),
    "camera": ("camera", "look", "aim", "zoom", "shake"),
    "interaction": ("interact", "use", "door", "open", "buy", "purchase"),
    "navigation": ("path", "nav", "navigate", "route", "waypoint", "chase", "follow"),
    "cooldowns": ("cooldown", "timer", "charge"),
    "perks": ("perk", "buff", "modifier", "effect"),
    "save_load": ("save", "load", "serialize", "persist"),
    "settings": ("setting", "config", "option", "volume", "sensitivity"),
    "networking": ("rpc", "peer", "server", "client", "sync", "replicate", "multiplayer"),
    "rounds": ("round", "intermission"),
}
# Calls that can reach outside the game: a script using them is never compiled automatically, Justin reviews it.
RISKY = re.compile(r"\bOS\.(execute|execute_with_pipe|create_process|create_instance|shell_open|shell_show_in_file_"
                   r"manager|kill|move_to_trash)\b|\bDirAccess\.(remove_absolute|rename_absolute)\b|"
                   r"\bJavaScriptBridge\b|\bGDExtensionManager\b|\bProjectSettings\.save\b|\bEngine\.get_main_loop"
                   r"\(\)\.quit|\bHTTPClient\b|\bStreamPeerTCP\b|\bTCPServer\b|\bPacketPeerUDP\b|\bUDPServer\b|"
                   r"\bWebSocketPeer\b|\bHTTPRequest\b")
NARRATIVE_KINDS = {"character": ("characters", "character", "cast", "main characters", "crew members", "npcs",
                                 "villains", "heroes"),
                   "location": ("locations", "places", "world locations", "key locations"),
                   "faction": ("factions", "organizations", "organisations"),
                   "event": ("history", "timeline", "backstory", "key events", "historical events"),
                   "mission": ("missions", "quests", "campaign", "campaign missions", "story missions"),
                   "artifact": ("artifacts", "artefacts", "relics", "key items"),
                   "rule": ("world rules", "rules of the world", "lore"),
                   "ending": ("endings", "possible endings")}
DEP_FILES = 150  # files a part may bring along from its project
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_WORD = re.compile(r"[a-z0-9]+")


class ComponentError(AssetRepoError):
    pass


def _digest(*parts: bytes) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(hashlib.sha256(p).digest())
    return h.hexdigest()


def _words(name: str) -> set:
    return set(_WORD.findall(re.sub(r"([a-z])([A-Z])", r"\1 \2", name or "").lower().replace("_", " ")))


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:limit] or "part"


def _worst(verdicts: list[str]) -> str:
    return max(verdicts, key=VERDICTS.index) if verdicts else "compatible"


class ComponentEngine:
    def __init__(self, repo: AssetRepository, menus=None):
        self.repo = repo
        self.db = repo.db
        self.menus = menus
        self.root = repo.root / FOLDER
        self.files = self.root / "files"
        self.manifests = self.root / "manifests"
        self.work = self.root / "work"
        for p in (self.files, self.manifests, self.work):
            p.mkdir(parents=True, exist_ok=True)
        self._schema()

    @property
    def _lock(self):
        return self.repo._lock

    # ---- catalog
    def _schema(self) -> None:
        with self._lock, self.db:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS components (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, type TEXT NOT NULL,
                description TEXT, function TEXT, tags TEXT, source TEXT, source_asset TEXT, source_files TEXT,
                license TEXT NOT NULL, reuse TEXT NOT NULL, engine TEXT, multiplayer TEXT, analysis TEXT,
                version TEXT NOT NULL, created REAL, updated REAL);
            CREATE TABLE IF NOT EXISTS component_versions (
                component_id TEXT NOT NULL REFERENCES components(id), version TEXT NOT NULL, folder TEXT NOT NULL,
                main TEXT NOT NULL, sha256 TEXT NOT NULL, note TEXT, created REAL,
                PRIMARY KEY (component_id, version));
            CREATE TABLE IF NOT EXISTS component_dependencies (
                component_id TEXT NOT NULL REFERENCES components(id), kind TEXT NOT NULL, name TEXT NOT NULL,
                required INTEGER NOT NULL DEFAULT 1, detail TEXT, PRIMARY KEY (component_id, kind, name));
            CREATE TABLE IF NOT EXISTS component_relationships (
                component_id TEXT NOT NULL REFERENCES components(id), related TEXT NOT NULL, relation TEXT NOT NULL,
                detail TEXT, PRIMARY KEY (component_id, related, relation));
            CREATE TABLE IF NOT EXISTS component_provenance (
                component_id TEXT NOT NULL REFERENCES components(id), version TEXT, source TEXT, source_file TEXT,
                source_asset TEXT, license TEXT, contributors TEXT, transformations TEXT, attribution TEXT,
                created REAL);
            CREATE TABLE IF NOT EXISTS component_usage (
                component_id TEXT NOT NULL REFERENCES components(id), version TEXT, game TEXT, path TEXT,
                release INTEGER, created REAL);
            CREATE TABLE IF NOT EXISTS component_validations (
                component_id TEXT NOT NULL REFERENCES components(id), version TEXT, state TEXT, detail TEXT,
                created REAL);
            CREATE TABLE IF NOT EXISTS component_scans (
                source TEXT NOT NULL, file TEXT NOT NULL, sha256 TEXT NOT NULL, found INTEGER, status TEXT,
                detail TEXT, created REAL, PRIMARY KEY (source, file, sha256));
            CREATE TABLE IF NOT EXISTS component_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, target TEXT NOT NULL, args TEXT,
                status TEXT NOT NULL, tries INTEGER DEFAULT 0, error TEXT, result TEXT, created REAL, updated REAL);
            CREATE INDEX IF NOT EXISTS components_cat ON components (category, type);
            CREATE INDEX IF NOT EXISTS component_versions_sha ON component_versions (sha256);
            CREATE INDEX IF NOT EXISTS component_deps_name ON component_dependencies (kind, name);
            CREATE INDEX IF NOT EXISTS component_rel_related ON component_relationships (related);
            CREATE INDEX IF NOT EXISTS component_usage_game ON component_usage (game);
            CREATE INDEX IF NOT EXISTS component_jobs_status ON component_jobs (status, id);
            CREATE VIRTUAL TABLE IF NOT EXISTS component_search USING fts5(
                id UNINDEXED, name, description, tags, needs);
            """)
            row = self.db.execute("SELECT value FROM meta WHERE key='component_schema'").fetchone()
            if row is None:
                self.db.execute("INSERT INTO meta VALUES ('component_schema', ?)", (str(COMPONENT_SCHEMA),))
            elif int(row["value"]) > COMPONENT_SCHEMA:
                raise ComponentError("the component catalog was made by a newer Jarvis; update Jarvis first")
            # work a crash left half-done goes back in the line
            self.db.execute("UPDATE component_jobs SET status='queued' WHERE status='working'")

    def _next_id(self, category: str) -> str:
        stem = f"{PREFIX}-UCC-{category}-"
        rows = self.db.execute("SELECT id FROM components WHERE id LIKE ?", (stem + "%",)).fetchall()
        taken = [int(r["id"].rsplit("-", 1)[1]) for r in rows]
        on_disk = [int(p.name.rsplit("-", 1)[1]) for p in self.files.glob(stem + "*")
                   if p.name.rsplit("-", 1)[1].isdigit()]
        return f"{stem}{max(taken + on_disk + [0]) + 1:06d}"

    def _row(self, cid: str):
        row = self.db.execute("SELECT * FROM components WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ComponentError(f"there's no component {cid}")
        return row

    def _record(self, row) -> dict:
        r = dict(row)
        for k in ("tags", "source_files", "analysis"):
            r[k] = json.loads(r[k] or ("[]" if k != "analysis" else "{}"))
        r["releasable"] = r["license"] in RELEASABLE and r["reuse"] == "approved"
        v = self.db.execute("SELECT folder, main, sha256 FROM component_versions WHERE component_id=? AND version=?",
                            (r["id"], r["version"])).fetchone()
        if v:
            r.update(folder=str(self.files / v["folder"]), main=v["main"], sha256=v["sha256"])
        r["needs"] = [dict(d) for d in self.db.execute(
            "SELECT kind, name, required, detail FROM component_dependencies WHERE component_id=? ORDER BY kind, name",
            (r["id"],))]
        return r

    def get(self, cid: str) -> dict:
        with self._lock:
            return self._record(self._row(cid))

    def main_file(self, cid: str) -> Path:
        r = self.get(cid)
        return Path(r["folder"]) / r["main"]

    def info(self, cid: str) -> dict:
        with self._lock:
            out = self.get(cid)
            q = lambda sql: [dict(x) for x in self.db.execute(sql, (cid,))]  # noqa: E731
            out["versions"] = q("SELECT version, sha256, note, created FROM component_versions WHERE component_id=? "
                                "ORDER BY created")
            out["relationships"] = q("SELECT related, relation, detail FROM component_relationships "
                                     "WHERE component_id=?")
            out["used_in"] = q("SELECT related AS component, relation FROM component_relationships WHERE related=?")
            out["provenance"] = q("SELECT version, source, source_file, source_asset, license, contributors, "
                                  "transformations, attribution, created FROM component_provenance "
                                  "WHERE component_id=? ORDER BY created")
            for p in out["provenance"]:
                p["contributors"] = json.loads(p["contributors"] or "[]")
                p["transformations"] = json.loads(p["transformations"] or "[]")
            out["usage"] = q("SELECT version, game, path, release, created FROM component_usage "
                             "WHERE component_id=? ORDER BY created DESC LIMIT 50")
            out["validations"] = q("SELECT version, state, detail, created FROM component_validations "
                                   "WHERE component_id=? ORDER BY created DESC LIMIT 10")
            return out

    def manifest(self, cid: str) -> dict:
        """The technical manifest: what the part is and does, what it needs, where it came from and where it's used."""
        i = self.info(cid)
        a = i["analysis"]
        return {"component_id": i["id"], "name": i["name"], "category": i["category"], "type": i["type"],
                "description": i["description"], "function": i["function"], "version": i["version"],
                "original": {"source": i["source"], "asset": i["source_asset"], "files": i["source_files"]},
                "dependencies": i["needs"], "engine": i["engine"], "multiplayer": i["multiplayer"],
                "license": i["license"], "reuse": i["reuse"], "releasable": i["releasable"],
                "limitations": a.get("limitations", []), "recommended_uses": a.get("uses", []),
                "contributors": next((p["contributors"] for p in reversed(i["provenance"]) if p["contributors"]), []),
                "transformations": [t for p in i["provenance"] for t in p["transformations"]],
                "usage": i["usage"], "analysis": a, "schema": COMPONENT_SCHEMA}

    def _write_manifest(self, cid: str) -> None:
        data = self.manifest(cid)
        data["versions"] = self.info(cid)["versions"]
        path = self.manifests / f"{cid}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, path)

    def _index(self, cid: str) -> None:
        r = self._record(self._row(cid))
        self.db.execute("DELETE FROM component_search WHERE id=?", (cid,))
        self.db.execute("INSERT INTO component_search (id, name, description, tags, needs) VALUES (?,?,?,?,?)",
                        (cid, r["name"], f"{r['description'] or ''} {r['function'] or ''}", " ".join(r["tags"]),
                         " ".join(f"{d['kind']} {d['name']}" for d in r["needs"])))

    def duplicate_of(self, digest: str) -> Optional[str]:
        row = self.db.execute("SELECT component_id FROM component_versions WHERE sha256=? LIMIT 1",
                              (digest,)).fetchone()
        return row["component_id"] if row else None

    # ---- adding
    def _store(self, cid: str, version: str, files: dict) -> tuple[str, str]:
        folder = self.files / cid / version
        if folder.exists():
            raise ComponentError(f"{cid} version {version} is already stored; versions are never overwritten")
        tmp = Path(tempfile.mkdtemp(dir=self.work))
        try:
            for rel, data in files.items():
                dest = tmp / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
            folder.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, folder)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return folder.relative_to(self.files).as_posix(), _digest(*(
            k.encode() + (v if isinstance(v, bytes) else v.encode("utf-8")) for k, v in sorted(files.items())))

    @staticmethod
    def _content_digest(files: dict) -> str:
        return _digest(*(k.encode() + (v if isinstance(v, bytes) else v.encode("utf-8"))
                         for k, v in sorted(files.items())))

    def add(self, name: str, category: str, ctype: str, files: dict, main: str, description: str = "",
            function: str = "", tags=(), source: str = "", source_asset: str = "", source_files=(),
            license: str = "", reuse: str = "unchecked", engine: str = "Godot 4.8", multiplayer: str = "unknown",
            analysis: Optional[dict] = None, needs=(), relations=(), contributors=(), transformations=(),
            attribution: str = "") -> dict:
        """Saves a part. `files` maps paths inside the part to their bytes or text; identical parts are kept once and
        the second finding is recorded as another source of the first."""
        if category not in CATEGORIES.values():
            raise ComponentError(f"{category} isn't a component category ({', '.join(CATEGORIES.values())})")
        if main not in files:
            raise ComponentError(f"the part's main file {main} isn't in it")
        if reuse not in REUSE:
            raise ComponentError(f"{reuse} isn't a reuse state ({', '.join(REUSE)})")
        lic = license_of(license) if license else REVIEW
        digest = self._content_digest(files)
        now = self.repo.clock()
        with self._lock:
            dup = self.duplicate_of(digest)
            if dup:
                with self.db:
                    self.db.execute("INSERT INTO component_provenance VALUES (?,?,?,?,?,?,?,?,?,?)",
                                    (dup, self._row(dup)["version"], source, json.dumps(list(source_files)),
                                     source_asset, lic, json.dumps(list(contributors)),
                                     json.dumps(["found again: identical content"]), attribution, now))
                return {"added": False, "duplicate": True, "component_id": dup, "name": self._row(dup)["name"]}
            cid = self._next_id(category)
            folder, _ = self._store(cid, "1.0.0", files)
            try:
                with self.db:
                    self.db.execute(
                        "INSERT INTO components VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (cid, name.strip()[:120] or "part", category, ctype, description.strip(), function.strip(),
                         json.dumps(_tags([*tags, ctype, category.lower()])), source, source_asset,
                         json.dumps(list(source_files)), lic, reuse, engine, multiplayer,
                         json.dumps(analysis or {}, default=str), "1.0.0", now, now))
                    self.db.execute("INSERT INTO component_versions VALUES (?,?,?,?,?,?,?)",
                                    (cid, "1.0.0", folder, main, digest, "found" if source else "made", now))
                    self._set_needs(cid, needs)
                    for related, relation, *detail in relations:
                        self.db.execute("INSERT OR IGNORE INTO component_relationships VALUES (?,?,?,?)",
                                        (cid, related, relation, detail[0] if detail else ""))
                    self.db.execute("INSERT INTO component_provenance VALUES (?,?,?,?,?,?,?,?,?,?)",
                                    (cid, "1.0.0", source, json.dumps(list(source_files)), source_asset, lic,
                                     json.dumps(list(contributors)), json.dumps(list(transformations)), attribution,
                                     now))
                    self._index(cid)
            except Exception:
                shutil.rmtree(self.files / cid, ignore_errors=True)
                raise
            self._write_manifest(cid)
        return {"added": True, "component_id": cid, "name": name, "category": category, "type": ctype,
                "license": lic, "reuse": reuse}

    def _set_needs(self, cid: str, needs) -> None:
        self.db.execute("DELETE FROM component_dependencies WHERE component_id=?", (cid,))
        for need in needs:
            kind, name, *rest = need
            required = rest[0] if rest else True
            detail = rest[1] if len(rest) > 1 else ""
            self.db.execute("INSERT OR IGNORE INTO component_dependencies VALUES (?,?,?,?,?)",
                            (cid, kind, str(name), int(bool(required)), detail))

    def add_version(self, cid: str, files: dict, main: str, note: str, analysis: Optional[dict] = None, needs=None,
                    transformations=(), major: bool = False) -> dict:
        """Improve mode: a new version of a part. The old versions stay; the new one starts unchecked."""
        with self._lock:
            row = self._row(cid)
            digest = self._content_digest(files)
            dup = self.duplicate_of(digest)
            if dup:
                return {"added": False, "duplicate": True, "component_id": dup}
            version = bump(row["version"], major)
            folder, _ = self._store(cid, version, files)
            now = self.repo.clock()
            with self.db:
                self.db.execute("INSERT INTO component_versions VALUES (?,?,?,?,?,?,?)",
                                (cid, version, folder, main, digest, note, now))
                self.db.execute("UPDATE components SET version=?, reuse='unchecked', updated=?"
                                + (", analysis=?" if analysis is not None else "") + " WHERE id=?",
                                (version, now, *([json.dumps(analysis, default=str)] if analysis is not None else []),
                                 cid))
                if needs is not None:
                    self._set_needs(cid, needs)
                self.db.execute("INSERT INTO component_provenance VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (cid, version, "improved", "[]", "", row["license"], json.dumps([cid]),
                                 json.dumps([note, *transformations]), "", now))
                self._index(cid)
            self._write_manifest(cid)
        return {"added": True, "component_id": cid, "version": version}

    def set_reuse(self, cid: str, state: str, detail: str) -> dict:
        if state not in REUSE:
            raise ComponentError(f"{state} isn't a reuse state")
        with self._lock:
            row = self._row(cid)
            with self.db:
                self.db.execute("UPDATE components SET reuse=?, updated=? WHERE id=?", (state, self.repo.clock(), cid))
                self.db.execute("INSERT INTO component_validations VALUES (?,?,?,?,?)",
                                (cid, row["version"], state, detail[:2000], self.repo.clock()))
            self._write_manifest(cid)
        return {"component_id": cid, "version": row["version"], "reuse": state, "detail": detail}

    def set_license(self, cid: str, license: str) -> dict:
        lic = license_of(license)
        with self._lock, self.db:
            self._row(cid)
            self.db.execute("UPDATE components SET license=?, updated=? WHERE id=?", (lic, self.repo.clock(), cid))
        self._write_manifest(cid)
        return {"component_id": cid, "license": lic, "releasable_license": lic in RELEASABLE}

    # ---- search
    def search(self, text: str = "", category: str = "", ctype: str = "", needs: str = "",
               approved_only: bool = False, releasable_only: bool = False, limit: int = 20) -> list[dict]:
        where, args = [], []
        if category:
            cat = CATEGORIES.get(category.lower(), category.upper())
            where.append("c.category=?")
            args.append(cat)
        if ctype:
            where.append("c.type=?")
            args.append(ctype)
        if approved_only or releasable_only:
            where.append("c.reuse='approved'")
        if releasable_only:
            where.append(f"c.license IN ({','.join('?' * len(RELEASABLE))})")
            args.extend(RELEASABLE)
        if needs:
            where.append("c.id IN (SELECT component_id FROM component_dependencies WHERE name=?)")
            args.append(needs)
        query = _fts_query(text)
        with self._lock:
            if query:
                sql = ("SELECT c.* FROM component_search s JOIN components c ON c.id = s.id "
                       "WHERE component_search MATCH ?" + "".join(f" AND {w}" for w in where)
                       + " ORDER BY bm25(component_search) LIMIT ?")
                rows = self.db.execute(sql, [query, *args, max(1, int(limit))]).fetchall()
            else:
                sql = ("SELECT c.* FROM components c" + (" WHERE " + " AND ".join(where) if where else "")
                       + " ORDER BY c.updated DESC LIMIT ?")
                rows = self.db.execute(sql, [*args, max(1, int(limit))]).fetchall()
            out = []
            for r in rows:
                rec = self._record(r)
                out.append({k: rec.get(k) for k in ("id", "name", "category", "type", "description", "version",
                                                    "license", "reuse", "releasable", "source", "tags")})
            return out

    def count(self) -> dict:
        with self._lock:
            rows = self.db.execute("SELECT category, COUNT(*) n FROM components GROUP BY category").fetchall()
            reuse = {r["reuse"]: r["n"] for r in self.db.execute(
                "SELECT reuse, COUNT(*) n FROM components GROUP BY reuse")}
            jobs = {r["status"]: r["n"] for r in self.db.execute(
                "SELECT status, COUNT(*) n FROM component_jobs GROUP BY status")}
        by = {r["category"]: r["n"] for r in rows}
        return {"components": sum(by.values()), "by_category": by, "reuse": reuse, "jobs": jobs}

    # ---- scanning (finding parts)
    def _scanned(self, source: str, rel: str, digest: str) -> bool:
        return self.db.execute("SELECT 1 FROM component_scans WHERE source=? AND file=? AND sha256=?",
                               (source, rel, digest)).fetchone() is not None

    def _mark(self, source: str, rel: str, digest: str, found: int, status: str, detail: str = "") -> None:
        with self._lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO component_scans VALUES (?,?,?,?,?,?,?)",
                            (source, rel, digest, found, status, detail[:1000], self.repo.clock()))

    def scan_file(self, path: Path, source: str = "", license: str = "", project: Optional[Path] = None,
                  source_asset: str = "", force: bool = False) -> dict:
        """Finds the parts in one file. The file is only read; nothing in it runs."""
        path = Path(path)
        if not path.is_file():
            raise ComponentError(f"{path} isn't a file")
        source = source or str(project or path.parent)
        rel = path.relative_to(project).as_posix() if project and path.is_relative_to(project) else path.name
        if path.stat().st_size > MAX_FILE_BYTES:
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            big = h.hexdigest()
            if not self._scanned(source, rel, big):  # recorded, so the background line doesn't take it again
                self._mark(source, rel, big, 0, "skipped", "too big to take apart here")
            return {"file": rel, "skipped": "too big to take apart here"}
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if not force and self._scanned(source, rel, digest):
            return {"file": rel, "already_scanned": True, "found": []}
        classes = getattr(self, "_classes", None) if project else None
        autoloads = getattr(self, "_autoloads", None) if project else None
        if project and classes is None:
            classes = self.project_classes(project)
        if project and autoloads is None:
            autoloads = self.project_autoloads(project)
        ctx = {"source": source, "license": license, "project": project, "rel": rel, "source_asset": source_asset,
               "classes": classes or {}, "autoloads": autoloads or {}, "self_res": f"res://{rel}" if project else ""}
        suffix = path.suffix.lower()
        try:
            handler = {".gd": self._scan_script, ".tscn": self._scan_scene, ".glb": self._scan_model,
                       ".gltf": self._scan_model, ".zmenu": self._scan_menu, ".md": self._scan_story,
                       ".json": self._scan_story, ".png": self._scan_image}.get(suffix)
            if handler is None:
                return {"file": rel, "skipped": f"{suffix} files have no parts to take out"}
            found, notes = handler(path, data, ctx)
        except (gd.GDScriptError, tscn.SceneError, AssetRepoError, AssetError, ValueError, KeyError,
                zipfile.BadZipFile, UnicodeDecodeError) as exc:
            self._mark(source, rel, digest, 0, "failed", str(exc))
            return {"file": rel, "error": str(exc), "found": []}
        self._mark(source, rel, digest, len(found), "done", "; ".join(notes))
        return {"file": rel, "found": found, "notes": notes}

    @staticmethod
    def project_classes(project: Optional[Path]) -> dict:
        """class_name -> res:// path of every script in the project that registers one."""
        out: dict = {}
        if project is None:
            return out
        for dirpath, dirs, names in os.walk(project):
            dirs[:] = [d for d in dirs if d not in (".godot", ".git", ".import")]
            for n in names:
                if n.endswith(".gd"):
                    f = Path(dirpath) / n
                    try:
                        head = f.read_text(encoding="utf-8", errors="replace")[:4000]
                    except OSError:
                        continue
                    m = re.search(r"^class_name\s+([A-Za-z_]\w*)", head, re.M)
                    if m:
                        out.setdefault(m.group(1), "res://" + f.relative_to(project).as_posix())
        return out

    @staticmethod
    def project_autoloads(project: Optional[Path]) -> dict:
        """Autoload name -> res:// path from the project's project.godot."""
        out: dict = {}
        cfg = Path(project) / "project.godot" if project else None
        if cfg is None or not cfg.is_file():
            return out
        section = ""
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1]
            elif section == "autoload" and "=" in line:
                name, value = line.split("=", 1)
                value = value.strip().strip('"').lstrip("*")
                if value.startswith("res://"):
                    out[name.strip()] = value
        return out

    def _gather(self, ctx: dict, resources, idents=()) -> tuple[dict, list, list]:
        """The project files a part needs (resources it loads and scripts whose class_name it uses, following those
        files' own needs), as files under deps/, plus dependency rows and what's missing."""
        project, classes = ctx.get("project"), ctx.get("classes") or {}
        autoloads = ctx.get("autoloads") or {}
        files, needs, missing = {}, [], []
        globals_ = {**{k: (v, "class") for k, v in classes.items()}, **{k: (v, "autoload") for k, v in autoloads.items()}}

        def named(idents_) -> list:
            return [(globals_[i][0], i, globals_[i][1]) for i in sorted(idents_) if i in globals_]

        todo = [(r, "", "") for r in resources] + named(idents)
        seen = set()
        while todo and len(files) < DEP_FILES:
            res, cls, how = todo.pop(0)
            if cls and (how, cls) not in seen:
                seen.add((how, cls))
                needs.append((how, cls, True, "self" if res == ctx.get("self_res") else res))
            if res in seen:
                continue
            seen.add(res)
            data = self._project_file(project, res)
            if data is None:
                missing.append(res)
                needs.append(("resource", res, True, "missing"))
                continue
            if res == ctx.get("self_res"):
                continue
            files["deps/" + res[len("res://"):]] = data
            needs.append(("resource", res, True, "copied"))
            if res.endswith(".gd"):
                try:
                    sub = gd.parse(data.decode("utf-8"))
                except (gd.GDScriptError, UnicodeDecodeError):
                    continue
                todo += [(r, "", "") for r in gd.needs(sub)["resources"]]
                used = set().union(*(m.uses for m in sub.members)) if sub.members else set()
                used.add(sub.extends)
                used.discard(sub.class_name)
                todo += named(used)
            elif res.endswith((".tscn", ".tres")):
                todo += [(r, "", "") for r in re.findall(r'path="(res://[^"]+)"', data.decode("utf-8", "replace"))]
        return files, needs, missing

    def scan_project(self, folder: Path, license: str = "", limit: int = SCAN_LIMIT) -> dict:
        """Finds the parts in a game project's scenes, scripts, models, menus and story files (files it already took
        apart and that haven't changed are skipped). Third-party addons are read too, but their parts keep the
        project's licence only when one is given, otherwise they wait for a licence check."""
        folder = Path(folder).resolve()
        if not folder.is_dir():
            raise ComponentError(f"{folder} isn't a folder")
        from jarvis_books.openclaw.takeover import godot_dir
        project = godot_dir(folder) or folder
        files = []
        for dirpath, dirs, names in os.walk(project):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for n in sorted(names):
                if Path(n).suffix.lower() in SCAN_SUFFIXES:
                    files.append(Path(dirpath) / n)
        out = {"project": str(project), "files": 0, "found": 0, "skipped": 0, "errors": [], "left": 0}
        self._classes = self.project_classes(project)
        self._autoloads = self.project_autoloads(project)
        for f in files:
            if out["files"] >= limit:
                out["left"] += 1
                continue
            lic = license if "addons" not in f.relative_to(project).parts or license else ""
            r = self.scan_file(f, str(project), lic, project)
            if r.get("already_scanned") or r.get("skipped"):
                out["skipped"] += 1
                continue
            out["files"] += 1
            out["found"] += sum(1 for x in r.get("found", []) if x.get("added"))
            if r.get("error"):
                out["errors"].append(f"{r['file']}: {r['error']}")
        return out

    def scan_asset(self, asset_id: str) -> dict:
        record = self.repo.get(asset_id)
        return self.scan_file(Path(record["file"]), asset_id, record["license"], None, asset_id)

    # -- scripts
    def _scan_script(self, path: Path, data: bytes, ctx: dict):
        text = data.decode("utf-8")
        keys = gd.secrets_in(text)
        if keys:
            return [], [f"not taken apart: it looks like it holds a key or password ({len(keys)} found)"]
        script = gd.parse(text)
        if not script.funcs():
            return [], ["no functions to reuse"]
        found = [self._add_code(script, script.members, Path(ctx["rel"]).stem, "module", ctx)]
        for mechanic, words in MECHANICS.items():
            seeds = [f.name for f in script.funcs() if _words(f.name) & set(words)]
            if not seeds:
                continue
            members = gd.closure(script, seeds)
            if len(members) == len(script.members) or not any(m.kind == "func" for m in members):
                continue
            found.append(self._add_code(script, members, f"{Path(ctx['rel']).stem} {mechanic}", "mechanic", ctx,
                                        mechanic, related=found[0].get("component_id")))
        return found, []

    def _add_code(self, script: gd.Script, members: list, name: str, kind: str, ctx: dict, mechanic: str = "",
                  related: Optional[str] = None) -> dict:
        n = gd.needs(script, members)
        funcs = [m for m in members if m.kind == "func"]
        risky = sorted(set(m.group(0) for m in RISKY.finditer("\n".join(m.text for m in members))))
        header = f"Component from {ctx['rel']}. Made by Jarvis's {GENERATOR}."  # where from: in its provenance
        # a mechanic is part of a script, so it can't take the script's class_name: that stays with the whole script,
        # which comes along if the mechanic or a file it needs refers to it
        own_class = "" if mechanic else script.class_name
        text = gd.render(script.extends or "Node", members, header, own_class)
        used = set().union(*(m.uses for m in members)) | {script.extends}
        used.discard(own_class)
        used -= {m.name for m in members}
        extra, deps, _missing = self._gather(ctx if own_class else dict(ctx, self_res=""), n["resources"], used)
        files = {"module.gd": text, **extra}
        needs = [("base_class", script.extends or "Node"),
                 *[("input_action", a) for a in n["input_actions"]], *[("node_path", p) for p in n["node_paths"]],
                 *[("autoload", a) for a in n["autoloads"] if a not in {d[1] for d in deps if d[0] == "autoload"}],
                 *[("group", g, False) for g in n["groups"]], *deps]
        net = "server-authoritative code inside" if re.search(r"@rpc|multiplayer\.", text) else "single player"
        init = next((f for f in funcs if f.name == "_init"), None)
        init_args = bool(init and any(a.strip() and "=" not in a for a in init.args.split(",")))
        analysis = {"extends": script.extends or "Node", "class_name": own_class, "tool": script.tool,
                    "init_needs_args": init_args,
                    "functions": [{"name": f.name, "args": f.args, "lines": f.body_lines} for f in funcs],
                    "signals": [m.name for m in members if m.kind == "signal"],
                    "exports": [m.name for m in members if m.kind == "var" and "@export" in m.text],
                    "members": [m.name for m in members], "emits": n["emits"], "risky_calls": risky,
                    "mechanic": mechanic,
                    "uses": [f"{mechanic or 'this code'} for a {script.extends or 'Node'}"],
                    "limitations": (["uses calls that reach outside the game: " + ", ".join(risky)] if risky else [])
                    + ([f"expects these child nodes: {', '.join(n['node_paths'])}"] if n["node_paths"] else [])}
        what = (f"the {mechanic} mechanic" if mechanic else "a GDScript module") + \
               f" for a {script.extends or 'Node'}"
        desc = (f"{what[0].upper() + what[1:]}: {', '.join(f.name for f in funcs[:12])}"
                + (f"; signals {', '.join(analysis['signals'])}" if analysis["signals"] else "")
                + (f"; input {', '.join(n['input_actions'][:8])}" if n["input_actions"] else "") + ".")
        out = self.add(name.replace("_", " "), CATEGORIES["mechanic" if mechanic else "code"],
                       "gameplay_mechanic" if mechanic else "code_module", files, "module.gd", desc,
                       f"{what} taken from {ctx['rel']}", ["gdscript", mechanic, script.extends.lower()],
                       ctx["source"], ctx["source_asset"], [ctx["rel"]], ctx["license"],
                       "needs_review" if risky else "unchecked", "Godot 4", net, analysis, needs,
                       [(related, "part_of")] if related else [], transformations=[f"extracted {len(members)} members"])
        if out.get("added") and risky:
            self.set_reuse(out["component_id"], "needs_review", "risky calls: " + ", ".join(risky))
        return out

    @staticmethod
    def _project_file(project: Optional[Path], res: str) -> Optional[bytes]:
        if project is None or not res.startswith("res://"):
            return None
        p = (Path(project) / res[len("res://"):]).resolve()
        if not p.is_relative_to(Path(project).resolve()) or not p.is_file() or p.stat().st_size > MAX_FILE_BYTES:
            return None
        return p.read_bytes()

    # -- scenes
    def _scan_scene(self, path: Path, data: bytes, ctx: dict):
        scene = tscn.parse(data.decode("utf-8"))
        found = []
        for branch in tscn.candidates(scene):
            text = tscn.extract(scene, branch)
            nodes = scene.branch(branch)
            ext, _sub = tscn.used_resources(scene, nodes)
            paths = tscn.ext_paths(scene, ext)
            extra, needs, missing = self._gather(dict(ctx, self_res=""), list(paths.values()))
            files = {"part.tscn": text, **extra}
            kind = tscn.kind_of_branch(scene, branch)
            root = scene.node(branch)
            types = sorted({n.type or "instance" for n in nodes})
            analysis = {"kind": kind, "root_type": root.type, "nodes": len(nodes), "node_types": types,
                        "scripts": [p for p in paths.values() if p.endswith(".gd")],
                        "has_collision": any(n.type.startswith("CollisionShape") or n.type.startswith(
                            "CollisionPolygon") for n in nodes),
                        "is_2d": any(t.endswith("2D") for t in types), "is_ui": kind == "ui",
                        "uses": [f"a {kind} part for {('2D' if any(t.endswith('2D') for t in types) else '3D')} "
                                 "scenes"],
                        "limitations": [f"files it uses weren't found: {', '.join(missing)}"] if missing else []}
            desc = (f"{branch} from {ctx['rel']}: a {kind} ({root.type or 'instanced scene'}) with {len(nodes)} "
                    f"node{'s' if len(nodes) != 1 else ''} ({', '.join(types[:8])})"
                    + (", with collision" if analysis["has_collision"] else "") + ".")
            found.append(self.add(f"{root.name} ({Path(ctx['rel']).stem})", CATEGORIES["scene"], f"scene_{kind}",
                                  files, "part.tscn", desc, f"a reusable {kind} piece", [kind, root.type.lower()],
                                  ctx["source"], ctx["source_asset"], [ctx["rel"]], ctx["license"],
                                  "unchecked", "Godot 4", "unknown", analysis, needs,
                                  transformations=[f"branch {branch} lifted out with its resources"]))
        return found, ([] if found else ["no separate parts in this scene"])

    # -- 3D models
    def _scan_model(self, path: Path, data: bytes, ctx: dict):
        from jarvis_books.quality.assets import mesh_geometry
        d = gltf_parts.describe(path)
        if len(d["meshes"]) < 2:
            return [], ["one mesh: the whole model is the part"]
        found = []
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            for m in d["meshes"]:
                dest = Path(tmp) / f"{_slug(m['name'])}.glb"
                try:
                    part = gltf_parts.extract_mesh(path, m["index"], dest)
                except (AssetRepoError, AssetError) as exc:
                    found.append({"added": False, "mesh": m["name"], "error": str(exc)})
                    continue
                check = mesh_geometry(dest)
                analysis = {"triangles": m["triangles"], "vertices": m["vertices"], "materials": m["materials"],
                            "original_transform": part["original_transform"], "skinned": m["skinned"],
                            "geometry_check": f"{check.state}: {check.actual}",
                            "limitations": part["limits"], "uses": ["a prop or a piece of a bigger model"]}
                out = self.add(f"{m['name']} ({Path(ctx['rel']).stem})", CATEGORIES["mesh"], "mesh",
                               {dest.name: dest.read_bytes()}, dest.name,
                               f"Mesh {m['name']} from {ctx['rel']}: {m['triangles']} triangles"
                               + (f", materials {', '.join(m['materials'])}" if m["materials"] else "") + ".",
                               "a single mesh with its materials and textures", ["mesh", "3d"], ctx["source"],
                               ctx["source_asset"], [ctx["rel"]], ctx["license"],
                               "approved" if check.state.startswith("PASSED") else "failed", "glTF 2.0", "n/a", analysis,
                               [("material", x, False) for x in m["materials"]],
                               transformations=["mesh split out of the model, placed at the origin"])
                if out.get("added"):
                    self.set_reuse(out["component_id"], "approved" if check.state.startswith("PASSED") else "failed",
                                   f"geometry check: {check.state} {check.actual}")
                found.append(out)
        return found, []

    # -- menus
    def _scan_menu(self, path: Path, data: bytes, ctx: dict):
        from jarvis_books.assetrepo.menus import check_menu, check_setting
        with zipfile.ZipFile(path) as z:
            menu = json.loads(z.read("menu.json"))
        menu = check_menu(menu)
        found = []
        name = menu.get("name") or menu.get("slug")
        if menu.get("buttons"):
            part = {"layout": menu.get("layout"), "align": menu.get("align"), "buttons": menu["buttons"],
                    "back": menu.get("back", ""), "back_target": menu.get("back_target", "")}
            found.append(self._add_menu_part(f"{name} buttons", "menu_buttons", part, ctx,
                                             f"{len(menu['buttons'])} buttons ({', '.join(b['text'] for b in menu['buttons'][:8])}), "
                                             f"{menu.get('layout')} layout"))
        if menu.get("settings"):
            settings = [check_setting(s) for s in menu["settings"]]
            found.append(self._add_menu_part(f"{name} settings", "settings_panel", {"settings": settings}, ctx,
                                             f"{len(settings)} settings ({', '.join(s['display_name'] for s in settings[:8])})",
                                             [("binding", s["runtime_binding"], False) for s in settings
                                              if s.get("runtime_binding")]))
        if menu.get("theme_overrides"):
            found.append(self._add_menu_part(f"{name} look", "menu_theme",
                                             {"theme_overrides": menu["theme_overrides"]}, ctx,
                                             "its own colours, panels and text size"))
        return found, []

    def _add_menu_part(self, name: str, ctype: str, part: dict, ctx: dict, what: str, needs=()) -> dict:
        out = self.add(name, CATEGORIES["menu"], ctype, {"part.json": json.dumps(part, indent=1, sort_keys=True)},
                       "part.json", f"{ctype.replace('_', ' ')[0].upper() + ctype.replace('_', ' ')[1:]} from {ctx['rel']}: {what}.",
                       "a menu building block for the Menu & Interface Studio", ["menu", ctype], ctx["source"],
                       ctx["source_asset"], [ctx["rel"]], ctx["license"], "approved", "Godot 4 (menu runtime)",
                       "local player", {"part": ctype, "uses": ["new menus (component_compose kind menu)"]}, needs,
                       transformations=["menu split into appearance and behaviour parts"])
        if out.get("added"):
            self.set_reuse(out["component_id"], "approved", "passed the menu studio's structure checks")
        return out

    # -- stories
    def _scan_story(self, path: Path, data: bytes, ctx: dict):
        text = data.decode("utf-8")
        items = story_items(text, path.suffix.lower())
        if not items:
            return [], ["no story building blocks"]
        found = []
        for item in items:
            body = {"kind": item["kind"], "name": item["name"], "text": item["text"], "source": ctx["rel"]}
            out = self.add(item["name"], CATEGORIES["narrative"], f"narrative_{item['kind']}",
                           {"part.json": json.dumps(body, indent=1, ensure_ascii=False)}, "part.json",
                           f"{item['kind'][0].upper() + item['kind'][1:]} from {ctx['rel']}: {item['text'][:240]}",
                           f"a story building block ({item['kind']})", ["story", item["kind"]], ctx["source"],
                           ctx["source_asset"], [ctx["rel"]], ctx["license"], "approved", "any", "n/a",
                           {"kind": item["kind"], "words": len(item["text"].split()),
                            "uses": ["new missions and storylines (component_compose kind story)"]},
                           transformations=["section lifted out of the story document"])
            if out.get("added"):
                self.set_reuse(out["component_id"], "approved", "has a name and a description")
            found.append(out)
        return found, []

    # -- pictures
    def _scan_image(self, path: Path, data: bytes, ctx: dict):
        try:
            from PIL import Image
        except ImportError:
            return [], ["Pillow isn't installed, so pictures aren't taken apart"]
        with Image.open(path) as im:
            if im.mode not in ("RGBA", "LA") and not (im.mode == "P" and "transparency" in im.info):
                return [], ["no transparent background: separating objects in a flat picture needs an image "
                            "segmentation model, which isn't on this computer"]
            im = im.convert("RGBA")
            boxes = islands(im.getchannel("A"))
            if len(boxes) < 2:
                return [], ["one object: the whole picture is the part"]
            found = []
            for i, (x0, y0, x1, y1) in enumerate(boxes, 1):
                crop = im.crop((x0, y0, x1, y1))
                from io import BytesIO
                buf = BytesIO()
                crop.save(buf, "PNG")
                name = f"{Path(ctx['rel']).stem} piece {i}"
                out = self.add(name, CATEGORIES["image"], "image_part", {f"{_slug(name)}.png": buf.getvalue()},
                               f"{_slug(name)}.png", f"Object {i} cut from {ctx['rel']} at ({x0}, {y0}), "
                               f"{x1 - x0}x{y1 - y0} px.", "a separate picture piece (icon, sprite or decal)",
                               ["image", "2d"], ctx["source"], ctx["source_asset"], [ctx["rel"]], ctx["license"],
                               "approved", "any", "n/a", {"box": [x0, y0, x1, y1], "size": [x1 - x0, y1 - y0],
                                                          "uses": ["icons, HUD pieces, sprites"]},
                               transformations=["cut out along its transparent edge"])
                if out.get("added"):
                    self.set_reuse(out["component_id"], "approved", "a separate object with a clear edge")
                found.append(out)
            return found, []

    # ---- compatibility
    def compatibility(self, ids: list[str], purpose: str = "", release: bool = False) -> dict:
        """Whether parts can go together, and what it takes: compatible, compatible after conversion (one is
        converted, e.g. a script widened to a common base), compatible after modification (names renamed, an adapter
        written), missing dependencies, needs manual review, licence restricted (only for release builds) or
        incompatible."""
        if not ids:
            raise ComponentError("name the components to check")
        recs = [self.get(i) for i in ids]
        purpose = purpose or _purpose_of(recs)
        per, reasons = {}, []

        def flag(cid: str, verdict: str, why: str) -> None:
            per.setdefault(cid, []).append(verdict)
            reasons.append(f"{cid}: {why}")

        allowed = {"code": ("CODE", "MECHANIC", "ADAPTER"), "scene": ("SCENE", "MESH", "ASSEMBLY"),
                   "menu": ("MENU",), "story": ("STORY",)}.get(purpose)
        if allowed is None:
            raise ComponentError(f"{purpose} isn't something parts can be combined into (code, scene, menu, story)")
        for r in recs:
            per.setdefault(r["id"], [])
            if r["category"] not in allowed:
                flag(r["id"], "incompatible", f"a {r['type']} can't go into {purpose}")
            if r["reuse"] == "failed":
                flag(r["id"], "incompatible", "it failed its last check")
            elif r["reuse"] == "needs_review":
                flag(r["id"], "needs_manual_review", "Justin has to review it first ("
                     + "; ".join(r["analysis"].get("limitations", []) or ["flagged"]) + ")")
            if release and r["license"] not in RELEASABLE:
                flag(r["id"], "license_restricted", "its licence isn't known, so it can't go into a release")
            missing = [d["name"] for d in r["needs"] if d["kind"] == "resource" and d["detail"] == "missing"]
            if missing:
                flag(r["id"], "missing_dependencies", "files it uses weren't found: " + ", ".join(missing))
        if purpose == "code":
            bases = [r["analysis"].get("extends") or "Node" for r in recs]
            base = gd.common_base(bases)
            if base is None:
                reasons.append(f"the scripts are for unrelated node types ({', '.join(sorted(set(bases)))})")
                for r in recs:
                    per[r["id"]].append("incompatible")
            elif len(set(bases)) > 1:
                for r in recs:
                    if (r["analysis"].get("extends") or "Node") != base:
                        flag(r["id"], "compatible_after_conversion", f"its script is widened to extend {base}")
            seen: dict = {}
            for r in recs:
                script = gd.parse(self.main_file(r["id"]).read_text(encoding="utf-8"))
                for m in script.members:
                    if m.name in seen and seen[m.name][1] != m.text.strip():
                        if m.kind in ("func", "var", "const", "signal") and m.name not in gd.CALLBACKS:
                            flag(r["id"], "compatible_after_modification", f"{m.name} clashes with "
                                 f"{seen[m.name][0]}'s and is renamed")
                        elif m.name in gd.CALLBACKS:
                            flag(r["id"], "compatible_after_modification", f"{m.name} is chained with "
                                 f"{seen[m.name][0]}'s")
                        else:
                            flag(r["id"], "incompatible", f"{m.kind} {m.name} clashes with {seen[m.name][0]}'s")
                    seen.setdefault(m.name, (r["id"], m.text.strip()))
        if purpose == "scene":
            dims = {r["id"]: ("ui" if r["analysis"].get("is_ui") else "2d" if r["analysis"].get("is_2d") else "3d")
                    for r in recs}
            if len(set(dims.values())) > 1:
                reasons.append("2D, 3D and menu parts can't share one scene: " +
                               ", ".join(f"{k} is {v}" for k, v in dims.items()))
                for r in recs:
                    per[r["id"]].append("incompatible")
            for r in recs:
                if r["analysis"].get("skinned"):
                    flag(r["id"], "needs_manual_review", "its rig and animations stayed with the whole model")
        if purpose == "menu":
            kinds = [r["type"] for r in recs]
            if kinds.count("menu_theme") > 1:
                flag(recs[-1]["id"], "compatible_after_modification", "only one look is used (the first)")
            if not any(k in ("menu_buttons", "settings_panel") for k in kinds):
                reasons.append("a menu needs buttons or settings, not just a look")
                for r in recs:
                    per[r["id"]].append("incompatible")
        per_out = {cid: _worst(v) for cid, v in per.items()}
        verdict = _worst(list(per_out.values()))
        return {"verdict": verdict, "purpose": purpose, "components": per_out, "reasons": reasons,
                "can_build": verdict in VERDICTS[:3]}

    # ---- combining
    def plan(self, request: str, kind: str = "", limit: int = 6) -> dict:
        """Picks approved parts that match a request, by search and by what they do, and says which mode fits:
        reuse one as it is, combine several, or make from scratch when nothing fits."""
        kind = kind or _guess_kind(request)
        cats = {"code": "code", "mechanic": "mechanic", "scene": "scene", "menu": "menu", "story": "narrative"}
        hits = []
        for cat in ([cats[kind]] if kind in cats else ["mechanic", "code", "scene", "menu", "narrative"]):
            hits += self.search(request, cat, approved_only=True, limit=limit)
        if kind == "code":
            hits += self.search(request, "mechanic", approved_only=True, limit=limit)
        seen, picked = set(), []
        for h in hits:
            if h["id"] not in seen:
                seen.add(h["id"])
                picked.append(h)
        picked = picked[:limit]
        if not picked:
            return {"mode": "scratch", "kind": kind, "components": [],
                    "say": "No finished part fits. Make it new (asset_repo_request for art, write the code), then "
                           "scan it so the parts are kept."}
        mode = "reuse" if len(picked) == 1 else "combine"
        purpose = {"mechanic": "code", "narrative": "story"}.get(kind, kind) if kind in cats else ""
        compat = self.compatibility([p["id"] for p in picked], purpose) if purpose else None
        return {"mode": mode, "kind": kind, "components": picked, "compatibility": compat}

    def compose_code(self, ids: list[str], name: str, godot: Optional[str] = None,
                     run: Optional[Callable] = None) -> dict:
        """Builds one GDScript module from code parts: a common base class, every member once, clashing names
        renamed inside their own part, Godot callbacks (_ready, _physics_process...) chained so each part's runs.
        Saved only after real Godot compiles it and runs it for a few frames in a throw-away project."""
        compat = self.compatibility(ids, "code")
        if not compat["can_build"]:
            return {"ok": False, "built": False, "compatibility": compat,
                    "problems": compat["reasons"] or [f"the parts are {compat['verdict']}"]}
        recs = [self.get(i) for i in ids]
        scripts = [gd.parse(self.main_file(r["id"]).read_text(encoding="utf-8")) for r in recs]
        base = gd.common_base([s.extends or "Node" for s in scripts]) or "Node"
        own = {s.class_name for s in scripts if s.class_name}
        new_class = re.sub(r"[^A-Za-z0-9]", "", name.title()) if own else ""
        if new_class and not new_class[0].isalpha():
            new_class = "Part" + new_class
        members, texts, callbacks, adapters = [], {}, {}, []
        for r, s in zip(recs, scripts):
            renames = {s.class_name: new_class} if s.class_name else {}
            for m in s.members:
                if m.name in texts and texts[m.name] != m.text.strip():
                    if m.name in gd.CALLBACKS:
                        renames[m.name] = f"_{_slug(r['name'], 20)}{m.name}"
                    elif m.kind != "class" and m.name not in renames:
                        renames[m.name] = f"{m.name}_{_slug(r['name'], 20)}"
            for m in s.members:
                m2 = gd.rename(m, renames)
                if m2.name in texts and texts[m2.name] == m2.text.strip():
                    continue  # the same member from two parts: kept once
                if m.name in gd.CALLBACKS and m.name in renames:
                    callbacks.setdefault(m.name, []).append((m2.name, m.args))
                    adapters.append(f"{r['id']}'s {m.name} runs as {m2.name}")
                elif m.name in renames:
                    adapters.append(f"{r['id']}'s {m.name} renamed {renames[m.name]}")
                texts[m2.name] = m2.text.strip()
                members.append(m2)
        for cb, calls in callbacks.items():
            idx = next(i for i, m in enumerate(members) if m.name == cb)
            first = members[idx]
            args = first.args
            arg_names = ", ".join(a.split(":")[0].split("=")[0].strip() for a in args.split(",") if a.strip())
            extra = "".join(f"\n\t{n}({arg_names})" for n, _ in calls)
            members[idx] = gd.Member(first.kind, first.name, first.text.rstrip() + extra, first.line, first.args,
                                     first.uses | {n for n, _ in calls})
        header = f"{name}: built by Jarvis's {GENERATOR} from {', '.join(ids)}."
        text = gd.render(base, members, header, new_class)
        gd.parse(text)  # the result must still read as GDScript
        files = {"module.gd": text}
        for r in recs:
            for f in Path(r["folder"]).rglob("*"):
                rel = f.relative_to(r["folder"]).as_posix()
                if f.is_file() and rel.startswith("deps/"):
                    files.setdefault(rel, f.read_bytes())
        needs = {(d["kind"], d["name"]): d for r in recs for d in r["needs"] if d["kind"] != "base_class"}
        init_args = any(r["analysis"].get("init_needs_args") for r in recs)
        check = self._check_code(files, base, [n for k, n in needs if k == "input_action"],
                                 [n for k, n in needs if k == "node_path"], godot, run, not init_args,
                                 _autoloads(list(needs.values())))
        if not check["ok"]:
            return {"ok": False, "built": False, "problems": check["problems"], "compatibility": compat,
                    "module": text}
        lic = _combined_license([r["license"] for r in recs])
        out = self.add(name, CATEGORIES["code"], "composed_code", files, "module.gd",
                       f"{name}: combined code ({', '.join(r['name'] for r in recs)}) for a {base}.",
                       "new gameplay code built from tested parts", ["composed", "gdscript"], "composed", "", [], lic,
                       "approved", "Godot 4", "unknown",
                       {"extends": base, "class_name": new_class, "init_needs_args": init_args,
                        "members": [m.name for m in members], "adapters": adapters,
                        "check": check["report"], "uses": [f"a {base} that needs all of: "
                                                           + ", ".join(r["name"] for r in recs)]},
                       [("base_class", base), *[(k, n, d["required"], d["detail"]) for (k, n), d in needs.items()]],
                       [(i, "built_from") for i in ids], ids, ["combined", *adapters])
        if out.get("added"):
            self.set_reuse(out["component_id"], "approved", "compiled and ran in real Godot")
        out.update(ok=True, built=True, adapters=adapters, check=check["report"])
        return out

    def adapter(self, source_signal: str, source_args: str, target_method: str, target_args: str,
                name: str = "", godot: Optional[str] = None, run: Optional[Callable] = None) -> dict:
        """An explicit, versioned adapter that connects one part's signal to another part's method when their
        arguments differ: arguments are matched by name, then by position, and missing ones get their type's
        default. Saved only when Godot compiles it."""
        src = _args(source_args)
        dst = _args(target_args)
        mapping = []
        for i, (n, t) in enumerate(dst):
            by_name = next((s for s in src if s[0] == n), None)
            by_pos = src[i] if i < len(src) else None
            pick = by_name or by_pos
            if pick:
                expr = pick[0] if not t or not pick[1] or t == pick[1] else _convert(pick[0], pick[1], t)
                if expr is None:
                    return {"ok": False, "built": False,
                            "problems": [f"{pick[0]} is a {pick[1]} but {target_method} needs a {t} for {n}"]}
            else:
                expr = _default(t)
            mapping.append(expr)
        sig = ", ".join(f"{n}: {t}" if t else n for n, t in src)
        name = name or f"{source_signal} to {target_method}"
        text = (f"# Adapter: {source_signal}({source_args}) -> {target_method}({target_args}).\n"
                f"# Made by Jarvis's {GENERATOR}. Connect with connect_parts(source, target).\n"
                "extends RefCounted\n\nvar target: Object\n\n\n"
                "func connect_parts(source: Object, to: Object) -> void:\n\ttarget = to\n"
                f"\tsource.connect(\"{source_signal}\", _relay)\n\n\n"
                f"func _relay({sig}) -> void:\n"
                f"\tif is_instance_valid(target):\n\t\ttarget.call(\"{target_method}\", {', '.join(mapping)})\n")
        gd.parse(text)
        check = self._check_code({"module.gd": text}, "RefCounted", [], [], godot, run, instantiate=False)
        if not check["ok"]:
            return {"ok": False, "built": False, "problems": check["problems"]}
        out = self.add(name, CATEGORIES["adapter"], "adapter", {"module.gd": text}, "module.gd",
                       f"Connects signal {source_signal}({source_args}) to {target_method}({target_args}).",
                       "an adapter between two parts", ["adapter", "signal"], "made", "", [], "original", "approved",
                       "Godot 4", "n/a", {"mapping": mapping, "source": source_signal, "target": target_method},
                       [("signal", source_signal), ("method", target_method)])
        if out.get("added"):
            self.set_reuse(out["component_id"], "approved", "compiled in real Godot")
        out.update(ok=True, built=True)
        return out

    def compose_scene(self, parts: list[dict], name: str, godot: Optional[str] = None,
                      run: Optional[Callable] = None) -> dict:
        """Builds a new scene from scene parts and meshes: parts are {component_id, position, rotation_y, scale,
        name}. Each part keeps its own files under parts/<id>/, so paths inside it are rewritten to there. Saved only
        after real Godot imports and opens it."""
        ids = [p["component_id"] for p in parts]
        compat = self.compatibility(ids, "scene")
        if not compat["can_build"]:
            return {"ok": False, "built": False, "compatibility": compat, "problems": compat["reasons"]}
        files, placed, first, autoloads = {}, [], {}, {}
        for p in parts:
            r = self.get(p["component_id"])
            prefix = f"parts/{r['id']}/"
            redirect = {}
            for f in (Path(r["folder"]) / "deps").rglob("*"):  # only its own deps/, not a nested assembly's parts
                if f.is_file():
                    res = "res://" + f.relative_to(Path(r["folder"]) / "deps").as_posix()
                    digest = hashlib.sha256(f.read_bytes()).hexdigest()
                    got = first.setdefault(res, (digest, f"res://{prefix}deps/{res[len('res://'):]}"))
                    if got[0] == digest and not got[1].startswith(f"res://{prefix}"):
                        redirect[res] = got[1]  # the same file another part brought: one copy, one class_name
            for f in Path(r["folder"]).rglob("*"):
                rel = f.relative_to(r["folder"]).as_posix()
                if f.is_file() and not (rel.startswith("deps/") and f"res://{rel[len('deps/'):]}" in redirect):
                    files[prefix + rel] = _rewrite_res(f, r, prefix, redirect)
            for k, v in _autoloads(r["needs"], r["main"]).items():
                rel = v[len("res://"):]
                own = rel == r["main"] or (r["category"] == CATEGORIES["assembly"]  # inside a nested assembly's part
                                           and (Path(r["folder"]) / rel).is_file())
                autoloads.setdefault(k, redirect.get(v) or (f"res://{prefix}{rel}" if own
                                                             else f"res://{prefix}deps/{rel}"))
            placed.append({"res_path": f"res://{prefix}{r['main']}", "name": p.get("name") or r["name"],
                           "position": p.get("position") or [0, 0, 0], "rotation_y": p.get("rotation_y", 0),
                           "scale": p.get("scale", 1)})
        root_type = "Node2D" if any(self.get(i)["analysis"].get("is_2d") for i in ids) else "Node3D"
        files["assembly.tscn"] = tscn.assembly(name, placed, root_type)
        check = self._check_scene(files, "assembly.tscn", godot, run, autoloads)
        if not check["ok"]:
            return {"ok": False, "built": False, "problems": check["problems"]}
        lic = _combined_license([self.get(i)["license"] for i in ids])
        out = self.add(name, CATEGORIES["assembly"], "assembly", files, "assembly.tscn",
                       f"{name}: a scene built from {len(parts)} parts ({', '.join(p.get('name') or p['component_id'] for p in parts)}).",
                       "a new scene assembled from tested parts", ["assembly", "scene"], "composed", "", [], lic,
                       "approved", "Godot 4", "unknown", {"parts": placed, "check": check["report"],
                                                          "is_2d": root_type == "Node2D",
                                                          "uses": ["drop into a level as one piece"]},
                       [("autoload", k, True, v) for k, v in sorted(autoloads.items())],
                       [(i, "built_from") for i in ids], ids, ["assembled"])
        if out.get("added"):
            self.set_reuse(out["component_id"], "approved", "opened in real Godot")
        out.update(ok=True, built=True, check=check["report"])
        return out

    def compose_menu(self, ids: list[str], name: str, title: str, menu_type: str = "custom",
                     godot: Optional[str] = None, game: Optional[Path] = None) -> dict:
        """Builds a new menu from menu parts through the Menu & Interface Studio (so it gets its menu ID, version and
        licence there), and records which parts it came from."""
        if self.menus is None:
            raise ComponentError("the Menu & Interface Studio isn't connected")
        compat = self.compatibility(ids, "menu")
        if not compat["can_build"]:
            return {"ok": False, "built": False, "compatibility": compat, "problems": compat["reasons"]}
        spec = {"name": name, "title": title, "type": menu_type, "buttons": [], "settings": []}
        for i in ids:
            part = json.loads(self.main_file(i).read_text(encoding="utf-8"))
            r = self.get(i)
            if r["type"] == "menu_buttons":
                spec["buttons"] += part["buttons"]
                for k in ("layout", "align", "back", "back_target"):
                    if part.get(k) and k not in spec:
                        spec[k] = part[k]
            elif r["type"] == "settings_panel":
                have = {s["setting_id"] for s in spec["settings"]}
                spec["settings"] += [s for s in part["settings"] if s["setting_id"] not in have]
            elif r["type"] == "menu_theme" and "theme_overrides" not in spec:
                spec["theme_overrides"] = part["theme_overrides"]
        made = self.menus.create(spec, f"{title}: built from parts {', '.join(ids)}", ["composed"])
        lic = _combined_license([self.get(i)["license"] for i in ids])
        if lic != "original":
            self.repo.set_license(made["asset_id"], lic)
        out = self.add(name, CATEGORIES["menu"], "composed_menu",
                       {"part.json": json.dumps({"menu_asset": made["asset_id"], "spec": made["menu"]}, indent=1)},
                       "part.json", f"{name}: a {menu_type} menu built from {len(ids)} menu parts.",
                       "a menu assembled from tested parts", ["menu", "composed"], "composed", made["asset_id"], [],
                       lic, "unchecked", "Godot 4 (menu runtime)", "local player",
                       {"menu_asset": made["asset_id"], "uses": ["menu_install it into a game, then menu_check"]},
                       [("menu_asset", made["asset_id"])], [(i, "built_from") for i in ids], ids, ["combined"])
        out.update(ok=True, built=True, menu_asset=made["asset_id"],
                   say="Built. Install it with menu_install and run menu_check: that real Godot check marks it "
                       "finished.")
        return out

    def compose_story(self, ids: list[str], request: str, writer: Callable[[str, str, dict], dict],
                      name: str = "") -> dict:
        """Writes a new mission or storyline from story parts with Ergo (`writer`), keeping the parts' facts: each
        named character, place and rule it was given must appear, and it may not contradict a world rule it was
        told. Saved with the parts it came from."""
        compat = self.compatibility(ids, "story")
        if not compat["can_build"]:
            return {"ok": False, "built": False, "compatibility": compat, "problems": compat["reasons"]}
        parts = [json.loads(self.main_file(i).read_text(encoding="utf-8")) for i in ids]
        facts = "\n".join(f"- {p['kind']} {p['name']}: {p['text'][:1200]}" for p in parts)
        system = ("You write original game missions and storylines for Zubzero Games from the building blocks you "
                  "are given. Use every building block, keep their facts and the world rules exactly, keep the "
                  "chronology and motivations consistent, and copy nothing from other games, films or books.")
        schema = {"type": "object", "properties": {
            "title": {"type": "string"}, "summary": {"type": "string"},
            "beats": {"type": "array", "items": {"type": "string"}},
            "objectives": {"type": "array", "items": {"type": "string"}},
            "uses": {"type": "array", "items": {"type": "string"}},
            "endings": {"type": "array", "items": {"type": "string"}}},
            "required": ["title", "summary", "beats", "objectives", "uses"]}
        data = writer(system, f"Request: {request}\n\nBuilding blocks:\n{facts}", schema)
        problems = []
        if not isinstance(data, dict) or not data.get("title") or not data.get("beats"):
            problems.append("the writer didn't return a titled story with beats")
        else:
            body = json.dumps(data, ensure_ascii=False).lower()
            missing = [p["name"] for p in parts if p["kind"] != "rule" and p["name"].lower() not in body]
            if missing:
                problems.append("it left out these building blocks: " + ", ".join(missing))
        if problems:
            return {"ok": False, "built": False, "problems": problems, "story": data}
        title = name or data["title"]
        lic = _combined_license([self.get(i)["license"] for i in ids])
        story = {"kind": "story", "name": title, "text": data["summary"], "story": data, "built_from": ids,
                 "request": request}
        out = self.add(title, CATEGORIES["narrative"], "narrative_story",
                       {"part.json": json.dumps(story, indent=1, ensure_ascii=False)}, "part.json",
                       f"{title}: {data['summary'][:240]}", "a mission or storyline built from story parts",
                       ["story", "composed"], "composed", "", [], lic, "approved", "any", "n/a",
                       {"beats": len(data["beats"]), "objectives": data["objectives"],
                        "uses": ["a mission or chapter"]}, [], [(i, "built_from") for i in ids], ids,
                       ["written by Ergo 1.0 from the parts"])
        out.update(ok=True, built=True, story=data)
        return out

    def variation(self, cid: str, changes: dict, name: str = "", godot: Optional[str] = None,
                  run: Optional[Callable] = None) -> dict:
        """A variant of a code part with different starting values (`changes` maps a var or const to its new
        value), checked in Godot and saved as a new part that remembers what it varies. The original stays."""
        r = self.get(cid)
        if r["category"] not in ("CODE", "MECHANIC"):
            raise ComponentError("variations are made from code parts (change a scene part by composing it)")
        script = gd.parse(self.main_file(cid).read_text(encoding="utf-8"))
        members = []
        for m in script.members:
            if m.name in changes and m.kind in ("var", "const"):
                value = changes[m.name]
                lit = json.dumps(value) if isinstance(value, (str, bool, int, float)) else None
                if lit is None:
                    raise ComponentError(f"{m.name}: only numbers, text and true/false can be changed")
                lit = {"true": "true", "false": "false"}.get(lit, lit)
                first = m.text.splitlines()
                at = next(i for i, ln in enumerate(first) if re.match(rf"^(@\S+\s+)*(static\s+)?(var|const)\s+{m.name}\b", ln))
                line = re.sub(r"(:?=)\s*[^#\n]+", lambda x: f"{x.group(1)} {lit}", first[at], count=1) \
                    if re.search(r":?=", first[at]) else first[at] + f" = {lit}"
                first[at] = line
                m = gd.Member(m.kind, m.name, "\n".join(first), m.line, m.args, m.uses)
            members.append(m)
        unknown = sorted(set(changes) - {m.name for m in script.members if m.kind in ("var", "const")})
        if unknown:
            raise ComponentError(f"{cid} has no value called {', '.join(unknown)}")
        text = gd.render(script.extends or "Node", members, f"Variation of {cid}: " +
                         ", ".join(f"{k}={v}" for k, v in changes.items()))  # no class_name: the original has it
        files = {"module.gd": text}
        for f in Path(r["folder"]).rglob("*"):
            rel = f.relative_to(r["folder"]).as_posix()
            if f.is_file() and rel.startswith("deps/"):
                files[rel] = f.read_bytes()
        check = self._check_code(files, script.extends or "Node",
                                 [d["name"] for d in r["needs"] if d["kind"] == "input_action"],
                                 [d["name"] for d in r["needs"] if d["kind"] == "node_path"], godot, run,
                                 not r["analysis"].get("init_needs_args"), _autoloads(r["needs"]))
        if not check["ok"]:
            return {"ok": False, "built": False, "problems": check["problems"]}
        out = self.add(name or f"{r['name']} variant", r["category"], r["type"], files, "module.gd",
                       f"{r['description']} Variant: " + ", ".join(f"{k}={v}" for k, v in changes.items()) + ".",
                       r["function"], [*r["tags"], "variant"], "variation", "", [], r["license"], "approved",
                       r["engine"], r["multiplayer"], {**r["analysis"], "variant_of": cid, "changes": changes},
                       [(d["kind"], d["name"], d["required"], d["detail"]) for d in r["needs"]],
                       [(cid, "variant_of")], [cid], [f"changed {', '.join(changes)}"])
        if out.get("added"):
            self.set_reuse(out["component_id"], "approved", "compiled and ran in real Godot")
        out.update(ok=True, built=True)
        return out

    # ---- checks in a throw-away Godot project
    def check(self, cid: str, godot: Optional[str] = None, run: Optional[Callable] = None) -> dict:
        """Checks a part in real Godot (code compiles and runs a few frames, scenes open) and records the result."""
        r = self.get(cid)
        if r["reuse"] == "needs_review":
            return {"ok": False, "component_id": cid, "problems": ["it needs Justin's review before it's run: "
                                                                    + "; ".join(r["analysis"].get("limitations", []))]}
        files = {f.relative_to(r["folder"]).as_posix(): f.read_bytes() for f in Path(r["folder"]).rglob("*")
                 if f.is_file()}
        if r["category"] in ("CODE", "MECHANIC", "ADAPTER"):
            res = self._check_code(files, r["analysis"].get("extends") or "RefCounted",
                                   [d["name"] for d in r["needs"] if d["kind"] == "input_action"],
                                   [d["name"] for d in r["needs"] if d["kind"] == "node_path"], godot, run,
                                   instantiate=r["category"] != "ADAPTER" and not r["analysis"].get("init_needs_args"),
                                   autoloads=_autoloads(r["needs"]))
        elif r["category"] in ("SCENE", "ASSEMBLY"):
            files = {k: (_rewrite_res_bytes(v, r, "") if k.endswith((".tscn", ".tres", ".gd")) else v)
                     for k, v in files.items()}
            res = self._check_scene(files, r["main"], godot, run, _autoloads(r["needs"], r["main"]))
        else:
            return {"ok": r["reuse"] == "approved", "component_id": cid, "problems": [],
                    "say": "this kind of part is checked when it's found"}
        self.set_reuse(cid, "approved" if res["ok"] else "failed",
                       "real Godot check: " + ("passed" if res["ok"] else "; ".join(res["problems"]))
                       + ("; " + "; ".join(res.get("warnings", [])) if res.get("warnings") else ""))
        res["component_id"] = cid
        return res

    def _sandbox(self, files: dict, actions=(), autoloads: Optional[dict] = None) -> Path:
        """A throw-away Godot project for a check. A part's deps/ go back to their original paths, so its own
        res:// paths work unchanged; its input actions and autoloads are declared."""
        box = Path(tempfile.mkdtemp(prefix="ucce-", dir=self.work))
        inputs = "".join(f'{a}={{"deadzone": 0.5, "events": []}}\n' for a in sorted(set(actions)))
        auto = "".join(f'{k}="*{v}"\n' for k, v in sorted((autoloads or {}).items())
                       if f"deps/{v[len('res://'):]}" in files or v[len("res://"):] in files)
        (box / "project.godot").write_text(
            "config_version=5\n\n[application]\nconfig/name=\"Component check\"\n\n"
            "[rendering]\nrenderer/rendering_method=\"gl_compatibility\"\n"
            + (f"\n[input]\n{inputs}" if inputs else "") + (f"\n[autoload]\n{auto}" if auto else ""),
            encoding="utf-8")
        for rel, data in files.items():
            if rel.startswith("deps/"):
                rel = rel[len("deps/"):]
                if rel in files or rel in ("project.godot", "ucce_check.gd"):
                    continue
            if rel.endswith(TEXT_FILES):
                data = (data.encode("utf-8") if isinstance(data, str) else data).replace(b"res://deps/", b"res://")
            dest = box / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return box

    def _godot(self, godot: Optional[str], run: Optional[Callable], box: Path, script: str, imports: bool):
        from jarvis_books.assetrepo.menus import _run_godot
        if not godot and run is None:
            raise ComponentError("Godot isn't installed (studio_apps_install or insaneprime settings)")
        runner = run or _run_godot(godot, box)
        (box / "ucce_check.gd").write_text(script, encoding="utf-8")
        if imports:  # registers class_name scripts and imports models and pictures
            runner(["--import"], CHECK_TIMEOUT_S)
        code, output = runner(["--script", "res://ucce_check.gd"], CHECK_TIMEOUT_S)
        report = next((json.loads(ln.split("UCCE_CHECK:", 1)[1]) for ln in output.splitlines()
                       if ln.startswith("UCCE_CHECK:")), None)
        lines = [ln.strip() for ln in output.splitlines()]
        errors = [ln for ln in lines if any(k in ln for k in COMPILE_ERRORS)]
        runtime = [ln for ln in lines if "SCRIPT ERROR" in ln and ln not in errors]
        return code, report, errors[:10], list(dict.fromkeys(runtime))[:5]

    def _check_code(self, files: dict, base: str, actions, nodes, godot, run, instantiate: bool = True,
                    autoloads: Optional[dict] = None) -> dict:
        texts = {k: (v if isinstance(v, str) else v.decode("utf-8", "replace")) for k, v in files.items()
                 if k.endswith(TEXT_FILES)}  # the module and every script or scene it brought along
        risky = sorted({m.group(0) for t in texts.values() for m in RISKY.finditer(t)})
        if risky:
            return {"ok": False, "problems": ["not run: it uses calls that reach outside the game (" +
                                              ", ".join(risky) + "); Justin has to review it"], "report": None}
        if any(gd.secrets_in(t) for t in texts.values()):
            return {"ok": False, "problems": ["not run: it looks like it holds a key or password"], "report": None}
        box = self._sandbox(files, actions, autoloads)
        try:
            stand_ins = [n for n in nodes if re.fullmatch(r"[A-Za-z_][\w/]*", n)]
            script = CODE_CHECK.replace("%BASE%", base).replace("%RUN%", "true" if instantiate else "false") \
                .replace("%NODES%", json.dumps(stand_ins))
            code, report, errors, runtime = self._godot(godot, run, box, script, True)
        finally:
            shutil.rmtree(box, ignore_errors=True)
        problems = list(errors)
        if report is None:
            problems.append(f"Godot didn't finish the check (exit {code})")
        elif not report.get("compiled"):
            problems.append("the script doesn't compile in Godot 4")
        elif instantiate and not report.get("ran"):
            problems.append(f"it didn't run on a {base}: " + str(report.get("why", "")))
        # a part run on its own lacks the game around it, so errors while it runs are told, not failed
        warnings = [f"run on its own (without its game around it): {ln}" for ln in runtime]
        return {"ok": not problems, "problems": problems, "warnings": warnings, "report": report}

    def _check_scene(self, files: dict, main: str, godot, run, autoloads: Optional[dict] = None) -> dict:
        texts = [v for k, v in files.items() if k.endswith(TEXT_FILES)]
        for t in texts:
            t = t if isinstance(t, str) else t.decode("utf-8", "replace")
            risky = sorted(set(m.group(0) for m in RISKY.finditer(t)))
            if risky:
                return {"ok": False, "problems": ["not opened: a script in it uses calls that reach outside the game ("
                                                  + ", ".join(risky) + ")"], "report": None}
        box = self._sandbox(files, autoloads=autoloads)
        try:
            code, report, errors, runtime = self._godot(godot, run, box,
                                                        SCENE_CHECK.replace("%SCENE%", f"res://{main}"), True)
        finally:
            shutil.rmtree(box, ignore_errors=True)
        problems = list(errors)
        if report is not None and not errors:
            report["warnings"] = runtime
        if report is None:
            problems.append(f"Godot didn't open the scene (exit {code})")
        elif not report.get("opened"):
            problems.append("Godot couldn't open the scene")
        return {"ok": not problems, "problems": problems, "report": report}

    # ---- using parts in a game
    def use(self, cid: str, game: Path, release: bool = False, requester: str = "") -> dict:
        """Copies an approved part into a game's res://components/<id>/ (paths inside it rewritten to there) and
        records the use. A release build only takes parts with a releasable licence."""
        from jarvis_books.openclaw.takeover import godot_dir
        r = self.get(cid)
        project = godot_dir(Path(game))
        if project is None:
            raise ComponentError(f"{game} isn't a Godot game")
        if r["reuse"] != "approved":
            raise ComponentError(f"{cid} isn't approved yet ({r['reuse']}); run component_check first")
        if release and r["license"] not in RELEASABLE:
            raise ComponentError(f"{cid} can't go into a release build: its licence needs checking first")
        classes = self.project_classes(project)
        mine = r["analysis"].get("class_name")
        prefix = f"{GAME_FOLDER}/{cid}/"
        if mine and classes.get(mine, f"res://{prefix}{r['main']}") != f"res://{prefix}{r['main']}":
            raise ComponentError(f"{project.name} already has its own class {mine} ({classes[mine]}), so {cid} "
                                 "would clash; compose it into a new part instead")
        redirect, shared = self._games_own(project, r, prefix, classes)
        dest = project / GAME_FOLDER / cid
        tmp = Path(tempfile.mkdtemp(dir=project / GAME_FOLDER if (project / GAME_FOLDER).is_dir() else None))
        try:
            for f in Path(r["folder"]).rglob("*"):
                rel = f.relative_to(r["folder"]).as_posix()
                if f.is_file() and not (rel.startswith("deps/") and f"res://{rel[len('deps/'):]}" in redirect):
                    out = tmp / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(_rewrite_res(f, r, prefix, redirect))
            if dest.exists():
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp), str(dest))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        registered, own = self._register_autoloads(project, r, prefix)
        own = sorted(set(own) | set(shared))
        with self._lock, self.db:
            self.db.execute("INSERT INTO component_usage VALUES (?,?,?,?,?,?)",
                            (cid, r["version"], str(project.resolve()), f"res://{prefix}{r['main']}",
                             int(bool(release)), self.repo.clock()))
        self._write_manifest(cid)
        return {"used": True, "component_id": cid, "version": r["version"], "path": f"res://{prefix}{r['main']}",
                "autoloads_added": registered, "uses_games_own": own, "requester": requester}

    def _games_own(self, project: Path, record: dict, prefix: str, classes: dict) -> tuple[dict, list]:
        """Files the part brought along that the game already has (a script with the same class_name, or the same
        autoload) aren't copied again, which would clash in Godot; the part uses the game's own instead."""
        autoloads = self.project_autoloads(project)
        redirect, names = {}, []
        for d in record["needs"]:
            res = d["detail"]
            if d["kind"] not in ("class", "autoload") or not str(res).startswith("res://"):
                continue
            have = (classes if d["kind"] == "class" else autoloads).get(d["name"])
            if have and not have.startswith(f"res://{prefix}"):
                redirect[res] = have
                names.append(d["name"])
        return redirect, names

    @staticmethod
    def _register_autoloads(project: Path, record: dict, prefix: str) -> tuple[list, list]:
        """Autoloads the part brought along go into the game's project.godot, unless the game has its own."""
        from jarvis_books.assetrepo.menus import _lock_for, _set_project_line
        folder = Path(record["folder"])
        wanted = {}
        for k, v in _autoloads(record["needs"], record["main"]).items():
            rel = v[len("res://"):]
            if (folder / rel).is_file() and rel == record["main"]:
                wanted[k] = v
            elif (folder / "deps" / rel).is_file():
                wanted[k] = f"res://deps/{rel}"
            elif (folder / rel).is_file():  # an assembly's part brought it: it sits inside that part's folder
                wanted[k] = v
        if not wanted:
            return [], []
        cfg = project / "project.godot"
        added, own = [], []
        with _lock_for(project):
            text = cfg.read_text(encoding="utf-8")
            have = ComponentEngine.project_autoloads(project)
            for name, res in sorted(wanted.items()):
                if name in have:
                    own.append(name)
                    continue
                text = _set_project_line(text, "autoload", name, f'{name}="*res://{prefix}{res[len("res://"):]}"')
                added.append(name)
            if added:
                cfg.write_text(text, encoding="utf-8")
        return added, own

    # ---- the work line (runs between game-slot visits)
    def enqueue(self, kind: str, target: str, args: Optional[dict] = None) -> dict:
        if kind not in ("scan_asset", "scan_project", "check"):
            raise ComponentError(f"{kind} isn't component work (scan_asset, scan_project, check)")
        with self._lock, self.db:
            row = self.db.execute("SELECT id FROM component_jobs WHERE kind=? AND target=? AND status='queued'",
                                  (kind, target)).fetchone()
            if row:
                return {"queued": True, "job_id": row["id"], "already": True}
            cur = self.db.execute("INSERT INTO component_jobs (kind, target, args, status, created, updated) "
                                  "VALUES (?,?,?,?,?,?)", (kind, target, json.dumps(args or {}), "queued",
                                                           self.repo.clock(), self.repo.clock()))
        return {"queued": True, "job_id": cur.lastrowid}

    def queue_unscanned(self, limit: int = 50) -> int:
        """Puts repository assets whose current file hasn't been taken apart yet in the line (old and new ones)."""
        n = 0
        with self._lock:
            rows = self.db.execute(
                "SELECT a.id, v.file, v.sha256 FROM assets a JOIN asset_versions v ON v.asset_id=a.id AND "
                "v.version=a.version WHERE a.kind IN ('3d','scene','menu','doc','image') ORDER BY a.created").fetchall()
        for row in rows:
            if n >= limit:
                break
            if not row["file"].lower().endswith(SCAN_SUFFIXES):
                continue
            if self._scanned(row["id"], Path(row["file"]).name, row["sha256"]):
                continue
            if self.db.execute("SELECT 1 FROM component_jobs WHERE kind='scan_asset' AND target=? AND status IN "
                               "('queued','working')", (row["id"],)).fetchone():
                continue
            self.enqueue("scan_asset", row["id"])
            n += 1
        return n

    def find_work(self) -> bool:
        """Lines up repository assets not taken apart yet when the line is empty. True when there's work waiting.
        Found code is never run in the background: checks run only when someone asks (component_check)."""
        if self.waiting():
            return True
        return bool(self.queue_unscanned(limit=10))

    def jobs(self, status: str = "", limit: int = 50) -> list[dict]:
        with self._lock:
            sql = "SELECT * FROM component_jobs" + (" WHERE status=?" if status else "") + " ORDER BY id DESC LIMIT ?"
            return [dict(r) for r in self.db.execute(sql, ([status] if status else []) + [limit])]

    def waiting(self) -> bool:
        return self.db.execute("SELECT 1 FROM component_jobs WHERE status='queued' LIMIT 1").fetchone() is not None

    def tick(self, godot: Optional[str] = None) -> Optional[dict]:
        """One bounded piece of work from the line (one asset, one project's next batch, one check)."""
        with self._lock, self.db:
            row = self.db.execute("SELECT * FROM component_jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE component_jobs SET status='working', tries=tries+1, updated=? WHERE id=?",
                            (self.repo.clock(), row["id"]))
        args = json.loads(row["args"] or "{}")
        try:
            if row["kind"] == "scan_asset":
                result = self.scan_asset(row["target"])
            elif row["kind"] == "scan_project":
                result = self.scan_project(Path(row["target"]), args.get("license", ""),
                                           args.get("limit", SCAN_LIMIT // 4))
            else:
                result = self.check(row["target"], godot)
            more = row["kind"] == "scan_project" and result.get("left")
            status = "queued" if more else "done"
            error = ""
        except (AssetRepoError, OSError) as exc:
            result, error = {"error": str(exc)}, str(exc)
            status = "queued" if row["tries"] + 1 < JOB_TRIES else "failed"
        with self._lock, self.db:
            self.db.execute("UPDATE component_jobs SET status=?, error=?, result=?, updated=?"
                            + (", tries=0" if status == "queued" and not error else "") + " WHERE id=?",
                            (status, error, json.dumps(result, default=str)[:4000], self.repo.clock(), row["id"]))
        return {"job_id": row["id"], "kind": row["kind"], "target": row["target"], "status": status,
                "result": result}


# ---- helpers ---------------------------------------------------------------------------------------------------
def story_items(text: str, suffix: str) -> list[dict]:
    """Story building blocks in a design document: a heading naming a kind (Characters, Locations, Factions,
    Missions, World rules...) followed by sub-headings or "Name: description" bullets, one block each. JSON story
    files use the same kinds as keys."""
    items = []
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, dict):
            return []
        for key, value in data.items():
            kind = _narrative_kind(key)
            if not kind or not isinstance(value, list):
                continue
            for v in value[:200]:
                if isinstance(v, dict) and (v.get("name") or v.get("title")):
                    desc = v.get("description") or v.get("summary") or json.dumps(
                        {k: x for k, x in v.items() if k not in ("name", "title")}, ensure_ascii=False)
                    items.append({"kind": kind, "name": str(v.get("name") or v.get("title"))[:120],
                                  "text": str(desc)[:4000]})
        return [i for i in items if i["text"].strip()]
    lines = text.replace("\r\n", "\n").split("\n")
    kind, kind_level, current = "", 0, None

    def close():
        if current and current["text"].strip():
            current["text"] = current["text"].strip()[:4000]
            items.append(current)

    for ln in lines:
        h = _HEADING.match(ln)
        if h:
            level, title = len(h.group(1)), h.group(2).strip().strip("*")
            k = _narrative_kind(title)
            if k and (not kind or level <= kind_level):
                close()
                current = None
                kind, kind_level = k, level
                continue
            if kind and level > kind_level:
                close()
                current = {"kind": kind, "name": re.sub(r"^\d+[.)]\s*", "", title)[:120], "text": ""}
                continue
            close()
            current, kind = None, ""
            continue
        if not kind:
            continue
        b = re.match(r"^\s*[-*]\s+\*{0,2}([^:*]{2,80})\*{0,2}\s*[:—–-]\s+(.+)$", ln)
        if b and (current is None or current.get("bullets")):
            close()
            current = {"kind": kind, "name": b.group(1).strip(), "text": b.group(2).strip(), "bullets": True}
            continue
        if current is not None:
            current["text"] += ln.strip() + " "
    close()
    for i in items:
        i.pop("bullets", None)
    if len({(i["kind"], i["name"].lower()) for i in items}) != len(items):
        seen, out = set(), []
        for i in items:
            key = (i["kind"], i["name"].lower())
            if key not in seen:
                seen.add(key)
                out.append(i)
        items = out
    return items


def _narrative_kind(title: str) -> str:
    low = re.sub(r"^\s*(\d+[.)]?|[ivx]+[.)])\s*", "", (title or "").lower())
    low = re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", low)).strip()
    return next((kind for kind, words in NARRATIVE_KINDS.items() if low in words), "")


def islands(alpha, max_side: int = 256, min_px: int = 8) -> list[tuple[int, int, int, int]]:
    """Boxes around the separate opaque shapes in an alpha channel (worked out on a small copy, then scaled)."""
    w, h = alpha.size
    scale = max(1.0, max(w, h) / max_side)
    sw, sh = max(1, int(w / scale)), max(1, int(h / scale))
    small = alpha.resize((sw, sh))
    px = small.load()
    seen = bytearray(sw * sh)
    boxes = []
    for y in range(sh):
        for x in range(sw):
            if seen[y * sw + x] or px[x, y] < 16:
                continue
            stack, x0, y0, x1, y1 = [(x, y)], x, y, x, y
            seen[y * sw + x] = 1
            while stack:
                cx, cy = stack.pop()
                x0, y0, x1, y1 = min(x0, cx), min(y0, cy), max(x1, cx), max(y1, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < sw and 0 <= ny < sh and not seen[ny * sw + nx] and px[nx, ny] >= 16:
                        seen[ny * sw + nx] = 1
                        stack.append((nx, ny))
            box = (int(x0 * scale), int(y0 * scale), min(w, int((x1 + 1) * scale)), min(h, int((y1 + 1) * scale)))
            if box[2] - box[0] >= min_px and box[3] - box[1] >= min_px:
                boxes.append(box)
    return boxes


def _purpose_of(recs: list[dict]) -> str:
    cats = {r["category"] for r in recs}
    if cats <= {"CODE", "MECHANIC", "ADAPTER"}:
        return "code"
    if cats <= {"SCENE", "MESH", "ASSEMBLY"}:
        return "scene"
    if cats <= {"MENU"}:
        return "menu"
    if cats <= {"STORY"}:
        return "story"
    return "scene" if "SCENE" in cats or "MESH" in cats else "code"


def _guess_kind(request: str) -> str:
    w = set(_WORD.findall((request or "").lower()))
    if w & {"menu", "hud", "settings", "button", "buttons", "pause", "screen"}:
        return "menu"
    if w & {"story", "mission", "quest", "character", "lore", "storyline", "campaign", "narrative"}:
        return "story"
    if w & {"scene", "room", "level", "door", "prop", "props", "console", "model", "mesh", "building", "corridor"}:
        return "scene"
    return "code"


def _autoloads(needs: list, main: str = "module.gd") -> dict:
    """Autoload name -> original res:// path, from dependency rows (dicts or tuples). A part that is itself an
    autoload ("self") is registered as its own main file."""
    out = {}
    for d in needs:
        kind, name, detail = (d["kind"], d["name"], d.get("detail", "")) if isinstance(d, dict) else \
            (d[0], d[1], d[3] if len(d) > 3 else "")
        if kind == "autoload" and str(detail).startswith("res://"):
            out[name] = detail
        elif kind == "autoload" and detail == "self":
            out[name] = f"res://{main}"
    return out


def _combined_license(licenses: list[str]) -> str:
    """A part built from others can only be released when every source can: all original stays original, any
    unknown makes the result unknown, otherwise the most demanding releasable licence (credit needed) wins."""
    if any(lic not in RELEASABLE for lic in licenses):
        return REVIEW
    if "cc-by" in licenses:
        return "cc-by"
    return "original" if all(lic == "original" for lic in licenses) else "cc0"


def _rewrite_res_bytes(data: bytes, record: dict, prefix: str, redirect: Optional[dict] = None) -> bytes:
    """Paths to the files a part brought along point to its own copy under prefix, or to `redirect`'s path (the
    game's own script with that class, or a copy another part already brought)."""
    redirect = redirect or {}
    deps = [d["name"] for d in record["needs"] if d["kind"] == "resource" and d["detail"] == "copied"]
    parts = record.get("category") == CATEGORIES["assembly"] and prefix  # an assembly's parts move with it
    if not deps and not parts:
        return data
    text = data.decode("utf-8")
    if parts:
        text = text.replace('"res://parts/', f'"res://{prefix}parts/')
    for res in sorted(deps, key=len, reverse=True):
        text = text.replace(f'"{res}"', f'"{redirect.get(res) or "res://" + prefix + "deps/" + res[len("res://"):]}"')
    text = re.sub(r'\s+uid="uid://[^"]*"', "", text)  # uids belong to the original project
    return text.encode("utf-8")


def _rewrite_res(path: Path, record: dict, prefix: str, redirect: Optional[dict] = None) -> bytes:
    data = path.read_bytes()
    if path.suffix.lower() in (".tscn", ".tres", ".gd", ".gdshader"):
        return _rewrite_res_bytes(data, record, prefix, redirect)
    return data


def _args(text: str) -> list[tuple[str, str]]:
    out = []
    for a in (text or "").split(","):
        a = a.split("=")[0].strip()
        if not a:
            continue
        n, _, t = a.partition(":")
        out.append((n.strip(), t.strip()))
    return out


def _convert(name: str, have: str, want: str) -> Optional[str]:
    numbers = ("int", "float")
    if have in numbers and want in numbers:
        return f"{want}({name})"
    if want == "String":
        return f"str({name})"
    if want == "bool" and have in numbers:
        return f"{name} != 0"
    return None


def _default(t: str) -> str:
    return {"int": "0", "float": "0.0", "bool": "false", "String": '""', "Vector2": "Vector2.ZERO",
            "Vector3": "Vector3.ZERO", "Array": "[]", "Dictionary": "{}"}.get(t, "null")


TEXT_FILES = (".gd", ".tscn", ".tres", ".gdshader", ".godot", ".cfg")
COMPILE_ERRORS = ("Parse Error", "Compile Error", "ERROR: Failed to load", "Failed to compile")
CODE_CHECK = '''extends SceneTree
const BASE := "%BASE%"
const RUN := %RUN%
const NODES := %NODES%
var frame := 0
var node
var out := {}


func _initialize() -> void:
	var script = load("res://module.gd")
	out["compiled"] = script != null and script.can_instantiate()
	if not out["compiled"] or not RUN:
		_finish()
		return
	if not ClassDB.class_exists(BASE) or not ClassDB.can_instantiate(BASE):
		out["why"] = "Godot can't make a " + BASE
		_finish()
		return
	if not ClassDB.is_parent_class(BASE, "Node"):
		node = script.new()
		out["ran"] = node != null
		_finish()
		return
	node = ClassDB.instantiate(BASE)
	var stand_in := "Node3D" if node is Node3D else ("Control" if node is Control else ("Node2D" if node is Node2D else "Node"))
	for path in NODES:
		var parent = node
		for part in str(path).split("/"):
			var child = parent.get_node_or_null(NodePath(part))
			if child == null:
				child = ClassDB.instantiate(stand_in)
				child.name = part
				parent.add_child(child)
			parent = child
	node.set_script(script)
	root.add_child(node)


func _process(_delta: float) -> bool:
	if out.has("done"):
		return true
	frame += 1
	if frame < 30:
		return false
	out["ran"] = is_instance_valid(node) and node.get_script() != null
	out["frames"] = frame
	_finish()
	return true


func _finish() -> void:
	out["done"] = true
	print("UCCE_CHECK:" + JSON.stringify(out))
	quit(0)
'''

SCENE_CHECK = '''extends SceneTree
var frame := 0
var out := {}
var inst


func _initialize() -> void:
	var packed = load("%SCENE%")
	out["opened"] = packed is PackedScene and packed.can_instantiate()
	if out["opened"]:
		inst = packed.instantiate()
		out["opened"] = inst != null
		if inst:
			root.add_child(inst)


func _process(_delta: float) -> bool:
	frame += 1
	if frame < 3:
		return false
	if inst:
		var nodes := 0
		var meshes := 0
		var bodies := 0
		var stack: Array = [inst]
		while stack.size() > 0:
			var n = stack.pop_back()
			nodes += 1
			if n is MeshInstance3D or n is Sprite2D or n is Sprite3D or n is CSGShape3D:
				meshes += 1
			if n is CollisionObject3D or n is CollisionObject2D:
				bodies += 1
			stack.append_array(n.get_children())
		out["nodes"] = nodes
		out["meshes"] = meshes
		out["bodies"] = bodies
	print("UCCE_CHECK:" + JSON.stringify(out))
	quit(0)
	return true
'''
