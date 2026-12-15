"""OpenClaw makes a whole game in stages: the stage prompts, the progress messages, Jarvis's own Godot check and the
fix rounds, and starting it from Jarvis's tools, the laptop chat and Telegram."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from jarvis_books.assets3d.kit import AssetError
from jarvis_books.assistant.chat import Assistant
from jarvis_books.assistant.permissions import SYSTEM, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.insaneprime.workspace import InsanePrimeError, StudioHub, open_workspace
from jarvis_books.jobs import JobManager
from jarvis_books.openclaw.games import STAGES, STILL_FIXING_EVERY, GameBuild, game_name, is_new_game
from jarvis_books.openclaw.manager import OpenClawError
from jarvis_books.studio_apps.api import StudioApps
from jarvis_books.studio_apps.locate import find_app
from jarvis_books.telegram_relay import OPENCLAW as RELAY_OPENCLAW, TelegramRelay
from jarvis_books.writer.pipeline import Cancelled
from test_telegram import msg, paired, wait_until

GODOT = find_app("godot")
needs_godot = pytest.mark.skipif(not GODOT, reason="Godot 4.8 isn't installed here")
BROKEN = "extends CharacterBody3D\nfunc _physics_process(delta: float) -> void:\n\tvelocity = \n"


class ScriptedOpenClaw:
    """Answers each stage; `on_ask` lets a test change the game's files the way OpenClaw's tool calls would."""

    def __init__(self, on_ask=None, why=None, saves=True):
        self.asked, self.on_ask, self.why, self.saves, self.hub = [], on_ask, why, saves, None

    def unavailable(self):
        return self.why

    def ask(self, text, channel):
        self.asked.append((text, channel))
        project = self.hub.last_project if self.hub is not None else None
        if self.saves and project is not None:  # like OpenClaw saving the design with Jarvis's tools
            (project.root / "design" / "brief.md").write_text(f"turn {len(self.asked)}")
        if self.on_ask is not None:
            out = self.on_ask(text, len(self.asked))
            if out is not None:
                return out
        return f"answer {len(self.asked)}"


@pytest.fixture
def hub(tmp_path):
    return StudioHub(tmp_path / "home", default_parent=tmp_path / "games")


def run_build(hub, openclaw, idea="a cube that collects coins", name="Coin Cube", checks=None, cancel=None,
              max_fixes=None):
    said, progress = [], []
    openclaw.hub = hub
    if checks is not None:
        results = iter(checks)
        hub.check_game = lambda project: next(results)
    out = GameBuild(openclaw, hub, said.append, max_fixes=max_fixes).run(idea, name, lambda f, t: progress.append(t),
                                                    cancel or threading.Event())
    return out, said, progress


# ---- what counts as a new game, and its name
@pytest.mark.parametrize("text", ["make me a racing game", "OpenClaw, build a small game about cats",
                                  "create a new 3D platformer game", "design us a video game where you dodge rocks"])
def test_asking_for_a_new_game(text):
    assert is_new_game(text)


@pytest.mark.parametrize("text", ["make the game's jump higher", "what game should I make?",
                                  "build the game again", "make a game plan for my book"])
def test_other_requests_are_not_a_new_game(text):
    assert not is_new_game(text)


def test_the_game_is_named_from_the_idea_and_never_over_an_old_one():
    none = lambda n: False
    assert game_name('make a game called "Star Hopper" with lasers', none) == "Star Hopper"
    assert game_name("build me a small game about sneaky cats and dogs", none) == "Sneaky Cats Dogs"
    assert game_name("make a racing game", none) == "Racing"
    assert game_name("make me a game", none) == "Zubzero Game"
    assert game_name("make a game about cats", lambda n: n in ("Cats", "Cats 2")) == "Cats 3"


# ---- the stages
def test_each_stage_is_its_own_turn_in_one_game_session_and_justin_hears_after_each(hub):
    openclaw = ScriptedOpenClaw()
    out, said, progress = run_build(hub, openclaw, checks=[{"ok": True, "scene": "res://scenes/main.tscn",
                                                            "nodes": ["Player", "Camera"], "errors": []}])
    project = open_workspace(Path(out["folder"]))
    assert out["ok"] and out["fix_rounds"] == 0 and out["game"] == "Coin Cube"
    assert [c for _, c in openclaw.asked] == [f"game-{project.id}"] * len(STAGES)
    first = openclaw.asked[0][0]
    assert "game='Coin Cube'" in first and str(project.game_dir) in first and "a cube that collects coins" in first
    assert [s.key for s in STAGES] == ["design", "assets", "models", "art", "scenes"]
    assert sum("is done" in s for s in said) == len(STAGES) and "opens in Godot (2 parts" in said[-1]
    assert progress[-1].startswith(f"Stage {len(STAGES) + 1}/{len(STAGES) + 1}")
    log = (project.root / "notes" / "activity.jsonl").read_text()
    assert all(f"openclaw_{s.key}" in log for s in STAGES)


def test_a_game_that_doesnt_open_goes_back_to_openclaw_until_it_does(hub):
    openclaw = ScriptedOpenClaw()
    fail = {"ok": False, "errors": ["res://scripts/player.gd:3 - Parse Error: Expected expression"]}
    out, said, _ = run_build(hub, openclaw, checks=[fail, fail, {"ok": True, "scene": "s", "nodes": []}])
    assert out["ok"] and out["fix_rounds"] == 2
    fix = openclaw.asked[-1][0]
    assert "Parse Error: Expected expression" in fix and "game='Coin Cube'" in fix
    assert sum("fixing it" in s for s in said) == 2


def test_a_caller_given_round_limit_ends_with_it_still_doesnt_open(hub):
    fail = {"ok": False, "errors": ["main scene didn't load"]}
    out, said, _ = run_build(hub, ScriptedOpenClaw(), checks=[fail] * 4, max_fixes=3)
    assert not out["ok"] and out["fix_rounds"] == 3
    assert "still doesn't open" in said[-1] and "main scene didn't load" in said[-1]


def test_it_keeps_fixing_past_any_round_count_until_the_game_opens(hub):
    openclaw = ScriptedOpenClaw()
    fails = [{"ok": False, "errors": [f"res://scripts/player.gd:{n} - Parse Error"]} for n in range(1, 11)]
    same = [{"ok": False, "errors": ["res://main.tscn: missing node Player"]}] * 3
    out, said, _ = run_build(hub, openclaw, checks=fails + same + [{"ok": True, "scene": "s", "nodes": []}])
    assert out["ok"] and out["fix_rounds"] == 13 and "opens in Godot" in said[-1]
    still = [s for s in said if "keeps fixing it until it does" in s]
    assert len(still) == 13 // STILL_FIXING_EVERY and "after 4 fixes" in still[0] and "Cancel the job" in still[0]
    fixes = [q for q, *_ in openclaw.asked if "headless Godot and it failed" in q]
    assert len(fixes) == 13 and not any("same problem" in q for q in fixes[:11])
    assert all("same problem as last time" in q and "different fix" in q for q in fixes[11:])


def test_cancelling_stops_the_endless_fixing(hub):
    cancel = threading.Event()
    checks = iter([{"ok": False, "errors": ["broken"]}] * 3)

    def check(project):
        result = next(checks)
        if "fixing" in " ".join(said_box):
            cancel.set()
        return result
    said_box = []
    hub.check_game = check
    openclaw = ScriptedOpenClaw()
    openclaw.hub = hub
    build = GameBuild(openclaw, hub, said_box.append)
    with pytest.raises(Cancelled, match="after 1 rounds"):
        build.run("a cube that collects coins", "Coin Cube", lambda f, t: None, cancel)


def test_openclaw_failing_a_stage_stops_the_build_and_says_where(hub):
    def on_ask(text, n):
        if n == 2:
            raise OpenClawError("OpenClaw didn't answer within 1800 seconds")
    said = []
    with pytest.raises(OpenClawError):
        GameBuild(ScriptedOpenClaw(on_ask), hub, said.append).run("cats", "Cats", lambda f, t: None,
                                                                    threading.Event())
    assert "stopped at stage 2/6 (the land, city and assets)" in said[-1]


@needs_godot
def test_real_godot_check_sends_a_broken_script_back_and_the_fix_opens_the_game(hub):
    """Real headless Godot 4.8: OpenClaw's 'scenes' stage breaks the player script, the fix round puts a good one."""
    good = {}

    def on_ask(text, n):
        player = Path(hub.last_project.game_dir if hub.last_project else "") / "scripts" / "player.gd"
        if "Stage 5" in text:
            good["code"] = player.read_text()
            player.write_text(BROKEN)
        elif text.startswith("Jarvis opened"):
            player.write_text(good["code"])
    out, said, _ = run_build(hub, ScriptedOpenClaw(on_ask))
    assert out["ok"], out
    assert out["fix_rounds"] == 1 and "opens in Godot" in said[-1]


