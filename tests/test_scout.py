"""Jarvis's GitHub scout: ranking projects, taking only the needed parts (licence-gated), deleting the download,
the parts catalog, the daily scan, and the tools behind the yes/no gate."""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from jarvis_books.assistant.permissions import CHANGE, READ, SAFE, SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.scout_tools import SCOUT_DECLARATIONS
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager
from jarvis_books.scout import GitHubScout, PartsCatalog, ScoutClock, ScoutError, score_repo
from jarvis_books.scout.scout import query_for

NOW = time.mktime(time.strptime("2026-11-29", "%Y-%m-%d"))
MIT = "MIT License\n\nCopyright (c) 2025 Ada\n\nPermission is hereby granted, free of charge...\n"
GIT = shutil.which("git")


def repo_info(repo, license="MIT", sha="abc123"):
    return {"repo": repo, "license": license, "description": "Fast EPUB tools", "topics": ["epub"], "sha": sha,
            "default_branch": "main", "stars": 900, "archived": False}


class FakeWeb:
    def __init__(self, results=None, license="MIT", source: Path | None = None):
        self.results, self.license, self.source = results or {}, license, source
        self.searches, self.downloads = [], []

    def github_search(self, query, limit=10):
        self.searches.append(query)
        if query == "broken":
            raise RuntimeError("rate limited")
        return {"query": query, "results": self.results.get(query, [])}

    def github_repo(self, repo):
        return repo_info(repo, self.license)

    def github_download(self, repo, folder, ref="", **kw):
        self.downloads.append((repo, ref))
        target = Path(folder) / repo.split("/")[1]
        shutil.copytree(self.source, target, ignore=shutil.ignore_patterns(".git"))
        return {"repo": repo, "folder": str(target), "bytes": 1}


