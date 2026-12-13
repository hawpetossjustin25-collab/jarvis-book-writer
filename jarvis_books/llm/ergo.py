"""Amazon Ergo 1.0 on Amazon Bedrock, behind the same request API as Gemini and Groq.

Justin's Bedrock API key (a bearer key) works for Ergo only in us-east-2: his AWS organization's policy refuses
bearer-key calls in the other regions. Ergo answers through Bedrock's OpenAI-style chat endpoint, with tools and JSON,
so it reuses the OpenAI-style client in groq.py. It is a brain the author picks, never a stand-in that switches on by
itself. The key is sealed for this Windows user like the Gemini and Groq keys and is never shown or logged.
"""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

import requests

from jarvis_books.keystore import unseal, write_sealed
from jarvis_books.llm.errors import LLMError
from jarvis_books.llm.groq import GroqEngine
from jarvis_books.llm.models import LLMRequest, LLMResponse

REGION = "us-east-2"
ERGO_URL = f"https://bedrock-runtime.{REGION}.amazonaws.com/openai/v1"
MODEL = "us.amazon.ergo-1.0"
LABEL = "Ergo 1.0"
ENV_VARS = ("JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK")
CONTEXT_TOKENS = 1_000_000  # measured: a 1,000,000-token prompt was accepted in us-east-2
# Ergo is billed per token, so a request uses a share of the window, and the share shrinks if Bedrock ever says the
# prompt is too long. Ergo thinks before it answers and that thinking counts as output, so the answer gets room.
INPUT_SHARE = 0.2
OUTPUT_TOKENS = 32_000
MIN_INPUT_TOKENS = 8_000


def key_path(root: Path) -> Path:
    return Path(root) / "ergo.key"


def save_ergo_key(key: str, root: Path) -> Path:
    key = key.strip()
    if not key:
        raise ValueError("empty key")
    return write_sealed(key_path(root), key.encode())


def load_ergo_key(root: Optional[Path]) -> Optional[str]:
    for var in ENV_VARS:
        if os.environ.get(var):
            return os.environ[var].strip()
    if root is None:
        return None
    path = key_path(root)
    if not path.exists():
        return None
    return unseal(path.read_bytes()).decode().strip() or None


class ErgoEngine(GroqEngine):
    provider = "ergo"
    max_tools = None  # measured: Ergo took all 363 of Jarvis's tools in one request (no 128 cap)

    def __init__(self, key: Callable[[], Optional[str]], session: Optional[requests.Session] = None,
                 timeout_s: float = 300.0, context_tokens: int = CONTEXT_TOKENS, base_url: str = ERGO_URL,
                 model: str = MODEL):
        super().__init__(key, model, session=session, timeout_s=timeout_s,
                         input_tokens=int(context_tokens * INPUT_SHARE), output_tokens=OUTPUT_TOKENS,
                         base_url=base_url, label=LABEL)

    def status(self) -> dict:
        ready = self.available
        return {"model": self.model, "region": REGION, "ready": ready, "input_tokens": self.input_tokens,
                "problem": "" if ready else f"no {self.label} key is saved"}

    def get_runtime_configuration(self):
        return replace(super().get_runtime_configuration(), reason=f"Amazon {self.label} in {REGION}")

    def build(self, request: LLMRequest, trimmed: Optional[list] = None) -> dict:
        """Ergo reads the whole tool list, the request's keyword-picked tools first so they are the last to go if the
        tool share of a shrunken context runs out."""
        if request.local_tools is not None and request.tools:
            picked = {d["name"] for d in request.local_tools}
            first = [d for d in request.tools if d["name"] in picked]
            request = replace(request, tools=first + [d for d in request.tools if d["name"] not in picked],
                              local_tools=None)
        return super().build(request, trimmed)

    def generate(self, request: LLMRequest) -> LLMResponse:
        while True:
            try:
                return super().generate(request)
            except LLMError as exc:
                if not _too_long(exc) or self.input_tokens <= MIN_INPUT_TOKENS:
                    raise
                self.input_tokens = max(MIN_INPUT_TOKENS, self.input_tokens // 2)


def _too_long(exc: LLMError) -> bool:
    text = str(exc).lower()
    return exc.kind in ("bad_request", "too_big") and ("context window" in text or "context_length" in text)
