"""2 a Million keeps going with the laptop off: the database travels through the `million-state` branch, locked
with the sync key, saved with a lease so the laptop and the GitHub job never overwrite each other's work."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from jarvis_books.million import Million, MillionStore
from jarvis_books.llm.errors import LLMError
from jarvis_books.million import cloud
from jarvis_books.million.sync import (DB_FILE, LAPTOP_FRESH_S, SCHEMA, STATE_FILE, GitRemote, MillionSync,
                                       MillionSyncClock, SyncError, ensure_sync_key, load_sync_key, lock, new_state,
                                       unlock)

START = 1_800_000_000.0
KEY = Fernet.generate_key().decode()


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


class Web:  # no pages: rounds still run (and are counted), the money rules still apply
    def research(self, question, pages=4, max_chars=0):
        return {"question": question, "sources": []}


def no_think(system, ask, schema, purpose):
    raise AssertionError("no thinking expected without pages")


@pytest.fixture
def bare(tmp_path):
    path = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(path)], check=True)
    return GitRemote(str(path))


def laptop(tmp_path, bare, clock, name="laptop", enabled=lambda: True):
    home = tmp_path / name
    sent = []
    store = MillionStore(home, clock=clock)
    store.put("ideas_added", True)
    eng = Million(store, Web(), no_think, None, notify=sent.append, clock=clock)
    eng.sent = sent
    return eng, MillionSync(eng, bare, lambda: KEY, home, enabled=enabled, clock=clock)


def test_the_database_is_locked_with_the_sync_key():
    blob = lock(b"SQLite format 3\x00 plans and money", KEY)
    assert b"plans" not in blob and unlock(blob, KEY) == b"SQLite format 3\x00 plans and money"
    with pytest.raises(SyncError, match="can't be opened"):
        unlock(blob, Fernet.generate_key().decode())


def test_the_sync_key_is_made_once_and_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("MILLION_SYNC_KEY", raising=False)
    assert load_sync_key(tmp_path) is None
    key = ensure_sync_key(tmp_path)
    assert ensure_sync_key(tmp_path) == key == load_sync_key(tmp_path)
    monkeypatch.setenv("MILLION_SYNC_KEY", "from-github")
    assert load_sync_key(tmp_path) == "from-github"


def test_the_branch_holds_one_commit_and_a_stale_save_is_refused(bare):
    assert bare.fetch() is None
    assert bare.push(new_state(1, "laptop", START, 0, False), b"one", None)
    first = bare.fetch()
    assert first.state["version"] == 1 and first.blob == b"one"
    assert not bare.push(new_state(1, "github", START, 0, False), b"other", None)  # it exists now
    assert bare.push(new_state(2, "github", START, 3, False), b"two", first.sha)
    assert not bare.push(new_state(2, "laptop", START, 1, False), b"late", first.sha)  # someone saved since
    second = bare.fetch()
    assert second.blob == b"two" and second.state["holder"] == "github"
    log = subprocess.run(["git", "--git-dir", bare.url, "rev-list", "--count", "million-state"],
                         capture_output=True, text=True, check=True)
    assert log.stdout.strip() == "1"  # every save replaces the commit, so the repo doesn't grow


def test_a_damaged_state_is_not_used(bare):
    bare.push(new_state(1, "laptop", START, 0, False), b"one", None)
    state = {**bare.fetch().state, "sha256": "0" * 64}
    with tempfile.TemporaryDirectory() as tmp:  # a commit whose checksum doesn't match its file
        def g(*args, data=None):
            return subprocess.run(["git", *args], cwd=tmp, input=data, capture_output=True, check=True,
                                  env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout
        g("init", "-q")
        s = g("hash-object", "-w", "--stdin", data=json.dumps(state).encode()).decode().strip()
        b = g("hash-object", "-w", "--stdin", data=b"one").decode().strip()
        t = g("mktree", data=f"100644 blob {b}\t{DB_FILE}\n100644 blob {s}\t{STATE_FILE}\n".encode()).decode().strip()
        c = g("commit-tree", t, "-m", "bad").decode().strip()
        g("push", "-q", "--force", bare.url, f"{c}:refs/heads/million-state")
    with pytest.raises(SyncError, match="damaged"):
        bare.fetch()


def test_laptop_saves_first_then_the_job_waits_while_its_heartbeat_is_fresh(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    eng.tick()
    assert sync.sync("laptop")["ok"] and sync.problem == ""
    snap = bare.fetch()
    assert snap.state["holder"] == "laptop" and snap.state["rounds"] == 1 and snap.state["version"] == 1
    assert b"rounds" not in snap.blob  # locked
    clock.now += LAPTOP_FRESH_S - 60
    got = cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock)
    assert got["skipped"] == "Jarvis on the laptop is running it"
    assert cloud.push(bare, tmp_path / "out")["skipped"] == "nothing to save"
    eng.store.close()


def test_with_the_laptop_off_the_job_runs_rounds_and_the_laptop_takes_them_when_it_opens(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    eng.tick()
    sync.sync("laptop")
    clock.now += LAPTOP_FRESH_S + 60  # the laptop went off without letting go
    got = cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock, rounds=3)
    assert got["rounds"] == 3 and got["version"] == 2
    assert cloud.push(bare, tmp_path / "out") == {"saved": True, "version": 2}
    snap = bare.fetch()
    assert snap.state["holder"] == "github" and snap.state["rounds"] == 4
    # Jarvis opens again: it takes the job's copy (and its unsent updates), then holds the state
    result = sync.sync("laptop")
    assert result["took_github"] and result["version"] == 3 and eng.store.round_count() == 4
    assert any("Seed money for month 1 of 4" in t for t in eng.sent)  # the job's updates, sent from the laptop
    assert eng.store.get("outbox", []) == []
    assert bare.fetch().state["holder"] == "laptop"
    eng.store.close()


def test_the_job_sends_updates_itself_when_telegram_is_set_up(tmp_path, bare):
    clock, sent = Clock(), []
    got = cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock, rounds=1,
                    send=lambda text: sent.append(text) or True)
    assert got["rounds"] == 1 and any("Seed money" in t for t in sent)
    cloud.push(bare, tmp_path / "out")
    eng, sync = laptop(tmp_path, bare, clock)
    sync.sync("laptop")
    assert eng.sent == [] and eng.store.round_count() == 1  # nothing left to send


def test_when_both_worked_the_copy_with_more_rounds_wins_and_the_other_is_kept(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    sync.sync("laptop")
    clock.now += LAPTOP_FRESH_S + 60  # the laptop was offline, but kept running rounds
    cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock, rounds=1)
    cloud.push(bare, tmp_path / "out")
    for _ in range(3):
        eng.tick()
    result = sync.sync("laptop")
    assert not result["took_github"] and eng.store.round_count() == 3
    assert Path(result["kept_copy"]).name.startswith("github-not-used-")
    assert bare.fetch().state["rounds"] == 3 and bare.fetch().state["version"] == 3

    clock.now += LAPTOP_FRESH_S + 60
    cloud.run(tmp_path / "job2", bare, KEY, tmp_path / "out2", no_think, Web(), clock=clock, rounds=4)
    cloud.push(bare, tmp_path / "out2")
    eng.tick()
    result = sync.sync("laptop")
    assert result["took_github"] and eng.store.round_count() == 7
    assert Path(result["kept_copy"]).name.startswith("laptop-before-github-")
    eng.store.close()


def test_the_laptop_wins_a_race_with_the_job(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    sync.sync("laptop")
    clock.now += LAPTOP_FRESH_S + 60
    cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock, rounds=2)
    sync.sync("laptop")  # Jarvis opened while the job was working
    assert cloud.push(bare, tmp_path / "out")["skipped"].startswith("Jarvis on the laptop saved first")
    assert bare.fetch().state["holder"] == "laptop"
    eng.store.close()


def test_turned_off_in_jarvis_the_job_stops_and_letting_go_lets_it_run(tmp_path, bare):
    clock, on = Clock(), {"v": False}
    eng, sync = laptop(tmp_path, bare, clock, enabled=lambda: on["v"])
    sync.sync("none")
    assert bare.fetch().state["paused"] is True
    assert cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock)["skipped"] == \
        "2 a Million is turned off in Jarvis"
    on["v"] = True
    sync.sync("none")  # Jarvis closing: it lets go, so the job doesn't wait 75 minutes
    assert cloud.run(tmp_path / "job2", bare, KEY, tmp_path / "out2", no_think, Web(), clock=clock,
                     rounds=1)["rounds"] == 1
    eng.store.close()


def test_without_a_key_or_github_the_laptop_keeps_working(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    sync.key = lambda: None
    assert sync.sync()["problem"] == "not set up: no sync key yet"
    sync.key = lambda: KEY
    sync.remote = GitRemote(str(tmp_path / "missing.git"))
    out = sync.sync()
    assert not out["ok"] and "git ls-remote failed" in sync.problem
    eng.tick()  # rounds go on locally
    assert eng.store.round_count() == 1 and sync.status()["on"] is True
    eng.store.close()


def test_the_clock_syncs_at_start_and_lets_go_at_shutdown(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    ticker = MillionSyncClock(sync, lambda: True, start_delay=0, beat_s=3600)
    ticker.start()
    assert ticker.first_done.wait(30)
    assert bare.fetch().state["holder"] == "laptop"
    ticker.stop()
    assert not ticker.running and bare.fetch().state["holder"] == "none"
    eng.store.close()


def test_the_job_without_the_secret_does_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MILLION_SYNC_KEY", raising=False)
    assert cloud.main(["run", "--out", str(tmp_path / "out")]) == 0
    assert "MILLION_SYNC_KEY secret is missing" in capsys.readouterr().out


def test_the_workflow_runs_hourly_and_only_the_save_step_gets_the_token():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/two-a-million.yml").read_text()
    assert 'cron: "' in text and "python -m jarvis_books.million.cloud run" in text
    run_step = text.split("python -m jarvis_books.million.cloud run")[0].rsplit("- name:", 1)[1]
    push_step = text.split("python -m jarvis_books.million.cloud push")[0].rsplit("- name:", 1)[1]
    assert "GITHUB_TOKEN" not in run_step and "GITHUB_TOKEN" in push_step
    assert "persist-credentials: false" in text and "contents: write" in text
    assert "MILLION_SYNC_KEY: ${{ secrets.MILLION_SYNC_KEY }}" in text
    assert "MILLION_GEMINI_KEY: ${{ secrets.MILLION_GEMINI_KEY }}" in text


def test_setup_puts_the_keys_on_github_as_secrets_through_stdin_only(tmp_path, monkeypatch):
    import sqlite3
    from jarvis_books.million.sync import setup_github
    for var in ("MILLION_SYNC_KEY", "JARVIS_TELEGRAM_KEY", "TELEGRAM_BOT_TOKEN", "JARVIS_GROQ_KEY", "GROQ_API_KEY",
                "MILLION_GEMINI_KEY", "JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:bot")
    db = sqlite3.connect(tmp_path / "library.db")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT INTO meta VALUES ('telegram.owner', '987654')")
    db.commit()
    db.close()
    calls = []

    def run(cmd, input=None, env=None, **kw):
        calls.append((cmd, input, env["GH_TOKEN"]))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    names = setup_github(tmp_path, token=lambda: "gh-token", run=run)
    assert names == ["MILLION_SYNC_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID"]  # no Groq key saved
    key = load_sync_key(tmp_path)
    assert [c[1] for c in calls] == [key.encode(), b"123456:bot", b"987654"]
    assert all(c[0][:3] == ["gh", "secret", "set"] and c[2] == "gh-token" for c in calls)
    assert all(key not in " ".join(c[0]) for c in calls)  # values never on the command line
    with pytest.raises(SyncError, match="isn't signed in"):
        setup_github(tmp_path, token=lambda: None, run=run)
    from jarvis_books.llm.ergo import save_ergo_key
    save_ergo_key("ABSK-ergo", tmp_path)
    calls.clear()
    assert setup_github(tmp_path, token=lambda: "gh-token", run=run)[-1] == "AWS_BEARER_TOKEN_BEDROCK"
    assert calls[-1][1] == b"ABSK-ergo" and all("ABSK-ergo" not in " ".join(c[0]) for c in calls)


def test_the_job_starts_gemini_before_asking_and_falls_through_to_the_next_brain():
    class Engine:
        def __init__(self, starts, answer):
            self.available, self.starts, self.answer, self.asked = False, starts, answer, 0

        def initialize(self, probe=True):
            assert probe is False
            self.available = self.starts
            return self.starts

        def generate(self, req):
            self.asked += 1
            return type("R", (), {"data": self.answer})()
    dead, gemini = Engine(False, {"x": 0}), Engine(True, {"x": 1})
    think = cloud.think_with([dead, gemini], lambda **kw: kw)
    assert think("s", "a", {}, "p") == {"x": 1} and dead.asked == 0 and gemini.available
    with pytest.raises(LLMError, match="unavailable"):
        cloud.think_with([Engine(False, {})], lambda **kw: kw)("s", "a", {}, "p")


def test_the_job_texts_only_the_owner_jarvis_still_has_paired(tmp_path, bare):
    clock, owner = Clock(), {"id": "42"}
    eng, sync = laptop(tmp_path, bare, clock)
    sync.owner = lambda: owner["id"]
    sync.sync("none")
    sent = []

    def send(text):
        sent.append(text)
        return True
    send.owner = "42"
    cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), send=send, clock=clock, rounds=1)
    cloud.push(bare, tmp_path / "out")
    assert sent, "paired: the job texts"
    owner["id"] = None  # unpaired in Jarvis
    sync.sync("none")
    sent.clear()
    clock.now += 31 * 86400  # a month later: new seed money to tell about
    cloud.run(tmp_path / "job2", bare, KEY, tmp_path / "out2", no_think, Web(), send=send, clock=clock, rounds=1)
    cloud.push(bare, tmp_path / "out2")
    assert sent == []
    sync.sync("laptop")
    assert eng.sent, "kept for Jarvis instead"
    eng.store.close()


def test_a_laptop_change_without_rounds_is_backed_up_before_taking_githubs_copy(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    sync.sync("none")
    cloud.run(tmp_path / "job", bare, KEY, tmp_path / "out", no_think, Web(), clock=clock, rounds=1)
    cloud.push(bare, tmp_path / "out")
    eng.store.put("profile_limits", ["no car"])  # made on the laptop after its last save, no round
    got = sync.sync("laptop")
    assert got["took_github"] and got["kept_copy"]
    assert Path(got["kept_copy"]).exists() and eng.store.get("profile_limits") is None
    eng.store.close()


def test_a_pause_made_since_the_last_heartbeat_is_saved_at_shutdown(tmp_path, bare):
    clock, on = Clock(), {"v": True}
    eng, sync = laptop(tmp_path, bare, clock, enabled=lambda: on["v"])
    ticker = MillionSyncClock(sync, lambda: on["v"], start_delay=0, beat_s=3600)
    ticker.start()
    assert ticker.first_done.wait(30)
    on["v"] = False  # turned off, then Jarvis quits before the next heartbeat
    ticker.stop()
    assert bare.fetch().state["paused"] is True
    eng.store.close()


def test_a_copy_saved_by_a_newer_jarvis_is_never_opened_or_overwritten(tmp_path, bare):
    clock = Clock()
    eng, sync = laptop(tmp_path, bare, clock)
    eng.tick()
    assert sync.sync("laptop")["ok"]
    snap = bare.fetch()
    assert snap.state["schema"] == SCHEMA == 2
    assert bare.push({**snap.state, "schema": SCHEMA + 1, "version": 9}, snap.blob, snap.sha)
    result = sync.sync("laptop")
    assert not result["ok"] and "newer Jarvis" in result["problem"]
    with pytest.raises(SyncError, match="newer Jarvis"):  # still the newer copy: the laptop didn't overwrite it
        bare.fetch()
    eng.store.close()
