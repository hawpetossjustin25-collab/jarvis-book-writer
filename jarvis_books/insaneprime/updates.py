"""Check for InsanePrime preview updates (CI/CD guide section 5). The four-hourly GitHub workflow publishes each new
commit of Jarvis as an immutable prerelease tagged insaneprime-<12-character commit> with the package, SHA256SUMS.txt
and update-manifest.json. This finds the newest one, checks its manifest and checksum file, and compares its commit
with the one installed. It never downloads or installs the package: the author opens the release page."""
from __future__ import annotations

import json
import platform
import re
import sys
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

REPO = "hawpetossjustin25-collab/jarvis-book-writer"
PRODUCT = "Jarvis Book Writer with InsanePrime"
TAG_PREFIX = "insaneprime-"
MANIFEST = "update-manifest.json"
SUMS = "SHA256SUMS.txt"
API = "https://api.github.com"
ASSET_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
CACHE_FILE = "insaneprime_updates.json"
SUPPORTED_SCHEMA = 1
TIMEOUT_S = 20
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")

Fetch = Callable[[str], tuple[int, bytes, str]]  # url -> (status, body, final url after redirects)


class UpdateError(ValueError):
    pass


def device_runtime() -> str:
    machine = platform.machine().lower()
    arch = "x64" if machine in ("amd64", "x86_64") else "arm64" if machine in ("arm64", "aarch64") else machine
    os_name = "win" if sys.platform.startswith("win") else "osx" if sys.platform == "darwin" else "linux"
    return f"{os_name}-{arch}"


def fetch(url: str) -> tuple[int, bytes, str]:
    import requests
    resp = requests.get(url, timeout=TIMEOUT_S, headers={"Accept": "application/vnd.github+json",
                                                          "User-Agent": "JarvisBookWriter-InsanePrime"})
    return resp.status_code, resp.content, resp.url


def _https(url: str, hosts: tuple[str, ...]) -> str:
    u = urlparse(url or "")
    if u.scheme != "https" or u.hostname not in hosts:
        raise UpdateError(f"refusing {url!r}: updates only come over HTTPS from {', '.join(hosts)}")
    return url


def _get(get: Fetch, url: str, hosts: tuple[str, ...]) -> bytes:
    status, body, final = get(_https(url, hosts))
    _https(final, hosts)  # a redirect must not leave GitHub either
    if status != 200:
        raise UpdateError(f"GitHub answered {status} for {url}")
    return body


def newest_preview(releases: list) -> Optional[dict]:
    good = [r for r in releases if isinstance(r, dict) and r.get("prerelease") and not r.get("draft")
            and str(r.get("tag_name", "")).startswith(TAG_PREFIX)]
    return max(good, key=lambda r: r.get("published_at") or "", default=None)


def validate_manifest(m: dict, release: dict, sums: str) -> dict:
    """The manifest must describe exactly this release, and its checksum must match SHA256SUMS.txt."""
    if not isinstance(m, dict):
        raise UpdateError("the update manifest isn't a JSON object")
    if m.get("schemaVersion") != SUPPORTED_SCHEMA:
        raise UpdateError(f"the update manifest is schema {m.get('schemaVersion')!r}; this Jarvis reads "
                          f"{SUPPORTED_SCHEMA}, so update Jarvis by hand from the release page")
    if m.get("product") != PRODUCT:
        raise UpdateError(f"the manifest is for {m.get('product')!r}, not {PRODUCT}")
    commit = str(m.get("commit", ""))
    tag = release.get("tag_name")
    if not HEX40.fullmatch(commit):
        raise UpdateError("the manifest has no full commit id")
    if m.get("releaseTag") != tag or tag != TAG_PREFIX + commit[:12]:
        raise UpdateError(f"the manifest says {m.get('releaseTag')!r} and commit {commit[:12]}, but the release is {tag}")
    if not HEX64.fullmatch(str(m.get("sha256", ""))):
        raise UpdateError("the manifest has no SHA-256 checksum")
    names = {a.get("name") for a in release.get("assets", [])}
    if m.get("package") not in names:
        raise UpdateError(f"the release has no package {m.get('package')!r}")
    listed = {}
    for line in sums.splitlines():
        parts = line.strip().split()
        if len(parts) == 2:
            listed[parts[1].lstrip("*")] = parts[0].lower()
    if listed.get(m["package"]) != m["sha256"]:
        raise UpdateError(f"{SUMS} doesn't match the manifest's checksum for {m['package']}")
    return m


