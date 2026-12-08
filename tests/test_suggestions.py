"""The Suggestions tab: ideas go to the self-improver on GitHub as `rsi` issues, wait while offline or signed out, are
never filed twice, and show when they're built and shipped. Also the GCM sign-in and Jarvis's control calls."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time

import pytest

from jarvis_books import suggestions
from jarvis_books.suggestions import DONE, MAX_CHARS, SENT, UNSENT, SuggestionBox, git_token
from jarvis_books.insaneprime.workspace import InsanePrimeError

REPO = "me/jarvis-book-writer"
API = f"https://api.github.com/repos/{REPO}"


class FakeGitHub:
    """Just enough of GitHub's issues API, with the owner's token."""

    def __init__(self, token="tok", label=False):
        self.token = token
        self.label = label
        self.issues: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.down = False
        self.fail_post_after_create = False

    def __call__(self, method, url, body, headers):
        self.calls.append((method, url))
        if self.down:
            raise ConnectionError("no internet")
        assert url.startswith(API)
        if headers.get("Authorization") != f"Bearer {self.token}":
            return 401, {"message": "Bad credentials"}
        path = url[len(API):]
        if path == "/labels/rsi" and method == "GET":
            return (200, {"name": "rsi"}) if self.label else (404, {"message": "Not Found"})
        if path == "/labels" and method == "POST":
            self.label = True
            return 201, {"name": body["name"]}
        if path.startswith("/issues?") and method == "GET":
            assert "labels=rsi" in path and "state=all" in path
            return 200, [dict(i) for i in self.issues if "rsi" in i["labels"]]
        if path == "/issues" and method == "POST":
            n = len(self.issues) + 1
            issue = {"number": n, "title": body["title"], "body": body["body"], "labels": body["labels"],
                     "state": "open", "state_reason": None, "html_url": f"https://github.com/{REPO}/issues/{n}"}
            self.issues.append(issue)
            if self.fail_post_after_create:  # filed on GitHub, but the answer never arrived
                self.fail_post_after_create = False
                raise TimeoutError("read timed out")
            return 201, dict(issue)
        m = re.fullmatch(r"/issues/(\d+)", path)
        if m and method == "GET":
            return 200, dict(self.issues[int(m.group(1)) - 1])
        if m and method == "PATCH":
            self.issues[int(m.group(1)) - 1].update(body)
            return 200, dict(self.issues[int(m.group(1)) - 1])
        return 404, {"message": "Not Found"}

    def close(self, n, reason="completed"):
        self.issues[n - 1].update(state="closed", state_reason=reason)


@pytest.fixture
def gh():
    return FakeGitHub()


def box_for(tmp_path, gh, token="tok"):
    return SuggestionBox(tmp_path / "home", repo=REPO, http=gh, token=lambda interactive=False: token,
                         commit=lambda: "c" * 40)


def test_a_suggestion_becomes_an_rsi_issue_the_self_improver_will_take(tmp_path, gh):
    box = box_for(tmp_path, gh)
    box.add("Add a day and night cycle to the starter level\nwith a moon at night")
    r = box.sync()
    assert r["ok"] and r["sent"] == 1
    issue = gh.issues[0]
    assert issue["title"] == "Suggestion: Add a day and night cycle to the starter level"
    assert issue["labels"] == ["rsi"] and gh.label  # the label is made the first time
    assert "with a moon at night" in issue["body"] and "installed version cccccccccccc" in issue["body"]
    [item] = box.items()
    assert item["state"] == SENT and item["issue"] == 1 and item["url"].endswith("/issues/1")
    assert item["words"] == "Sent: waiting for the self-improver"
    assert json.loads((tmp_path / "home" / suggestions.FILE).read_text())["suggestions"][0]["issue"] == 1


def test_offline_or_signed_out_suggestions_wait_and_go_out_later(tmp_path, gh):
    box = box_for(tmp_path, gh, token=None)
    box.add("Make trees sway in the wind")
    r = box.sync()
    assert not r["ok"] and r["signed_in"] is False and "Sign in to GitHub" in r["why"]
    assert box.items()[0]["state"] == UNSENT and "Sign in" in box.items()[0]["error"]
    box = box_for(tmp_path, gh)
    gh.down = True
    r = box.sync()
    assert not r["ok"] and r["signed_in"] and "couldn't reach GitHub" in r["why"]
    assert box.items()[0]["state"] == UNSENT and gh.issues == []
    gh.down = False
    assert box.sync()["sent"] == 1
    assert box.items()[0]["state"] == SENT and box.items()[0]["error"] == ""


def test_a_send_whose_answer_was_lost_is_never_filed_twice(tmp_path, gh):
    box = box_for(tmp_path, gh)
    box.add("Add footstep sounds")
    gh.fail_post_after_create = True
    assert not box.sync()["ok"]
    assert len(gh.issues) == 1 and box.items()[0]["state"] == UNSENT
    r = box.sync()
    assert r["ok"] and r["sent"] == 0 and len(gh.issues) == 1  # found by its hidden marker
    assert box.items()[0]["issue"] == 1 and box.items()[0]["state"] == SENT


def test_shipped_and_closed_suggestions_show_what_happened(tmp_path, gh):
    box = box_for(tmp_path, gh)
    for text in ("first idea", "second idea", "third idea"):
        box.add(text)
    box.sync()
    assert [i["title"] for i in gh.issues] == ["Suggestion: first idea", "Suggestion: second idea",
                                                "Suggestion: third idea"]  # oldest first
    gh.close(1)
    gh.close(2, "not_planned")
    r = box.sync()
    assert r["ok"] and r["finished"] == 2
    words = {i["text"]: i["words"] for i in box.items()}
    assert words == {"first idea": "Built and shipped", "second idea": "Closed without a change",
                     "third idea": "Sent: waiting for the self-improver"}
    assert box.sync()["finished"] == 0  # counted once


def test_an_old_suggestion_beyond_the_listed_issues_is_read_by_number(tmp_path, gh):
    box = box_for(tmp_path, gh)
    box.add("an old one")
    box.sync()
    gh.issues[0]["labels"] = []  # someone took the label off: it isn't in the rsi list any more
    gh.close(1)
    box.sync()
    assert box.items()[0]["state"] == DONE and ("GET", f"{API}/issues/1") in gh.calls


def test_an_expired_sign_in_is_explained_and_nothing_is_lost(tmp_path, gh):
    forgotten = []
    box = SuggestionBox(tmp_path / "home", repo=REPO, http=gh, token=lambda interactive=False: "old",
                        forget=forgotten.append)
    box.add("Add a minimap")
    r = box.sync()
    assert not r["ok"] and "sign in to GitHub again" in r["why"]
    assert r["signed_in"] is False  # the tab shows Sign in to GitHub again
    assert forgotten == ["old"]  # so GCM asks GitHub for a fresh login instead of handing back the dead one
    assert box.items()[0]["state"] == UNSENT


def test_a_dead_login_is_dropped_from_gcm_but_an_environment_token_is_left_alone(monkeypatch):
    got = FakeGit(out="protocol=https\nhost=github.com\nusername=me\npassword=gho_dead\n")
    assert git_token(run=got) == "gho_dead"
    run = FakeGit()
    suggestions.forget_token("gho_dead", run=run)
    [(cmd, kw)] = run.calls
    assert cmd == ["git", "credential", "reject"] and "username=me\npassword=gho_dead" in kw["input"]
    assert kw["env"]["GCM_INTERACTIVE"] == "never"
    unknown = FakeGit()  # a token with no known username: GCM could match another account, so nothing is erased
    suggestions.forget_token("gho_who", run=unknown)
    assert unknown.calls == []
    monkeypatch.setenv("JARVIS_GITHUB_TOKEN", "env-token")
    run2 = FakeGit()
    suggestions.forget_token("env-token", run=run2)
    assert run2.calls == []


def test_a_403_from_github_keeps_the_login(tmp_path):
    forgotten = []

    def limited(method, url, body, headers):
        return 403, {"message": "API rate limit exceeded"}
    box = SuggestionBox(tmp_path / "home", repo=REPO, http=limited, token=lambda interactive=False: "tok",
                        forget=forgotten.append)
    box.add("Add birds")
    r = box.sync()
    assert not r["ok"] and r["signed_in"] and "too many requests" in r["why"] and forgotten == []
    assert box.items()[0]["state"] == UNSENT


def test_an_account_without_access_shows_sign_in_but_keeps_its_login(tmp_path):
    forgotten = []

    def denied(method, url, body, headers):
        return 403, {"message": "Resource not accessible by personal access token"}
    box = SuggestionBox(tmp_path / "home", repo=REPO, http=denied, token=lambda interactive=False: "tok",
                        forget=forgotten.append)
    box.add("Add birds")
    r = box.sync()
    assert not r["ok"] and not r["signed_in"] and "owner's account" in r["why"] and forgotten == []
    box.sync(interactive=True)  # Sign in: GCM must ask again instead of handing back the refused account
    assert forgotten == ["tok"]


def test_without_git_installed_the_tab_says_what_to_install(tmp_path, gh, monkeypatch):
    monkeypatch.setattr(suggestions.shutil, "which", lambda name: None)
    box = SuggestionBox(tmp_path / "home", repo=REPO, http=gh)
    box.add("Add fog")
    r = box.sync()
    assert not r["ok"] and not r["signed_in"] and "Git for Windows" in r["why"] and "git-scm.com" in r["why"]
    assert box.items()[0]["error"] == suggestions.NO_GIT


def test_taking_back_a_send_whose_answer_was_lost_closes_it_on_github(tmp_path, gh):
    box = box_for(tmp_path, gh)
    item = box.add("Add rain")
    gh.fail_post_after_create = True
    assert not box.sync()["ok"]
    assert len(gh.issues) == 1 and box.items()[0]["state"] == UNSENT
    r = box.remove(item["id"])
    assert r["pending"] and box.items()[0]["words"] == "Being taken back"
    assert box.sync()["ok"]
    assert gh.issues[0]["state"] == "closed" and gh.issues[0]["state_reason"] == "not_planned"
    assert box.items() == [] and len(gh.issues) == 1


def test_a_suggestion_cant_be_taken_back_while_it_is_being_sent(tmp_path, gh):
    box = box_for(tmp_path, gh)
    item = box.add("Add snow")
    with box._sync:
        with pytest.raises(InsanePrimeError, match="being sent right now"):
            box.remove(item["id"])
    assert box.remove(item["id"]) == {"ok": True, "removed": item["id"], "pending": False}


def test_the_tab_and_jarvis_share_one_sync_so_nothing_is_filed_twice(tmp_path, gh):
    tab, jarvis = box_for(tmp_path, gh), box_for(tmp_path, gh)
    assert tab._sync is jarvis._sync
    tab.add("one")
    slow = gh.__call__
    results = []

    def lagging(method, url, body, headers):
        if method == "POST" and url.endswith("/issues"):
            results.append(jarvis.sync())  # Jarvis sends while the tab's sync is mid-POST
        return slow(method, url, body, headers)
    tab._http = lagging
    assert tab.sync()["ok"]
    assert results and results[0].get("busy")
    assert [i["title"] for i in gh.issues] == ["Suggestion: one"]


def test_empty_long_and_taken_back_suggestions(tmp_path, gh):
    box = box_for(tmp_path, gh)
    with pytest.raises(InsanePrimeError, match="Write the suggestion"):
        box.add("   ")
    with pytest.raises(InsanePrimeError, match="up to"):
        box.add("x" * (MAX_CHARS + 1))
    a = box.add("keep me")
    b = box.add("take me back")
    assert box.remove(b["id"])["ok"]
    assert [i["text"] for i in box.items()] == ["keep me"]
    box.sync()
    with pytest.raises(InsanePrimeError, match="already sent"):
        box.remove(a["id"])
    with pytest.raises(InsanePrimeError, match="isn't on the list"):
        box.remove("nope")


def test_suggestions_added_while_a_sync_runs_are_all_kept(tmp_path, gh):
    box = box_for(tmp_path, gh)
    box.add("one")
    slow = gh.__call__

    def lagging(method, url, body, headers):
        if method == "POST" and url.endswith("/issues"):
            box.add("added mid-sync")
            time.sleep(0.05)
        return slow(method, url, body, headers)
    box._http = lagging
    errors = []
    threads = [threading.Thread(target=lambda: errors.append(box.sync())) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for r in errors if r.get("busy")) >= 1  # only one sync runs at a time
    assert sorted(i["text"] for i in box.items()) == ["added mid-sync", "one"]
    box._http = gh
    box.sync()
    assert sorted(i["title"] for i in gh.issues) == ["Suggestion: added mid-sync", "Suggestion: one"]
    assert not list((tmp_path / "home").glob("*.tmp"))


def test_a_damaged_list_file_starts_empty_instead_of_crashing(tmp_path, gh):
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / suggestions.FILE).write_text("{not json")
    box = box_for(tmp_path, gh)
    assert box.items() == []
    box.add("still works")
    assert [i["text"] for i in box.items()] == ["still works"]


# ---- the GitHub sign-in (Git Credential Manager)
class FakeGit:
    def __init__(self, out="protocol=https\nhost=github.com\nusername=me\npassword=gho_abc\n", code=0):
        self.out, self.code, self.calls = out, code, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, self.code, self.out if cmd[2] == "fill" else "", "")


def test_the_background_sync_never_opens_a_sign_in_window():
    run = FakeGit()
    assert git_token(run=run) == "gho_abc"
    [(cmd, kw)] = run.calls
    assert cmd == ["git", "credential", "fill"] and kw["env"]["GCM_INTERACTIVE"] == "never"
    assert kw["env"]["GIT_TERMINAL_PROMPT"] == "0" and "host=github.com" in kw["input"]


def test_signing_in_opens_gcm_and_keeps_the_login():
    run = FakeGit()
    assert git_token(interactive=True, run=run) == "gho_abc"
    assert run.calls[0][1]["env"]["GCM_INTERACTIVE"] == "always"
    assert run.calls[1][0] == ["git", "credential", "approve"] and "password=gho_abc" in run.calls[1][1]["input"]


def test_no_saved_login_or_no_git_means_not_signed_in():
    assert git_token(run=FakeGit(code=128, out="")) is None
    assert git_token(run=FakeGit(out="protocol=https\nhost=github.com\n")) is None

    def missing(cmd, **kw):
        raise FileNotFoundError("git")
    assert git_token(run=missing) is None


def test_a_token_in_the_environment_is_used_first(monkeypatch):
    monkeypatch.setenv("JARVIS_GITHUB_TOKEN", "env-token")
    assert git_token(run=FakeGit()) == "env-token"


# ---- Jarvis and the window


# ---- Jarvis's tools
@pytest.fixture
def tools(library, tmp_path, gh):
    from jarvis_books.assistant.permissions import PermissionGate
    from jarvis_books.assistant.tools import ToolBox
    from jarvis_books.jobs import JobManager
    t = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    t.suggestions = box_for(tmp_path, gh)
    return t


def test_jarvis_sends_a_suggestion_only_after_a_yes(tools, gh):
    from jarvis_books.assistant.permissions import OUTSIDE, READ, level_of
    assert level_of("rsi_suggest") == OUTSIDE and level_of("rsi_sign_in") == OUTSIDE
    assert level_of("rsi_suggestions") == READ
    r = tools.call("rsi_suggest", {"text": "Read my chapters back faster"})
    assert r["needs_approval"] and "Read my chapters back faster" in r["asking"] and not gh.issues
    done = tools.gate.answer(True, r["request_id"])["result"]
    assert done["ok"] and done["sent"] and done["suggestion"]["issue"] == 1
    assert done["suggestion"]["status"] == "Sent: waiting for the self-improver"
    assert gh.issues[0]["labels"] == ["rsi"]
    listed = tools.call("rsi_suggestions")
    assert [i["text"] for i in listed["suggestions"]] == ["Read my chapters back faster"]


def test_an_offline_suggestion_is_kept_for_later(tools, gh):
    gh.down = True
    r = tools.call("rsi_suggest", {"text": "Offline idea"})
    done = tools.gate.answer(True, r["request_id"])["result"]
    assert done["ok"] and not done["sent"] and "couldn't reach GitHub" in done["why"]
    gh.down = False
    assert tools.call("rsi_suggestions")["suggestions"][0]["state"] == "sent"


def test_suggestion_words_offer_the_suggestion_tools(tools):
    names = [d["name"] for d in tools.select("send a suggestion to your self-improver")]
    assert "rsi_suggest" in names


def test_signing_in_runs_in_the_background_not_on_the_window_thread(tools):
    r = tools.call("rsi_sign_in")
    started = tools.gate.answer(True, r["request_id"])["result"]
    assert started["started"] and started["job_id"]


def test_a_cancelled_sign_in_sends_nothing(tmp_path, gh):
    import threading
    cancel = threading.Event()

    def sign_in(interactive):
        cancel.set()  # the author cancelled while the browser was open
        return "tok"
    box = SuggestionBox(tmp_path / "home", repo=REPO, http=gh, token=sign_in)
    box.add("Make the caves brighter")
    out = box.sync(interactive=True, cancel=cancel)
    assert out["cancelled"] and out["sent"] == 0 and box.items()[0]["state"] == "unsent"


def test_tests_never_ask_the_real_git_credential_manager(tmp_path, gh, monkeypatch):
    asked = []
    monkeypatch.setattr(suggestions.subprocess, "run", lambda cmd, **kw: asked.append(cmd))
    box = SuggestionBox(tmp_path / "home", repo=REPO, http=gh)
    box.add("Add fog")
    assert not box.sync()["ok"] and asked == [] and gh.calls == []