def test_stages_that_save_nothing_dont_count_as_a_made_game(hub):
    checked = []
    hub.check_game = lambda project: checked.append(project) or {"ok": True}
    out, said, _ = run_build(hub, ScriptedOpenClaw(saves=False))
    assert out == {"ok": False, "game": "Coin Cube", "folder": out["folder"], "error": "Zubzero Studio saved no game files",
                   "fix_rounds": 0, "answers": out["answers"]}
    assert checked == [] and "without saving any game files" in said[-1]


# ---- starting it
@pytest.fixture
def box(library, hub):
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.openclaw, tools.insaneprime = ScriptedOpenClaw(), hub
    tools.openclaw.hub = hub
    tools.studio_apps = StudioApps(kit=FakeKit(ready=True))  # never downloads the real 3 GB kit
    tools.openclaw_notify = (sent := []).append
    tools.sent = sent
    hub.check_game = lambda project: {"ok": True, "scene": "res://scenes/main.tscn", "nodes": ["Player"]}
    return tools


def wait_job(box, job_id):
    end = time.time() + 15
    while time.time() < end:
        job = box.jobs.get(job_id)
        if job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("the job didn't finish")


def test_jarvis_starts_a_game_build_after_a_yes_and_it_is_hidden_from_openclaw_itself(box, hub, tmp_path):
    assert level_of("openclaw_make_game") == SYSTEM
    r = box.call("openclaw_make_game", {"idea": "make a game about space bees"})
    assert r["needs_approval"] and not (tmp_path / "games").exists()
    started = box.gate.answer(True, r["request_id"])["result"]
    assert started["game"] == "Space Bees"
    job = wait_job(box, started["job_id"])
    assert job.status == "done", job.error
    assert (tmp_path / "games" / "Space Bees" / "game" / "project.godot").is_file()
    assert "opens in Godot" in box.sent[-1]
    hub.create("Taken", "")
    assert "already a game folder" in box._t_openclaw_make_game("a game", "Taken")["error"]
    box.openclaw.why = "OpenClaw isn't installed yet"
    assert box._t_openclaw_make_game("make a game about frogs")["error"] == "OpenClaw isn't installed yet"


