"""2 a Million keeps going when the laptop is off: its whole database travels between Jarvis on the laptop and a
GitHub job (.github/workflows/two-a-million.yml) through one branch, `million-state`, of the public repo.

The branch always holds a single commit with two files: `state.json` (version, who holds it, last heartbeat, rounds
done, paused) and `million.db.enc`, the database compressed and locked with the owner's sync key (Fernet, AES with
HMAC), because the repo is public. Every save replaces that commit, so the repo doesn't grow, and is pushed with
`--force-with-lease` on the commit the saver last read: two savers can never overwrite each other's work by
accident; the loser reads again. Jarvis holds the state while it's open and 2 a Million is on (a heartbeat every 30
minutes); the GitHub job runs rounds only when that heartbeat is older than 75 minutes. When both did rounds (the
laptop was offline), the copy with more rounds is kept and the other is saved as a file next to the database."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from cryptography.fernet import Fernet, InvalidToken

from jarvis_books.keystore import unseal, write_sealed

log = logging.getLogger(__name__)

REPO_URL = "https://github.com/hawpetossjustin25-collab/jarvis-book-writer.git"
BRANCH = "million-state"
REF = f"refs/heads/{BRANCH}"
STATE_FILE, DB_FILE = "state.json", "million.db.enc"
KEY_FILE = "million_sync.key"
KEY_ENV = "MILLION_SYNC_KEY"
SCHEMA = 2  # 2: the ledger has a tier for each move; a copy saved by a newer Jarvis is never opened by an older one
BEAT_S = 30 * 60  # the laptop saves this often while it holds the state
LAPTOP_FRESH_S = 75 * 60  # the GitHub job leaves the state alone while the laptop's heartbeat is newer than this
KEEP_BACKUPS = 5
GIT_TIMEOUT_S = 180
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Jarvis runs windowless (pythonw): no console flashes


class SyncError(RuntimeError):
    pass


# ---- the sync key and the locked database ---------------------------------------------------------------------
def key_path(home: Path) -> Path:
    return Path(home) / KEY_FILE


def load_sync_key(home: Path) -> Optional[str]:
    if os.environ.get(KEY_ENV):
        return os.environ[KEY_ENV].strip()
    path = key_path(home)
    if not path.exists():
        return None
    return unseal(path.read_bytes()).decode().strip() or None


def ensure_sync_key(home: Path) -> str:
    """The owner's sync key, made (and sealed for this Windows user) the first time."""
    key = load_sync_key(home)
    if not key:
        key = Fernet.generate_key().decode()
        write_sealed(key_path(home), key.encode())
    return key


def lock(raw: bytes, key: str) -> bytes:
    return Fernet(key.encode()).encrypt(zlib.compress(raw, 9))


def unlock(blob: bytes, key: str) -> bytes:
    try:
        return zlib.decompress(Fernet(key.encode()).decrypt(blob))
    except (InvalidToken, ValueError, zlib.error) as exc:
        raise SyncError("the saved 2 a Million state can't be opened with this sync key") from exc


# ---- the branch ---------------------------------------------------------------------------------------------
@dataclass
class Snapshot:
    sha: str
    state: dict
    blob: bytes


