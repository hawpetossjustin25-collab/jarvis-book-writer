"""Steam: a game's Steam settings, Valve's app build script, SteamCMD (install, sign-in, build log) and the Jarvis
tools that export a game and upload it to its beta branch. SteamCMD and Steam are faked; no network."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from jarvis_books.assistant.permissions import CHANGE, OUTSIDE, READ, SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.insaneprime.workspace import StudioHub
from jarvis_books.jobs import JobManager
from jarvis_books.steam.build import (SteamApp, SteamError, app_build_script, check_content, load_app,
                                      parse_build_log, save_app, write_build_script)
from jarvis_books.steam.steamcmd import SteamCmd

OK_LOG = ("Logging in user 'jbuilds' to Steam Public...OK\nWaiting for user info...OK\n"
          "Building depot 1001...\nSuccessfully finished AppID 1000 build (BuildID 22334455).\n")


def app(**kw):
    return SteamApp(**{"app_id": "1000", "depot_id": "1001", "account": "jbuilds", **kw})


# ---- settings
@pytest.mark.parametrize("kw, why", [({"app_id": "abc"}, "numbers"), ({"depot_id": "1000"}, "different number"),
                                     ({"account": "a b"}, "account name"), ({"branch": "default"}, "never 'default'"),
                                     ({"branch": "Has Spaces"}, "beta branch")])
def test_steam_settings_refuse_wrong_ids_accounts_and_the_default_branch(kw, why):
    with pytest.raises(SteamError, match=why):
        app(**kw)


def test_steam_settings_are_kept_in_the_game_and_hold_no_password(tmp_path):
    (tmp_path / "notes").mkdir()
    path = save_app(tmp_path, app(branch="Playtest"))
    assert path == tmp_path / "notes" / "steam.json"
    assert json.loads(path.read_text()) == {"app_id": "1000", "depot_id": "1001", "account": "jbuilds",
                                            "branch": "playtest"}
    assert load_app(tmp_path) == app(branch="playtest")
    path.write_text("{broken")
    with pytest.raises(SteamError, match="can't be read"):
        load_app(tmp_path)


WINDOWS = sys.platform.startswith("win")


# ---- the build script
def link(path: Path, target: Path) -> None:
    """A folder link, or a skip where this Windows account can't make one (no Developer Mode or admin rights)."""
    try:
        path.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("this account can't make symlinks")


def exported(tmp_path, exe=True):
    out = tmp_path / "export"
    (out / "data").mkdir(parents=True)
    if exe:
        (out / "Cube Run.exe").write_bytes(b"MZ")
    (out / "data" / "level.pck").write_bytes(b"x")
    return out


def test_app_build_script_is_valves_format_and_sets_live_on_the_beta_branch_only(tmp_path):
    content = exported(tmp_path)
    text = app_build_script(app(), content, tmp_path / "out", 'Cube "Run"\nfirst build')
    assert text.splitlines()[:2] == ['"AppBuild"', "{"]
    assert '\t"AppID" "1000"' in text and '\t"SetLive" "testing"' in text
    assert '\t"Desc" "Cube Run first build"' in text
    assert f'\t"ContentRoot" "{escaped(content.resolve())}"' in text
    assert '\t\t"1001"' in text and '"LocalPath" "*"' in text and '"recursive" "1"' in text
    assert text.count("{") == text.count("}")
    script = write_build_script(app(), content, tmp_path / "work", "x")
    assert script.name == "app_build_1000.vdf" and (tmp_path / "work" / "output").is_dir()


def escaped(path) -> str:
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def test_backslashes_and_quotes_in_paths_are_escaped(tmp_path):
    weird = tmp_path / ('my games' if WINDOWS else 'my "games"')  # Windows doesn't allow " in a file name
    weird.mkdir()
    text = app_build_script(app(), weird, tmp_path, "d")
    assert f'"ContentRoot" "{escaped(weird.resolve())}"' in text
    assert ('\\\\' in text) if WINDOWS else ('\\"games\\"' in text)


