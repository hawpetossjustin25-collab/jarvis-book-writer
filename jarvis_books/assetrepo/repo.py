"""The asset repository: one place on this computer for every asset Zubzero Games' games use.

Files live under `JarvisBooks\\asset_repository\\files\\<asset id>\\<version>\\` and are never overwritten: a change
is a new version, and restoring an old one makes another new version. `catalog.db` (SQLite, metadata only) indexes
them, and every asset also has a manifest JSON beside its files, so the catalog can always be rebuilt from the files
(`rebuild`). Licences are never made up: anything without a known licence is `license_review_required` and can't go
into a release build until Justin sorts it out."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional

ROOT = "asset_repository"
PREFIX = "ZG"
SCHEMA = 1
KINDS = {
    "3d": (".glb", ".gltf", ".obj", ".fbx", ".blend", ".dae"),
    "image": (".png", ".jpg", ".jpeg", ".webp", ".exr", ".hdr", ".svg", ".kra"),
    "audio": (".wav", ".ogg", ".mp3", ".flac"),
    "scene": (".tscn", ".scn", ".tres", ".res"),
    "shader": (".gdshader", ".shader"),
    "material": (".ptex",),
    "doc": (".md", ".txt", ".json"),
    "video": (".mp4", ".webm", ".mov", ".mkv"),  # film clips (AceBot Films)
    "menu": (".zmenu",),  # Menu & Interface Studio menus (menus.py)
}
REVIEW = "license_review_required"
# Licences that may ship in a game Justin sells. "original" is made on this computer by Jarvis's own makers or by hand.
RELEASABLE = {"original": "Original (made for Zubzero Games)", "cc0": "CC0 1.0 (public domain)",
              "public-domain": "Public domain", "cc-by": "CC BY 4.0 (credit the author)"}
VALIDATION = ("unchecked", "approved", "failed")
SEARCH_LIMIT = 20
USE_FOLDER = "assets/library"

_SLUG = re.compile(r"[^A-Z0-9]+")
_WORD = re.compile(r"[A-Za-z0-9]+")


class AssetRepoError(Exception):
    pass


def kind_of(path: Path) -> str:
    suffix = Path(path).suffix.lower()
    for kind, suffixes in KINDS.items():
        if suffix in suffixes:
            return kind
    raise AssetRepoError(f"{Path(path).name}: {suffix or 'no extension'} isn't an asset type the repository keeps "
                         f"({', '.join(s for v in KINDS.values() for s in v)})")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def license_of(text: str) -> str:
    """The licence key for what was said, or `license_review_required` when it isn't one we can be sure of."""
    low = (text or "").strip().lower().replace("_", "-")
    if not low:
        return REVIEW
    if low in RELEASABLE:
        return low
    if low in ("cc0 1.0", "cc0-1.0", "creative commons zero"):
        return "cc0"
    if low in ("cc by", "cc by 4.0", "cc-by-4.0", "cc-by 4.0"):
        return "cc-by"
    if low in ("public domain", "pd"):
        return "public-domain"
    if low in ("original generated asset", "made by jarvis", "generated", "own", "mine"):
        return "original"
    return REVIEW


def bump(version: str, major: bool = False) -> str:
    a, b, _ = (int(x) for x in version.split("."))
    return f"{a + 1}.0.0" if major else f"{a}.{b + 1}.0"


def _category(text: str) -> str:
    slug = _SLUG.sub("-", (text or "").upper()).strip("-")[:20].strip("-")
    return slug or "GENERAL"


def _tags(tags) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,;]", tags)
    return sorted({t.strip().lower() for t in (tags or []) if t and t.strip()})[:30]


def _fts_query(text: str) -> str:
    words = _WORD.findall(text or "")
    return " OR ".join(f'"{w}"*' for w in words[:12])