def test_asking_openclaw_for_a_new_game_in_the_laptop_chat_starts_the_staged_build(box, library, engine):
    a = Assistant(engine, library, box)
    a.send("switch to OpenClaw")
    reply = a.send("make me a small game about racing snails")
    assert reply.startswith("Zubzero Studio wants to: ") and reply.endswith("Yes or no?")
    assert box.openclaw.asked == []
    assert a.send("make the snails faster") == "Zubzero Studio: answer 1"  # a change, not a new game: one turn


def test_asking_openclaw_for_a_new_game_on_telegram_starts_the_staged_build(library, tmp_path):
    b, api, gate = paired(library, relay=TelegramRelay(tmp_path))
    b.openclaw = ScriptedOpenClaw()
    started = []
    b.make_game = lambda idea: started.append(idea) or {"started": True, "say": "OpenClaw is making the game 'Snails'."}
    b.handle(api, msg("OpenClaw make me a racing game with snails"))
    assert started == ["make me a racing game with snails"]
    assert api.sent[-1]["text"] == "[Zubzero Studio] OpenClaw is making the game 'Snails'."
    assert b.openclaw.asked == []
    b.make_game = lambda idea: {"needs_approval": True, "request_id": 99, "asking": "have OpenClaw make the game 'Frogs'"}
    b.handle(api, msg("OpenClaw build a game about frogs"))
    assert "say yes to: have OpenClaw make the game 'Frogs'" in api.sent[-1]["text"]
    b.handle(api, msg("OpenClaw how is the game going?"))
    wait_until(lambda: b.openclaw.asked)
    assert b.openclaw.asked == [("how is the game going?", "telegram")]


def test_only_one_game_is_made_at_a_time(box, hub):
    release = threading.Event()
    box.openclaw.on_ask = lambda text, n: release.wait(10) and None
    first = box._t_openclaw_make_game("make a game about owls")
    assert first["started"]
    second = box._t_openclaw_make_game("make a game about frogs")
    assert second == {"error": "Zubzero Studio is still making another game (Owls); one game at a time"}
    release.set()
    assert wait_job(box, first["job_id"]).status == "done"
    assert box._t_openclaw_make_game("make a game about frogs")["started"]


def test_a_telegram_game_request_gets_yes_no_buttons_and_a_typed_yes_starts_it(library, tmp_path, monkeypatch):
    from jarvis_books.assistant.permissions import OPENCLAW
    from jarvis_books.telegram import TelegramBridge, buttons_for
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))
    b, api, gate = paired(library, relay=TelegramRelay(tmp_path))
    b.openclaw = ScriptedOpenClaw()
    started = []

    def make_game(idea):  # what ToolBox.call does for openclaw_make_game with source=OPENCLAW
        req = gate.request("openclaw_make_game", {"idea": idea}, "have OpenClaw make the game 'Frogs'",
                           lambda: started.append(idea) or {"started": True}, source=OPENCLAW)
        return {"needs_approval": True, "request_id": req.id, "asking": req.summary}
    b.make_game = make_game
    b.handle(api, msg("OpenClaw build a game about frogs"))
    assert api.sent[-1]["buttons"] == buttons_for(gate.pending.id)
    assert sum("Frogs" in m["text"] for m in api.sent) == 1
    b.handle(api, msg("yes"))
    assert started == ["build a game about frogs"] and b.openclaw.asked == []