def test_an_export_with_no_exe_or_a_link_outside_is_refused(tmp_path):
    with pytest.raises(SteamError, match="doesn't exist"):
        check_content(tmp_path / "missing")
    with pytest.raises(SteamError, match="no .exe"):
        check_content(exported(tmp_path / "a", exe=False))
    assert check_content(exported(tmp_path / "c")) == ["Cube Run.exe", "data/level.pck"]
    content = exported(tmp_path / "b")
    link(content / "secrets", tmp_path)
    with pytest.raises(SteamError, match="links outside"):
        check_content(content)


def test_build_log_gives_the_build_id_or_the_first_problem():
    assert parse_build_log(OK_LOG, "1000") == {"ok": True, "build_id": "22334455"}
    assert not parse_build_log(OK_LOG, "2000")["ok"]  # a build for another app isn't this one
    bad = "Logging in...\nERROR! Failed to get application info for app 1000 (check login and subscription)\n"
    assert parse_build_log(bad, "1000") == {"ok": False, "error": "ERROR! Failed to get application info for app "
                                                                    "1000 (check login and subscription)"}
    assert parse_build_log("", "1000")["error"] == "SteamCMD didn't say the build finished"


# ---- SteamCMD
class FakeRunner:
    def __init__(self, out=OK_LOG, code=0):
        self.calls, self.out, self.code = [], out, code

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, self.code, self.out, "")


def windows_zip(names=("steamcmd.exe",)):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, b"MZ")
    return buf.getvalue()


def linux_tar():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        data = b"#!/bin/sh\n"
        info = tarfile.TarInfo("steamcmd.sh")
        info.size, info.mode = len(data), 0o755
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_install_checks_valves_download_and_keeps_the_saved_sign_in(tmp_path):
    runner, fetched = FakeRunner("", 7), []
    s = SteamCmd(tmp_path, runner=runner, fetch=lambda url: fetched.append(url) or windows_zip(),
                 signed=lambda exe: exe.name == "steamcmd.exe", windows=True)
    (s.home / "config").mkdir(parents=True)
    (s.home / "config" / "config.vdf").write_text("token")
    out = s.install()
    assert fetched == ["https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip"]
    assert out["updated"] and s.exe == tmp_path / "steamcmd" / "steamcmd.exe" and s.exe.is_file()
    assert (s.home / "config" / "config.vdf").read_text() == "token"
    assert runner.calls[0][0] == [str(s.exe), "+quit"] and runner.calls[0][1]["stdin"] == subprocess.DEVNULL


def test_install_refuses_an_unsigned_or_wrong_download_and_keeps_the_old_copy(tmp_path):
    s = SteamCmd(tmp_path, runner=FakeRunner(), fetch=lambda url: windows_zip(), signed=lambda exe: False, windows=True)
    s.home.mkdir(parents=True)
    s.exe.write_text("old")
    with pytest.raises(SteamError, match="isn't signed by Valve"):
        s.install()
    s.fetch = lambda url: windows_zip(("readme.txt",))
    with pytest.raises(SteamError, match="no steamcmd.exe"):
        s.install()
    s.fetch = lambda url: b"not a zip"
    with pytest.raises(SteamError, match="damaged"):
        s.install()
    assert s.exe.read_text() == "old" and not (tmp_path / "steamcmd.new").exists()


def test_the_signature_check_hands_powershell_the_file_by_environment(monkeypatch, tmp_path):
    from jarvis_books.steam import steamcmd
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw["env"]["JARVIS_SIGNED_FILE"]))
        return subprocess.CompletedProcess(cmd, 0, "VALVE\r\n", "")
    monkeypatch.setattr(steamcmd.subprocess, "run", fake_run)
    exe = tmp_path / "my files" / "steamcmd.exe"
    assert steamcmd._valve_signed(exe)
    (cmd, given), = seen
    assert given == str(exe) and "$env:JARVIS_SIGNED_FILE" in cmd[-1] and str(exe) not in cmd