class AssetRepository:
    def __init__(self, home: Path, clock: Callable[[], float] = time.time):
        self.root = Path(home) / ROOT
        self.files = self.root / "files"
        self.manifests = self.root / "manifests"
        self.clock = clock
        self._lock = threading.RLock()
        self.files.mkdir(parents=True, exist_ok=True)
        self.manifests.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "catalog.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self._schema()

    # ---- catalog
    def _schema(self) -> None:
        with self._lock, self.db:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS assets (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, category TEXT NOT NULL,
                description TEXT, tags TEXT, license TEXT NOT NULL, source_url TEXT, creator TEXT, generator TEXT,
                prompt TEXT, parent TEXT, version TEXT NOT NULL, validation TEXT NOT NULL, created REAL, updated REAL);
            CREATE TABLE IF NOT EXISTS asset_versions (
                asset_id TEXT, version TEXT, file TEXT, sha256 TEXT, size INTEGER, note TEXT, created REAL,
                PRIMARY KEY (asset_id, version));
            CREATE INDEX IF NOT EXISTS versions_sha ON asset_versions (sha256);
            CREATE TABLE IF NOT EXISTS asset_validations (
                asset_id TEXT, version TEXT, state TEXT, detail TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS asset_usage (
                asset_id TEXT, version TEXT, game TEXT, path TEXT, release INTEGER, created REAL);
            CREATE TABLE IF NOT EXISTS asset_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT, game TEXT, description TEXT, kind TEXT, category TEXT,
                requester TEXT, status TEXT, asset_id TEXT, error TEXT, tries INTEGER DEFAULT 0, created REAL,
                updated REAL);
            CREATE INDEX IF NOT EXISTS assets_kind ON assets (kind, category);
            CREATE VIRTUAL TABLE IF NOT EXISTS asset_search USING fts5(id UNINDEXED, name, description, tags);
            """)
            self.db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
            # requests a crash left half-done go back in the line
            self.db.execute("UPDATE asset_requests SET status='queued' WHERE status='working'")

    def _next_id(self, kind: str, category: str) -> str:
        stem = f"{PREFIX}-{kind.upper()}-{category}-"
        rows = self.db.execute("SELECT id FROM assets WHERE id LIKE ?", (stem + "%",)).fetchall()
        taken = [int(r["id"].rsplit("-", 1)[1]) for r in rows if r["id"].rsplit("-", 1)[1].isdigit()]
        on_disk = [int(p.name.rsplit("-", 1)[1]) for p in self.files.glob(stem + "*") if p.name.rsplit("-", 1)[1].isdigit()]
        return f"{stem}{max(taken + on_disk + [0]) + 1:06d}"

    def _row(self, asset_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            raise AssetRepoError(f"there's no asset {asset_id} in the repository")
        return row

    def _record(self, row: sqlite3.Row) -> dict:
        r = dict(row)
        r["tags"] = json.loads(r["tags"] or "[]")
        r["releasable"] = r["license"] in RELEASABLE and r["validation"] != "failed"
        v = self.db.execute("SELECT file, sha256, size FROM asset_versions WHERE asset_id=? AND version=?",
                            (r["id"], r["version"])).fetchone()
        if v:
            r.update(file=str(self.files / v["file"]), sha256=v["sha256"], size=v["size"])
        return r

    def _manifest(self, asset_id: str) -> None:
        row = self._row(asset_id)
        data = dict(row)
        data["tags"] = json.loads(data["tags"] or "[]")
        data["versions"] = [dict(v) for v in self.db.execute(
            "SELECT version, file, sha256, size, note, created FROM asset_versions WHERE asset_id=? ORDER BY created",
            (asset_id,))]
        data["validations"] = [dict(v) for v in self.db.execute(
            "SELECT version, state, detail, created FROM asset_validations WHERE asset_id=? ORDER BY created",
            (asset_id,))]
        data["schema"] = SCHEMA
        path = self.manifests / f"{asset_id}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _index(self, asset_id: str) -> None:
        row = self._row(asset_id)
        self.db.execute("DELETE FROM asset_search WHERE id=?", (asset_id,))
        self.db.execute("INSERT INTO asset_search (id, name, description, tags) VALUES (?,?,?,?)",
                        (asset_id, row["name"], row["description"] or "", " ".join(json.loads(row["tags"] or "[]"))))

    def _store_file(self, src: Path, asset_id: str, version: str) -> tuple[str, int]:
        folder = self.files / asset_id / version
        if folder.exists():
            raise AssetRepoError(f"{asset_id} version {version} is already stored; versions are never overwritten")
        folder.mkdir(parents=True)
        dest = folder / Path(src).name
        shutil.copy2(src, dest)
        return dest.relative_to(self.files).as_posix(), dest.stat().st_size

    # ---- adding
    def duplicate_of(self, digest: str) -> Optional[str]:
        row = self.db.execute("SELECT asset_id FROM asset_versions WHERE sha256=? LIMIT 1", (digest,)).fetchone()
        return row["asset_id"] if row else None

    def add(self, path: Path, name: str, category: str = "", description: str = "", tags=(), license: str = "",
            source_url: str = "", creator: str = "", generator: str = "", prompt: str = "",
            parent: str = "") -> dict:
        """Registers a file as a new asset (copied in, never moved). The exact same file already in the repository
        comes back as that asset instead (`duplicate`); assets that only look alike are listed in `similar`."""
        path = Path(path)
        if not path.is_file():
            raise AssetRepoError(f"there's no file at {path}")
        if not (name or "").strip():
            raise AssetRepoError("give the asset a name")
        kind = kind_of(path)
        digest = sha256(path)
        with self._lock:
            same = self.duplicate_of(digest)
            if same:
                return {"duplicate": True, "asset_id": same, "asset": self.get(same)}
            if parent:
                self._row(parent)
            cat = _category(category)
            asset_id = self._next_id(kind, cat)
            lic = license_of(license)
            now = self.clock()
            try:
                rel, size = self._store_file(path, asset_id, "1.0.0")
                with self.db:
                    self.db.execute(
                        "INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (asset_id, name.strip()[:120], kind, cat, (description or "").strip()[:2000],
                         json.dumps(_tags(tags)), lic, source_url or "", creator or "", generator or "",
                         (prompt or "")[:4000], parent or "", "1.0.0", "unchecked", now, now))
                    self.db.execute("INSERT INTO asset_versions VALUES (?,?,?,?,?,?,?)",
                                    (asset_id, "1.0.0", rel, digest, size, "original", now))
                    self._index(asset_id)
            except Exception:
                shutil.rmtree(self.files / asset_id, ignore_errors=True)
                raise
            self._manifest(asset_id)
            similar = [a["id"] for a in self.search(f"{name} {' '.join(_tags(tags))}", kind=kind, limit=6)
                       if a["id"] != asset_id]
            return {"added": True, "asset_id": asset_id, "license": lic, "asset": self.get(asset_id),
                    "similar": similar,
                    **({"warning": "no licence we can be sure of, so it's marked license_review_required and can't "
                                   "go into a release build"} if lic == REVIEW else {})}

    def add_version(self, asset_id: str, path: Path, note: str = "", major: bool = False) -> dict:
        """A changed file becomes the asset's next version; every earlier version stays as it was."""
        path = Path(path)
        if not path.is_file():
            raise AssetRepoError(f"there's no file at {path}")
        with self._lock:
            row = self._row(asset_id)
            if kind_of(path) != row["kind"]:
                raise AssetRepoError(f"{asset_id} is a {row['kind']} asset; {path.name} isn't")
            digest = sha256(path)
            same = self.duplicate_of(digest)
            if same:
                return {"duplicate": True, "asset_id": same, "asset": self.get(same)}
            version = bump(row["version"], major)
            now = self.clock()
            rel, size = self._store_file(path, asset_id, version)
            with self.db:
                self.db.execute("INSERT INTO asset_versions VALUES (?,?,?,?,?,?,?)",
                                (asset_id, version, rel, digest, size, (note or "changed")[:500], now))
                self.db.execute("UPDATE assets SET version=?, validation='unchecked', updated=? WHERE id=?",
                                (version, now, asset_id))
            self._manifest(asset_id)
            return {"versioned": True, "asset_id": asset_id, "version": version, "asset": self.get(asset_id)}

    def restore(self, asset_id: str, version: str) -> dict:
        """Brings back an old version as a new one (nothing is ever overwritten)."""
        with self._lock:
            self._row(asset_id)
            v = self.db.execute("SELECT * FROM asset_versions WHERE asset_id=? AND version=?",
                                (asset_id, version)).fetchone()
            if v is None:
                raise AssetRepoError(f"{asset_id} has no version {version}")
            row = self._row(asset_id)
            new = bump(row["version"])
            now = self.clock()
            folder = self.files / asset_id / new
            folder.mkdir(parents=True)
            src = self.files / v["file"]
            shutil.copy2(src, folder / src.name)
            with self.db:
                self.db.execute("INSERT INTO asset_versions VALUES (?,?,?,?,?,?,?)",
                                (asset_id, new, (folder / src.name).relative_to(self.files).as_posix(), v["sha256"],
                                 v["size"], f"restored {version}", now))
                self.db.execute("UPDATE assets SET version=?, validation='unchecked', updated=? WHERE id=?",
                                (new, now, asset_id))
            self._manifest(asset_id)
            return {"restored": True, "asset_id": asset_id, "from": version, "version": new}

    def set_license(self, asset_id: str, license: str, source_url: str = "") -> dict:
        lic = license_of(license)
        with self._lock, self.db:
            self._row(asset_id)
            self.db.execute("UPDATE assets SET license=?, source_url=COALESCE(NULLIF(?, ''), source_url), updated=? "
                            "WHERE id=?", (lic, source_url, self.clock(), asset_id))
        self._manifest(asset_id)
        return self.get(asset_id)

    # ---- checking
    def validate(self, asset_id: str, check: Callable[[Path], tuple[bool, str]]) -> dict:
        """Runs `check` on the current version's file and keeps the result (approved or failed)."""
        record = self.get(asset_id)
        try:
            ok, detail = check(Path(record["file"]))
        except Exception as exc:  # noqa: BLE001 - a crashing checker is a failed check, not a lost asset
            ok, detail = False, f"the check crashed: {exc}"
        state = "approved" if ok else "failed"
        with self._lock, self.db:
            self.db.execute("INSERT INTO asset_validations VALUES (?,?,?,?,?)",
                            (asset_id, record["version"], state, str(detail)[:2000], self.clock()))
            self.db.execute("UPDATE assets SET validation=? WHERE id=?", (state, asset_id))
        self._manifest(asset_id)
        return {"asset_id": asset_id, "version": record["version"], "state": state, "detail": str(detail)[:2000]}

    # ---- finding
    def get(self, asset_id: str) -> dict:
        with self._lock:
            return self._record(self._row(asset_id))

    def info(self, asset_id: str) -> dict:
        with self._lock:
            out = self.get(asset_id)
            out["versions"] = [dict(v) for v in self.db.execute(
                "SELECT version, sha256, size, note, created FROM asset_versions WHERE asset_id=? ORDER BY created",
                (asset_id,))]
            out["validations"] = [dict(v) for v in self.db.execute(
                "SELECT version, state, detail, created FROM asset_validations WHERE asset_id=? ORDER BY created DESC "
                "LIMIT 10", (asset_id,))]
            out["used_by"] = self.usage(asset_id)
            out["derived"] = [r["id"] for r in self.db.execute("SELECT id FROM assets WHERE parent=?", (asset_id,))]
            return out

    def search(self, text: str = "", kind: str = "", category: str = "", releasable_only: bool = False,
               limit: int = SEARCH_LIMIT) -> list[dict]:
        where, args = [], []
        if kind:
            where.append("a.kind=?")
            args.append(kind.lower())
        if category:
            where.append("a.category=?")
            args.append(_category(category))
        if releasable_only:
            where.append(f"a.license IN ({','.join('?' * len(RELEASABLE))}) AND a.validation != 'failed'")
            args.extend(RELEASABLE)
        query = _fts_query(text)
        with self._lock:
            if query:
                sql = ("SELECT a.* FROM asset_search s JOIN assets a ON a.id = s.id WHERE asset_search MATCH ?"
                       + "".join(f" AND {w}" for w in where) + " ORDER BY bm25(asset_search) LIMIT ?")
                rows = self.db.execute(sql, [query, *args, max(1, int(limit))]).fetchall()
            else:
                sql = ("SELECT a.* FROM assets a" + (" WHERE " + " AND ".join(where) if where else "")
                       + " ORDER BY a.updated DESC LIMIT ?")
                rows = self.db.execute(sql, [*args, max(1, int(limit))]).fetchall()
            return [self._record(r) for r in rows]

    def count(self) -> dict:
        with self._lock:
            rows = self.db.execute("SELECT kind, COUNT(*) n FROM assets GROUP BY kind").fetchall()
            review = self.db.execute("SELECT COUNT(*) FROM assets WHERE license=?", (REVIEW,)).fetchone()[0]
            failed = self.db.execute("SELECT COUNT(*) FROM assets WHERE validation='failed'").fetchone()[0]
        kinds = {r["kind"]: r["n"] for r in rows}
        return {"assets": sum(kinds.values()), "by_kind": kinds, "license_review": review, "failed_checks": failed}

    # ---- using in a game
    def use(self, asset_id: str, game: Path, release: bool = False, requester: str = "") -> dict:
        """Copies the asset's current version into a project's `assets/library/<id>/` and records it: a game's Godot
        project (path given as res://), or any other project folder, like an AceBot Films film (path given as the
        file). A release only takes assets with a releasable licence that didn't fail their check."""
        from jarvis_books.openclaw.takeover import godot_dir
        project = godot_dir(Path(game))
        godot = project is not None
        if not godot:
            project = Path(game)
            if not (project.is_absolute() and project.is_dir()):
                raise AssetRepoError(f"{game} isn't a game or project folder")
        record = self.get(asset_id)
        if release and not record["releasable"]:
            why = ("its licence needs checking first" if record["license"] not in RELEASABLE
                   else "it failed its last check")
            raise AssetRepoError(f"{asset_id} can't go into a release build: {why}")
        src = Path(record["file"])
        dest_dir = project / USE_FOLDER / asset_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        shutil.copy2(src, dest)
        rel = dest.relative_to(project).as_posix()
        with self._lock, self.db:
            self.db.execute("INSERT INTO asset_usage VALUES (?,?,?,?,?,?)",
                            (asset_id, record["version"], str(project.resolve()), rel, int(bool(release)), self.clock()))
        path = f"res://{rel}" if godot else str(dest)
        _log_in_game(project, record, path, requester)
        return {"used": True, "asset_id": asset_id, "version": record["version"], "path": path, "file": str(dest)}

    def usage(self, asset_id: str = "", game: str = "") -> list[dict]:
        where, args = [], []
        if asset_id:
            where.append("asset_id=?")
            args.append(asset_id)
        if game:
            where.append("game=?")
            args.append(game)
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM asset_usage" + (" WHERE " + " AND ".join(where) if where else "")
                + " ORDER BY created DESC LIMIT 200", args)]

    # ---- requests (the factory's line)
    def request(self, game: str, description: str, kind: str = "3d", category: str = "", requester: str = "") -> dict:
        description = (description or "").strip()
        if not description:
            raise AssetRepoError("say what asset is needed")
        kind = (kind or "3d").lower()
        if kind not in ("3d", "image", "texture", "sky"):
            raise AssetRepoError("the factory makes 3d models and image, texture or sky pictures")
        with self._lock, self.db:
            open_ = self.db.execute("SELECT id FROM asset_requests WHERE game=? AND lower(description)=lower(?) AND "
                                    "kind=? AND status IN ('queued','working')", (game, description, kind)).fetchone()
            if open_:
                return {"queued": True, "request_id": open_["id"], "already": True}
            now = self.clock()
            cur = self.db.execute("INSERT INTO asset_requests (game, description, kind, category, requester, status, "
                                  "created, updated) VALUES (?,?,?,?,?,'queued',?,?)",
                                  (game, description[:1000], kind, _category(category), requester or "", now, now))
            return {"queued": True, "request_id": cur.lastrowid}

    def requests(self, status: str = "", limit: int = 50) -> list[dict]:
        with self._lock:
            sql = "SELECT * FROM asset_requests" + (" WHERE status=?" if status else "") + " ORDER BY id DESC LIMIT ?"
            return [dict(r) for r in self.db.execute(sql, ([status] if status else []) + [int(limit)])]

    def take_request(self) -> Optional[dict]:
        with self._lock, self.db:
            row = self.db.execute("SELECT * FROM asset_requests WHERE status='queued' ORDER BY tries, id LIMIT 1"
                                  ).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE asset_requests SET status='working', tries=tries+1, updated=? WHERE id=?",
                            (self.clock(), row["id"]))
            return dict(row)

    def finish_request(self, request_id: int, asset_id: str = "", error: str = "", retry: bool = False,
                       counted: bool = True) -> None:
        """counted=False: the request never got a real try (e.g. the makers aren't installed yet)."""
        status = "done" if asset_id else ("queued" if retry else "failed")
        with self._lock, self.db:
            self.db.execute("UPDATE asset_requests SET status=?, asset_id=?, error=?, updated=?, "
                            "tries=tries-? WHERE id=?",
                            (status, asset_id or None, (error or "")[:1000] or None, self.clock(),
                             0 if counted else 1, request_id))

    # ---- recovery
    def rebuild(self) -> dict:
        """Rebuilds the catalog from the manifests and stored files (after a damaged or deleted catalog.db)."""
        loaded, skipped = 0, []
        with self._lock, self.db:
            for table in ("assets", "asset_versions", "asset_validations", "asset_search"):
                self.db.execute(f"DELETE FROM {table}")
            for path in sorted(self.manifests.glob("*.json")):
                try:
                    m = json.loads(path.read_text(encoding="utf-8"))
                    self.db.execute("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (m["id"], m["name"], m["kind"], m["category"], m.get("description", ""),
                                     json.dumps(m.get("tags", [])), m["license"], m.get("source_url", ""),
                                     m.get("creator", ""), m.get("generator", ""), m.get("prompt", ""),
                                     m.get("parent", ""), m["version"], m.get("validation", "unchecked"),
                                     m.get("created"), m.get("updated")))
                    for v in m.get("versions", []):
                        if not (self.files / v["file"]).is_file():
                            raise AssetRepoError(f"missing file {v['file']}")
                        self.db.execute("INSERT INTO asset_versions VALUES (?,?,?,?,?,?,?)",
                                        (m["id"], v["version"], v["file"], v["sha256"], v["size"], v.get("note", ""),
                                         v.get("created")))
                    for v in m.get("validations", []):
                        self.db.execute("INSERT INTO asset_validations VALUES (?,?,?,?,?)",
                                        (m["id"], v["version"], v["state"], v.get("detail", ""), v.get("created")))
                    self._index(m["id"])
                    loaded += 1
                except (KeyError, ValueError, AssetRepoError, sqlite3.Error) as exc:
                    self.db.execute("DELETE FROM assets WHERE id=?", (path.stem,))
                    self.db.execute("DELETE FROM asset_versions WHERE asset_id=?", (path.stem,))
                    self.db.execute("DELETE FROM asset_validations WHERE asset_id=?", (path.stem,))
                    skipped.append(f"{path.name}: {exc}")
        return {"rebuilt": loaded, "skipped": skipped}

    def close(self) -> None:
        self.db.close()


def _log_in_game(project: Path, record: dict, path: str, requester: str) -> None:
    """The game keeps its own list of the repository assets it uses (with licence and source) for credits and
    Valve's AI-content question."""
    notes = project / USE_FOLDER / "library.json"
    try:
        data = json.loads(notes.read_text(encoding="utf-8")) if notes.is_file() else {}
    except ValueError:
        data = {}
    data[record["id"]] = {"name": record["name"], "version": record["version"], "path": path,
                          "license": record["license"], "source_url": record.get("source_url", ""),
                          "generator": record.get("generator", ""), "requested_by": requester}
    notes.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")