class GitRemote:
    """The `million-state` branch, read and written with plain git (so the laptop uses the login Git Credential
    Manager already has, and the GitHub job its own token). Each call works in a fresh temporary folder."""

    def __init__(self, url: str = REPO_URL, token: Optional[str] = None,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        self.url, self.token, self._run = url, token, run

    def _env(self) -> dict:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
               "GIT_AUTHOR_NAME": "Jarvis 2 a Million", "GIT_AUTHOR_EMAIL": "jarvis@users.noreply.github.com",
               "GIT_COMMITTER_NAME": "Jarvis 2 a Million", "GIT_COMMITTER_EMAIL": "jarvis@users.noreply.github.com"}
        if self.token:  # given through git's environment config, never on the command line
            basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"})
        return env

    def _git(self, cwd: Path, *args: str, data: Optional[bytes] = None) -> subprocess.CompletedProcess:
        try:
            return self._run(["git", *args], cwd=str(cwd), input=data, capture_output=True, env=self._env(),
                             timeout=GIT_TIMEOUT_S, check=False, creationflags=NO_WINDOW)
        except FileNotFoundError as exc:
            raise SyncError("git isn't installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise SyncError("GitHub took too long to answer") from exc

    def _ok(self, cwd: Path, *args: str, data: Optional[bytes] = None) -> bytes:
        out = self._git(cwd, *args, data=data)
        if out.returncode != 0:
            raise SyncError(f"git {args[0]} failed: {_why(out)}")
        return out.stdout

    def fetch(self) -> Optional[Snapshot]:
        with tempfile.TemporaryDirectory(prefix="million-sync-") as tmp:
            work = Path(tmp)
            self._ok(work, "init", "-q")
            listed = self._ok(work, "ls-remote", self.url, REF).decode().split()
            if not listed:
                return None
            self._ok(work, "fetch", "-q", "--depth", "1", self.url, f"+{REF}:refs/remotes/state")
            sha = self._ok(work, "rev-parse", "refs/remotes/state").decode().strip()
            try:
                state = json.loads(self._ok(work, "show", f"{sha}:{STATE_FILE}"))
                blob = self._ok(work, "show", f"{sha}:{DB_FILE}")
            except (SyncError, ValueError) as exc:
                raise SyncError("the million-state branch doesn't hold a 2 a Million state") from exc
            if not isinstance(state, dict) or hashlib.sha256(blob).hexdigest() != state.get("sha256"):
                raise SyncError("the saved 2 a Million state is damaged (its checksum doesn't match)")
            if int(state.get("schema", 1)) > SCHEMA:
                raise SyncError("GitHub's 2 a Million copy was saved by a newer Jarvis; update Jarvis to keep syncing")
            return Snapshot(sha, state, blob)

    def push(self, state: dict, blob: bytes, expect: Optional[str]) -> bool:
        """Replace the branch with one commit holding `state` and `blob`, only if it still is `expect` (None: only
        if the branch doesn't exist). False when someone else saved first."""
        with tempfile.TemporaryDirectory(prefix="million-sync-") as tmp:
            work = Path(tmp)
            self._ok(work, "init", "-q")
            state = {**state, "sha256": hashlib.sha256(blob).hexdigest()}
            s = self._ok(work, "hash-object", "-w", "--stdin", data=json.dumps(state, indent=1).encode()).decode().strip()
            b = self._ok(work, "hash-object", "-w", "--stdin", data=blob).decode().strip()
            tree = self._ok(work, "mktree", data=f"100644 blob {b}\t{DB_FILE}\n100644 blob {s}\t{STATE_FILE}\n".encode())
            commit = self._ok(work, "commit-tree", tree.decode().strip(), "-m",
                              f"2 a Million state v{state.get('version')} from {state.get('holder')} [skip ci]")
            out = self._git(work, "push", "--porcelain", f"--force-with-lease={REF}:{expect or ''}", self.url,
                            f"{commit.decode().strip()}:{REF}")
            if out.returncode == 0:
                return True
            text = (out.stdout + out.stderr).decode(errors="replace").lower()
            if "stale info" in text or "fetch first" in text or "[rejected]" in text or "non-fast-forward" in text:
                return False
            raise SyncError(f"couldn't save to GitHub: {_why(out)}")


def _why(out: subprocess.CompletedProcess) -> str:
    text = (out.stderr or b"").decode(errors="replace").strip().splitlines()
    line = next((t for t in reversed(text) if t.strip()), f"exit {out.returncode}")
    return line.replace("fatal: ", "")[:200]


# ---- moving the database in and out ----------------------------------------------------------------------------
def snapshot_bytes(store) -> bytes:
    with tempfile.TemporaryDirectory(prefix="million-db-") as tmp:
        return store.db.backup_to(Path(tmp) / "million.db").read_bytes()


def adopt_bytes(store, raw: bytes) -> None:
    with tempfile.TemporaryDirectory(prefix="million-db-") as tmp:
        path = Path(tmp) / "million.db"
        path.write_bytes(raw)
        store.db.restore_from(path)


def new_state(version: int, holder: str, now: float, rounds: int, paused: bool) -> dict:
    return {"schema": SCHEMA, "version": int(version), "holder": holder, "heartbeat": now, "rounds": int(rounds),
            "paused": bool(paused)}


# ---- the laptop's side --------------------------------------------------------------------------------------
class MillionSync:
    """Jarvis's side: read GitHub's copy at start, hold the state with heartbeats, let go at shutdown."""

    def __init__(self, engine, remote: GitRemote, key: Callable[[], Optional[str]], home: Path,
                 enabled: Callable[[], bool] = lambda: True, clock: Callable[[], float] = time.time,
                 owner: Optional[Callable[[], Optional[str]]] = None):
        self.engine, self.remote, self.key, self.enabled, self.clock = engine, remote, key, enabled, clock
        self.owner = owner  # Jarvis's paired Telegram owner: the GitHub job texts only while it matches
        self.folder = Path(home) / "million_sync"
        self.problem = ""
        self.last_saved = 0.0
        self.last_news = ""
        self._lock = threading.Lock()

    # what this copy last agreed with GitHub on
    def _local(self) -> dict:
        try:
            data = json.loads((self.folder / "local.json").read_text(encoding="utf-8"))
            return {"version": int(data.get("version", 0)), "rounds": int(data.get("rounds", 0)),
                    "sha256": str(data.get("sha256", ""))}
        except (OSError, ValueError):
            return {"version": 0, "rounds": 0, "sha256": ""}

    def _save_local(self, version: int, rounds: int, raw: bytes) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / "local.json.tmp"
        tmp.write_text(json.dumps({"version": version, "rounds": rounds, "sha256": hashlib.sha256(raw).hexdigest()}),
                       encoding="utf-8")
        tmp.replace(self.folder / "local.json")

    def _keep_copy(self, raw: bytes, why: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{why}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(self.clock()))}.db"
        path.write_bytes(raw)
        for old in sorted(self.folder.glob("*.db"))[:-KEEP_BACKUPS]:
            old.unlink(missing_ok=True)
        return path

    def sync(self, holder: str = "laptop") -> dict:
        """Read GitHub's copy (taking it when it has newer work), then save this copy as `holder` ("laptop" while
        Jarvis runs it, "none" when letting go). Never raises: problems go in `problem`."""
        with self._lock:
            key = self.key()
            if not key:
                self.problem = "not set up: no sync key yet"
                return {"ok": False, "problem": self.problem}
            try:
                for _ in range(3):
                    result = self._try(key, holder)
                    if result is not None:
                        self.problem = ""
                        return {"ok": True, **result}
                self.problem = "GitHub's copy kept changing; trying again later"
            except SyncError as exc:
                self.problem = str(exc)
            except Exception as exc:  # a broken network or disk must never stop Jarvis
                log.exception("2 a Million cloud sync failed")
                self.problem = f"{type(exc).__name__}: {exc}"[:300]
            return {"ok": False, "problem": self.problem}

    def _try(self, key: str, holder: str) -> Optional[dict]:
        store = self.engine.store
        snap = self.remote.fetch()
        local, took, kept = self._local(), False, ""
        if snap is not None and int(snap.state.get("version", 0)) > local["version"]:
            theirs = unlock(snap.blob, key)
            with self.engine._lock:
                mine_new = store.round_count() - local["rounds"]
                theirs_new = int(snap.state.get("rounds", 0)) - local["rounds"]
                took = not (mine_new > 0 and mine_new > theirs_new)  # both worked: the copy with more rounds wins
                if took:
                    mine = snapshot_bytes(store)
                    if mine_new > 0 or hashlib.sha256(mine).hexdigest() != local["sha256"]:
                        kept = str(self._keep_copy(mine, "laptop-before-github"))  # changed since the last save
                    adopt_bytes(store, theirs)
                else:
                    kept = str(self._keep_copy(theirs, "github-not-used"))
            if took:
                self._send_outbox()
        with self.engine._lock:
            if self.owner is not None and store.get("telegram_owner") != (self.owner() or ""):
                store.put("telegram_owner", self.owner() or "")
            raw, rounds = snapshot_bytes(store), store.round_count()
        version = (int(snap.state.get("version", 0)) if snap else 0) + 1
        now = self.clock()
        state = new_state(version, holder, now, rounds, paused=not self.enabled())
        if not self.remote.push(state, lock(raw, key), snap.sha if snap else None):
            return None
        self._save_local(version, rounds, raw)
        self.last_saved = now
        if took:
            self.last_news = f"took GitHub's copy (version {version - 1}, {rounds} rounds)"
        elif kept:
            self.last_news = "kept this laptop's copy; it had more work than GitHub's"
        return {"version": version, "took_github": took, "kept_copy": kept, "rounds": rounds}

    def _send_outbox(self) -> None:
        """Updates the GitHub job couldn't send itself (no Telegram secrets there) go out now."""
        store = self.engine.store
        outbox = store.get("outbox", [])
        if not outbox:
            return
        store.put("outbox", [])
        for text in outbox:
            try:
                self.engine.notify(text)
            except Exception:
                log.exception("couldn't send a 2 a Million update")

    def status(self) -> dict:
        return {"on": bool(self.key()), "last_saved": (time.strftime("%b %d, %H:%M", time.localtime(self.last_saved))
                                                         if self.last_saved else None),
                "problem": self.problem, "last_news": self.last_news}


