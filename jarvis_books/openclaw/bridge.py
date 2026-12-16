"""The Jarvis bridge: a small MCP server (Streamable HTTP, JSON-RPC 2.0) that gives OpenClaw Jarvis's tools.

Jarvis has hundreds of tools; sending all their schemas with every Ergo request would cost tens of thousands of
tokens each time. So OpenClaw gets three tools: an overview of Jarvis's areas, a search that returns the exact tools it
needs with their JSON schemas, and one call that runs any Jarvis tool through `ToolBox.call`, so validation, the Tell
Jarvis plan gate, the yes/no gate (auto-approved while OpenClaw has full control, except the always-ask tools) and the
refusal of catastrophic commands all still apply. Calls are logged with the source "openclaw".

It listens on this computer only and needs a bearer token sealed for this Windows user (`openclaw_bridge.key`).
"""
from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assistant import tools as toolbox
from jarvis_books.assistant.permissions import ALWAYS_ASK, OPENCLAW, LEVEL_LABELS, level_of
from jarvis_books.openclaw.guide import INSTRUCTIONS
from jarvis_books.keystore import unseal, write_sealed
from jarvis_books.llm.local import to_json_schema

log = logging.getLogger(__name__)

PORT = 8771
PATH = "/mcp"
MAX_BODY = 2_000_000
MAX_RESULT_CHARS = 60_000
DEFAULT_PROTOCOL = "2025-06-18"
FIND_LIMIT, FIND_MAX = 8, 20
HIDDEN_PREFIX = "openclaw_"  # OpenClaw never calls itself through Jarvis
# Justin: client work and other people's code are never pushed to his GitHub, so OpenClaw uploads nothing to GitHub;
# what goes there is up to Justin (or Devin, working for him)
# any "push" (or "remote ... add/set-url") word after git in the same command counts, whatever options sit between,
# so option values can't hide it; a commit message that mentions push is one quoted word and doesn't count. Words are
# read one at a time (no regex backtracking on long commands)
_GIT_EXE = re.compile(r"(^|[\\/])git(\.exe)?$", re.I)
# grouping ( ) { } and `...` start a new command too, as in (git push) or $(git push)
_SEPARATORS = set(";&|\n(){}`")
_SHELL_WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s;&|(){}`]+|[;&|\n(){}`]")
_GH_UPLOAD = re.compile(r"\bgh(\.exe)?\s+(repo\s+(create|fork|sync|edit|rename|delete)|pr\s+(create|merge)|"
                        r"release\s+(create|upload)|gist\s+create|api\b)")
_GITHUB_HOSTS = re.compile(r"^https?://([^/]+\.)?(github\.com|githubusercontent\.com)(:\d+)?(/|$)", re.I)
GITHUB_TOOLS = {"rsi_suggest"}  # files an issue in Justin's Jarvis repository
NO_GITHUB = ("OpenClaw doesn't upload to GitHub: Justin's rule is that client work and other people's code never go "
             "to his GitHub. Keep the work on this computer and tell Justin it's ready; he decides where it goes.")


def github_upload(tool: str, arguments: dict) -> bool:
    """True when the call would send code or changes to GitHub (a git push, a gh repo/PR/release/api call, or a
    write to GitHub's API)."""
    if tool == "run_command":
        command = str(arguments.get("command") or "")
        return _git_upload(command) or bool(_GH_UPLOAD.search(command.lower()))
    if tool in GITHUB_TOOLS:
        return True
    if tool == "send_api":
        return bool(_GITHUB_HOSTS.match(str(arguments.get("url") or "").strip()))
    return False


def _git_upload(command: str) -> bool:
    """True when a git in the command runs push or remote add/set-url."""
    git = remote = False
    for raw in _SHELL_WORD.findall(command):
        if raw in _SEPARATORS:
            git = remote = False
            continue
        word = raw.strip("\"'").lower()
        if _GIT_EXE.search(word):
            git, remote = True, False
        elif git and (word == "push" or (remote and word in ("add", "set-url"))):
            return True
        elif git and word == "remote":
            remote = True
    return False


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

