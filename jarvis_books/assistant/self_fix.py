"""Jarvis and Agent S fix their own limits. When either answers "I can't do that", an upgrade starts that finds
the code behind it and adds or removes code until the full test suite passes. When the same limit stops the
author more than once, an upgrade starts that removes or loosens it. Catastrophic blocks (wiping drives, deleting
Windows) are counted but never loosened. Building runs through the yes/no gate like any System action (straight
away in Full control), and installing waits for the author's yes."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Callable, Optional

log = logging.getLogger(__name__)

META = "self_fix.blocks"
SETTING = "self_fix"
REPEAT = 2  # times the same limit may stop the author before it is removed
COOLDOWN_S = 6 * 3600  # one upgrade per limit at a time; a failed one may start again after this

CANT = re.compile(
    r"\b(i\s*(can'?t|cannot|can not|am not able to|'m not able to|am unable to|'m unable to|have no way to)"
    r"|i\s*don'?t\s+have\s+(a|the|any)\s+(tool|way|ability|feature|function|access)"
    r"|(that|this|it)\s*(isn'?t|is not)\s+(supported|possible for me|something i can)"
    r"|(i'?m|i am)\s+not\s+(built|designed|set up)\s+(to|for)"
    r"|(not|isn'?t)\s+(built|designed)\s+(like that|to do that|for that)"
    r"|there'?s\s+no\s+tool\s+(for|to))", re.I)
# a tool error that is a limit in the app (not a typo or a missing file)
LIMIT = re.compile(r"\b(can'?t|cannot|not supported|isn'?t supported|not allowed|too (many|long|big)|at most|"
                   r"limit|only (one|\d+)|still working on|stopped after \d+ steps|without finishing)\b", re.I)


QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|‘[^’]*’|(?<!\w)'[^']*'(?!\w)")
CANT_HEAD = 300  # a refusal comes first in a short answer; deeper in, "I can't" is drafted text or a character


def says_cant(reply: str) -> bool:
    """Jarvis's own refusal, not a character's words or quoted text in something he wrote."""
    text = reply or ""
    if len(text) > 1500:
        return False
    return bool(CANT.search(QUOTED.sub(" ", text)[:CANT_HEAD]))


def limit_key(kind: str, text: str) -> str:
    """The same limit gives the same key, whatever the numbers or names in the message."""
    t = re.sub(r"'[^']*'|\"[^\"]*\"", "_", (text or "").lower())
    t = re.sub(r"\d+", "#", t)
    return f"{kind}:{re.sub(r'[^a-z#_ ]+', ' ', t).split(':')[0].strip()[:90]}"


class SelfFixer:
    def __init__(self, library, start_upgrade: Callable[[str], dict], enabled: Callable[[], bool] = lambda: True,
                 clock: Callable[[], float] = time.time):
        self.library = library
        self.start_upgrade = start_upgrade
        self.enabled = enabled
        self.clock = clock

    def blocks(self) -> dict:
        try:
            return json.loads(self.library.get_meta(META, "{}") or "{}")
        except (ValueError, TypeError):
            return {}

    def _save(self, blocks: dict) -> None:
        self.library.set_meta(META, json.dumps(blocks))

    def _upgrade(self, blocks: dict, key: str, request: str) -> Optional[dict]:
        entry = blocks[key]
        if not self.enabled() or ("upgrade_at" in entry and self.clock() - entry["upgrade_at"] < COOLDOWN_S):
            return None
        try:
            started = self.start_upgrade(request)
        except Exception as exc:
            log.warning("self-fix upgrade for %s didn't start: %s", key, exc)
            return None
        if not started or "error" in started:  # a no-tool refusal or busy upgrader: try again next time
            return None
        if started.get("needs_approval"):  # only a question so far: a no mustn't block the next offer
            entry["asked_at"], entry["asked_id"] = self.clock(), started.get("request_id")
            return started
        entry["upgrade_at"] = self.clock()
        entry["upgrade_id"] = started.get("upgrade_id")
        return started

    def on_gate(self, event: str, info: dict) -> None:
        """A yes to one of the self-fix questions starts the build, and with it the cooldown."""
        req = info.get("request")
        if event != "closed" or not info.get("approved") or getattr(req, "tool", "") != "build_upgrade":
            return
        result = info.get("result") or {}
        if not result.get("started"):
            return
        blocks = self.blocks()
        for entry in blocks.values():
            if entry.get("asked_id") == req.id:
                entry.pop("asked_id")
                entry["upgrade_at"], entry["upgrade_id"] = self.clock(), result.get("upgrade_id")
                self._save(blocks)
                return

    def on_reply(self, request: str, reply: str, who: str = "Jarvis") -> Optional[dict]:
        """An 'I can't' answer starts an upgrade that builds what was missing."""
        if not says_cant(reply) or not (request or "").strip():
            return None
        blocks = self.blocks()
        key = limit_key("cant", request)
        entry = blocks.setdefault(key, {"kind": "cant", "count": 0, "permanent": False})
        entry.update(count=entry["count"] + 1, last=self.clock(), sample=reply[:300], request=request[:300])
        started = self._upgrade(blocks, key, (
            f"The author asked {who}: \"{request[:600]}\". {who} answered that it can't: \"{reply[:600]}\". Search "
            f"{who}'s own code for what makes this impossible (a missing tool, feature or ability, or a check that "
            "says no), then add or remove code so it can do what was asked, with tests that prove it works. Agent S "
            "changes go in jarvis_books/agent_s/ (its patches over the gui-agents package). Keep the yes/no gate "
            "and the catastrophic-command blocks in computer/terminal.py."))
        self._save(blocks)
        return started

    def on_block(self, kind: str, why: str, request: str = "", permanent: bool = False) -> Optional[dict]:
        """A limit stopped the author. After REPEAT times, an upgrade removes or loosens it (never a permanent one)."""
        if not why:
            return None
        blocks = self.blocks()
        key = limit_key(kind, why)
        entry = blocks.setdefault(key, {"kind": kind, "count": 0, "permanent": permanent})
        entry.update(count=entry["count"] + 1, last=self.clock(), sample=why[:300], request=(request or "")[:300])
        entry["permanent"] = entry["permanent"] or permanent
        started = None
        if not entry["permanent"] and entry["count"] >= REPEAT:
            started = self._upgrade(blocks, key, (
                f"This limit has stopped the author {entry['count']} times: \"{why[:500]}\" (from {kind}"
                + (f", while doing: \"{request[:300]}\"" if request else "") + "). Find the code that sets this "
                "limit and remove it, or loosen it as far as is safe, with tests. Keep the yes/no gate (Full control "
                "still skips it) and the catastrophic-command blocks in computer/terminal.py."))
        self._save(blocks)
        return started

    def report(self) -> list[dict]:
        """Every limit seen, most frequent first."""
        return sorted(({"key": k, **v} for k, v in self.blocks().items()), key=lambda e: -e["count"])