def _compare(get: Fetch, repo: str, installed: str, commit: str) -> Optional[str]:
    """ahead: the release is newer than what's installed; behind: older; diverged; None when GitHub can't say."""
    try:
        data = json.loads(_get(get, f"{API}/repos/{repo}/compare/{installed}...{commit}", ("api.github.com",)))
        return data.get("status") if data.get("status") in ("ahead", "behind", "identical", "diverged") else None
    except (UpdateError, ValueError, OSError):
        return None


def check(cache_dir: Path, installed: Optional[str], get: Fetch = fetch, repo: str = REPO,
          clock: Callable[[], float] = time.time) -> dict:
    """The installed commit, the newest preview, and whether it's an update. Offline, the last check is shown."""
    cache = Path(cache_dir) / CACHE_FILE
    installed = (installed or "").strip().lower() or None
    base = {"installed": installed, "runtime": device_runtime(), "repo": repo}
    try:
        try:
            releases = json.loads(_get(get, f"{API}/repos/{repo}/releases?per_page=30", ("api.github.com",)))
        except ValueError as exc:
            raise UpdateError(f"GitHub's release list isn't JSON ({exc})") from exc
        release = newest_preview(releases if isinstance(releases, list) else [])
        if release is None:
            out = {**base, "ok": True, "latest": None, "update_available": False,
                   "note": "no InsanePrime preview has been published yet"}
        else:
            assets = {a.get("name"): a.get("browser_download_url") for a in release.get("assets", [])}
            if MANIFEST not in assets or SUMS not in assets:
                raise UpdateError(f"release {release.get('tag_name')} is missing {MANIFEST} or {SUMS}")
            try:
                manifest = json.loads(_get(get, assets[MANIFEST], ASSET_HOSTS))
            except ValueError as exc:
                raise UpdateError(f"the update manifest isn't JSON ({exc})") from exc
            sums = _get(get, assets[SUMS], ASSET_HOSTS).decode("utf-8", errors="replace")
            m = validate_manifest(manifest, release, sums)
            page = _https(release.get("html_url", ""), ("github.com",))
            if not page.startswith(f"https://github.com/{repo}/releases/"):
                raise UpdateError(f"the release page {page} isn't in {repo}")
            if installed and m["commit"].startswith(installed):
                relation = "identical"
            elif installed:
                relation = _compare(get, repo, installed, m["commit"])
            else:
                relation = None
            for_here = m.get("runtime") == base["runtime"]
            out = {**base, "ok": True, "latest": {"version": m.get("version"), "commit": m["commit"],
                                                 "tag": release["tag_name"], "built": m.get("builtAtUtc"),
                                                 "package": m["package"], "sha256": m["sha256"],
                                                 "runtime": m.get("runtime"), "page": page},
                   "relation": relation, "for_this_computer": for_here,
                   "update_available": bool(for_here and relation in ("ahead", "diverged"))}
            if relation is None and installed:
                out["note"] = "GitHub couldn't say whether this preview is newer than what's installed"
            if not for_here:
                out["note"] = f"this preview is for {m.get('runtime')}; this computer is {base['runtime']}"
        out["checked"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out, indent=2), encoding="utf-8")
        return out
    except (UpdateError, OSError) as exc:
        return {**base, "ok": False, "error": str(exc), "last_check": last_check(cache_dir)}
    except Exception as exc:  # requests' own errors (no connection, timeouts) without importing requests here
        if type(exc).__module__.split(".")[0] not in ("requests", "urllib3"):
            raise
        return {**base, "ok": False, "error": f"couldn't reach GitHub ({exc.__class__.__name__})",
                "last_check": last_check(cache_dir)}


def last_check(cache_dir: Path) -> Optional[dict]:
    try:
        return json.loads((Path(cache_dir) / CACHE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
