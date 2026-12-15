"""Zubzero Studio's game data: one DuckDB file per game with its play-test events and its assets, so Jarvis answers
"which level is too hard?" or "which models are never used?" from numbers instead of reading logs into Ergo.

Games write events as JSON lines through the EventLog autoload (res://addons/zubzero/event_log.gd): Jarvis's
headless play-tests into the game's notes, and real play into Godot's user folder for the game. DuckDB runs inside
Jarvis (no server), with 2 threads and at most 1 GB, and never calls a model or the internet."""
from __future__ import annotations

import datetime as _dt
import decimal
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path
from typing import Optional

import duckdb

from jarvis_books.assets3d.kit import ai_made

PROJECT_FILE = "insaneprime.project.json"  # an InsanePrime workspace keeps its notes beside the Godot project
EVENT_LOG = "addons/zubzero/event_log.gd"
AUTOLOAD = f'EventLog="*res://{EVENT_LOG}"'
TEMPLATE_GAME = Path(__file__).resolve().parents[1] / "insaneprime" / "template" / "game"
THREADS = 2
MEMORY_LIMIT = "1GB"
QUERY_ROWS = 200
QUERY_SECONDS = 20
MAX_PICTURE = 1024  # heatmap picture: squares across at most, and pixels across at most
REPORTS = ("summary", "difficulty", "heatmap", "performance", "assets")
ASSET_KINDS = {".glb": "model", ".gltf": "model", ".blend": "model", ".png": "picture", ".jpg": "picture",
               ".jpeg": "picture", ".webp": "picture", ".svg": "picture", ".ogg": "sound", ".wav": "sound",
               ".mp3": "sound"}
REFERENCING = (".tscn", ".tres", ".gd", ".godot", ".gdshader", ".cfg")  # text files that name res:// files
RES = re.compile(r"res://[^\"'\s)\]]+")
SCHEMA = """
create table if not exists events (source varchar, session varchar, t double, event varchar, level varchar,
    x double, y double, z double, fps double, ms double, headless boolean, data json);
create table if not exists sources (path varchar primary key, size bigint, mtime double, rows bigint, bad bigint);
"""
INGEST = """
insert into events
select ?, coalesce(json_extract_string(j, '$.session'), ?), try_cast(json_extract_string(j, '$.t') as double), json_extract_string(j, '$.event'), coalesce(json_extract_string(j, '$.level'), ''),
       try_cast(json_extract_string(j, '$.x') as double), try_cast(json_extract_string(j, '$.y') as double), try_cast(json_extract_string(j, '$.z') as double),
       try_cast(json_extract_string(j, '$.fps') as double), try_cast(json_extract_string(j, '$.ms') as double),
       coalesce(try_cast(json_extract_string(j, '$.headless') as boolean), false), j
from (select json as j from read_ndjson_objects(?, ignore_errors = true))
where j is not null and json_type(j) = 'OBJECT' and json_extract_string(j, '$.event') is not null
"""
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class GameDataError(Exception):
    pass


def data_root(project: Path) -> Path:
    """notes/ of an InsanePrime workspace, else a .jarvis folder in the Godot project that Godot skips."""
    project = Path(project)
    if (project.parent / PROJECT_FILE).is_file():
        from jarvis_books.insaneprime.workspace import InsanePrimeError, notes_path  # it imports studio_apps -> us
        try:
            return notes_path(project.parent)  # refuses a notes folder linked outside the game
        except InsanePrimeError as exc:
            raise GameDataError(str(exc)) from None
    own = project / ".jarvis"
    if own.is_symlink() or (own.exists() and project.resolve() not in own.resolve().parents):
        raise GameDataError(f"{own} links outside the game; Jarvis won't write game data there")
    return own


def _setting(text: str, key: str) -> str:
    m = re.search(rf"^{re.escape(key)}=(.*)$", text, re.M)
    return m.group(1).strip().strip('"') if m else ""


def godot_user_dir(project: Path) -> Optional[Path]:
    """Where Godot keeps the game's user:// files on this computer (its own rule, from project.godot)."""
    try:
        text = (Path(project) / "project.godot").read_text(encoding="utf-8")
    except OSError:
        return None
    name = _setting(text, "config/name")
    custom = _setting(text, "config/use_custom_user_dir") == "true"
    if custom:
        name = _setting(text, "config/custom_user_dir_name") or name
    if not name:
        return None
    if sys.platform.startswith("win"):
        base, godot = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"), "Godot"
    elif sys.platform == "darwin":
        base, godot = Path.home() / "Library" / "Application Support", "Godot"
    else:
        base, godot = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"), "godot"
    return base / name if custom else base / godot / "app_userdata" / name


