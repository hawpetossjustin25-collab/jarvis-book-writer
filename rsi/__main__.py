"""python -m rsi [--root DIR] [--state FILE] [--report FILE]: one RSI run. Exit 0 always for a finished run (shipped,
nothing to do, failed or blocked), with the outcome in the report; nonzero only when the run itself broke."""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from rsi import config, llm, scout
from rsi.engine import Engine, Outcome


KEY_NAMES = ("GEMINI_API_KEY", "GEMINI_API_KEY_2")  # repository secrets, tried in this order
ERGO_KEY = "AWS_BEARER_TOKEN_BEDROCK"  # Amazon Ergo 1.0: when set, the RSI writes with Ergo instead of Gemini


class _Resting(Exception):
    """Not this repository's day: the shared Gemini keys belong to another repository today."""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsi")
    ap.add_argument("--root", default=".")
    ap.add_argument("--state", default=".rsi-state/state.json")
    ap.add_argument("--report", default="rsi-report.json")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    cfg = config.load(root)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    today, why = config.runs_today(cfg)
    keys = [os.environ.get(n, "") for n in KEY_NAMES]
    try:
        if not today:
            raise _Resting(why)
        ergo = os.environ.get(ERGO_KEY, "").strip()
        brain = llm.Ergo(ergo, max_calls=cfg.max_calls) if ergo else \
            llm.Gemini(keys, prefer=tuple(cfg.prefer_models), max_calls=cfg.max_calls)
    except _Resting as exc:
        outcome = Outcome("nothing", reason=str(exc))
    except llm.LLMError as exc:
        outcome = Outcome("blocked", reason=str(exc))
    else:
        finder = scout.Scout(os.environ.get("GITHUB_TOKEN", ""), own=repo)
        outcome = Engine(root, cfg, brain, finder, repo, Path(args.state)).run()
    report = {**asdict(outcome), "models": [m["model"] for m in getattr(locals().get("brain"), "log", [])],
              "calls": [{k: m.get(k) for k in ("model", "status", "key")}
                        for m in getattr(locals().get("brain"), "log", [])]}
    Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"RSI: {outcome.result}" + (f" ({outcome.commit[:12]}) {outcome.summary}" if outcome.commit else
                                      f": {outcome.reason}" if outcome.reason else ""))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"result={outcome.result}\ncommit={outcome.commit}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
