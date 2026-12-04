"""InsanePrime's Tell Jarvis queue (priorities, pausing at checkpoints, resume after a restart, atomic state), the
two-pass plan gate before a task changes files, preview update checks (manifest and checksum validation, offline),
the release packager, the GitHub workflow's shape, the tools behind the yes/no gate, and the tab's panels."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from jarvis_books.assistant.insaneprime_tools import INSANEPRIME_DECLARATIONS
from jarvis_books.assistant.permissions import READ, SAFE, level_of
from jarvis_books.insaneprime import drafts, updates, work
from jarvis_books.insaneprime.workspace import InsanePrimeError, StudioHub

ROOT = Path(__file__).resolve().parent.parent
REVIEW = "## Missed\nnothing\n## Additions\nsmall: a test\n## Deferred\nnone\n## Final plan\n1. write the brief"


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def hub(tmp_path):
    return StudioHub(tmp_path / "jarvis", find=lambda a: None, default_parent=tmp_path / "games")


@pytest.fixture
def game(hub):
    return hub.create("Zombie Mall", "Survive the night in a shopping mall")


def restart(monkeypatch):
    monkeypatch.setattr(work, "SESSION", "a-later-run-of-jarvis")


# ---- the queue
def test_requests_are_kept_exactly_and_ranked_author_first_then_priority_then_order(game):
    a = work.enqueue(game, "jarvis_plan", "Jarvis's own idea: add fog")["item"]
    b = work.enqueue(game, "task", "Add a second floor", priority="normal")["item"]
    c = work.enqueue(game, "suggestion", "Maybe night time?", priority="high")["item"]
    d = work.enqueue(game, "message", "  Exact words, kept.  ", priority="do_first")["item"]
    q = work.queue(game)
    assert q["order"] == [d["id"], c["id"], b["id"], a["id"]]
    assert q["waiting"][0]["text"] == "Exact words, kept."
    assert b["needs_plan"] and not c["needs_plan"] and not d["needs_plan"]
    state = json.loads((game.root / "jarvis" / "state.json").read_text())
    assert state["schemaVersion"] == work.SCHEMA and state["sequence"] == 4
    assert [e["event"] for e in work.events(game)] == ["queued"] * 4


def test_bad_requests_are_refused(game):
    with pytest.raises(InsanePrimeError, match="kind"):
        work.enqueue(game, "order", "x")
    with pytest.raises(InsanePrimeError, match="priority"):
        work.enqueue(game, "task", "x", priority="urgent!!")
    with pytest.raises(InsanePrimeError, match="empty"):
        work.enqueue(game, "task", "   ")


def test_a_new_request_pauses_the_work_at_its_checkpoint_and_the_paused_work_comes_back_after(game):
    first = work.enqueue(game, "suggestion", "Rename the mall")["item"]
    work.start(game)
    work.checkpoint(game, first["id"], goal="rename", steps=["read brief", "write brief"], next_step=1,
                    done_step="read brief", touched=["design/brief.md"], tool_action="insaneprime_read brief")
    new = work.enqueue(game, "message", "Quick: what's the player's name?")
    assert new["paused"] == first["id"] and new["position"] == 1
    q = work.queue(game)
    assert q["active"] is None and q["order"] == [new["item"]["id"], first["id"]]
    with pytest.raises(InsanePrimeError, match="nothing is being worked on"):
        work.pause(game)
    work.start(game)
    assert work.queue(game)["active"]["id"] == new["item"]["id"]
    done = work.finish(game, new["item"]["id"], "completed", "answered: Sam")
    assert done["next_item"]["id"] == first["id"] and "resume" in done["next"]
    back = work.start(game, first["id"])
    cp = back["item"]["checkpoint"]
    assert cp["completed"] == ["read brief"] and cp["next_step"] == 1 and cp["touched"] == ["design/brief.md"]
    assert "step 2" in back["next"]


def test_jarvis_own_ideas_never_pause_the_authors_work_and_lower_priority_waits(game):
    task = work.enqueue(game, "suggestion", "Darker lighting", priority="do_first")["item"]
    work.start(game)
    assert work.enqueue(game, "jarvis_plan", "Jarvis: tidy scripts")["paused"] is None
    assert work.enqueue(game, "message", "a normal note")["paused"] is None
    assert work.queue(game)["active"]["id"] == task["id"]


def test_only_one_item_is_worked_on_at_a_time(game):
    work.enqueue(game, "suggestion", "one")
    two = work.enqueue(game, "suggestion", "two")["item"]
    work.start(game)
    with pytest.raises(InsanePrimeError, match="pause or finish it first"):
        work.start(game, two["id"])


def test_work_going_when_jarvis_closed_needs_resume_and_waits_for_the_author(game, monkeypatch):
    it = work.enqueue(game, "suggestion", "Add rain")["item"]
    work.start(game)
    work.checkpoint(game, it["id"], steps=["a", "b"], next_step=1, done_step="a")
    restart(monkeypatch)
    q = work.queue(game)
    assert q["active"] is None and q["needs_resume"][0]["id"] == it["id"]
    assert q["order"] == []  # it isn't picked up by itself
    assert any(e["event"] == "needs_resume" for e in work.events(game))
    back = work.start(game, it["id"])
    assert back["item"]["status"] == "active" and back["item"]["checkpoint"]["completed"] == ["a"]


def test_a_question_waits_for_the_author_and_cancel_keeps_a_note(game):
    it = work.enqueue(game, "suggestion", "New hero")["item"]
    work.start(game)
    work.checkpoint(game, question="Should the hero be a guard or a shopper?")
    q = work.queue(game)
    assert q["needs_user"][0]["id"] == it["id"] and q["active"] is None
    other = work.enqueue(game, "suggestion", "Other work")["item"]
    work.start(game, other["id"])
    work.checkpoint(game, it["id"], note="still waiting for the author")
    q = work.queue(game)
    assert q["active"]["id"] == other["id"] and q["needs_user"][0]["id"] == it["id"]
    assert q["needs_user"][0]["checkpoint"]["question"].startswith("Should the hero")
    work.pause(game)
    back = work.start(game, it["id"])
    assert back["item"]["status"] == "active" and back["item"]["checkpoint"]["question"] is None
    out = work.finish(game, it["id"], "cancelled", "the author changed their mind; nothing was written")
    assert out["item"]["status"] == "cancelled" and out["item"]["result"].startswith("the author")
    with pytest.raises(InsanePrimeError, match="already cancelled"):
        work.finish(game, it["id"], "failed", "x")


def test_checkpoints_refuse_paths_outside_the_game(game):
    work.enqueue(game, "suggestion", "x")
    work.start(game)
    with pytest.raises(InsanePrimeError):
        work.checkpoint(game, touched=["../../Windows/system.ini"])


def test_state_is_written_atomically_and_a_broken_or_newer_state_explains_recovery(game, monkeypatch):
    work.enqueue(game, "task", "x")
    folder = game.root / "jarvis"
    assert not list(folder.glob("*.tmp"))
    real = work.os.replace

    def crash(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(work.os, "replace", crash)
    with pytest.raises(OSError):
        work.enqueue(game, "task", "y")
    monkeypatch.setattr(work.os, "replace", real)
    assert len(work.queue(game)["waiting"]) == 1  # the old state is intact
    (folder / "state.json").write_text("{not json")
    with pytest.raises(InsanePrimeError, match="version history"):
        work.queue(game)
    (folder / "state.json").write_text(json.dumps({"schemaVersion": 99, "items": []}))
    with pytest.raises(InsanePrimeError, match="schema version 99"):
        work.queue(game)


def test_a_jarvis_folder_linked_outside_the_game_is_refused(game, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    try:
        (game.root / "jarvis").rmdir()
        (game.root / "jarvis").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account can't make symlinks")
    with pytest.raises(InsanePrimeError, match="outside"):
        work.enqueue(game, "task", "x")
    assert not list(outside.iterdir())


# ---- the two-pass plan gate
def spec(tmp_path) -> Path:
    f = tmp_path / "INSANEPRIME_IDE_SPEC.md"
    f.write_bytes(b"# spec\nsection 7\n")
    return f


def test_a_task_cannot_change_files_until_its_plan_and_second_review_are_saved(game, tmp_path):
    it = work.enqueue(game, "task", "Write the story", priority="high")["item"]
    out = work.start(game)
    assert "insaneprime_work_plan" in out["next"]
    with pytest.raises(InsanePrimeError, match="hasn't saved its plan"):
        drafts.propose(game, "design/story.md", "# Story\nA mall at night.\n")
    with pytest.raises(InsanePrimeError, match="first-pass plan"):
        work.save_review(game, it["id"], REVIEW, ["design/brief.md"])
    doc = spec(tmp_path)
    p = work.save_plan(game, it["id"], "1. write the story", ["design/brief.md", str(doc)])
    assert p["phase"] == "reviewing"
    with pytest.raises(InsanePrimeError, match="second-pass review"):
        drafts.propose(game, "design/story.md", "# Story\n")
    with pytest.raises(InsanePrimeError, match="## Deferred"):
        work.save_review(game, it["id"], "## Missed\n## Additions\n## Final plan\n", ["design/brief.md", str(doc)])
    with pytest.raises(InsanePrimeError, match="reread these documents"):
        work.save_review(game, it["id"], REVIEW, ["design/brief.md"])
    doc.write_bytes(b"# spec\nsection 7, edited\n")
    r = work.save_review(game, it["id"], REVIEW, ["design/brief.md", str(doc)],
                         suggestions=["Add a minimap later"], deferred=["voice acting: needs a budget"])
    assert r["phase"] == "ready" and r["docs_changed_since_plan"] == [str(doc.resolve())]
    d = drafts.propose(game, "design/story.md", "# Story\nA mall at night.\n")
    assert drafts.load(game, d["draft"])["work_item"] == it["id"]
    folder = game.root / "jarvis" / "plans" / it["id"]
    assert sorted(f.name for f in folder.iterdir()) == ["plan.md", "request.md", "review.md", "status.json"]
    assert "Write the story" in (folder / "request.md").read_text() and "high" in (folder / "request.md").read_text()
    plan_md = (folder / "plan.md").read_text()
    assert "design/brief.md" in plan_md and hashlib.sha256(b"# spec\nsection 7\n").hexdigest()[:16] in plan_md
    status = json.loads((folder / "status.json").read_text())
    assert status["phase"] == "building" and status["workItemId"] == it["id"]
    assert any("voice acting" in x for x in status["deferred"])
    suggestion = work.queue(game)["waiting"][-1]
    assert suggestion["kind"] == "jarvis_plan" and suggestion["text"] == "Add a minimap later"
    done = work.finish(game, it["id"], "completed", "design/story.md saved after the author's yes")
    assert json.loads((folder / "status.json").read_text())["phase"] == "complete"
    assert done["item"]["phase"] == "complete"


def test_a_task_without_a_review_cannot_be_completed_and_a_new_plan_needs_a_new_review(game, tmp_path):
    it = work.enqueue(game, "task", "Add a quest")["item"]
    work.start(game)
    with pytest.raises(InsanePrimeError, match="no saved plan"):
        work.finish(game, it["id"], "completed", "done")
    docs = ["design/brief.md"]
    work.save_plan(game, it["id"], "plan v1", docs)
    work.save_review(game, it["id"], REVIEW, docs)
    work.save_plan(game, it["id"], "plan v2", docs)
    folder = game.root / "jarvis" / "plans" / it["id"]
    assert not (folder / "review.md").exists() and list(folder.glob("review.superseded-*.md"))
    with pytest.raises(InsanePrimeError, match="second-pass review"):
        drafts.propose(game, "design/quests/q1.md", "# Quest\n")


def test_messages_and_suggestions_need_no_plan_and_plans_need_real_documents(game):
    msg = work.enqueue(game, "message", "hello")["item"]
    work.start(game)
    with pytest.raises(InsanePrimeError, match="only tasks need a plan"):
        work.save_plan(game, msg["id"], "x", ["design/brief.md"])
    assert drafts.propose(game, "design/story.md", "# Story\nhi\n")["draft"]
    work.finish(game, msg["id"], "completed", "said hello")
    work.enqueue(game, "task", "t")
    work.start(game)
    for docs, why in (([], "list the documents"), (["design/nope.md"], "no document"),
                      (["../../etc/passwd"], "outside")):
        with pytest.raises(InsanePrimeError, match=why):
            work.save_plan(game, "", "x", docs)


# ---- update checks
def manifest(commit: str, sha: str, **over) -> dict:
    m = {"schemaVersion": 1, "product": updates.PRODUCT, "channel": "preview", "version": f"1.0.0-preview+{commit[:12]}",
         "commit": commit, "builtAtUtc": "2026-11-29T16:17:00Z", "runtime": updates.device_runtime(),
         "package": "pkg.zip", "sha256": sha, "releaseTag": updates.TAG_PREFIX + commit[:12]}
    m.update(over)
    return m


class FakeGitHub:
    def __init__(self, commit="b" * 40, sha="c" * 64, sums=None, compare="ahead", man=None, page=None):
        tag = updates.TAG_PREFIX + commit[:12]
        dl = f"https://github.com/{updates.REPO}/releases/download/{tag}/"
        self.urls = []
        self.routes = {
            f"{updates.API}/repos/{updates.REPO}/releases?per_page=30": json.dumps([
                {"tag_name": "v0.9", "prerelease": False, "published_at": "2026-12-01T00:00:00Z"},
                {"tag_name": updates.TAG_PREFIX + "a" * 12, "prerelease": True, "draft": True,
                 "published_at": "2026-12-02T00:00:00Z"},
                {"tag_name": tag, "prerelease": True, "draft": False, "published_at": "2026-11-29T16:20:00Z",
                 "html_url": page or f"https://github.com/{updates.REPO}/releases/tag/{tag}",
                 "assets": [{"name": n, "browser_download_url": dl + n}
                            for n in ("pkg.zip", updates.SUMS, updates.MANIFEST)]}]),
            dl + updates.MANIFEST: json.dumps(man or manifest(commit, sha)),
            dl + updates.SUMS: sums if sums is not None else f"{sha}  pkg.zip\n",
        }
        self.compare = compare

    def __call__(self, url):
        self.urls.append(url)
        if "/compare/" in url:
            return 200, json.dumps({"status": self.compare}).encode(), url
        if url not in self.routes:
            return 404, b"", url
        final = url.replace("https://github.com/", "https://objects.githubusercontent.com/") if "download" in url else url
        return 200, self.routes[url].encode(), final


def test_the_newest_preview_is_checked_and_compared_with_whats_installed(tmp_path):
    gh = FakeGitHub()
    out = updates.check(tmp_path, "a" * 40, get=gh, clock=lambda: 0)
    assert out["ok"] and out["update_available"] and out["relation"] == "ahead"
    assert out["latest"]["tag"] == updates.TAG_PREFIX + "b" * 12 and out["latest"]["page"].startswith("https://github.com/")
    assert out["checked"] == "1970-01-01T00:00:00Z"
    assert not any(u.endswith("pkg.zip") for u in gh.urls)  # never downloads the package
    same = updates.check(tmp_path, "b" * 12, get=FakeGitHub())
    assert same["relation"] == "identical" and not same["update_available"]
    older = updates.check(tmp_path, "d" * 40, get=FakeGitHub(compare="behind"))
    assert older["relation"] == "behind" and not older["update_available"]


@pytest.mark.parametrize("gh, why", [
    (FakeGitHub(sums="0" * 64 + "  pkg.zip\n"), "doesn't match"),
    (FakeGitHub(man=manifest("b" * 40, "c" * 64, schemaVersion=2)), "schema 2"),
    (FakeGitHub(man=manifest("b" * 40, "c" * 64, releaseTag="insaneprime-other")), "release is"),
    (FakeGitHub(man=manifest("b" * 40, "c" * 64, product="Something else")), "not Jarvis"),
    (FakeGitHub(man=manifest("b" * 40, "c" * 64, package="other.zip")), "no package"),
    (FakeGitHub(page="https://evil.example/releases/x"), "refusing"),
])
def test_a_wrong_manifest_or_checksum_is_refused_and_the_last_good_check_is_kept(tmp_path, gh, why):
    good = updates.check(tmp_path, "a" * 40, get=FakeGitHub())
    out = updates.check(tmp_path, "a" * 40, get=gh)
    assert not out["ok"] and why in out["error"]
    assert out["last_check"]["latest"] == good["latest"]


def test_offline_shows_the_installed_version_and_a_redirect_off_github_is_refused(tmp_path):
    def offline(url):
        raise OSError("no network")
    out = updates.check(tmp_path, "a" * 40, get=offline)
    assert not out["ok"] and out["installed"] == "a" * 40 and out["last_check"] is None

    def bounce(url):
        return 200, b"[]", "https://evil.example/"
    assert "refusing" in updates.check(tmp_path, None, get=bounce)["error"]


def test_no_preview_yet_and_a_preview_for_another_computer(tmp_path):
    none = updates.check(tmp_path, "a" * 40, get=lambda u: (200, b"[]", u))
    assert none["ok"] and none["latest"] is None and "no InsanePrime preview" in none["note"]
    other = updates.check(tmp_path, "a" * 40, get=FakeGitHub(man=manifest("b" * 40, "c" * 64, runtime="mac-arm64")))
    assert other["ok"] and not other["update_available"] and "mac-arm64" in other["note"]


def test_the_hub_checks_with_the_installed_commit(tmp_path):
    hub = StudioHub(tmp_path / "j", find=lambda a: None, fetch=FakeGitHub(), installed=lambda: "a" * 40)
    assert hub.check_updates()["update_available"]


# ---- the release packager and the workflow
def make_repo(tmp_path, extra: dict = None) -> Path:
    repo = tmp_path / "repo"
    (repo / "jarvis_books").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.2.3"\n')
    (repo / "jarvis_books" / "__main__.py").write_text("print('jarvis')\n")
    for rel, text in (extra or {}).items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    (repo / "untracked-notes.txt").write_text("private")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_AUTHOR_DATE": "2026-11-29T12:00:00Z", "GIT_COMMITTER_DATE": "2026-11-29T12:00:00Z", "HOME": str(tmp_path)}
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, env=env)
    run("init", "-q")
    run("add", "pyproject.toml", "jarvis_books", *(extra or {}))
    run("commit", "-qm", "c")
    return repo


def package(repo: Path, out: Path, *more: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "package_release.py"), "--repo", str(repo),
                           "--out", str(out), "--built-at", "2026-11-29T16:17:00Z", *more],
                          capture_output=True, text=True)


def test_the_packager_makes_a_repeatable_checked_release_from_tracked_files_only(tmp_path):
    repo = make_repo(tmp_path)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    env_file = tmp_path / "github_env"
    r = package(repo, tmp_path / "out1", "--github-env", str(env_file), "--run-url", "https://github.com/x/y/runs/1")
    assert r.returncode == 0, r.stderr
    m = json.loads((tmp_path / "out1" / updates.MANIFEST).read_text())
    assert m["commit"] == commit and m["releaseTag"] == updates.TAG_PREFIX + commit[:12]
    assert m["version"] == f"1.2.3-preview+{commit[:12]}" and m["product"] == updates.PRODUCT
    zip_path = tmp_path / "out1" / m["package"]
    assert hashlib.sha256(zip_path.read_bytes()).hexdigest() == m["sha256"]
    assert (tmp_path / "out1" / updates.SUMS).read_text() == f"{m['sha256']}  {m['package']}\n"
    with zipfile.ZipFile(zip_path) as z:
        assert not any("untracked" in n for n in z.namelist())
    assert "runs/1" in (tmp_path / "out1" / "release-notes.md").read_text()
    assert f"TAG={m['releaseTag']}" in env_file.read_text() and f"ZIP_SHA256={m['sha256']}" in env_file.read_text()
    assert package(repo, tmp_path / "out2").returncode == 0
    assert json.loads((tmp_path / "out2" / updates.MANIFEST).read_text())["sha256"] == m["sha256"]
    release = {"tag_name": m["releaseTag"], "assets": [{"name": m["package"]}]}
    assert updates.validate_manifest(m, release, (tmp_path / "out1" / updates.SUMS).read_text()) == m


def test_the_packager_refuses_private_files(tmp_path):
    repo = make_repo(tmp_path, {"config/gemini.key": "secret"})
    r = package(repo, tmp_path / "out")
    assert r.returncode == 1 and "private-looking" in r.stderr and not list((tmp_path / "out").glob("*.zip"))
    for rel in ("config/gemini.key", "jarvis_books/__main__.py"):
        subprocess.run(["git", "-C", str(repo), "rm", "-q", rel], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "rm"],
                   check=True, capture_output=True)
    r = package(repo, tmp_path / "out")
    assert r.returncode == 1 and "wouldn't start" in r.stderr and not list((tmp_path / "out").glob("*.zip"))


def test_this_repository_packages_without_private_files(tmp_path):
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    r = package(ROOT, tmp_path / "out")
    assert r.returncode == 0, r.stderr


def test_the_workflow_tests_every_change_and_publishes_only_scheduled_runs_on_main():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "insaneprime-updates.yml").read_text())
    on = wf[True] if True in wf else wf["on"]  # YAML 1.1 reads the key `on` as True
    assert on["schedule"] == [{"cron": "17 */4 * * *"}] and "workflow_dispatch" in on
    assert on["push"]["branches"] == ["main"] and on["pull_request"]["branches"] == ["main"]
    assert wf["permissions"] == {"contents": "read"}
    assert wf["concurrency"]["cancel-in-progress"] is False
    jobs = wf["jobs"]
    verify = jobs["verify"]
    assert verify["runs-on"] == "windows-latest" and "permissions" not in verify
    assert any("pytest" in s.get("run", "") for s in verify["steps"])
    pack, pub = jobs["package-preview"], jobs["publish-preview"]
    # the commit's own code (the packager imports the app) only runs where nothing can be written to the repository
    assert pack["permissions"] == {"contents": "read"} and "package_release.py" in json.dumps(pack["steps"])
    assert pub["permissions"] == {"contents": "write"}
    assert set(pub["needs"]) == {"already-released", "verify", "package-preview"}
    assert not any("checkout" in str(s.get("uses")) or "setup-python" in str(s.get("uses")) for s in pub["steps"])
    assert "package_release" not in json.dumps(pub["steps"]) and 'insaneprime-${COMMIT_SHA:0:12}' in json.dumps(pub)
    assert "refs/heads/main" in pub["if"] and "pull_request" not in pub["if"]
    assert "schedule" in pub["if"] and "workflow_dispatch" in pub["if"]
    script = "\n".join(s.get("run", "") for s in pub["steps"])
    assert "gh release view" in script and "--prerelease" in script and "sha256sum -c" in script
    assert "--clobber" not in script and "gh release delete" not in script and "edit" not in script
    for job in jobs.values():
        for step in job["steps"]:
            if "uses" in step:
                ref = step["uses"].split("@")[1]
                assert len(ref) == 40, f"{step['uses']} must be pinned to a full commit"
    for job in jobs.values():
        assert "secrets." not in json.dumps(job)


# ---- tools and the tab
def test_the_new_tools_are_declared_and_gated():
    names = {d["name"] for d in INSANEPRIME_DECLARATIONS}
    want = {"insaneprime_tell": SAFE, "insaneprime_queue": READ, "insaneprime_work": SAFE,
            "insaneprime_checkpoint": SAFE, "insaneprime_work_plan": SAFE, "insaneprime_work_review": SAFE,
            "insaneprime_check_updates": READ}
    for name, level in want.items():
        assert name in names and level_of(name) == level


def test_jarvis_runs_a_task_through_the_tools(game, hub, tmp_path):
    from jarvis_books.assistant.tools import ToolBox
    tb = ToolBox.__new__(ToolBox)
    tb.insaneprime = hub
    t = tb._t_insaneprime_tell("task", "Write the story", priority="do_first")
    assert t["item"]["priority_label"] == "do_first"
    assert tb._t_insaneprime_work("start")["item"]["id"] == t["item"]["id"]
    tb._t_insaneprime_work_plan("1. story", ["design/brief.md"])
    tb._t_insaneprime_work_review(REVIEW, ["design/brief.md"])
    tb._t_insaneprime_checkpoint(steps=["write", "show"], next_step=1, done_step="write")
    assert tb._t_insaneprime_propose_change("design/story.md", "# Story\n")["draft"]
    q = tb._t_insaneprime_queue()
    assert q["active"]["phase"] == "building" and q["recent"]
    assert tb._t_insaneprime_work("complete", result="story saved")["item"]["status"] == "completed"
    with pytest.raises(InsanePrimeError, match="action is"):
        tb._t_insaneprime_work("explode")


def test_the_tab_tells_jarvis_pauses_resumes_and_checks_updates(qapp, hub, game, monkeypatch):
    from jarvis_books.ui.insaneprime_tab import InsanePrimeTab
    hub.fetch = FakeGitHub()
    hub.installed = lambda: "a" * 40
    tab = InsanePrimeTab(hub, ask=lambda title, text: True)
    told = []
    tab.told.connect(told.append)

    def settle():
        for _ in range(200):
            qapp.processEvents()
            if not tab._busy:
                return
            __import__("time").sleep(0.02)
    settle()
    tab.load(str(game.root))
    settle()
    assert all(b.isEnabled() for b in tab.tell_buttons.values())
    tab.tell_text.setPlainText("Make it night time")
    assert tab.tell("suggestion")
    settle()
    assert told and "Make it night time" in told[0] and "already in the queue" in told[0]
    assert tab.queue_list.count() == 1 and tab.resume_btn.isEnabled() is False
    work.start(game)
    tab.priority.setCurrentIndex(2)
    assert tab.tell("message", "Stop and answer this first")
    settle()
    assert "paused" in told[-1] and tab.resume_btn.isEnabled()
    assert tab.queue_list.count() == 2
    tab.queue_list.setCurrentRow(1)
    assert tab.resume_work()
    settle()
    assert "Make it night time" in tab.working.text() and tab.pause_btn.isEnabled()
    assert "pressed Resume" in told[-1] and "Carry on" in told[-1]
    assert tab.pause_work()
    settle()
    tab.queue_list.setCurrentRow(0)
    assert tab.cancel_work()
    settle()
    assert tab.check_updates()
    settle()
    assert "A newer preview is ready" in tab.update_view.text() and tab.release_btn.isEnabled()
    opened = []
    monkeypatch.setattr("jarvis_books.ui.insaneprime_tab.QDesktopServices.openUrl", lambda url: opened.append(url) or True)
    assert tab.open_release() and opened[0].toString().startswith("https://github.com/")
    tab.shutdown()


def test_the_tab_shows_needs_resume_after_a_restart(qapp, hub, game, monkeypatch):
    from jarvis_books.ui.insaneprime_tab import InsanePrimeTab
    work.enqueue(game, "suggestion", "Add rain")
    work.start(game)
    restart(monkeypatch)
    tab = InsanePrimeTab(hub, ask=lambda t, x: True)
    tab.load(str(game.root))
    for _ in range(200):
        qapp.processEvents()
        if not tab._busy:
            break
        __import__("time").sleep(0.02)
    assert "needs resume" in tab.queue_list.item(0).text() and tab.resume_btn.isEnabled()
    tab.shutdown()


def test_a_save_waits_out_a_file_windows_has_open(game, monkeypatch):
    import jarvis_books.insaneprime.workspace as ws
    real, refused = os.replace, []

    def busy(src, dst):
        if len(refused) < 3:
            refused.append(dst)
            raise PermissionError(5, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(ws.os, "replace", busy)
    work.enqueue(game, "task", "Write the story outline")
    assert len(refused) == 3 and work.queue(game)["waiting"][0]["title"]
    assert not list((game.root / "jarvis").glob("*.tmp"))


def test_a_save_gives_up_cleanly_when_the_file_stays_locked(tmp_path, monkeypatch):
    import jarvis_books.insaneprime.workspace as ws

    def locked(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(ws.os, "replace", locked)
    tmp = tmp_path / "x.tmp"
    tmp.write_text("new")
    with pytest.raises(PermissionError):
        ws.replace_file(tmp, tmp_path / "x.json", tries=3, wait=0)
    assert not tmp.exists()


def test_a_self_upgrade_copy_has_the_files_the_release_tests_read(tmp_path):
    from jarvis_books.upgrade import COPY_ITEMS, EDITABLE_DIRS
    for rel in (".github/workflows/insaneprime-updates.yml", "scripts/package_release.py"):
        assert rel.split("/")[0] in COPY_ITEMS and (ROOT / rel).is_file()
        assert not rel.startswith(EDITABLE_DIRS)