def test_install_on_linux_unpacks_valves_tarball(tmp_path):
    s = SteamCmd(tmp_path, runner=FakeRunner("", 0), fetch=lambda url: linux_tar(), windows=False)
    s.install()
    assert s.exe == tmp_path / "steamcmd" / "steamcmd.sh" and s.exe.is_file()


def installed(tmp_path, runner, popen=None):
    s = SteamCmd(tmp_path, runner=runner, windows=True, popen=popen or (lambda *a, **k: None))
    s.home.mkdir(parents=True)
    s.exe.write_bytes(b"MZ")
    return s


def test_sign_in_opens_steamcmd_for_justin_and_jarvis_never_handles_the_password(tmp_path):
    opened = []
    s = installed(tmp_path, FakeRunner(), popen=lambda cmd, **kw: opened.append(cmd))
    assert "Steam Guard" in s.open_signin("jbuilds")["say"]
    assert opened == [[str(s.exe), "+login", "jbuilds"]]
    with pytest.raises(SteamError, match="account name"):
        s.open_signin("jbuilds +quit")


def test_signed_in_uses_the_saved_token_only(tmp_path):
    runner = FakeRunner("Logging in user 'jbuilds'...\nWaiting for user info...OK\n")
    s = installed(tmp_path, runner)
    assert s.signed_in("jbuilds") == {"signed_in": True}
    assert runner.calls[-1][0] == [str(s.exe), "+login", "jbuilds", "+info", "+quit"]
    runner.out = "Cached credentials not found.\npassword: "
    assert s.signed_in("jbuilds") == {"signed_in": False, "why": "Cached credentials not found"}


def test_run_build_passes_the_script_and_spots_a_lost_sign_in(tmp_path):
    runner = FakeRunner()
    s = installed(tmp_path, runner)
    r = s.run_build("jbuilds", tmp_path / "app_build_1000.vdf", "1000")
    assert r["ok"] and r["build_id"] == "22334455"
    assert runner.calls[-1][0][1:4] == ["+login", "jbuilds", "+run_app_build"]
    runner.out = "Login Failure: Invalid Password\n"
    assert s.run_build("jbuilds", tmp_path / "x.vdf", "1000")["error"] == ("SteamCMD needs Justin to sign in again "
                                                                          "(steam_signin)")


def test_nothing_runs_before_steamcmd_is_installed(tmp_path):
    s = SteamCmd(tmp_path, runner=FakeRunner(), windows=True)
    with pytest.raises(SteamError, match="isn't installed"):
        s.signed_in("jbuilds")


# ---- Jarvis's tools
class FakeGodot:
    def __init__(self, ok=True):
        self.ok, self.exports = ok, []

    def export(self, preset, out, debug=False):
        self.exports.append((preset, out))
        if not self.ok:
            return {"ok": False, "error": "Godot's export templates for this exact version aren't installed",
                    "output": ""}
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"MZ")
        return {"ok": True, "output": ""}


class FakeApps:
    def __init__(self, godot):
        self._godot, self.games = godot, []

    def for_game(self, game):
        self.games.append(game)
        return self

    def godot(self):
        return self._godot


@pytest.fixture
def box(library, tmp_path):
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.insaneprime = StudioHub(tmp_path / "home", default_parent=tmp_path / "games")
    tools.steam = installed(tmp_path / "jb", FakeRunner())
    tools.studio_apps = FakeApps(FakeGodot())
    tools.openclaw_notify = (sent := []).append
    tools.sent = sent
    tools.project = tools.insaneprime.create("Cube Run", "a cube")
    return tools


