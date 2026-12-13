"""The RSI's brain: Amazon Ergo 1.0 when its key is set, else Gemini through its REST API, found and sized at run time.
Gemini's model list comes from the API (only models that can generateContent), each model's own input and output token
limits size the prompts, and a model that is retired (404), out of quota (429) or failing (5xx) hands over to the next
one. Ergo answers through Bedrock's OpenAI-style endpoint in us-east-2, the one region the owner's AWS organization
lets a Bedrock API key call; it never hands over to another model by itself."""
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
ERGO_URL = "https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1/chat/completions"
ERGO_MODEL = "us.amazon.ergo-1.0"
# A 1,000,000-token prompt was accepted; Ergo is billed per token, so prompts use a fifth of that. Its thinking counts
# as output, so the answer gets room. A "too long" answer halves the prompt size down to ERGO_MIN_INPUT.
ERGO_INPUT_TOKENS, ERGO_OUTPUT_TOKENS, ERGO_MIN_INPUT = 200_000, 32_000, 8_000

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
        self._dead: set[int] = set()  # keys Gemini refused (revoked or wrong): skipped for the rest of the run
        self._http, self.prefer, self.max_calls, self._sleep = http, tuple(prefer), max_calls, sleep
        self.calls = 0
        self._models: Optional[list[Model]] = None
        self._at = 0
        self.log: list[dict] = []

    def _live(self, start: int) -> Optional[int]:
        return next((i for i in range(start, len(self._keys)) if i not in self._dead), None)

    def _headers(self) -> dict:
        return {"x-goog-api-key": self._keys[self._k], "Content-Type": "application/json"}

    @property
    def models(self) -> list[Model]:
        if self._models is None:
            self._k = 0
            while True:
                status, body = self._http("GET", f"{API}/models?pageSize=1000", None, self._headers())
                if status == 200:
                    break
                if _refused(status, body):
                    self._dead.add(self._k)
                nxt = self._live(self._k + 1)
                if nxt is None:
                    break
                self._k = nxt
            self._k = self._live(0) if self._live(0) is not None else 0
            if status != 200 and len(self._dead) == len(self._keys):
                raise LLMError("Gemini refused every key (check the GEMINI_API_KEY secrets)", "off")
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
            if status not in (401, 403, 404, 429):  # a retired model, a refused key or an empty quota costs nothing and isn't counted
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
            if _refused(status, raw):  # a revoked or wrong key: never used again this run
                self._dead.add(self._k)
                nxt = self._live(0)
                if nxt is None:
                    raise LLMError("Gemini refused every key (check the GEMINI_API_KEY secrets)", "off")
                self._k, tried = nxt, 0
                continue
            nxt = self._live(self._k + 1)
            if status == 429 and nxt is not None:  # this key's quota is used up: the next key
                self._k, tried = nxt, 0
                continue
            self._k = self._live(0) if self._live(0) is not None else 0
            self._at, tried = self._at + 1, 0  # 404 retired, 429 out of quota, 400 too big, or still failing
        raise LLMError("every Gemini model is out of quota or failing right now", "quota")


def _refused(status: int, body) -> bool:
    """Gemini turned the key itself down: 401/403, or 400 with API_KEY_INVALID."""
    if status in (401, 403):
        return True
    raw = body if isinstance(body, (bytes, str)) else b""
    raw = raw.encode() if isinstance(raw, str) else raw
    return status == 400 and (b"API_KEY_INVALID" in raw or b"API key not valid" in raw)


def openai_schema(schema):
    """Gemini's responseSchema (OBJECT, STRING...) as JSON Schema (object, string...)."""
    if isinstance(schema, dict):
        return {k: (v.lower() if k == "type" and isinstance(v, str) else openai_schema(v)) for k, v in schema.items()}
    if isinstance(schema, list):
        return [openai_schema(v) for v in schema]
    return schema


TYPES = {"OBJECT": dict, "ARRAY": list, "STRING": str, "BOOLEAN": bool, "INTEGER": int, "NUMBER": (int, float)}


