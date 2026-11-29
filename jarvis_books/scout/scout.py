"""Finds GitHub projects that would make Jarvis better, ranks them, and takes only the files Jarvis needs.

A take: check the licence allows copying, fetch the project's latest commit (git sparse checkout of just the asked
paths when git is installed, else the zip), copy the parts and the licence/credit files into the catalog, then
delete the download. Code is only stored; it goes into Jarvis through a normal self-upgrade (tests, then a yes)."""
from __future__ import annotations

import logging
import math
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Optional

from jarvis_books.scout.catalog import PartsCatalog, words

log = logging.getLogger(__name__)

# Licences that allow copying parts into Jarvis as long as the notice is kept.
PERMISSIVE = frozenset({"MIT", "MIT-0", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "0BSD", "Unlicense",
                        "Zlib", "BSL-1.0", "CC0-1.0", "PSF-2.0", "Python-2.0"})
NOTICE_FILES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")
MAX_FILES = 200
MAX_FILE_BYTES = 1 << 20
MAX_PART_BYTES = 4 << 20
STOP = words("a an the and or of to for in on with my me i you it is be can do does make want need jarvis please "
             "that this so from into how what when your get have has not cant can't cannot able ability way")
LAST_SCAN = "scout.last_scan"
TOPICS = "scout.topics"
SCAN_EVERY_S = 24 * 3600


class ScoutError(ValueError):
    pass