@pytest.fixture
def project(tmp_path):
    """A real little project with a licence, code, a docs folder and a big binary."""
    src = tmp_path / "upstream"
    (src / "epubtools").mkdir(parents=True)
    (src / "LICENSE").write_text(MIT)
    (src / "epubtools" / "toc.py").write_text("def toc(chapters):\n    return [c.title for c in chapters]\n")
    (src / "epubtools" / "zipper.py").write_text("import zipfile\n")
    (src / "docs").mkdir()
    (src / "docs" / "guide.md").write_text("# guide\n")
    (src / "model.bin").write_bytes(b"\0" * (2 << 20))
    if GIT:
        g = lambda *a: subprocess.run(["git", *a], cwd=src, check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        g("add", ".")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first")
    return src


@pytest.fixture
def catalog(tmp_path):
    c = PartsCatalog(tmp_path / "home")
    yield c
    c.close()


def scout_for(catalog, web, library=None, git=None, project=None, needs=lambda: []):
    return GitHubScout(lambda: web, catalog, library, needs, git=git or "",
                       remote=lambda repo: project.as_uri() if project else "", clock=lambda: NOW)


# ---- ranking
def test_a_busy_permissive_project_ranks_above_an_archived_or_unlicensed_one():
    good = {"repo": "ada/epub-tools", "stars": 5000, "updated": "2026-11-01", "license": "MIT",
            "description": "EPUB table of contents tools", "topics": ["epub"]}
    gpl = {**good, "repo": "x/epub-gpl", "license": "GPL-3.0"}
    old = {**good, "repo": "x/epub-old", "archived": True, "updated": "2019-01-01"}
    s_good, why = score_repo(good, "make an epub table of contents", NOW)
    assert s_good > score_repo(gpl, "make an epub table of contents", NOW)[0] > score_repo(old, "x", NOW)[0]
    assert any("MIT" in r for r in why) and any("fits" in r for r in why)
    assert 0 <= score_repo({"repo": "a/b"}, "", NOW)[0] <= 100


def test_a_request_becomes_a_short_search():
    assert query_for("Jarvis, can you make an EPUB table of contents for me?") == "epub table contents"


# ---- finding
def test_scan_ranks_and_remembers_the_finds(catalog, library):
    web = FakeWeb({"epub": [
        {"repo": "a/epub", "stars": 10, "updated": "2026-11-01", "license": "MIT", "description": "epub"},
        {"repo": "b/epub", "stars": 9000, "updated": "2026-10-01", "license": "Apache-2.0", "description": "epub"}],
        "pdf": [{"repo": "b/epub", "stars": 9000, "updated": "2026-10-01", "license": "Apache-2.0"}]})
    s = scout_for(catalog, web, library, needs=lambda: ["pdf", "broken"])
    s.watch("epub")
    out = s.scan()
    assert out["searched"] == ["epub", "pdf", "broken"] and "rate limited" in out["errors"][0]
    best = s.best()
    assert [b["repo"] for b in best] == ["b/epub", "a/epub"] and best[0]["copyable"]
    assert catalog.candidate("b/epub")["need"] == "epub"  # its best score is kept
    assert catalog.candidate("a/epub")["status"] == "shown" and not s.due()
    s.skip("b/epub")
    assert [b["repo"] for b in s.best()] == ["a/epub"]
    with pytest.raises(ScoutError):
        scout_for(catalog, web).scan()  # nothing to look for


def test_a_topic_search_shows_its_own_projects_not_earlier_leaders(catalog, library):
    web = FakeWeb({"epub": [{"repo": f"big/epub{i}", "stars": 50000, "updated": "2026-11-01", "license": "MIT"}
                            for i in range(6)],
                   "voice": [{"repo": "v/voice", "stars": 3, "updated": "2025-01-01", "license": "MIT"}]})
    s = scout_for(catalog, web, library)
    s.scan("epub")
    out = s.scan("voice")
    assert [b["repo"] for b in out["best"]] == ["v/voice"]


def test_the_daily_alert_counts_every_new_copyable_find_not_just_the_top_five(catalog, library):
    web = FakeWeb({"epub": [{"repo": f"old/epub{i}", "stars": 50000, "updated": "2026-11-01", "license": "MIT"}
                            for i in range(5)]})
    s = scout_for(catalog, web, library)
    s.watch("epub")
    told = []
    clock = ScoutClock(s, lambda: True, told.append)
    clock.tick()
    web.results["epub"].append({"repo": "new/epub", "stars": 2, "updated": "2024-01-01", "license": "MIT"})
    library.set_meta("scout.last_scan", "0")
    clock.tick()
    assert len(told) == 2 and "new/epub" in told[1] and "old/epub0" not in told[1]


# ---- taking parts
@pytest.mark.skipif(not GIT, reason="git isn't installed")
def test_take_keeps_only_the_asked_files_and_the_licence_then_deletes_the_clone(catalog, project):
    s = scout_for(catalog, FakeWeb(), git=GIT, project=project)
    r = s.take("ada/epub-tools", ["epubtools/toc.py"], "epub toc", "builds a table of contents", ["epub"])
    assert r["files"] == ["LICENSE", "epubtools/toc.py"] and r["download_removed"] and r["license"] == "MIT"
    assert len(r["commit"]) == 40  # the exact commit it came from
    assert list((catalog.root / "tmp").iterdir()) == []
    stored = catalog.path("epub toc")
    assert (stored / "epubtools/toc.py").read_text().startswith("def toc") and not (stored / "model.bin").exists()
    assert catalog.search("table of contents")[0]["name"] == "epub toc"
    assert "def toc" in catalog.read("epub toc")["texts"]["epubtools/toc.py"]
    folder = s.take("ada/epub-tools", ["epubtools", "model.bin"], "epub all")
    assert folder["files"] == ["LICENSE", "epubtools/toc.py", "epubtools/zipper.py"]  # big binaries are left out


def test_without_git_the_zip_is_used_and_still_deleted(catalog, project):
    web = FakeWeb(source=project)
    r = scout_for(catalog, web).take("ada/epub-tools", ["docs/guide.md"], "guide")
    assert r["commit"] == "abc123" and web.downloads == [("ada/epub-tools", "abc123")]
    assert list((catalog.root / "tmp").iterdir()) == []


def test_copyleft_unsafe_and_missing_paths_take_nothing(catalog, project):
    with pytest.raises(ScoutError, match="licence"):
        scout_for(catalog, FakeWeb(license="GPL-3.0", source=project)).take("x/y", ["docs"], "p")
    s = scout_for(catalog, FakeWeb(source=project))
    for bad in (["../etc/passwd"], ["/etc"], ["C:/Windows"], [".git/config"], []):
        with pytest.raises(ScoutError):
            s.take("x/y", bad, "p")
    with pytest.raises(ScoutError, match="not in the project"):
        s.take("x/y", ["nope.py"], "p")
    assert catalog.parts() == [] and list((catalog.root / "tmp").iterdir()) == []
    (project / "LICENSE").unlink()
    with pytest.raises(ScoutError, match="no licence file"):
        s.take("x/y", ["docs"], "p")


def test_catalog_names_and_removal(catalog, project):
    s = scout_for(catalog, FakeWeb(source=project))
    s.take("x/y", ["docs"], "guide")
    with pytest.raises(ScoutError, match="already"):
        s.take("x/y", ["docs"], "guide")
    with pytest.raises(ValueError):
        catalog.add_part("../bad", "x/y", "", "MIT", "", [], project, [])
    assert catalog.stats()["parts"] == 1
    catalog.remove("guide")
    assert catalog.parts() == [] and not (catalog.store / "1").exists()


def test_a_number_like_name_is_never_mistaken_for_another_parts_id(catalog, project):
    s = scout_for(catalog, FakeWeb(source=project))
    s.take("x/y", ["docs"], "guide")
    s.take("x/y", ["epubtools/toc.py"], "02")
    catalog.remove("02")
    assert [p["name"] for p in catalog.parts()] == ["guide"]
    assert catalog.get(1)["name"] == "guide" and catalog.get("1")["name"] == "guide"


def test_closing_jarvis_during_a_copy_leaves_no_half_part(tmp_path, project, monkeypatch):
    from jarvis_books.scout import catalog as catalog_mod
    c = PartsCatalog(tmp_path / "home")
    real = catalog_mod.shutil.copyfile
    monkeypatch.setattr(catalog_mod.shutil, "copyfile", lambda a, b: (c.close(), real(a, b))[1])
    with pytest.raises(sqlite3.ProgrammingError):
        c.add_part("guide", "x/y", "abc", "MIT", "", [], project, ["LICENSE", "docs/guide.md"])
    monkeypatch.setattr(catalog_mod.shutil, "copyfile", real)
    again = PartsCatalog(tmp_path / "home")
    assert again.parts() == [] and list(again.store.iterdir()) == []
    p = again.add_part("guide", "x/y", "abc", "MIT", "", [], project, ["LICENSE", "docs/guide.md"])
    assert p["files"] == ["LICENSE", "docs/guide.md"] and (again.store / str(p["id"]) / "docs" / "guide.md").is_file()
    again.close()


def test_use_part_builds_an_upgrade_request_with_the_code_and_licence(catalog, project):
    s = scout_for(catalog, FakeWeb(source=project))
    s.take("ada/epub-tools", ["docs/guide.md"], "guide", "a guide")
    req = s.upgrade_request("guide", "Teach Jarvis the guide")
    assert req.startswith("Teach Jarvis the guide") and "# guide" in req and "MIT licence" in req
    assert "comment naming the project" in req and "ada/epub-tools" in req and "MIT License" in req


def test_a_big_part_is_built_a_few_whole_files_at_a_time(catalog, project):
    s = scout_for(catalog, FakeWeb(source=project))
    s.take("ada/epub-tools", ["epubtools"], "epub")
    with pytest.raises(ScoutError, match="name the files.*epubtools/toc.py"):
        s.upgrade_request("epub", "Add tables of contents", max_chars=120)
    req = s.upgrade_request("epub", "Add tables of contents", ["epubtools/toc.py"], max_chars=2000)
    assert "def toc(chapters)" in req and "import zipfile" not in req and "--- LICENSE ---" in req
    with pytest.raises(ScoutError, match="has no nope.py"):
        s.upgrade_request("epub", "x", ["nope.py"])
    with pytest.raises(ScoutError, match="take a smaller file"):
        s.upgrade_request("epub", "x", ["./epubtools/toc.py"], max_chars=100)


def test_dot_folders_in_a_part_keep_their_dot(catalog, project):
    (project / ".github").mkdir()
    (project / ".github" / "ci.yml").write_text("on: push\n")
    s = scout_for(catalog, FakeWeb(source=project))
    s.take("x/y", [".github/ci.yml"], "ci")
    assert "on: push" in s.upgrade_request("ci", "x", [".github/ci.yml"])
    assert "on: push" in s.upgrade_request("ci", "x", ["./.github/ci.yml"])
    assert "on: push" in s.upgrade_request("ci", "x", ["/.github/ci.yml"])
    assert "on: push" in s.upgrade_request("ci", "x", ["\\.github\\ci.yml"])


def test_the_part_budget_follows_the_upgrade_models_real_window():
    from types import SimpleNamespace
    from jarvis_books.scout.scout import part_budget

    class Engine:
        def get_runtime_configuration(self):
            return SimpleNamespace(routes={"planner": ["big-model"]})

        def profile(self, model):
            return SimpleNamespace(context_window=1_000_000)

        def _chars_per_token(self, model):
            return 4.0

    assert part_budget(Engine()) == 1_600_000
    assert part_budget(None) == 14000


# ---- the daily scan
def test_the_clock_scans_once_a_day_and_tells_about_new_copyable_finds(catalog, library):
    web = FakeWeb({"epub": [{"repo": "a/epub", "stars": 50, "updated": "2026-11-01", "license": "MIT"},
                            {"repo": "g/epub", "stars": 90, "updated": "2026-11-01", "license": "GPL-3.0"}]})
    s = scout_for(catalog, web, library)
    told, on = [], [True]
    clock = ScoutClock(s, lambda: on[0], told.append)
    assert clock.tick() is None  # nothing to look for yet
    s.watch("epub")
    assert clock.tick()["found"] == 2 and len(told) == 1 and "a/epub" in told[0] and "g/epub" not in told[0]
    assert clock.tick() is None  # not due again today
    library.set_meta("scout.last_scan", "0")
    on[0] = False
    assert clock.tick() is None
    on[0] = True
    clock.tick()
    assert len(told) == 1  # nothing new to tell


def test_scheduled_scans_never_send_the_authors_requests_to_github(catalog, library):
    web = FakeWeb({"epub": [{"repo": "a/epub", "stars": 50, "updated": "2026-11-01", "license": "MIT"}]})
    s = scout_for(catalog, web, library, needs=lambda: ["email my lawyer about the divorce"])
    clock = ScoutClock(s, lambda: True)
    assert clock.tick() is None and web.searches == []
    s.watch("epub")
    clock.tick()
    assert web.searches == ["epub"]
    s.scan()  # the author asked for this scan, so Jarvis's own gaps are searched too
    assert len(web.searches) == 3


def test_the_clock_thread_stops(catalog):
    clock = ScoutClock(scout_for(catalog, FakeWeb()), lambda: True, start_delay=60)
    clock.start()
    clock.stop()
    clock._thread.join(2)
    assert not clock._thread.is_alive()


# ---- behind Jarvis's yes/no gate
@pytest.fixture
def box(library, catalog, project):
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1),
                    gate=PermissionGate(library))
    tools.scout = scout_for(catalog, FakeWeb(source=project), library)
    return tools


