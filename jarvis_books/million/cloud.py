"""The GitHub job's side of 2 a Million (see sync.py and .github/workflows/two-a-million.yml).

`python -m jarvis_books.million.cloud run --out DIR` reads the `million-state` branch and, unless the laptop holds
it (heartbeat newer than 75 minutes) or 2 a Million is turned off, runs up to 4 rounds with the same engine and
rules as the laptop, thinking with Amazon Ergo 1.0 alone when AWS_BEARER_TOKEN_BEDROCK is set (Justin: no automatic fallback from
Ergo), else Gemini (MILLION_GEMINI_KEY, GEMINI_API_KEY, GEMINI_API_KEY_2) and then Groq (GROQ_API_KEY). It
writes the new locked state to DIR. `push --out DIR` saves it, only if nobody saved since (the laptop wins a tie).
Updates go to Telegram when TELEGRAM_BOT_TOKEN and TELEGRAM_OWNER_ID are set, else into the state's outbox, which
Jarvis sends when it next opens. The repo is public, so the log only ever shows counts, never plans or money."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.llm.errors import LLMError
from jarvis_books.million.engine import Million
from jarvis_books.million.store import MillionStore
from jarvis_books.million.sync import (DB_FILE, LAPTOP_FRESH_S, REPO_URL, STATE_FILE, GitRemote, SyncError,
                                       adopt_bytes, load_sync_key, lock, new_state, snapshot_bytes, unlock)

ROUNDS_PER_RUN = 4  # the laptop's default pace is one round every 15 minutes; the job runs hourly
BUDGET_S = 40 * 60
OUTBOX_MAX = 200
EXPECT_FILE = "expect.txt"


def cloud_think(home: Path) -> Callable[[str, str, dict, str], dict]:
    """The researcher's think() for the GitHub job: Ergo 1.0 alone when its key is set, else the Gemini keys, then Groq."""
    from jarvis_books.llm.engine import AdaptiveLLMEngine
    from jarvis_books.llm.ergo import ErgoEngine, load_ergo_key
    from jarvis_books.llm.gemini import GeminiClient
    from jarvis_books.llm.groq import RESEARCH_MODEL, GroqEngine
    from jarvis_books.llm.models import LLMRequest
    from jarvis_books.llm.store import EngineStore

    engines = []
    ergo_key = load_ergo_key(None)
    if ergo_key:
        return think_with([ErgoEngine(lambda: ergo_key)], LLMRequest)
    for i, var in enumerate(("MILLION_GEMINI_KEY", "GEMINI_API_KEY", "GEMINI_API_KEY_2")):
        key = os.environ.get(var, "").strip()
        if key:
            engines.append(AdaptiveLLMEngine(GeminiClient(key), EngineStore(Path(home) / f"adaptive_llm{i}.db")))
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if groq_key:
        engines.append(GroqEngine(lambda: groq_key, RESEARCH_MODEL))
    return think_with(engines, lambda **kw: LLMRequest(**kw))


def think_with(engines: list, request: Callable[..., object]) -> Callable[[str, str, dict, str], dict]:
    """think() over engines in order; an engine not started yet (Gemini's adaptive engine) is started first."""
    def think(system: str, ask: str, schema: dict, purpose: str) -> dict:
        req = request(role="summarizer", system=system, instruction=ask, json_schema=schema, temperature=0.2,
                      purpose=purpose)
        problems = []
        for engine in engines:
            try:
                if not getattr(engine, "available", True) and not engine.initialize(probe=False):
                    problems.append("unavailable")
                    continue
                data = engine.generate(req).data
                return data if isinstance(data, dict) else {}
            except LLMError as exc:
                if exc.kind in ("invalid", "invalid_output"):
                    raise
                problems.append(exc.kind)
        raise LLMError("no brain can answer in the GitHub job: " + (", ".join(problems) or "no keys set"),
                       kind="unavailable")
    return think


def cloud_web():
    from jarvis_books.computer.web import Web
    from jarvis_books.llm.groq import GroqSearch
    web = Web()
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if groq_key:
        web.ai_search = GroqSearch(lambda: groq_key).search
    return web