# The feature areas Jarvis's overview shows; the tools in none of them are the core book, voice, memory, settings
# and upgrade tools.
AREAS = (
    ("Computer: files, commands, downloads, GitHub", "COMPUTER_DECLARATIONS"),
    ("Planner, reminders and alarm", "PLANNER_DECLARATIONS"),
    ("Desktop control: screen, mouse, keyboard, programs", "DESKTOP_DECLARATIONS"),
    ("Research and the 24/7 researcher", "RESEARCH_DECLARATIONS"),
    ("AI Tutor", "TUTOR_DECLARATIONS"),
    ("2 a Million (practice money)", "MILLION_DECLARATIONS"),
    ("NEXUS: web explorer, facts, models, releases, Collective", "NEXUS_DECLARATIONS"),
    ("Phone app", "PHONE_DECLARATIONS"),
    ("Android phone control", "PHONE_DEVICE_DECLARATIONS"),
    ("Games", "GAME_DECLARATIONS"),
    ("Imagination game", "IMAGINATION_DECLARATIONS"),
    ("The Matter Compiler game", "MATTER_DECLARATIONS"),
    ("Agent S computer-use agent", "AGENT_S_DECLARATIONS"),
    ("Game studio apps: Godot, Blender, Krita, Material Maker", "STUDIO_DECLARATIONS"),
    ("Asset repository and factory, five game slots, five AceBot Films film slots", "ASSET_REPO_DECLARATIONS"),
    ("InsanePrime game studio", "INSANEPRIME_DECLARATIONS"),
    ("Tell Jarvis work queue and plan gate", "WORK_DECLARATIONS"),
    ("GitHub scout and parts catalog", "SCOUT_DECLARATIONS"),
    ("Suggestions for Jarvis's self-improvement", "SUGGESTION_DECLARATIONS"),
    ("Sports Betting (play money) and Kalshi data", "BETTING_DECLARATIONS"),
)
CORE_AREA = "Books, writing, audiobooks, voices, memory, settings, upgrades"

BRIDGE_TOOLS = [
    {"name": "jarvis_overview",
     "description": "What Jarvis can do: his feature areas with how many tools each has and a few of their names, "
                    "and whether OpenClaw has full control (changes run without asking Justin).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "jarvis_find_tools",
     "description": "Find Jarvis's tools for a job by plain words (e.g. 'write chapters', 'set a reminder', "
                    "'2 a million plans', 'run a command'), or get exact tools by name. Returns each tool's name, "
                    "what it does, its permission level and its JSON arguments. Call this before jarvis_use.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "what you want to do, in plain words"},
         "names": {"type": "array", "items": {"type": "string"}, "description": "exact tool names to fetch"},
         "limit": {"type": "integer", "description": f"how many tools (default {FIND_LIMIT}, at most {FIND_MAX})"}}}},
    {"name": "jarvis_use",
     "description": "Run one of Jarvis's tools with its arguments (look it up with jarvis_find_tools first). "
                    "A result with needs_approval means Justin was asked on screen and on Telegram; tell him "
                    "and don't call it again.",
     "inputSchema": {"type": "object", "properties": {
         "tool": {"type": "string", "description": "the Jarvis tool's exact name"},
         "arguments": {"type": "object", "description": "the tool's arguments, as its schema says"}},
         "required": ["tool"]}},
]