@pytest.mark.parametrize("text, rest", [("Zubzero Studio make me a snail game", "make me a snail game"),
                                        ("zubzero, how is it going", "how is it going"),
                                        ("OpenClaw hi", "hi")])
def test_zubzero_studio_is_openclaws_name_on_telegram(tmp_path, text, rest):
    assert TelegramRelay(tmp_path).route(text) == (RELAY_OPENCLAW, rest)


def test_zubzero_studio_is_openclaws_name_in_the_laptop_chat():
    from jarvis_books.assistant.agent_s_tools import NAMES, wants_openclaw
    from jarvis_books.openclaw import BUSINESS, NAME
    assert (NAME, BUSINESS) == ("Zubzero Studio", "Zubzero Games") and NAMES["openclaw"] == NAME
    assert all(map(wants_openclaw, ("switch to Zubzero Studio", "talk to zubzero", "talk to OpenClaw")))


class FakeKit:
    """The picture/3D kit as GameBuild sees it: installed or not, and an install that may fail."""

    def __init__(self, ready=False, fails=None):
        self.ready, self.fails, self.installs = ready, fails, []

    def images_ready(self):
        return self.ready

    def models_ready(self):
        return self.ready

    def install(self, progress, missing_only=False):
        self.installs.append(time.monotonic())
        if self.fails:
            raise self.fails
        progress(1.0, "Pictures and 3D models are ready")
        self.ready = True


def test_the_picture_and_3d_makers_are_installed_before_the_asset_stage_outside_openclaws_turns(hub):
    kit, order = FakeKit(), []
    openclaw = ScriptedOpenClaw(lambda text, n: order.append(("ask", f"turn {n}", "Stage 2," in text)) and None)
    real_install = kit.install
    kit.install = lambda progress, missing_only: (order.append(("install", missing_only)), real_install(progress))
    said, progress = [], []
    openclaw.hub = hub
    hub.check_game = lambda project: {"ok": True}
    GameBuild(openclaw, hub, said.append, assets=kit).run("cats", "Cats", lambda f, t: progress.append(t),
                                                          threading.Event())
    assert order[:3] == [("ask", "turn 1", False), ("install", True), ("ask", "turn 2", True)] and len(kit.installs) == 1
    assert any("installing the free picture and 3D model makers" in s for s in said)
    assert "Pictures and 3D models are ready" in progress
    GameBuild(ScriptedOpenClaw(), hub, said.append, assets=kit).run("dogs", "Dogs", lambda f, t: None,
                                                                    threading.Event())
    assert len(kit.installs) == 1  # already installed: not again


@pytest.mark.parametrize("error", [AssetError("the sdxs.safetensors download didn't match its pinned SHA-256"),
                                   OSError(28, "No space left on device")])
def test_a_failed_install_is_said_and_the_build_goes_on_with_blender(hub, error):
    kit = FakeKit(fails=error)
    said = []
    openclaw = ScriptedOpenClaw()
    openclaw.hub = hub
    hub.check_game = lambda project: {"ok": True}
    out = GameBuild(openclaw, hub, said.append, assets=kit).run("cats", "Cats", lambda f, t: None, threading.Event())
    assert out["ok"] and len(openclaw.asked) == len(STAGES)
    assert any("didn't install" in s and str(error) in s and "in Blender instead" in s for s in said)


@pytest.mark.parametrize("ready", [True, False])
def test_the_yes_for_a_game_says_when_it_also_installs_the_picture_and_3d_makers(box, ready):
    box.studio_apps = StudioApps(kit=FakeKit(ready=ready))
    asked = box.describe("openclaw_make_game", {"idea": "snails racing through a city"})
    assert "new 3D game" in asked and "snails racing through a city" in asked
    assert ("installing the free picture and 3D model makers first" in asked) is not ready


def test_without_godot_it_doesnt_fix_a_game_it_cant_check(hub):
    def no_godot(project):
        raise InsanePrimeError("Godot isn't set up. Choose its program in the InsanePrime tab")
    hub.app_path = lambda app: None
    hub.check_game = no_godot
    openclaw = ScriptedOpenClaw()
    out, said, _ = run_build(hub, openclaw)
    assert not out["ok"] and out["fix_rounds"] == 0 and out["check"]["setup"]
    assert len(openclaw.asked) == len(STAGES) and "couldn't be opened to check it" in said[-1]
    assert "Godot isn't set up" in said[-1]