class MillionSyncClock:
    """Syncs once soon after start, then every BEAT_S while Jarvis runs; lets go of the state at shutdown."""

    def __init__(self, sync: MillionSync, enabled: Callable[[], bool], start_delay: float = 20.0,
                 beat_s: float = BEAT_S):
        self.sync, self.enabled, self.start_delay, self.beat_s = sync, enabled, start_delay, beat_s
        self.first_done = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="two-a-million-sync", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        self._stop.wait(self.start_delay)
        paused_sent = False
        while not self._stop.is_set():
            if self.enabled():
                self.sync.sync("laptop")
                paused_sent = False
            elif not paused_sent:  # turned off on the laptop: tell the GitHub job to stop too
                paused_sent = self.sync.sync("none").get("ok", False)
            self.first_done.set()
            self._stop.wait(self.beat_s)

    def stop(self, timeout: float = 30.0) -> None:
        """Stop the heartbeats and hand the state back (holder "none"), so the GitHub job carries on at once."""
        running = bool(self._thread and self._thread.is_alive())
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if running and self.first_done.is_set():  # also saves a pause made since the last heartbeat
            done = threading.Thread(target=self.sync.sync, args=("none",), name="two-a-million-sync-off", daemon=True)
            done.start()
            done.join(timeout=timeout)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())