def telegram_sender() -> Optional[Callable[[str], bool]]:
    token, owner = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_OWNER_ID", "").strip()
    if not token or not owner.lstrip("-").isdigit():
        return None
    from jarvis_books.telegram import TelegramAPI, TelegramError
    api = TelegramAPI(token)

    def send(text: str) -> bool:
        try:
            api.send_message(int(owner), text)
            return True
        except TelegramError:
            return False
    send.owner = owner  # only used while Jarvis still has this owner paired (run() checks)
    return send


def run(home: Path, remote: GitRemote, key: str, out: Path, think, web,
        send: Optional[Callable[[str], bool]] = None, clock: Callable[[], float] = time.time,
        rounds: int = ROUNDS_PER_RUN, budget_s: float = BUDGET_S) -> dict:
    """One GitHub job: read the state, maybe run rounds, write what to save into `out`."""
    out.mkdir(parents=True, exist_ok=True)
    snap = remote.fetch()
    now = clock()
    if snap is not None:
        st = snap.state
        if st.get("paused"):
            return {"saved": False, "skipped": "2 a Million is turned off in Jarvis"}
        if st.get("holder") == "laptop" and now - float(st.get("heartbeat", 0)) < LAPTOP_FRESH_S:
            return {"saved": False, "skipped": "Jarvis on the laptop is running it"}
    store = MillionStore(home, clock=clock)
    try:
        if snap is not None:
            adopt_bytes(store, unlock(snap.blob, key))
        owner = getattr(send, "owner", None)
        if owner is not None and str(store.get("telegram_owner") or "") != owner:
            send = None  # unpaired (or paired to someone else) in Jarvis since setup: keep updates for Jarvis

        def notify(text: str) -> None:
            if send is None or not send(text):
                store.put("outbox", (store.get("outbox", []) + [text])[-OUTBOX_MAX:])
        engine = Million(store, web, think, None, notify=notify, clock=clock)
        ran, failed, problem = 0, 0, ""
        start = time.monotonic()
        while ran < rounds and time.monotonic() - start < budget_s:
            try:
                result = engine.tick()
            except LLMError as exc:
                problem = f"brain unavailable ({exc.kind})"
                break
            ran += 1
            failed += 0 if result.get("ok", True) else 1
        raw, count = snapshot_bytes(store), store.round_count()
    finally:
        store.close()
    version = (int(snap.state.get("version", 0)) if snap else 0) + 1
    state = new_state(version, "github", clock(), count, paused=False)
    (out / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    (out / DB_FILE).write_bytes(lock(raw, key))
    (out / EXPECT_FILE).write_text(snap.sha if snap else "", encoding="utf-8")
    return {"saved": False, "rounds": ran, "failed_rounds": failed, "version": version, "problem": problem}


def push(remote: GitRemote, out: Path) -> dict:
    if not (out / STATE_FILE).exists():
        return {"saved": False, "skipped": "nothing to save"}
    state = json.loads((out / STATE_FILE).read_text(encoding="utf-8"))
    expect = (out / EXPECT_FILE).read_text(encoding="utf-8").strip() or None
    if remote.push(state, (out / DB_FILE).read_bytes(), expect):
        return {"saved": True, "version": state["version"]}
    return {"saved": False, "skipped": "Jarvis on the laptop saved first, so this run's work is dropped"}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jarvis_books.million.cloud")
    parser.add_argument("command", choices=("run", "push"))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--home", type=Path, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.CRITICAL)  # public log: no page text, plans or money in tracebacks
    key = load_sync_key(Path(args.home or args.out))
    if not key:
        print(json.dumps({"saved": False, "skipped": "not set up: the MILLION_SYNC_KEY secret is missing"}))
        return 0
    try:
        if args.command == "run":
            home = args.home or (args.out.parent / "million-home")
            home.mkdir(parents=True, exist_ok=True)
            result = run(home, GitRemote(REPO_URL), key, args.out, cloud_think(home), cloud_web(),
                         send=telegram_sender())
        else:
            result = push(GitRemote(REPO_URL, token=os.environ.get("GITHUB_TOKEN") or None), args.out)
    except SyncError as exc:
        print(json.dumps({"saved": False, "problem": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