def glb_faces(path: Path) -> Optional[int]:
    """Triangles in a .glb's meshes, from its JSON header (no mesh data read); None if it isn't a .glb."""
    try:
        with open(path, "rb") as f:
            magic, _version, _length, size, kind = struct.unpack("<4sIIII", f.read(20))
            if magic != b"glTF" or kind != 0x4E4F534A:
                return None
            doc = json.loads(f.read(size))
    except (OSError, ValueError, struct.error):
        return None
    accessors, total = doc.get("accessors") or [], 0
    for mesh in doc.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            if prim.get("mode", 4) != 4:
                continue
            i = prim.get("indices", (prim.get("attributes") or {}).get("POSITION"))
            if isinstance(i, int) and 0 <= i < len(accessors):
                total += int(accessors[i].get("count", 0)) // 3
    return total


def write_png(path: Path, pixels: list[list[tuple[int, int, int]]]) -> Path:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    h, w = len(pixels), len(pixels[0])
    raw = b"".join(b"\x00" + bytes(c for px in row for c in px) for row in pixels)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    return path


def _plain(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (_dt.date, _dt.datetime, _dt.time, _dt.timedelta, uuid.UUID)):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    return v


def _rows(cur) -> list[dict]:
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, map(_plain, r))) for r in cur.fetchall()]