# ---- one-time setup from the laptop ------------------------------------------------------------------------
REPO_SLUG = REPO_URL.removeprefix("https://github.com/").removesuffix(".git")


def _telegram_owner(home: Path) -> Optional[str]:
    import sqlite3
    path = Path(home) / "library.db"
    if not path.exists():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='telegram.owner'").fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return str(row[0]) if row and str(row[0]).lstrip("-").isdigit() else None


def setup_github(home: Path, token: Optional[Callable[[], Optional[str]]] = None,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[str]:
    """Give the GitHub job what it needs, as hidden repository secrets: the sync key (made now if new) and, when
    Jarvis has them, the Telegram bot key and owner (so the job texts NEXUS itself), the Groq and Ergo 1.0 keys, and
    2 a Million's own Gemini key from MILLION_GEMINI_KEY in the environment. Uses the
    GitHub login Git Credential Manager already has. Returns the secret names set, never their values."""
    from jarvis_books.llm.ergo import load_ergo_key
    from jarvis_books.llm.groq import load_groq_key
    from jarvis_books.suggestions import git_token
    from jarvis_books.telegram import load_bot_key
    gh_token = (token or git_token)()
    if not gh_token:
        raise SyncError("GitHub isn't signed in on this computer (send a suggestion in Jarvis once to sign in)")
    values = {"MILLION_SYNC_KEY": ensure_sync_key(home), "TELEGRAM_BOT_TOKEN": load_bot_key(Path(home)),
              "TELEGRAM_OWNER_ID": _telegram_owner(home), "GROQ_API_KEY": load_groq_key(Path(home)),
              "MILLION_GEMINI_KEY": os.environ.get("MILLION_GEMINI_KEY", "").strip(),
              "AWS_BEARER_TOKEN_BEDROCK": load_ergo_key(Path(home))}
    done = []
    for name, value in values.items():
        if not value:
            continue
        try:
            out = run(["gh", "secret", "set", name, "--repo", REPO_SLUG], input=value.encode(), capture_output=True,
                      env={**os.environ, "GH_TOKEN": gh_token}, timeout=GIT_TIMEOUT_S, check=False,
                      creationflags=NO_WINDOW)
        except FileNotFoundError as exc:
            raise SyncError("the GitHub command line (gh) isn't installed") from exc
        if out.returncode != 0:
            raise SyncError(f"GitHub didn't take the {name} secret: {_why(out)}")
        done.append(name)
    return done


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import sys
    from jarvis_books.paths import data_dir
    parser = argparse.ArgumentParser(prog="python -m jarvis_books.million.sync")
    parser.add_argument("command", choices=("setup",))
    parser.add_argument("--home", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        names = setup_github(args.home or data_dir())
    except SyncError as exc:
        print(f"2 a Million GitHub setup failed: {exc}", file=sys.stderr)
        return 1
    print("2 a Million GitHub secrets set: " + ", ".join(names))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