def wait_job(box, job_id):
    end = time.time() + 15
    while time.time() < end:
        job = box.jobs.get(job_id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("the job didn't finish")


def test_steam_tool_levels():
    assert [level_of(n) for n in ("steam_status", "steam_setup", "steam_install", "steam_signin", "steam_upload")] \
        == [READ, CHANGE, SYSTEM, SYSTEM, OUTSIDE]


def test_upload_exports_for_windows_and_puts_the_build_on_the_beta_branch(box):
    assert "no Steam settings" in box._t_steam_upload("Cube Run")["error"]
    assert box._t_steam_setup("Cube Run", "1000", "1001", "jbuilds", "playtest")["branch"] == "playtest"
    status = box._t_steam_status("Cube Run")
    assert status["steam"]["app_id"] == "1000" and status["windows_export"] == "none yet" and status["signed_in"]
    r = box.call("steam_upload", {"game": "Cube Run", "note": "first build"})
    assert r["needs_approval"]
    started = box.gate.answer(True, r["request_id"])["result"]
    job = wait_job(box, started["job_id"])
    assert job.status == "done", job.error
    assert job.result == {"game": "Cube Run", "build_id": "22334455", "branch": "playtest", "files": 1}
    root = box.project.root
    assert box.studio_apps._godot.exports == [("Windows Desktop", str(root / "exports/steam/windows/Cube Run.exe"))]
    script = (root / "exports/steam/build/app_build_1000.vdf").read_text()
    assert '"SetLive" "playtest"' in script and '"Desc" "first build"' in script
    assert "BuildID 22334455" in box.sent[-1] and "default branch in Steamworks" in box.sent[-1]
    assert "steam_upload" in (root / "notes" / "activity.jsonl").read_text()


def test_upload_stops_when_not_signed_in_or_the_export_fails(box):
    box._t_steam_setup("Cube Run", "1000", "1001", "jbuilds")
    box.steam.runner.out = "Cached credentials not found."
    job = wait_job(box, box._t_steam_upload("Cube Run")["job_id"])
    assert job.status == "failed" and "isn't signed in as jbuilds" in job.error and "steam_signin" in job.error
    box.steam.runner.out = OK_LOG
    box.studio_apps._godot.ok = False
    job = wait_job(box, box._t_steam_upload("Cube Run")["job_id"])
    assert job.status == "failed" and "export templates" in job.error


def test_a_failed_upload_tells_justin_why(box):
    box._t_steam_setup("Cube Run", "1000", "1001", "jbuilds")
    box.steam.runner.out = "Waiting for user info...OK\nERROR! Failed to commit build for AppID 1000 : Failure\n"
    job = wait_job(box, box._t_steam_upload("Cube Run")["job_id"])
    assert job.status == "failed" and "Failed to commit build" in box.sent[-1]


def test_steam_problems_come_back_in_plain_words(box):
    assert box._t_steam_setup("Cube Run", "1000", "1000", "jbuilds") == {
        "error": "the depot ID is a different number from the App ID (usually the App ID + 1)"}
    assert "error" in box._t_steam_status("No Such Game")
    box.steam = None
    assert box._t_steam_install() == {"error": "Steam isn't part of this Jarvis"}


def test_an_export_folder_linked_outside_the_game_is_never_uploaded(box, tmp_path):
    box._t_steam_setup("Cube Run", "1000", "1001", "jbuilds")
    elsewhere = tmp_path / "private"
    elsewhere.mkdir()
    (elsewhere / "taxes.pdf").write_text("x")
    (box.project.root / "exports" / "steam").mkdir(parents=True)
    link(box.project.root / "exports" / "steam" / "windows", elsewhere)
    job = wait_job(box, box._t_steam_upload("Cube Run")["job_id"])
    assert job.status == "failed" and "leads outside the game's folder" in job.error
    assert box.studio_apps._godot.exports == [] and len(box.steam.runner.calls) == 1  # only the sign-in check
    with pytest.raises(SteamError, match="is a link"):
        check_content(box.project.root / "exports" / "steam" / "windows")
