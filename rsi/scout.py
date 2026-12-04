"""Ideas from other projects: GitHub search for projects like this one and for new ones that just came out, ranked
by popularity, recent work, licence and fit (the same scoring as Jarvis Book Writer's GitHub scout). Code may only be
copied from a project whose licence allows it (PERMISSIVE), with its licence kept in third_party/ and a line in
THIRD_PARTY_NOTICES.md; from any other project only the idea is used and the RSI writes its own code."""
from __future__ import annotations

import base64
import json
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from urllib.parse import quote

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
PERMISSIVE = frozenset({"MIT", "MIT-0", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "0BSD", "Unlicense",
                        "Zlib", "BSL-1.0", "CC0-1.0", "PSF-2.0", "Python-2.0"})
README_CHARS = 8000
FILE_CHARS = 60_000
NEW_DAYS = 45

Get = Callable[[str, dict], tuple[int, bytes]]  # url, headers -> status, body


def get(url: str, headers: dict) -> tuple[int, bytes]:
    import requests
    resp = requests.get(url, headers=headers, timeout=30)
    return resp.status_code, resp.content


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2}


def score_repo(r: dict, need: str = "", now: Optional[float] = None) -> tuple[float, list[str]]:
    """0-100: popularity, recent work, a licence that lets code be copied, and how well it fits the need."""
    now = time.time() if now is None else now
    stars = int(r.get("stargazers_count") or 0)
    score = min(1.0, math.log10(stars + 1) / 5) * 35
    reasons = [f"{stars} stars"]
    try:
        age = (now - datetime.strptime(str(r.get("pushed_at"))[:10], "%Y-%m-%d")
               .replace(tzinfo=timezone.utc).timestamp()) / 86400
        score += 25 if age <= 90 else 15 if age <= 365 else 5 if age <= 3 * 365 else 0
        reasons.append(f"worked on {max(0, int(age))} days ago")
    except ValueError:
        pass
    lic = ((r.get("license") or {}).get("spdx_id")) or ""
    if lic in PERMISSIVE:
        score += 20
        reasons.append(f"{lic} licence (code can be copied)")
    else:
        reasons.append(f"licence {lic or 'unknown'}: only ideas, no code")
    want = _words(need)
    if want:
        have = _words(" ".join([r.get("full_name", ""), r.get("description") or "", " ".join(r.get("topics") or [])]))
        fit = len(want & have) / len(want)
        score += 20 * fit
        reasons.append(f"fits {round(fit * 100)}%")
    if r.get("archived"):
        score -= 30
        reasons.append("archived")
    return round(max(0.0, min(100.0, score)), 1), reasons


class Scout:
    def __init__(self, token: str = "", get: Get = get, own: str = "", now: Callable[[], float] = time.time):
        self._get, self.own, self._now = get, own.lower(), now
        self._headers = {"Accept": "application/vnd.github+json", "User-Agent": "rsi-scout",
                         **({"Authorization": f"Bearer {token}"} if token else {})}

    def _json(self, url: str):
        status, body = self._get(url, self._headers)
        if status != 200:
            raise OSError(f"GitHub answered {status} for {url.split('?')[0]}")
        return json.loads(body)

    def search(self, queries: list[str], seen: dict) -> list[dict]:
        """Projects for each query (recently worked on, and new ones), best first, skipping our own and seen ones."""
        now = self._now()
        recent = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%d")
        new = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=NEW_DAYS)).strftime("%Y-%m-%d")
        found: dict[str, dict] = {}
        for q in queries:
            for extra in (f"pushed:>{recent}", f"created:>{new}"):
                try:
                    items = self._json(f"{API}/search/repositories?q={quote(q + ' ' + extra)}&sort=stars&per_page=10")
                except (OSError, ValueError):
                    continue
                for r in items.get("items", []):
                    name = str(r.get("full_name", ""))
                    if not name or name.lower().startswith(self.own.split("/")[0] + "/") or r.get("fork"):
                        continue
                    if seen.get(name) == r.get("pushed_at"):
                        continue
                    score, why = score_repo(r, q, now)
                    if name not in found or found[name]["score"] < score:
                        lic = ((r.get("license") or {}).get("spdx_id")) or ""
                        found[name] = {"repo": name, "score": score, "why": why, "license": lic,
                                       "copyable": lic in PERMISSIVE, "pushed": r.get("pushed_at"),
                                       "branch": r.get("default_branch") or "main",
                                       "description": (r.get("description") or "")[:300], "query": q}
        return sorted(found.values(), key=lambda f: -f["score"])

    def details(self, find: dict) -> dict:
        """The exact commit, the README (as untrusted text) and, for copyable projects, the licence text and file list."""
        repo = find["repo"]
        commit = self._json(f"{API}/repos/{repo}/commits/{quote(find['branch'])}")["sha"]
        out = {**find, "commit": commit, "readme": "", "files": [], "license_text": ""}
        try:
            r = self._json(f"{API}/repos/{repo}/readme")
            out["readme"] = base64.b64decode(r.get("content", "")).decode("utf-8", "replace")[:README_CHARS]
        except (OSError, ValueError):
            pass
        if find["copyable"]:
            lic = self._json(f"{API}/repos/{repo}/license")
            out["license_text"] = base64.b64decode(lic.get("content", "")).decode("utf-8", "replace")
            tree = self._json(f"{API}/repos/{repo}/git/trees/{commit}?recursive=1")
            out["files"] = [t["path"] for t in tree.get("tree", []) if t.get("type") == "blob"
                            and t.get("size", 0) <= FILE_CHARS][:400]
        return out

    def read(self, repo: str, commit: str, path: str) -> str:
        if ".." in path.split("/") or path.startswith("/"):
            raise OSError(f"refusing path {path!r}")
        status, body = self._get(f"{RAW}/{repo}/{commit}/{quote(path)}", {"User-Agent": "rsi-scout"})
        if status != 200:
            raise OSError(f"couldn't read {repo}/{path} ({status})")
        return body.decode("utf-8", "replace")[:FILE_CHARS]

    def owner_issues(self, repo: str) -> list[dict]:
        """Open issues labelled `rsi` written by the owner or a collaborator (anyone can file issues on a public repo,
        so nobody else's text becomes an instruction), oldest first: suggestions are built in the order they were sent."""
        try:
            items = self._json(f"{API}/repos/{repo}/issues?labels=rsi&state=open&sort=created&direction=asc&per_page=20")
        except (OSError, ValueError):
            return []
        return [{"number": i["number"], "title": i.get("title", ""), "body": (i.get("body") or "")[:4000]}
                for i in items if isinstance(i, dict) and "pull_request" not in i
                and i.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR")]