def fits(value, schema: dict) -> bool:
    """Ergo's json_object mode only promises JSON, so the answer is checked against the schema: "false" is no BOOLEAN."""
    kind = str(schema.get("type", "")).upper()
    want = TYPES.get(kind)
    if want is not None and (not isinstance(value, want) or (kind != "BOOLEAN" and isinstance(value, bool))):
        return False
    if kind == "OBJECT":
        props = schema.get("properties", {})
        return all(k in value for k in schema.get("required", [])) and \
            all(fits(v, props[k]) for k, v in value.items() if k in props)
    if kind == "ARRAY" and "items" in schema:
        return all(fits(v, schema["items"]) for v in value)
    return True


class Ergo:
    """Amazon Ergo 1.0 with the same json() and prompt_chars() as Gemini, so the engine doesn't know which it has."""

    def __init__(self, key: str, http: Http = http, max_calls: int = 20, sleep: Callable[[float], None] = time.sleep):
        self._key = (key or "").strip()
        if not self._key:
            raise LLMError("no Ergo key (set the AWS_BEARER_TOKEN_BEDROCK secret)", "off")
        self._http, self.max_calls, self._sleep = http, max_calls, sleep
        self.calls = 0
        self.model = Model(ERGO_MODEL, ERGO_INPUT_TOKENS, ERGO_OUTPUT_TOKENS)
        self.log: list[dict] = []

    def prompt_chars(self, share: float = 0.5, cap: int = 0) -> int:
        n = int(self.model.input_tokens * CHARS_PER_TOKEN * share)
        return min(n, cap) if cap else n

    def json(self, system: str, prompt: str, schema: dict, max_out: int = 0, temperature: float = 0.2) -> dict:
        unreadable = failing = 0
        while True:
            if self.calls >= self.max_calls:
                raise LLMError(f"this run's limit of {self.max_calls} Ergo calls is used up", "budget")
            m = self.model
            body = {"model": m.name, "temperature": temperature,
                    "max_completion_tokens": min(max_out or m.output_tokens, m.output_tokens),
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "system", "content": f"{system}\n\nAnswer with one JSON object only, "
                                  f"matching this JSON schema: {json.dumps(openai_schema(schema))}"},
                                 {"role": "user", "content": prompt[: m.input_tokens * CHARS_PER_TOKEN]}]}
            try:
                status, raw = self._http("POST", ERGO_URL, body, {"Authorization": f"Bearer {self._key}",
                                                                 "Content-Type": "application/json"})
            except OSError as exc:
                status, raw = 0, str(exc).encode()
            except Exception as exc:  # requests' connection errors and timeouts
                if type(exc).__module__.split(".")[0] not in ("requests", "urllib3"):
                    raise
                status, raw = 0, type(exc).__name__.encode()
            self.log.append({"model": m.name, "status": status, "prompt_chars": len(prompt), "key": 1})
            if status not in (401, 403, 429):  # a refused key or throttling isn't billed
                self.calls += 1
            if status == 200:
                try:
                    text = json.loads(raw)["choices"][0]["message"].get("content") or ""
                    got = json.loads(text[text.find("{"): text.rfind("}") + 1])
                    if not isinstance(got, dict) or not fits(got, schema):
                        raise ValueError("not the asked object")
                    return got
                except (KeyError, IndexError, TypeError, ValueError):
                    unreadable += 1
                    if unreadable >= 2:
                        raise LLMError("Ergo's answer could not be read twice", "bad")
                    continue
            if status in (401, 403):
                raise LLMError(f"Ergo refused the key ({status}); check the AWS_BEARER_TOKEN_BEDROCK secret", "off")
            if status == 429:
                raise LLMError("Ergo is throttled right now", "quota")
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            if status == 400 and "context" in text.lower() and m.input_tokens > ERGO_MIN_INPUT:
                self.model = Model(m.name, max(ERGO_MIN_INPUT, m.input_tokens // 2), m.output_tokens)
                continue
            if status in (500, 502, 503, 504, 0) and failing < 2:
                failing += 1
                self._sleep(5 * failing)
                continue
            raise LLMError(f"Ergo answered {status}", "down")