def _age_days(updated: str, now: float) -> Optional[float]:
    try:
        t = datetime.strptime(updated[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None
    return max(0.0, (now - t) / 86400)


def score_repo(r: dict, need: str = "", now: Optional[float] = None) -> tuple[float, list[str]]:
    """0-100: popularity, recent work, a licence that lets Jarvis copy parts, and how well it fits the need."""
    now = time.time() if now is None else now
    stars = int(r.get("stars") or 0)
    score = min(1.0, math.log10(stars + 1) / 5) * 35
    reasons = [f"{stars} stars"]
    age = _age_days(r.get("updated") or "", now)
    if age is not None:
        fresh = 25 if age <= 90 else 15 if age <= 365 else 5 if age <= 3 * 365 else 0
        score += fresh
        reasons.append(f"updated {int(age)} days ago")
    lic = r.get("license") or ""
    if lic in PERMISSIVE:
        score += 20
        reasons.append(f"{lic} licence (parts can be copied)")
    else:
        reasons.append(f"licence {lic or 'unknown'}: parts can't be copied")
    want = words(need) - STOP
    if want:
        have = words(" ".join([r.get("repo", "").replace("/", " ").replace("-", " "), r.get("description") or "",
                               " ".join(r.get("topics") or [])]))
        fit = len(want & have) / len(want)
        score += 20 * fit
        reasons.append(f"fits '{need}' {round(fit * 100)}%")
    if r.get("archived"):
        score -= 30
        reasons.append("archived (no longer worked on)")
    return round(max(0.0, min(100.0, score)), 1), reasons


def query_for(need: str) -> str:
    """A GitHub search from a request: its meaningful words, at most five."""
    keep = [w for w in (need or "").lower().replace("-", " ").split() if w.strip(".,!?\"'") not in STOP]
    return " ".join(w.strip(".,!?\"'") for w in keep[:5]).strip()


def _remove_tree(path: Path) -> None:
    """Deletes a folder, including git's read-only files on Windows."""
    def again(fn, p, *_):
        try:
            os.chmod(p, stat.S_IWRITE)
            fn(p)
        except OSError:
            pass
    if not Path(path).exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=again)
    else:
        shutil.rmtree(path, onerror=again)


def _clean_paths(paths: Iterable[str]) -> list[str]:
    out = []
    for p in paths:
        p = str(p).strip().replace("\\", "/").strip("/")
        pp = PurePosixPath(p)
        if not p or pp.is_absolute() or ".." in pp.parts or ":" in p or ".git" in pp.parts:
            raise ScoutError(f"'{p}' isn't a path inside the project")
        out.append(str(pp))
    if not out:
        raise ScoutError("say which files or folders to take")
    if len(out) > 20:
        raise ScoutError("take at most 20 files or folders at once")
    return out


class GitHubScout:
    def __init__(self, web: Callable[[], object], catalog: PartsCatalog, library=None,
                 needs: Callable[[], list[str]] = lambda: [], git: Optional[str] = None,
                 remote: Callable[[str], str] = lambda repo: f"https://github.com/{repo}.git",
                 clock: Callable[[], float] = time.time):
        self.web = web  # returns the Web (made lazily by the ToolBox)
        self.catalog = catalog
        self.library = library
        self.needs = needs
        self.git = git if git is not None else shutil.which("git")
        self.remote = remote
        self.clock = clock
        self.tmp = catalog.root / "tmp"

    # ---- what to look for
    def topics(self) -> list[str]:
        if self.library is None:
            return []
        raw = self.library.get_meta(TOPICS, "") or ""
        return [t for t in raw.split("\n") if t.strip()]

    def watch(self, topic: str) -> dict:
        topic = " ".join((topic or "").split())[:120]
        if not topic:
            raise ScoutError("say what kind of project to look for")
        if self.library is None:
            raise ScoutError("the scout has no library to remember topics in")
        topics = [t for t in self.topics() if t.lower() != topic.lower()] + [topic]
        self.library.set_meta(TOPICS, "\n".join(topics[-30:]))
        return {"watching": topics[-30:]}

    def wanted(self, own_requests: bool = True) -> list[str]:
        """The author's topics, then (only when he starts the scan himself) what Jarvis has said he can't do or
        kept being stopped by; those come from his own requests, so they never leave on a timer."""
        seen, out = set(), []
        for need in self.topics() + (list(self.needs() or []) if own_requests else []):
            q = query_for(need)
            if q and q not in seen:
                seen.add(q)
                out.append(need)
        return out[:12]

    # ---- finding
    def scan(self, need: str = "", per: int = 8, scheduled: bool = False) -> dict:
        needs = [need] if need.strip() else self.wanted(own_requests=not scheduled)
        if not needs:
            raise ScoutError("nothing to look for yet: give the scout a topic, or ask for something Jarvis can't do")
        found, errors, seen = 0, [], {}
        for n in needs:
            q = query_for(n) or n
            try:
                results = self.web().github_search(q, per)["results"]
            except Exception as exc:  # one failed search shouldn't lose the rest
                errors.append(f"{q}: {exc}")
                continue
            for r in results:
                s, reasons = score_repo(r, n, self.clock())
                self.catalog.save_candidate({**r, "score": s, "reasons": reasons, "need": n})
                seen[r["repo"]] = None
                found += 1
        if self.library is not None:
            self.library.set_meta(LAST_SCAN, str(self.clock()))
        # Only this search's projects (not earlier leaders), best first, skipped ones left out.
        mine = [c for c in (self.catalog.candidate(repo) for repo in seen) if c and c["status"] != "skipped"]
        mine.sort(key=lambda c: -c["score"])
        return {"searched": needs, "found": found, "results": [self._public(c) for c in mine],
                "best": [self._public(c) for c in mine[:5]], **({"errors": errors} if errors else {})}

    def best(self, n: int = 5, mark: bool = True) -> list[dict]:
        out = self.catalog.candidates(n)
        if mark:
            for c in out:
                if c["status"] == "new":
                    self.catalog.set_status(c["repo"], "shown")
        return [self._public(c) for c in out]

    @staticmethod
    def _public(c: dict) -> dict:
        return ({k: c[k] for k in ("repo", "description", "stars", "license", "updated", "score", "reasons", "need")}
                | {"copyable": c["license"] in PERMISSIVE})

    def skip(self, repo: str) -> dict:
        self.catalog.set_status(repo, "skipped")
        return {"skipped": repo}

    def due(self) -> bool:
        if self.library is None:
            return False
        try:
            last = float(self.library.get_meta(LAST_SCAN, "0") or 0)
        except ValueError:
            last = 0.0
        return self.clock() - last >= SCAN_EVERY_S

    # ---- taking parts
    def take(self, repo: str, paths: list[str], name: str, summary: str = "", tags: Optional[list[str]] = None,
             progress: Callable[[float, str], None] = lambda p, m: None,
             cancel: Optional[threading.Event] = None) -> dict:
        paths = _clean_paths(paths)
        info = self.web().github_repo(repo)
        repo, lic = info["repo"], info.get("license") or ""
        if lic not in PERMISSIVE:
            raise ScoutError(f"{repo}'s licence ({lic or 'none given'}) doesn't allow copying its code into Jarvis")
        if self.catalog.get(name) is not None:
            raise ScoutError(f"there's already a part called '{name}'")
        work = self.tmp / uuid.uuid4().hex[:12]
        work.mkdir(parents=True, exist_ok=True)
        try:
            progress(0.1, f"Getting {repo}")
            src, commit = self._fetch(repo, info, paths, work)
            if cancel is not None and cancel.is_set():
                from jarvis_books.writer.pipeline import Cancelled
                raise Cancelled("stopped")
            progress(0.7, "Taking the parts")
            files = self._collect(src, paths)
            notices = [f.name for f in sorted(src.iterdir()) if f.is_file() and not f.is_symlink() and
                       f.name.upper().split(".")[0] in NOTICE_FILES]
            if not notices:
                raise ScoutError(f"{repo} has no licence file to keep with the part, so nothing was taken")
            part = self.catalog.add_part(name, repo, commit, lic, summary or info.get("description") or "",
                                         list(tags or []) + [w for w in (info.get("topics") or [])][:10],
                                         src, sorted(set(files + notices)))
        finally:
            _remove_tree(work)  # the download never stays: only the parts are kept
        if self.catalog.candidate(repo) is not None:
            self.catalog.set_status(repo, "taken")
        progress(1.0, "done")
        return {"part": part["name"], "id": part["id"], "repo": repo, "commit": commit, "license": lic,
                "files": part["files"], "bytes": part["bytes"], "download_removed": not work.exists()}

    def _fetch(self, repo: str, info: dict, paths: list[str], work: Path) -> tuple[Path, str]:
        dest = work / "src"
        if self.git:
            try:
                return dest, self._git_fetch(repo, paths, dest)
            except (subprocess.SubprocessError, OSError) as exc:
                log.info("scout: git couldn't fetch %s (%s); using the zip", repo, exc)
                _remove_tree(dest)
        sha = info.get("sha") or ""
        out = self.web().github_download(repo, work, sha)
        os.replace(out["folder"], dest)
        return dest, sha or "HEAD"

    def _git_fetch(self, repo: str, paths: list[str], dest: Path) -> str:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

        def git(*args: str) -> str:
            return subprocess.run([self.git, *args], capture_output=True, text=True, check=True, timeout=600,
                                  env=env, creationflags=flags).stdout.strip()
        git("clone", "--quiet", "--depth", "1", "--filter=blob:none", "--sparse", self.remote(repo), str(dest))
        git("-C", str(dest), "sparse-checkout", "set", "--no-cone", *paths,
            *[f"/{n}*" for n in NOTICE_FILES])
        return git("-C", str(dest), "rev-parse", "HEAD")

    @staticmethod
    def _collect(src: Path, paths: list[str]) -> list[str]:
        files, missing, total = [], [], 0
        root = src.resolve()

        def inside(f: Path) -> bool:  # links could point at the author's own files, so they are never kept
            rel = f.relative_to(src)
            if any((src / Path(*rel.parts[:i + 1])).is_symlink() for i in range(len(rel.parts))):
                return False
            try:
                f.resolve().relative_to(root)
            except ValueError:
                return False
            return True

        for p in paths:
            target = src / p
            if (target.is_file() or target.is_dir()) and not inside(target):
                missing.append(p)
                continue
            if target.is_file():
                found = [target]
            elif target.is_dir():
                found = [f for f in sorted(target.rglob("*")) if f.is_file() and ".git" not in f.relative_to(src).parts
                         and inside(f)]
            else:
                missing.append(p)
                continue
            for f in found:
                size = f.stat().st_size
                if size > MAX_FILE_BYTES:
                    continue  # models, videos and the like aren't code parts
                files.append(f.relative_to(src).as_posix())
                total += size
        if missing:
            raise ScoutError(f"not in the project: {', '.join(missing)}")
        if not files:
            raise ScoutError("those paths have no files small enough to keep")
        if len(files) > MAX_FILES or total > MAX_PART_BYTES:
            raise ScoutError(f"that's {len(files)} files and {total // 1024} KB; take a smaller part "
                             f"(at most {MAX_FILES} files and {MAX_PART_BYTES >> 20} MB)")
        return files

    # ---- using parts
    def upgrade_request(self, part, goal: str, files: Optional[list[str]] = None, max_chars: int = 14000) -> str:
        """The self-upgrade request that builds a stored part into Jarvis. The builder only sees this text, so
        every file it needs goes in whole; a part too big for that has to be used a few files at a time."""
        p = self.catalog.need(part)
        notices = [f for f in p["files"] if "/" not in f and f.upper().split(".")[0] in NOTICE_FILES]
        chosen = [_rel(f) for f in (files or []) if f.strip()] or p["files"]
        unknown = [f for f in chosen if f not in p["files"]]
        if unknown:
            raise ScoutError(f"the part '{p['name']}' has no {', '.join(unknown)}; it has {', '.join(p['files'])}")
        root = self.catalog.path(p["id"])
        texts = {rel: (root / rel).read_text(encoding="utf-8", errors="replace")
                 for rel in list(dict.fromkeys(notices + chosen))}
        size = sum(len(t) for t in texts.values())
        if size > max_chars and len(chosen) == 1:
            raise ScoutError(f"{chosen[0]} with its licence is {size:,} characters, more than the upgrade model can "
                             f"read at once ({max_chars:,}); take a smaller file or function from the project instead")
        if size > max_chars:
            raise ScoutError(f"the part '{p['name']}' is {size:,} characters, more than one upgrade can read "
                             f"({max_chars:,}); name the files to build in this time: {', '.join(p['files'])}")
        code = "\n\n".join(f"--- {rel} ---\n{text}" for rel, text in texts.items())
        return (f"{goal.strip() or 'Add this part to Jarvis'}. Use the part '{p['name']}' from the GitHub project "
                f"{p['repo']} (commit {p['commit_sha'][:12]}, {p['license']} licence): {p['summary']}. Adapt it to "
                "Jarvis's structure instead of pasting it whole, add tests that prove it works, and keep the "
                "licence: start each new .py file with a comment naming the project, the commit and the licence, "
                f"followed by the licence notice below. Files:\n\n{code}")


def _rel(path: str) -> str:
    """A catalog path as the author may say it: './a/b.py' is 'a/b.py', but '.github/x.yml' keeps its dot."""
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def part_budget(engine, share: float = 0.4, fallback: int = 14000) -> int:
    """How many characters of a part one upgrade can read: a share of the upgrade model's real context window
    (the rest is the app's own files and the answer), in that model's measured characters per token."""
    try:
        model = engine.get_runtime_configuration().routes["planner"][0]
        window = engine.profile(model).context_window
        cpt = engine._chars_per_token(model)
    except Exception:
        return fallback
    return int(window * share * cpt) if window else fallback


class ScoutClock:
    """Scans GitHub once a day while the scout setting is on, and tells the author about the best new finds."""

    def __init__(self, scout: GitHubScout, enabled: Callable[[], bool], notify: Callable[[str], object] = lambda t: None,
                 start_delay: float = 600, check_every: float = 3600):
        self.scout = scout
        self.enabled = enabled
        self.notify = notify
        self.start_delay = start_delay
        self.check_every = check_every
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="github-scout", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        if self._stop.wait(self.start_delay):
            return
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("GitHub scout round failed")
            self._stop.wait(self.check_every)

    def tick(self) -> Optional[dict]:
        if not self.enabled() or not self.scout.due() or not self.scout.wanted(own_requests=False):
            return None
        before = {c["repo"] for c in self.scout.catalog.candidates(1000, ("new", "shown", "taken", "skipped"))}
        result = self.scout.scan(scheduled=True)
        new = [c for c in result["results"] if c["repo"] not in before and c["copyable"]]
        if new:
            self.notify("GitHub scout found projects that could make me better:\n" + "\n".join(
                f"- {c['repo']} ({c['score']}/100): {(c['description'] or '')[:90]}" for c in new[:3])
                + "\nAsk me to show the scout's finds.")
        return result
