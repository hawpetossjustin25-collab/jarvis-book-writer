"""The RSI's brain: Gemini through its REST API, found and sized at run time. The model list comes from the API
(only models that can generateContent), each model's own input and output token limits size the prompts, and a model
that is retired (404), out of quota (429) or failing (5xx) hands over to the next one."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Callable, Optional

API = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_S = 300
CHARS_PER_TOKEN = 3  # conservative for code; prompts are sized from the model's real token limit
# Families in order of preference for writing code; versions within a family are compared from the model name.
FAMILIES = ("pro", "flash", "flash-lite")

Http = Callable[[str, str, Optional[dict], dict], tuple[int, bytes]]  # method, url, json body, headers


class LLMError(RuntimeError):
    def __init__(self, message: str, kind: str = "down"):
        super().__init__(message)
        self.kind = kind  # "quota", "down", "bad" (unreadable answer), "budget" (this run's call limit)


@dataclass
class Model:
    name: str
    input_tokens: int
    output_tokens: int


def http(method: str, url: str, body: Optional[dict], headers: dict) -> tuple[int, bytes]:
    import requests
    resp = requests.request(method, url, json=body, headers=headers, timeout=TIMEOUT_S)
    return resp.status_code, resp.content


def _rank(name: str) -> tuple:
    short = name.split("/")[-1]
    family = next((i for i, f in sorted(enumerate(FAMILIES), key=lambda x: -len(x[1])) if f"-{f}" in short), None)
    version = tuple(int(x) for x in re.findall(r"\d+", short.split("-")[1])) if short.count("-") else ()
    unstable = any(w in short for w in ("preview", "exp", "latest"))
    return (family if family is not None else len(FAMILIES), not version, tuple(-v for v in version), unstable, short)


def choose(models: list[dict], prefer: tuple[str, ...] = ()) -> list[Model]:
    """Text models that can generateContent, best first: configured names, then pro, flash, flash-lite, newest."""
    out = []
    for m in models:
        name = str(m.get("name", ""))
        short = name.split("/")[-1]
        if "generateContent" not in m.get("supportedGenerationMethods", []) or not short.startswith("gemini-"):
            continue
        if any(w in short for w in ("embedding", "image", "tts", "audio", "live", "vision", "robotics", "computer")):
            continue
        out.append(Model(short, int(m.get("inputTokenLimit") or 0), int(m.get("outputTokenLimit") or 0)))
    out = [m for m in out if m.input_tokens >= 32_000 and m.output_tokens >= 8_000]
    out.sort(key=lambda m: (0 if m.name in prefer else 1, prefer.index(m.name) if m.name in prefer else 0,
                            _rank(m.name)))
    return out


class Gemini:
    def __init__(self, key, http: Http = http, prefer: tuple[str, ...] = (), max_calls: int = 20,
                 sleep: Callable[[float], None] = time.sleep):
        """`key` is one Gemini key or several, in order: a model out of quota on one key is tried on the next."""
        keys = [key] if isinstance(key, str) else list(key or [])
        self._keys = list(dict.fromkeys(k for k in keys if k))
        if not self._keys:
            raise LLMError("no Gemini key (set the GEMINI_API_KEY secret)", "off")
        self._k = 0
        self._http, self.prefer, self.max_calls, self._sleep = http, tuple(prefer), max_calls, sleep
        self.calls = 0
        self._models: Optional[list[Model]] = None
        self._at = 0
        self.log: list[dict] = []

    def _headers(self) -> dict:
        return {"x-goog-api-key": self._keys[self._k], "Content-Type": "application/json"}

    @property
    def models(self) -> list[Model]:
        if self._models is None:
            status, body = self._http("GET", f"{API}/models?pageSize=1000", None, self._headers())
            while status == 429 and self._k + 1 < len(self._keys):
                self._k += 1
                status, body = self._http("GET", f"{API}/models?pageSize=1000", None, self._headers())
            self._k = 0
            if status != 200:
                raise LLMError(f"Gemini's model list answered {status}", "quota" if status == 429 else "down")
            self._models = choose(json.loads(body).get("models", []), self.prefer)
            if not self._models:
                raise LLMError("Gemini offers no text model that can write code")
        return self._models

    @property
    def model(self) -> Model:
        return self.models[min(self._at, len(self.models) - 1)]

    def prompt_chars(self, share: float = 0.5, cap: int = 0) -> int:
        """How much text one prompt may hold: a share of the current model's own input limit (and an optional cap)."""
        n = int(self.model.input_tokens * CHARS_PER_TOKEN * share)
        return min(n, cap) if cap else n

    def json(self, system: str, prompt: str, schema: dict, max_out: int = 0, temperature: float = 0.2) -> dict:
        """One JSON answer that follows `schema`, trying the next model when one is gone, out of quota or failing."""
        tried = 0
        while self._at < len(self.models):
            if self.calls >= self.max_calls:
                raise LLMError(f"this run's limit of {self.max_calls} Gemini calls is used up", "budget")
            m = self.model
            out = min(max_out or m.output_tokens, m.output_tokens)
            body = {"systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt[: m.input_tokens * CHARS_PER_TOKEN]}]}],
                    "generationConfig": {"temperature": temperature, "maxOutputTokens": out,
                                         "responseMimeType": "application/json", "responseSchema": schema}}
            try:
                status, raw = self._http("POST", f"{API}/models/{m.name}:generateContent", body, self._headers())
            except OSError as exc:
                status, raw = 0, str(exc).encode()
            except Exception as exc:  # requests' connection errors and timeouts
                if type(exc).__module__.split(".")[0] not in ("requests", "urllib3"):
                    raise
                status, raw = 0, type(exc).__name__.encode()
            self.log.append({"model": m.name, "status": status, "prompt_chars": len(prompt), "key": self._k + 1})
            if status not in (404, 429):  # a retired model or an empty quota costs nothing and isn't counted
                self.calls += 1
            if status == 200:
                try:
                    data = json.loads(raw)
                    parts = data["candidates"][0]["content"]["parts"]
                    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                    got = json.loads(text)
                    if not isinstance(got, dict):
                        raise ValueError("not an object")
                    return got
                except (KeyError, IndexError, TypeError, ValueError):
                    tried += 1
                    if tried >= 2:  # the same model twice unreadable: try the next one
                        self._at, tried = self._at + 1, 0
                    continue
            if status in (500, 502, 503, 504, 0) and tried < 2:
                tried += 1
                self._sleep(5 * tried)
                continue
            if status == 429 and self._k + 1 < len(self._keys):  # this key's quota is used up: the next key
                self._k, tried = self._k + 1, 0
                continue
            self._k = 0
            self._at, tried = self._at + 1, 0  # 404 retired, 429 out of quota, 400 too big, or still failing
        raise LLMError("every Gemini model is out of quota or failing right now", "quota")