def bridge_token(home: Path) -> str:
    """The bridge's bearer token, made once and sealed for this Windows user."""
    path = Path(home) / "openclaw_bridge.key"
    if path.exists():
        try:
            token = unseal(path.read_bytes()).decode().strip()
            if len(token) >= 32:
                return token
        except Exception:
            log.warning("openclaw bridge: the saved token couldn't be read; making a new one")
    token = secrets.token_urlsafe(32)
    write_sealed(path, token.encode())
    return token


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(w) > 1]


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class JarvisBridge:
    """Serves `tools` (a ToolBox) to OpenClaw on 127.0.0.1:`port`/mcp."""

    def __init__(self, tools, token: Callable[[], str], openclaw_control: Callable[[], bool] = lambda: False,
                 port: int = PORT, host: str = "127.0.0.1", version: str = ""):
        self.tools, self.token, self.openclaw_control = tools, token, openclaw_control
        self.host, self.requested_port, self.port, self.version = host, port, port, version
        self.calls = 0
        self.error = ""
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # ---- running -----------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}{PATH}"

    def start(self) -> bool:
        with self._lock:
            if self._server is not None:
                return True
            bridge = self

            class Handler(_Handler):
                owner = bridge

            try:
                server = _Server((self.host, self.requested_port), Handler)
            except OSError as exc:
                self.error = f"port {self.requested_port} is busy ({exc.strerror or exc})"
                log.warning("openclaw bridge: %s", self.error)
                return False
            server.daemon_threads = True
            self._server, self.error = server, ""
            self.port = server.server_address[1]
            self._thread = threading.Thread(target=server.serve_forever, name="jarvis-openclaw-bridge", daemon=True)
            self._thread.start()
            log.info("openclaw bridge on %s", self.url)
            return True

    def stop(self) -> None:
        with self._lock:
            server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()

    def status(self) -> dict:
        return {"running": self.running, "url": self.url if self.running else "", "error": self.error,
                "calls": self.calls}

    def authorized(self, header: str) -> bool:
        given = header[7:].strip() if header.lower().startswith("bearer ") else ""
        try:
            expected = self.token() or ""
        except Exception:
            log.exception("openclaw bridge: token unavailable")
            return False
        return bool(given and expected) and hmac.compare_digest(given.encode(), expected.encode())

    # ---- the catalog ---------------------------------------------------------------------------------------
    def _offered(self) -> list[dict]:
        return [d for d in self.tools.declarations() if not d["name"].startswith(HIDDEN_PREFIX)]

    def describe(self, decl: dict) -> dict:
        name = decl["name"]
        level = level_of(name)
        return {"name": name, "description": decl.get("description", ""),
                "permission": LEVEL_LABELS.get(level, level) + (" (always asks Justin)" if name in ALWAYS_ASK else ""),
                "arguments": to_json_schema(decl.get("parameters") or {"type": "OBJECT"})}

    def overview(self) -> dict:
        offered = {d["name"] for d in self._offered()}
        areas, seen = [], set()
        for title, attr in AREAS:
            names = [d["name"] for d in getattr(toolbox, attr, []) if d["name"] in offered]
            seen.update(names)
            if names:
                areas.append({"area": title, "tools": len(names), "examples": names[:6]})
        core = [n for n in sorted(offered) if n not in seen]
        areas.insert(0, {"area": CORE_AREA, "tools": len(core), "examples": core[:8]})
        return {"app": "Jarvis Book Writer", "tools": len(offered), "areas": areas,
                "openclaw_full_control": bool(self.openclaw_control()),
                "always_asks": list(ALWAYS_ASK),
                "how": "Find the tools for a job with jarvis_find_tools, then run one with jarvis_use."}

    def find(self, query: str = "", names: Optional[list] = None, limit: Optional[int] = None) -> dict:
        offered = self._offered()
        limit = max(1, min(FIND_MAX, int(limit or FIND_LIMIT)))
        if names:
            wanted = {str(n) for n in names}
            found = [d for d in offered if d["name"] in wanted]
            missing = sorted(wanted - {d["name"] for d in found})
            out = {"tools": [self.describe(d) for d in found]}
            if missing:
                out["unknown"] = missing
            return out
        words = _words(query)
        if not words:
            return {"error": "say what you want to do (query) or give exact tool names (names)"}
        scored = []
        for d in offered:
            name_words, desc = _words(d["name"].replace("_", " ")), " ".join(_words(d.get("description", "")))
            score = sum(3 * (w in name_words) + (w in desc) for w in words)
            score += sum(2 for w in words if any(n.startswith(w) or w.startswith(n) for n in name_words if len(n) > 3))
            if score:
                scored.append((-score, d["name"], d))
        scored.sort(key=lambda t: (t[0], t[1]))
        return {"tools": [self.describe(d) for _, _, d in scored[:limit]],
                "matched": len(scored)}

    def use(self, tool: str, arguments: Optional[dict] = None) -> dict:
        tool = str(tool or "").strip()
        if not tool:
            return {"error": "give the tool's name"}
        if tool.startswith(HIDDEN_PREFIX):
            return {"error": f"{tool} is Jarvis's way to reach OpenClaw; OpenClaw can't call it"}
        if arguments is not None and not isinstance(arguments, dict):
            return {"error": "arguments must be a JSON object"}
        if tool not in {d["name"] for d in self.tools.declarations()}:
            return {"error": f"Jarvis has no tool called {tool} here; look it up with jarvis_find_tools"}
        if github_upload(tool, arguments or {}):
            log.info("openclaw bridge: refused a GitHub upload through %s", tool)
            return {"error": NO_GITHUB, "refused": "github_upload"}
        self.calls += 1
        result = self.tools.call(tool, arguments or {}, source=OPENCLAW)
        if isinstance(result, dict) and result.get("needs_approval"):
            result = {**result, "for_openclaw": "Justin was asked to say yes or no. Tell him; don't call it again."}
        return result if isinstance(result, dict) else {"result": result}

    # ---- JSON-RPC --------------------------------------------------------------------------------------------
    def handle(self, message) -> Optional[dict]:
        """One JSON-RPC message; None for a notification (no reply)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": -32600, "message": "invalid request"}}
        has_id = "id" in message
        try:
            result = self._method(message["method"], message.get("params") or {})
        except RpcError as exc:
            return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": exc.code, "message": exc.message}} \
                if has_id else None
        except Exception:
            log.exception("openclaw bridge: %s failed", message["method"])
            return {"jsonrpc": "2.0", "id": message.get("id"),
                    "error": {"code": -32603, "message": "Jarvis hit an internal error"}} if has_id else None
        return {"jsonrpc": "2.0", "id": message["id"], "result": result} if has_id else None

    def _method(self, method: str, params: dict) -> dict:
        if not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {"protocolVersion": asked if isinstance(asked, str) and asked else DEFAULT_PROTOCOL,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "jarvis", "title": "Jarvis Book Writer", "version": self.version or "1"},
                    "instructions": INSTRUCTIONS}
        if method == "ping" or method.startswith("notifications/"):
            return {}
        if method == "tools/list":
            return {"tools": BRIDGE_TOOLS}
        if method == "tools/call":
            return self._call(params.get("name"), params.get("arguments") or {})
        raise RpcError(-32601, f"unknown method {method}")

    def _call(self, name, args) -> dict:
        if not isinstance(args, dict):
            raise RpcError(-32602, "arguments must be an object")
        if name == "jarvis_overview":
            out = self.overview()
        elif name == "jarvis_find_tools":
            out = self.find(args.get("query", ""), args.get("names"), args.get("limit"))
        elif name == "jarvis_use":
            out = self.use(args.get("tool", ""), args.get("arguments"))
        else:
            raise RpcError(-32602, f"unknown tool {name}")
        text = json.dumps(out, ensure_ascii=False, default=str)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f" ... [cut: the full result was {len(text)} characters]"
        failed = isinstance(out, dict) and "error" in out and len(out) <= 2
        return {"content": [{"type": "text", "text": text}], "isError": failed}


class _Server(ThreadingHTTPServer):
    """On Windows SO_REUSEADDR lets a second program bind a port that is already listening, so the bridge asks for
    the port to itself instead."""

    if sys.platform == "win32":
        allow_reuse_address = False

        def server_bind(self) -> None:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    owner: JarvisBridge
    protocol_version = "HTTP/1.1"
    server_version = "JarvisBridge"
    sys_version = ""

    def log_message(self, fmt, *args):  # never log headers (the token) or bodies
        pass

    def _send(self, status: int, body=None, extra: Optional[dict] = None) -> None:
        data = b"" if body is None else json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        origin = (self.headers.get("Origin") or "").strip().lower()
        origin_host = re.sub(r"^[a-z]+://", "", origin).split("/")[0].rsplit(":", 1)[0].strip("[]")
        if host not in LOCAL_HOSTS or (origin and origin_host not in LOCAL_HOSTS):
            self._send(403, {"error": "local requests only"})
            return False
        if self.path.split("?")[0] != PATH:
            self._send(404, {"error": "unknown path"})
            return False
        if not self.owner.authorized(self.headers.get("Authorization", "")):
            self._send(401, {"error": "a valid bearer token is required"}, {"WWW-Authenticate": "Bearer"})
            return False
        return True

    def do_GET(self):  # no server-sent stream: the spec lets a server answer 405 here
        if self._allowed():
            self._send(405, {"error": "use POST"}, {"Allow": "POST"})

    def do_DELETE(self):
        if self._allowed():
            self._send(405, {"error": "use POST"}, {"Allow": "POST"})

    def do_POST(self):
        if not self._allowed():
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._send(413 if length > MAX_BODY else 400,
                              {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "send one JSON body"}})
        try:
            message = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not JSON"}})
        if isinstance(message, list):
            replies = [r for r in (self.owner.handle(m) for m in message) if r is not None]
            return self._send(200, replies) if replies else self._send(202)
        reply = self.owner.handle(message)
        return self._send(200, reply) if reply is not None else self._send(202)