class GameData:
    def __init__(self, project: Path, user_dir: Optional[Path] = None):
        self.project = Path(project)
        if not (self.project / "project.godot").is_file():
            raise GameDataError(f"{self.project} isn't a Godot project (no project.godot)")
        self.root = data_root(self.project)
        self.db = self.root / "game.duckdb"
        self.playtests = self.root / "playtests"
        self.user_dir = Path(user_dir) if user_dir else godot_user_dir(self.project)

    def event_dirs(self) -> dict[str, Path]:
        return {"notes": self.playtests, **({"user": self.user_dir / "playtests"} if self.user_dir else {})}

    def source_key(self, path: Path) -> str:
        """A play-test file's name in the data, relative to its folder, so moving the game doesn't read it twice."""
        path = Path(path).resolve()
        for label, folder in self.event_dirs().items():
            if folder.resolve() in path.parents:
                return f"{label}/{path.relative_to(folder.resolve()).as_posix()}"
        raise GameDataError(f"{path} isn't in the game's play-test folders")

    def _event_files(self) -> list[tuple[str, Path]]:
        found: dict[str, Path] = {}
        for label, folder in self.event_dirs().items():
            if folder.is_dir():
                for p in folder.rglob("*.jsonl"):
                    if p.is_file():
                        found.setdefault(f"{label}/{p.relative_to(folder).as_posix()}", p)
        return sorted(found.items())

    def _lock(self) -> threading.Lock:
        with _LOCKS_GUARD:
            return _LOCKS.setdefault(str(self.db.resolve()), threading.Lock())

    def _connect(self, read_only: bool = False) -> duckdb.DuckDBPyConnection:
        config = {"threads": THREADS, "memory_limit": MEMORY_LIMIT, "autoinstall_known_extensions": False,
                  "autoload_known_extensions": False}
        if read_only:  # the questions Zubzero asks can't touch files or change settings
            config.update(enable_external_access=False, lock_configuration=True)
        try:
            return duckdb.connect(str(self.db), read_only=read_only, config=config)
        except duckdb.Error as exc:
            raise GameDataError(f"the game data ({self.db}) didn't open: {exc}") from exc

    # ---- reading the game in
    def refresh(self) -> dict:
        """Reads new or changed play-test files and every asset; running it twice adds nothing twice."""
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.name == ".jarvis":
            (self.root / ".gdignore").touch()
        with self._lock(), self._connect() as con:
            con.execute(SCHEMA)
            files, added, bad = self._ingest(con)
            assets = self._scan_assets(con)
            total = con.execute("select count(*) from events").fetchone()[0]
        return {"ok": True, "files_read": files, "events_added": added, "bad_lines": bad, "events": total,
                "assets": assets, "database": str(self.db)}

    def _ingest(self, con) -> tuple[int, int, int]:
        known = {r[0]: (r[1], r[2]) for r in con.execute("select path, size, mtime from sources").fetchall()}
        read = added = bad = 0
        for key, p in self._event_files():
            st = p.stat()
            if known.get(key) == (st.st_size, st.st_mtime):
                continue
            con.execute("begin transaction")
            try:
                con.execute("delete from events where source = ?", [key])
                con.execute(INGEST, [key, p.stem, str(p)])
                rows = con.execute("select count(*) from events where source = ?", [key]).fetchone()[0]
                lines = con.execute("select count(*) from read_ndjson_objects(?, ignore_errors = true)",
                                    [str(p)]).fetchone()[0]
                con.execute("insert or replace into sources values (?, ?, ?, ?, ?)",
                            [key, st.st_size, st.st_mtime, rows, lines - rows])
                con.execute("commit")
            except duckdb.Error as exc:
                con.execute("rollback")
                raise GameDataError(f"couldn't read {p.name}: {exc}") from exc
            read, added, bad = read + 1, added + rows, bad + lines - rows
        return read, added, bad

    def _references(self) -> set[str]:
        found: set[str] = set()
        for f in self._files(REFERENCING):
            try:
                found.update(m.rstrip(".,;") for m in RES.findall(f.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
        return found

    def _files(self, suffixes) -> list[Path]:
        out = []
        for here, dirs, names in os.walk(self.project):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))  # .godot (import cache), .jarvis, .git
            out += [Path(here) / n for n in sorted(names) if Path(n).suffix.lower() in suffixes]
        return out

    def _scan_assets(self, con) -> int:
        refs, made = self._references(), {}
        for line in ai_made(self.project):
            for f in line.get("files") or []:
                made[f] = (line.get("made", ""), line.get("prompt", ""), line.get("tool", ""))
        rows = []
        for p in self._files(tuple(ASSET_KINDS)):
            res = "res://" + p.relative_to(self.project).as_posix()
            ai = made.get(res)
            rows.append((res, ASSET_KINDS[p.suffix.lower()], p.stat().st_size,
                         glb_faces(p) if p.suffix.lower() == ".glb" else None, res in refs, ai is not None,
                         *(ai or (None, None, None))))
        con.execute("create or replace table assets (path varchar, kind varchar, bytes bigint, faces bigint, "
                    "used boolean, ai_made boolean, made varchar, prompt varchar, tool varchar)")
        if rows:
            con.executemany("insert into assets values (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        return len(rows)

    # ---- answers
    def report(self, kind: str = "summary", event: str = "death", level: str = "", cell: float = 10.0) -> dict:
        if kind not in REPORTS:
            raise GameDataError(f"kind is one of {', '.join(REPORTS)}")
        if not 0.5 <= float(cell) <= 1000:
            raise GameDataError("cell is the square's size in metres, from 0.5 to 1000")
        self.refresh()
        with self._lock(), self._connect(read_only=True) as con:
            answer = {"summary": self._summary, "difficulty": self._difficulty, "heatmap": self._heatmap,
                      "performance": self._performance, "assets": self._asset_report}[kind]
            try:
                return {"ok": True, "kind": kind, **answer(con, event, level, float(cell))}
            except duckdb.Error as exc:
                raise GameDataError(f"DuckDB: {exc}") from exc

    def _summary(self, con, *_):
        e = _rows(con.execute(
            "select count(distinct session) sessions, count(*) events, count(*) filter (where event = 'death') "
            "deaths, count(*) filter (where event = 'win') wins, count(*) filter (where event = 'lose') losses, "
            "count(distinct level) filter (where level <> '') levels, count(distinct session) filter (where "
            "headless) headless_sessions from events"))[0]
        a = _rows(con.execute(
            "select count(*) assets, coalesce(sum(bytes), 0) bytes, count(*) filter (where ai_made) ai_made, "
            "count(*) filter (where not used) unused from assets"))[0]
        bad = con.execute("select coalesce(sum(bad), 0) from sources").fetchone()[0]
        return {"play": e, "assets": a, "bad_lines": int(bad)}

    def _difficulty(self, con, *_):
        return {"levels": _rows(con.execute("""
            with per as (
                select level, session, count(*) filter (where event = 'death') deaths, bool_or(event = 'win') won,
                       bool_or(event = 'lose') lost, max(t) - min(t) secs
                from events where level <> '' group by level, session)
            select level, count(*) sessions, sum(deaths)::bigint deaths, round(avg(deaths), 2) deaths_per_session,
                   count(*) filter (where won) wins, count(*) filter (where lost) losses,
                   round(100.0 * count(*) filter (where won) / count(*), 1) win_pct, round(avg(secs) / 60, 2) as minutes
            from per group by level order by deaths_per_session desc, win_pct asc, level""")),
            "note": "hardest first: most deaths per play-test, then fewest wins"}

    def _heatmap(self, con, event, level, cell):
        cells = con.execute(
            "select floor(x / ?)::bigint cx, floor(z / ?)::bigint cz, count(*) n from events where event = ? and "
            "x is not null and z is not null and (? = '' or level = ?) group by all order by n desc, cx, cz",
            [cell, cell, event, level, level]).fetchall()
        out = {"event": event, "level": level or "all", "cell_m": cell, "count": sum(c[2] for c in cells)}
        if not cells:
            return {**out, "cells": [], "picture": None}
        xs, zs, top = [c[0] for c in cells], [c[1] for c in cells], cells[0][2]
        x0, z0 = min(xs), min(zs)
        across = max(max(xs) - x0, max(zs) - z0) + 1
        if across > MAX_PICTURE:
            return {**out, "picture": None, "note": f"the places span {across} squares; ask again with a bigger cell "
                    f"for a picture (at most {MAX_PICTURE} squares across)",
                    "cells": [{"x_m": [c[0] * cell, (c[0] + 1) * cell], "z_m": [c[1] * cell, (c[1] + 1) * cell],
                               "count": c[2]} for c in cells[:20]]}
        scale = max(1, min(16, MAX_PICTURE // across))
        grid = {(c[0], c[1]): c[2] for c in cells}
        pixels = []
        for gz in range(z0, max(zs) + 1):
            row = []
            for gx in range(x0, max(xs) + 1):
                heat = grid.get((gx, gz), 0) / top
                row += [(255, int(255 * (1 - heat)), int(255 * (1 - heat)))] * scale
            pixels += [row] * scale
        name = re.sub(r"[^a-z0-9]+", "_", f"heatmap {event} {level or 'all'}".lower()).strip("_")
        png = write_png(self.root / "reports" / f"{name}.png", pixels)
        return {**out, "picture": str(png), "picture_covers_m": {"x": [x0 * cell, (max(xs) + 1) * cell],
                                                                  "z": [z0 * cell, (max(zs) + 1) * cell]},
                "cells": [{"x_m": [c[0] * cell, (c[0] + 1) * cell], "z_m": [c[1] * cell, (c[1] + 1) * cell],
                           "count": c[2]} for c in cells[:20]]}

    def _performance(self, con, *_):
        return {"levels": _rows(con.execute(
            "select level, count(*) as seconds, round(avg(fps), 1) avg_fps, round(quantile_cont(fps, 0.05), 1) "
            "low_fps, round(avg(ms), 2) avg_ms, round(quantile_cont(ms, 0.95), 2) p95_ms from events "
            "where event = 'frame' and fps is not null and not headless group by level order by low_fps, level")),
            "note": "real play only (headless play-tests have no drawing); low_fps is the slowest 5% of seconds"}

    def _asset_report(self, con, *_):
        top = lambda order, where="": _rows(con.execute(
            f"select path, kind, bytes, faces, used, ai_made from assets {where} order by {order} limit 10"))
        return {"biggest": top("bytes desc, path"), "most_faces": top("faces desc, path", "where faces is not null"),
                "unused": [r[0] for r in con.execute(
                    "select path from assets where not used order by bytes desc, path limit 50").fetchall()],
                "ai_made": _rows(con.execute(
                    "select made, count(*) files from assets where ai_made group by made order by files desc, made")),
                "note": "unused = not named in any scene, script or resource (a script that builds the path itself "
                        "isn't seen)"}

    def query(self, sql: str, limit: int = QUERY_ROWS, timeout: float = QUERY_SECONDS) -> dict:
        """One read-only SELECT on the game data; files and settings are out of its reach."""
        text = (sql or "").strip().rstrip(";").strip()
        if not re.match(r"(?is)^(select|with)\b", text):
            raise GameDataError("only one SELECT (or WITH ... SELECT) question is allowed")
        limit = max(1, min(int(limit), 1000))
        self.refresh()
        with self._lock(), self._connect(read_only=True) as con:
            try:
                statements = con.extract_statements(text)
            except duckdb.Error as exc:
                raise GameDataError(f"DuckDB: {exc}") from exc
            if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
                raise GameDataError("only one SELECT (or WITH ... SELECT) question is allowed")
            timer = threading.Timer(timeout, con.interrupt)
            timer.start()
            try:
                cur = con.execute(text)
                cols = [d[0] for d in cur.description]
                rows = cur.fetchmany(limit + 1)
            except duckdb.InterruptException:
                raise GameDataError(f"the question took longer than {timeout:g} s") from None
            except duckdb.Error as exc:
                raise GameDataError(f"DuckDB: {exc}") from exc
            finally:
                timer.cancel()
        return {"ok": True, "columns": cols, "rows": [[_plain(v) for v in r] for r in rows[:limit]],
                "more": len(rows) > limit}

    def run_summary(self, source: Path) -> dict:
        """What one play-test file recorded: events by kind, deaths with places, and where the player ended."""
        key = self.source_key(source)
        with self._lock(), self._connect(read_only=True) as con:
            kinds = dict(con.execute("select event, count(*) from events where source = ? group by event "
                                     "order by event", [key]).fetchall())
            deaths = _rows(con.execute("select t, level, x, y, z, json_extract_string(data, '$.cause') cause from events where "
                                       "source = ? and event = 'death' order by t limit 20", [key]))
            last = _rows(con.execute("select t, level, x, y, z from events where source = ? and x is not null "
                                     "order by t desc limit 1", [key]))
            bad = con.execute("select coalesce(max(bad), 0) from sources where path = ?", [key]).fetchone()[0]
            levels = [r[0] for r in con.execute("select distinct level from events where source = ? and level <> '' "
                                                "order by level", [key]).fetchall()]
        return {"events": kinds, "levels": levels, "deaths": deaths, "last_position": last[0] if last else None,
                "bad_lines": int(bad)}


def install_event_log(project: Path) -> dict:
    """Puts the play-test recorder in a game: the EventLog script and its autoload line in project.godot."""
    project = Path(project)
    godot = project / "project.godot"
    if not godot.is_file():
        raise GameDataError(f"{project} isn't a Godot project (no project.godot)")
    src, dest = TEMPLATE_GAME / EVENT_LOG, project / EVENT_LOG
    copied = not dest.is_file()  # a recorder the game already has (maybe edited) is kept
    if copied:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    text = godot.read_text(encoding="utf-8")
    if re.search(r"^EventLog=", text, re.M):
        autoload = "already there"
    else:
        autoload = "added"
        if re.search(r"^\[autoload\]$", text, re.M):
            text = re.sub(r"^\[autoload\]\n", lambda m: m.group(0) + "\n" + AUTOLOAD + "\n", text, count=1, flags=re.M)
        else:
            text = text.rstrip("\n") + "\n\n[autoload]\n\n" + AUTOLOAD + "\n"
        godot.write_text(text, encoding="utf-8", newline="\n")
    return {"ok": True, "script": f"res://{EVENT_LOG}", "script_updated": copied, "autoload": autoload,
            "use": 'EventLog.event("death"), EventLog.event("win"), EventLog.event("pickup", {"item": "coin"}); '
                   'put the player in the "player" group'}


def has_event_log(project: Path) -> bool:
    try:
        text = (Path(project) / "project.godot").read_text(encoding="utf-8")
    except OSError:
        return False
    return (Path(project) / EVENT_LOG).is_file() and bool(re.search(r"^EventLog=", text, re.M))


def playtest(godot, data: GameData, seconds: int = 30) -> dict:
    """Runs the game headless for `seconds` of game time at a fixed 60 frames a second, with EventLog writing into
    the game's notes, then reads it in. No window and no input: it shows what the game does by itself."""
    seconds = int(seconds)
    if not 1 <= seconds <= 600:
        raise GameDataError("seconds is from 1 to 600")
    if not has_event_log(data.project):
        raise GameDataError("the game has no play-test recorder yet (game_events_install adds it)")
    data.playtests.mkdir(parents=True, exist_ok=True)
    out = data.playtests / f"headless-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.jsonl"
    godot._run(["--import"], 600)
    proc = godot._run(["--fixed-fps", "60", "--quit-after", str(seconds * 60), "--", f"--events={out.as_posix()}"],
                      seconds * 10 + 120)
    errors = godot._errors(f"{proc.stdout}\n{proc.stderr}")
    if proc.returncode != 0:
        errors.append(f"Godot ended with exit code {proc.returncode}")
    if not out.is_file():
        return {"ok": False, "error": "the game wrote no play-test events (did the main scene start?)",
                "errors": errors, "output": (proc.stdout + proc.stderr)[-1500:]}
    data.refresh()
    summary = data.run_summary(out)
    if not summary["levels"]:
        errors.append("the main scene didn't start (no event came from a scene)")
    return {"ok": not errors, "seconds": seconds, "file": str(out), **summary, "errors": errors}
