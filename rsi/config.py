"""A repository's RSI settings, from .rsi.json at its root. Paths are POSIX globs relative to the root."""
from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

FILE = ".rsi.json"
# Never edited by the RSI whatever a repository says: its own engine, CI, and anything holding secrets.
ALWAYS_PROTECTED = (".github/*", ".github/**", "rsi/*", "rsi/**", ".rsi.json", ".rsi/**", ".git/**", "*.key", "*.pem",
                    "docs/rsi/**", ".env", ".env.*", "**/.env", "**/*.key", "**/*.pem", "third_party/**", "THIRD_PARTY_NOTICES.md")


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    product: str
    description: str
    test_command: list[str]
    test_globs: list[str] = field(default_factory=lambda: ["tests/**"])
    test_pattern: str = r"^\s*(?:async\s+)?def (test_\w+)|\b(?:it|test)\(\s*['\"`]([^'\"`]+)"
    protected: list[str] = field(default_factory=list)
    always_read: list[str] = field(default_factory=lambda: ["AGENTS.md", "README.md"])
    goals: list[str] = field(default_factory=list)
    scout_queries: list[str] = field(default_factory=list)
    prefer_models: list[str] = field(default_factory=list)
    max_calls: int = 16
    max_attempts: int = 6
    fresh_every: int = 3
    max_files: int = 12
    max_changed_lines: int = 1500
    max_file_bytes: int = 200_000
    test_timeout_s: int = 3600
    prompt_cap_chars: int = 400_000
    days: list[str] = field(default_factory=lambda: list(DAYS))  # the days of the week this repository's RSI runs
    timezone: str = "UTC"  # whose days they are, e.g. "America/Chicago"

    def is_protected(self, path: str) -> bool:
        return any(fnmatch.fnmatchcase(path, g) for g in (*ALWAYS_PROTECTED, *self.protected))

    def is_test(self, path: str) -> bool:
        return any(fnmatch.fnmatchcase(path, g) for g in self.test_globs)


def load(root: Path) -> Config:
    try:
        raw = json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{FILE} is missing or broken ({exc})") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{FILE} must be a JSON object")
    known = set(Config.__dataclass_fields__)
    extra = set(raw) - known
    if extra:
        raise ConfigError(f"{FILE} has unknown settings: {', '.join(sorted(extra))}")
    for need in ("product", "description", "test_command"):
        if not raw.get(need):
            raise ConfigError(f"{FILE} needs {need}")
    if not (isinstance(raw["test_command"], list) and all(isinstance(x, str) for x in raw["test_command"])):
        raise ConfigError("test_command must be a list of words, e.g. [\"python\", \"-m\", \"pytest\", \"-q\"]")
    days = raw.get("days", list(DAYS))
    if not (isinstance(days, list) and days and all(d in DAYS for d in days)):
        raise ConfigError(f"days must be a list of {', '.join(DAYS)}")
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(str(raw.get("timezone", "UTC")))
    except (ValueError, KeyError, ImportError) as exc:
        raise ConfigError(f"timezone {raw.get('timezone')!r} isn't a known time zone ({exc})") from None
    return Config(**raw)


def runs_today(cfg: Config, now: Optional[datetime] = None) -> tuple[bool, str]:
    """Whether this repository's RSI works today, in its own time zone (the Gemini keys are shared out by day)."""
    from zoneinfo import ZoneInfo
    here = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(cfg.timezone))
    day = DAYS[here.weekday()]
    if day in cfg.days:
        return True, day
    return False, (f"this repository's RSI works on {', '.join(cfg.days)} ({cfg.timezone}); today is "
                   f"{here.strftime('%A')}")