def wait_job(box, job_id):
    for _ in range(300):
        job = box.jobs.get(job_id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job didn't finish")


def test_levels():
    names = {d["name"] for d in SCOUT_DECLARATIONS}
    assert all(level_of(n) != SYSTEM or n == "use_part" for n in names)
    assert level_of("scout_github") == READ and level_of("scout_watch") == SAFE
    assert level_of("take_part") == CHANGE and level_of("use_part") == SYSTEM


def test_taking_asks_first_then_runs_as_a_job(box):
    r = box.call("take_part", {"repo": "ada/epub-tools", "paths": "docs/guide.md", "name": "guide"})
    assert r["needs_approval"] and "delete the download" in r["asking"] and box.scout.catalog.parts() == []
    job = wait_job(box, box.gate.answer(True, r["request_id"])["result"]["job_id"])
    assert job.status == "done", job.error
    found = box.call("find_parts", {"query": "guide"})
    assert found["parts"][0]["name"] == "guide" and found["parts"][0]["license"] == "MIT"
    assert "# guide" in box.call("read_part", {"part": "guide"})["texts"]["docs/guide.md"]


def test_using_a_part_is_a_self_upgrade_after_a_yes(box):
    box.scout.take("ada/epub-tools", ["docs/guide.md"], "guide")
    built = []
    box._t_build_upgrade = lambda request: built.append(request) or {"started": True, "upgrade_id": 7}
    r = box.call("use_part", {"part": "guide", "goal": "Add the guide"})
    assert r["needs_approval"] and built == []
    done = box.gate.answer(True, r["request_id"])["result"]
    assert done["upgrade_id"] == 7 and "# guide" in built[0] and box.scout.catalog.get("guide")["used"] == 1
    r = box.call("use_part", {"part": "nope", "goal": "x"})
    assert "nope" in box.gate.answer(True, r["request_id"])["result"]["error"] and len(built) == 1


def test_scout_tools_report_when_the_scout_is_off(library):
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1),
                    gate=PermissionGate(library))
    assert "isn't running" in tools.call("scout_finds", {})["error"]



@pytest.mark.skipif(__import__("sys").platform.startswith("win"), reason="symlinks need extra rights on Windows")
def test_links_out_of_the_project_are_never_taken(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("my private notes")
    (project / "docs" / "notes.md").symlink_to(outside / "secret.txt")
    (project / "linked").symlink_to(outside)
    with pytest.raises(ScoutError, match="not in the project"):
        GitHubScout._collect(project, ["linked/secret.txt"])
    with pytest.raises(ScoutError, match="not in the project"):
        GitHubScout._collect(project, ["docs/notes.md"])
    assert GitHubScout._collect(project, ["docs"]) == ["docs/guide.md"]
