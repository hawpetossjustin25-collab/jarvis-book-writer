"""Suggestions for Jarvis Book Writer itself. What the author asks Jarvis to suggest (tool rsi_suggest) becomes work
for the self-improver (RSI) on GitHub: each suggestion is filed as an issue labelled `rsi` in Jarvis's repository,
signed in as the author (the RSI only takes `rsi` issues written by the repository's owner), and the self-improver
builds it, runs the full suite and ships it as an update. Its commit says "Fixes #N", so GitHub closes the issue.

Suggestions are kept in %LOCALAPPDATA%\\JarvisBooks\\suggestions.json first, so one made while offline or signed out
is sent on the next sync. Each issue carries a hidden marker with the suggestion's id: a sync that sent it but
crashed before saving finds it again instead of filing it twice. The GitHub sign-in is Git Credential Manager's (the
same one `git` uses); Jarvis never stores the token. Same design as InsanePrime's Suggestions tab."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.insaneprime import updates
from jarvis_books.insaneprime.workspace import InsanePrimeError, replace_file

REPO = updates.REPO
API = updates.API
LABEL = "rsi"
FILE = "suggestions.json"
MAX_CHARS = 4000  # the RSI reads at most this much of an issue
TITLE_CHARS = 80
TIMEOUT_S = 20
SIGN_IN_TIMEOUT_S = 600
MARK = "jarvis-suggestion:"
MARK_RE = re.compile(r"<!-- jarvis-suggestion:([0-9a-f]{12}) -->")

UNSENT, SENT, DONE, CLOSED, WITHDRAWN = "unsent", "sent", "done", "closed", "withdrawn"
STATE_WORDS = {UNSENT: "Waiting to send", SENT: "Sent: waiting for the self-improver", DONE: "Built and shipped",
               CLOSED: "Closed without a change", WITHDRAWN: "Being taken back"}
NO_GIT = ("Sending suggestions needs Git for Windows, which brings the GitHub sign-in (Git Credential Manager). "
          "Install it from https://git-scm.com/download/win, then click Sign in to GitHub.")

Http = Callable[[str, str, Optional[dict], dict], tuple[int, object]]  # method, url, json body, headers
_lock = threading.Lock()
_sync_locks: dict[str, threading.Lock] = {}  # one per list file: the tab and Jarvis's control calls share it


_logins: dict[str, str] = {}  # token -> the GitHub username GCM gave it, so a dead login is forgotten by name


class SignedOut(OSError):
    """GitHub refused the saved login: expired or revoked (dead), or an account without access to the repo."""

    def __init__(self, why: str, dead: bool = True):
        super().__init__(why)
        self.dead = dead


def _sync_lock(path: Path) -> threading.Lock:
    with _lock:
        return _sync_locks.setdefault(str(path.resolve()), threading.Lock())


def http(method: str, url: str, body: Optional[dict], headers: dict) -> tuple[int, object]:
    import requests
    resp = requests.request(method, url, json=body, headers=headers, timeout=TIMEOUT_S)
    try:
        return resp.status_code, resp.json() if resp.content else {}
    except ValueError:
        return resp.status_code, {}


def git_token(interactive: bool = False, run: Callable = subprocess.run) -> Optional[str]:
    """Justin's GitHub token from Git Credential Manager. Not interactive (the background sync) never opens a window;
    interactive opens GCM's sign-in and keeps the token GCM gets."""
    if os.environ.get("JARVIS_GITHUB_TOKEN"):
        return os.environ["JARVIS_GITHUB_TOKEN"]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "always" if interactive else "never"}
    ask = "protocol=https\nhost=github.com\n\n"
    try:
        out = run(["git", "credential", "fill"], input=ask, capture_output=True, text=True, env=env,
                  timeout=SIGN_IN_TIMEOUT_S if interactive else 30)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    fields = dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)
    token = fields.get("password", "").strip()
    if token and fields.get("username"):
        with _lock:
            _logins[token] = fields["username"].strip()
    if token and interactive:
        try:  # tell GCM the sign-in worked so it keeps it for the background syncs
            run(["git", "credential", "approve"], input=out.stdout + "\n", capture_output=True, text=True, env=env,
                timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
    return token or None


def forget_token(token: str, run: Callable = subprocess.run) -> None:
    """Tell GCM a saved login no longer works, so the next Sign in to GitHub asks GitHub again."""
    with _lock:
        user = _logins.pop(token, None) if token else None
    if not user or token == os.environ.get("JARVIS_GITHUB_TOKEN"):
        return  # without the username GCM could erase a different account's login
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        run(["git", "credential", "reject"], input=f"protocol=https\nhost=github.com\nusername={user}\npassword={token}\n\n",
            capture_output=True, text=True, env=env, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


class SuggestionBox:
    def __init__(self, home: Path, repo: str = REPO, http: Optional[Http] = None,
                 token: Optional[Callable[..., Optional[str]]] = None, now: Callable[[], float] = time.time,
                 commit: Optional[Callable[[], Optional[str]]] = None,
                 forget: Optional[Callable[[str], None]] = None):
        self.path = Path(home) / FILE
        self.repo = repo
        self._http = http
        self._token = token
        self.now = now
        self.commit = commit or (lambda: None)
        self._forget = forget
        self._denied: Optional[str] = None  # a login GitHub refused (403): the next sign-in drops it first
        self._sync = _sync_lock(self.path)

    # ---- the local list
    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data.get("suggestions") if isinstance(data, dict) else None
        return [i for i in items or [] if isinstance(i, dict) and isinstance(i.get("id"), str)
                and isinstance(i.get("text"), str) and i.get("state") in STATE_WORDS]

    def _save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{FILE}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps({"schemaVersion": 1, "suggestions": items}, indent=2) + "\n", encoding="utf-8")
        replace_file(tmp, self.path)

    def _update(self, sid: str, **changes) -> None:
        with _lock:
            items = self._load()
            for i in items:
                if i["id"] == sid:
                    i.update(changes)
            self._save(items)

    def items(self) -> list[dict]:
        """Newest first, each with `words`: its state in plain words."""
        with _lock:
            items = self._load()
        return [{**i, "words": STATE_WORDS[i["state"]]} for i in reversed(items)]

    def add(self, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            raise InsanePrimeError("Write the suggestion first.")
        if len(text) > MAX_CHARS:
            raise InsanePrimeError(f"That's {len(text)} characters; a suggestion can be up to {MAX_CHARS}. "
                                   "Split it into a few.")
        item = {"id": uuid.uuid4().hex[:12], "text": text, "created": int(self.now()), "state": UNSENT,
                "issue": None, "url": None, "error": ""}
        with _lock:
            items = self._load()
            items.append(item)
            self._save(items)
        return {**item, "words": STATE_WORDS[UNSENT]}

    def remove(self, sid: str) -> dict:
        """Take back a suggestion that hasn't been sent yet. One whose send may have reached GitHub (the answer was
        lost) is marked to be taken back, and the next sync closes its issue if GitHub has it."""
        if not self._sync.acquire(blocking=False):
            raise InsanePrimeError("The suggestions are being sent right now. Try again in a moment.")
        try:
            with _lock:
                items = self._load()
                hit = next((i for i in items if i["id"] == sid), None)
                if hit is None:
                    raise InsanePrimeError("That suggestion isn't on the list.")
                if hit["state"] not in (UNSENT, WITHDRAWN):
                    raise InsanePrimeError("It was already sent to the self-improver, so it can't be taken back "
                                           "here.")
                if hit.get("tried"):
                    hit["state"] = WITHDRAWN
                    self._save(items)
                    return {"ok": True, "removed": sid, "pending": True}
                self._save([i for i in items if i["id"] != sid])
        finally:
            self._sync.release()
        return {"ok": True, "removed": sid, "pending": False}

    def _drop(self, sid: str) -> None:
        with _lock:
            self._save([i for i in self._load() if i["id"] != sid])

    # ---- GitHub
    def _call(self, method: str, path: str, token: str, body: Optional[dict] = None) -> tuple[int, object]:
        send = self._http or http
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "JarvisBookWriter"}
        try:
            return send(method, f"{API}/repos/{self.repo}{path}", body, headers)
        except Exception as exc:  # no internet, DNS, timeouts: the suggestion waits for the next sync
            raise OSError(f"couldn't reach GitHub ({exc.__class__.__name__})") from exc

    def _ensure_label(self, token: str) -> None:
        status, body = self._call("GET", f"/labels/{LABEL}", token)
        if status == 404:
            status, body = self._call("POST", "/labels", token, {"name": LABEL, "color": "5319e7",
                                                                 "description": "Work for the self-improver (RSI)"})
            if status not in (201, 422):  # 422: someone made it meanwhile
                raise _error("make the rsi label", status, body)
        elif status != 200:
            raise _error("read the rsi label", status, body)

    def _filed(self, token: str) -> dict[str, dict]:
        """Issues this program filed already, by suggestion id (from the hidden marker)."""
        status, body = self._call("GET", f"/issues?labels={LABEL}&state=all&per_page=100", token)
        if status != 200 or not isinstance(body, list):
            raise _error("list the suggestions on GitHub", status, body)
        out = {}
        for issue in body:
            m = MARK_RE.search((issue.get("body") or "") if isinstance(issue, dict) else "")
            if m and "pull_request" not in issue:
                out[m.group(1)] = issue
        return out

    def _body(self, item: dict) -> str:
        commit = self.commit()
        made = f" (installed version {commit[:12]})" if commit else ""
        return (f"{item['text']}\n\n---\nSent to Jarvis Book Writer's self-improver by Jarvis{made}.\n"
                f"<!-- {MARK}{item['id']} -->")

    def sync(self, interactive: bool = False, cancel: Optional[threading.Event] = None) -> dict:
        """Send what's waiting and read back what the self-improver did. Never raises for GitHub or network
        trouble: the reason is kept on the suggestions and returned."""
        if not self._sync.acquire(blocking=False):
            return {"ok": False, "busy": True, "why": "A sync is already running."}
        try:
            return self._sync_now(interactive, cancel)
        finally:
            self._sync.release()

    def _sync_now(self, interactive: bool, cancel: Optional[threading.Event] = None) -> dict:
        get = self._token or git_token
        if interactive and self._denied:  # signing in again must not hand back the account GitHub just refused
            (self._forget or forget_token)(self._denied)
            self._denied = None
        token = get(interactive)
        items = self.items()
        if cancel is not None and cancel.is_set():  # cancelled while the browser sign-in was open: send nothing
            return {"ok": False, "cancelled": True, "why": "The sign-in was cancelled.", "sent": 0, "items": items}
        if not token:
            why = NO_GIT if self._token is None and shutil.which("git") is None else \
                "Not signed in to GitHub yet. Click Sign in to GitHub."
            for i in items:
                if i["state"] == UNSENT:
                    self._update(i["id"], error=why)
            return {"ok": False, "signed_in": False, "why": why, "sent": 0, "items": self.items()}
        sent = finished = 0
        try:
            if any(i["state"] == UNSENT for i in items):
                self._ensure_label(token)
            filed = self._filed(token) if items else {}
            for item in reversed(items):  # oldest first, so GitHub's order matches the author's
                issue = filed.get(item["id"])
                if item["state"] == WITHDRAWN:
                    if issue is not None and issue.get("state") != "closed":
                        status, body = self._call("PATCH", f"/issues/{int(issue['number'])}", token,
                                                  {"state": "closed", "state_reason": "not_planned"})
                        if status != 200:
                            raise _error("take back the suggestion", status, body)
                    self._drop(item["id"])
                    continue
                if item["state"] == UNSENT and issue is None:
                    title = item["text"].splitlines()[0].strip()
                    title = title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 3].rstrip() + "..."
                    self._update(item["id"], tried=True)  # from here GitHub may have it, even if the answer is lost
                    status, body = self._call("POST", "/issues", token, {"title": f"Suggestion: {title}",
                                                                         "body": self._body(item), "labels": [LABEL]})
                    if status != 201 or not isinstance(body, dict):
                        raise _error("send the suggestion", status, body)
                    issue = body
                    sent += 1
                elif issue is None and item.get("issue"):
                    status, body = self._call("GET", f"/issues/{int(item['issue'])}", token)
                    issue = body if status == 200 and isinstance(body, dict) else None
                if issue is None:
                    continue
                state = _state(issue)
                if state in (DONE, CLOSED) and item["state"] not in (DONE, CLOSED):
                    finished += 1
                self._update(item["id"], state=state, issue=issue.get("number"), url=issue.get("html_url"),
                             error="")
        except OSError as exc:
            signed_in = not isinstance(exc, SignedOut)
            if not signed_in and exc.dead:
                (self._forget or forget_token)(token)
            elif not signed_in:
                self._denied = token
            for i in self.items():
                if i["state"] == UNSENT:
                    self._update(i["id"], error=str(exc))
            return {"ok": False, "signed_in": signed_in, "why": str(exc), "sent": sent, "items": self.items()}
        return {"ok": True, "signed_in": True, "sent": sent, "finished": finished, "items": self.items()}


def _state(issue: dict) -> str:
    if issue.get("state") != "closed":
        return SENT
    return DONE if issue.get("state_reason") in (None, "completed") else CLOSED


def _error(what: str, status: int, body: object) -> OSError:
    # Only 401 means the login is dead; a 403 is also how GitHub says "rate limited" or "no access to this repo".
    why = _why(what, status, body)
    if status == 401:
        return SignedOut(why)
    if status == 403 and "rate limit" not in why.lower():  # an account without access: offer a different sign-in
        return SignedOut(why, dead=False)
    return OSError(why)


def _why(what: str, status: int, body: object) -> str:
    msg = body.get("message", "") if isinstance(body, dict) else ""
    if status == 401:
        return f"GitHub refused to {what} ({status}): sign in to GitHub again. {msg}".strip()
    if status == 403 and "rate limit" in msg.lower():
        return f"GitHub refused to {what} (403) for a while (too many requests). It's tried again later. {msg}".strip()
    if status == 403:
        return f"GitHub refused to {what} (403): this GitHub account can't add issues to {REPO}. Sign in with the " \
               f"owner's account. {msg}".strip()
    return f"Couldn't {what}: GitHub answered {status}. {msg}".strip()
