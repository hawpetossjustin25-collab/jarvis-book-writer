"""OpenClaw inside Jarvis: the bridge (MCP over HTTP), the gate's OpenClaw full control, the Ergo-only config,
the gateway's life, the Telegram route ("OpenClaw ..."), Jarvis's openclaw_* tools and the OpenClaw tab. No real OpenClaw,
Ergo or Telegram is reached: OpenClaw's process and HTTP are fakes."""
import hashlib
import json
import os
import subprocess
import sys
import time

import pytest
import requests

from conftest import hardware
from fakes import FakeGemini
from jarvis_books.assistant.chat import Assistant
from jarvis_books.assistant.permissions import ALWAYS_ASK, OPENCLAW, PermissionGate
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.jobs import JobManager
from jarvis_books.openclaw import manager as mgr
from jarvis_books.openclaw.bridge import MAX_RESULT_CHARS, JarvisBridge, bridge_token
from jarvis_books.openclaw.manager import (OpenClawClient, OpenClawError, OpenClawManager, ergo_only, find_openclaw,
                                         gateway_env)
from jarvis_books.keystore import unseal
from jarvis_books.llm.ergo import ERGO_URL, MODEL
from jarvis_books.studio import Studio
from jarvis_books.telegram_relay import BOOK, OPENCLAW as RELAY_OPENCLAW, TelegramRelay
from test_telegram import msg, paired, wait_until

TOKEN = "t" * 43
ERGO_SECRET = "ergo-secret-value-never-written"


# ---- the gate ---------------------------------------------------------------------------------------------
def test_openclaw_full_control_only_covers_openclaw_calls_and_never_the_always_ask_tools():
    gate = PermissionGate()
    on = {"v": False}
    gate.openclaw_control = lambda: on["v"]
    assert gate.decide("run_command", OPENCLAW) == "ask"
    on["v"] = True
    assert gate.decide("run_command", OPENCLAW) == "auto"
    assert gate.decide("run_command") == "ask" and gate.decide("run_command", "telegram") == "ask"
    for tool in ALWAYS_ASK:
        assert gate.decide(tool, OPENCLAW) == "ask"
    assert gate.decide("list_books", OPENCLAW) == "free"


def test_a_broken_openclaw_switch_means_ask():
    gate = PermissionGate()
    gate.openclaw_control = lambda: 1 / 0
    assert gate.decide("write_file", OPENCLAW) == "ask"


# ---- the bridge -------------------------------------------------------------------------------------------
class FakeTools:
    def __init__(self, decls, result=None):
        self.decls, self.result, self.calls = decls, result, []

    def declarations(self):
        return self.decls

    def call(self, name, args, source="ai"):
        self.calls.append((name, args, source))
        return self.result if self.result is not None else {"ok": name}


DECLS = [
    {"name": "write_chapters", "description": "Write the next chapters of a book.",
     "parameters": {"type": "OBJECT", "properties": {"book": {"type": "STRING"}, "count": {"type": "INTEGER"}}}},
    {"name": "add_reminder", "description": "Set a reminder for a time.",
     "parameters": {"type": "OBJECT", "properties": {"text": {"type": "STRING"}}, "required": ["text"]}},
    {"name": "run_command", "description": "Run a command in the terminal.",
     "parameters": {"type": "OBJECT", "properties": {"command": {"type": "STRING"}}, "required": ["command"]}},
    {"name": "openclaw_task", "description": "Hand a job to OpenClaw.",
     "parameters": {"type": "OBJECT", "properties": {"task": {"type": "STRING"}}}},
]


@pytest.fixture
def served():
    tools = FakeTools(DECLS)
    bridge = JarvisBridge(tools, lambda: TOKEN, lambda: True, port=0)
    assert bridge.start()
    yield bridge, tools
    bridge.stop()


def rpc(bridge, method, params=None, id_=1, token=TOKEN, headers=None):
    body = {"jsonrpc": "2.0", "method": method, **({"id": id_} if id_ is not None else {}),
            **({"params": params} if params is not None else {})}
    return requests.post(bridge.url, json=body, timeout=5,
                         headers={"Authorization": f"Bearer {token}", **(headers or {})})


def tool_json(resp):
    result = resp.json()["result"]
    return json.loads(result["content"][0]["text"]), result["isError"]


def test_bridge_needs_the_token_a_local_host_and_no_web_page(served):
    bridge, tools = served
    assert rpc(bridge, "ping", token="wrong").status_code == 401
    assert requests.post(bridge.url, json={}, timeout=5).status_code == 401
    assert rpc(bridge, "ping", headers={"Host": "evil.example:80"}).status_code == 403
    assert rpc(bridge, "ping", headers={"Origin": "https://evil.example"}).status_code == 403
    assert rpc(bridge, "ping", headers={"Origin": "http://localhost:3000"}).status_code == 200
    assert requests.post(bridge.url.replace("/mcp", "/other"), timeout=5,
                         headers={"Authorization": f"Bearer {TOKEN}"}, json={}).status_code == 404
    assert requests.get(bridge.url, timeout=5, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 405
    bad = requests.post(bridge.url, data=b"{nope", timeout=5, headers={"Authorization": f"Bearer {TOKEN}",
                                                                       "Content-Type": "application/json"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
    assert tools.calls == []


def test_bridge_speaks_mcp(served):
    bridge, _ = served
    init = rpc(bridge, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                      "clientInfo": {"name": "openclaw", "version": "1.0.3"}}).json()["result"]
    assert init["protocolVersion"] == "2025-03-26" and init["serverInfo"]["name"] == "jarvis"
    assert "tools" in init["capabilities"] and "jarvis_find_tools" in init["instructions"]
    assert rpc(bridge, "initialize", {}).json()["result"]["protocolVersion"]
    note = rpc(bridge, "notifications/initialized", id_=None)
    assert note.status_code == 202 and note.content == b""
    listed = rpc(bridge, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in listed] == ["jarvis_overview", "jarvis_find_tools", "jarvis_use"]
    assert all(t["inputSchema"]["type"] == "object" for t in listed)
    assert rpc(bridge, "nope").json()["error"]["code"] == -32601
    assert rpc(bridge, "tools/call", {"name": "nope"}).json()["error"]["code"] == -32602
    batch = requests.post(bridge.url, timeout=5, headers={"Authorization": f"Bearer {TOKEN}"},
                          json=[{"jsonrpc": "2.0", "id": 7, "method": "ping"},
                                {"jsonrpc": "2.0", "method": "notifications/initialized"}]).json()
    assert batch == [{"jsonrpc": "2.0", "id": 7, "result": {}}]
    assert rpc(bridge, "ping", id_=3).json() == {"jsonrpc": "2.0", "id": 3, "result": {}}
    bad = requests.post(bridge.url, timeout=5, headers={"Authorization": f"Bearer {TOKEN}"}, json={"id": 4}).json()
    assert bad["error"]["code"] == -32600


def test_find_returns_real_schemas_and_hides_openclaw_own_tools(served):
    bridge, _ = served
    found, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools",
                                                      "arguments": {"query": "write the next chapters"}}))
    assert not err and found["tools"][0]["name"] == "write_chapters"
    assert found["tools"][0]["arguments"] == {"type": "object", "properties": {"book": {"type": "string"},
                                                                               "count": {"type": "integer"}}}
    assert found["tools"][0]["permission"] == "Change"
    by_name, _ = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools",
                                                      "arguments": {"names": ["run_command", "openclaw_task", "x"]}}))
    assert [t["name"] for t in by_name["tools"]] == ["run_command"] and by_name["unknown"] == ["openclaw_task", "x"]
    openclaw, _ = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools", "arguments": {"query": "openclaw"}}))
    assert all(not t["name"].startswith("openclaw_") for t in openclaw["tools"])
    empty, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools", "arguments": {}}))
    assert err and "query" in empty["error"]


def test_use_runs_the_tool_through_the_gate_as_openclaw(served):
    bridge, tools = served
    out, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_use", "arguments": {
        "tool": "add_reminder", "arguments": {"text": "call mom"}}}))
    assert not err and out == {"ok": "add_reminder"}
    assert tools.calls == [("add_reminder", {"text": "call mom"}, OPENCLAW)] and bridge.calls == 1
    for args in ({"tool": "openclaw_task", "arguments": {"task": "x"}}, {"tool": "made_up"}, {"tool": ""},
                 {"tool": "add_reminder", "arguments": "text"}):
        out, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_use", "arguments": args}))
        assert err and out["error"]
    assert len(tools.calls) == 1


def test_use_explains_a_question_to_justin_and_cuts_huge_results():
    tools = FakeTools(DECLS, {"needs_approval": True, "request_id": 5, "summary": "run a command"})
    bridge = JarvisBridge(tools, lambda: TOKEN)
    out = bridge.use("run_command", {"command": "dir"})
    assert out["needs_approval"] and "don't call it again" in out["for_openclaw"]
    tools.result = {"text": "x" * (MAX_RESULT_CHARS * 2)}
    text = bridge._call("jarvis_use", {"tool": "run_command", "arguments": {"command": "dir"}})["content"][0]["text"]
    assert len(text) < MAX_RESULT_CHARS + 200 and text.endswith("characters]")


def test_bridge_refuses_a_busy_port_and_its_token_is_sealed(tmp_path):
    first = JarvisBridge(FakeTools(DECLS), lambda: TOKEN, port=0)
    assert first.start()
    try:
        second = JarvisBridge(FakeTools(DECLS), lambda: TOKEN, port=first.port)
        assert not second.start() and "busy" in second.status()["error"]
    finally:
        first.stop()
    assert not first.running
    token = bridge_token(tmp_path)
    assert len(token) >= 32 and bridge_token(tmp_path) == token
    raw = (tmp_path / "openclaw_bridge.key").read_bytes()
    assert token.encode() not in raw and unseal(raw).decode() == token
    (tmp_path / "openclaw_bridge.key").write_bytes(b"plain:!!")
    assert bridge_token(tmp_path) != token


# ---- Ergo-only config ----------------------------------------------------------------------------------------
def test_config_is_ergo_only_with_no_fallback_and_keeps_other_settings(tmp_path):
    old = {"models": {"providers": {"openai": {"apiKey": "sk"}, "anthropic": {}}},
           "agents": {"defaults": {"model": {"primary": "openai/gpt", "fallbacks": ["anthropic/claude"]},
                                   "imageModel": "openai/img", "thinkingDefault": "low"},
                      "entries": {"work": {"model": "anthropic/claude", "workspace": "/w"}, "plain": {"name": "p"}}},
           "tools": {"deny": ["browser"], "exec": {"mode": "full"}},
           "gateway": {"auth": {"mode": "token", "token": "saved-secret"}, "port": 1,
                       "http": {"endpoints": {"responses": {"enabled": True}}}},
           "channels": {"telegram": {"botToken": "x"}, "discord": {"enabled": False}},
           "mcp": {"servers": {"github": {"command": "npx"}}}, "session": {"scope": "per-sender"}}
    cfg = ergo_only(old, "http://127.0.0.1:8771/mcp", tmp_path / "ws", 18799)
    assert list(cfg["models"]["providers"]) == ["ergo"]
    ergo = cfg["models"]["providers"]["ergo"]
    assert ergo["baseUrl"] == ERGO_URL and ergo["apiKey"] == "${ERGO_API_KEY}" and ergo["api"] == "openai-completions"
    assert [m["id"] for m in ergo["models"]] == [MODEL] and ergo["models"][0]["contextWindow"] == 1_000_000
    d = cfg["agents"]["defaults"]
    assert d["model"] == {"primary": f"ergo/{MODEL}", "fallbacks": []} and "imageModel" not in d
    assert d["skipBootstrap"] is True and d["workspace"] == str(tmp_path / "ws") and d["thinkingDefault"] == "low"
    assert cfg["agents"]["entries"]["work"] == {"model": {"primary": f"ergo/{MODEL}", "fallbacks": []}, "workspace": "/w"}
    assert cfg["agents"]["entries"]["plain"] == {"name": "p"}
    assert cfg["tools"]["exec"] == {"mode": "deny"} and cfg["tools"]["deny"][0] == "browser"
    assert {"group:runtime", "group:fs", "group:automation"} <= set(cfg["tools"]["deny"])
    g = cfg["gateway"]
    assert g["auth"] == {"mode": "token"} and g["bind"] == "loopback" and g["port"] == 18799 and g["mode"] == "local"
    assert g["http"]["endpoints"] == {"responses": {"enabled": True}, "chatCompletions": {"enabled": True}}
    assert cfg["channels"] == {"discord": {"enabled": False}}
    assert cfg["mcp"]["servers"]["github"] == {"command": "npx"}
    jarvis = cfg["mcp"]["servers"]["jarvis"]
    assert jarvis["url"] == "http://127.0.0.1:8771/mcp" and jarvis["transport"] == "streamable-http"
    assert jarvis["headers"] == {"Authorization": "Bearer ${JARVIS_BRIDGE_TOKEN}"}
    assert cfg["plugins"]["entries"]["memory-core"]["config"]["dreaming"]["enabled"] is False
    assert cfg["session"] == {"scope": "per-sender"}
    assert old["agents"]["defaults"]["model"]["fallbacks"] == ["anthropic/claude"]  # the input isn't changed
    assert ergo_only("not a dict", "u", tmp_path)["agents"]["defaults"]["model"]["fallbacks"] == []


def test_gateway_environment_has_ergo_and_no_telegram_or_other_model_keys(tmp_path):
    base = {"PATH": "/bin", "TELEGRAM_BOT_TOKEN": "bot", "TELEGRAM_ALLOWED_USERS": "1", "GEMINI_API_KEY": "g",
            "AWS_BEARER_TOKEN_BEDROCK": "b", "JARVIS_ERGO_KEY": "j", "OPENROUTER_API_KEY": "o", "GROQ_API_KEY": "q",
            "OPENCLAW_PROFILE": "other", "OPENCLAW_GATEWAY_PASSWORD": "pw", "DISCORD_BOT_TOKEN": "d",
            "JARVIS_GEMINI_KEY": "jg", "JARVIS_GROQ_KEY": "jq", "GITHUB_TOKEN": "gh", "SOME_SERVICE_SECRET": "s",
            "HOME": "/home/j"}
    env = gateway_env(base, tmp_path, ERGO_SECRET, "gw" * 20, TOKEN)
    assert env["PATH"] == "/bin" and env["ERGO_API_KEY"] == ERGO_SECRET and env["OPENCLAW_HOME"] == str(tmp_path)
    assert env["OPENCLAW_STATE_DIR"] == str(tmp_path / "state")
    assert env["OPENCLAW_CONFIG_PATH"] == str(tmp_path / "openclaw.json")
    assert env["JARVIS_BRIDGE_TOKEN"] == TOKEN and env["OPENCLAW_GATEWAY_TOKEN"] == "gw" * 20
    for gone in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USERS", "GEMINI_API_KEY", "AWS_BEARER_TOKEN_BEDROCK",
                 "JARVIS_ERGO_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "OPENCLAW_PROFILE",
                 "OPENCLAW_GATEWAY_PASSWORD", "DISCORD_BOT_TOKEN", "JARVIS_GEMINI_KEY", "JARVIS_GROQ_KEY",
                 "GITHUB_TOKEN", "SOME_SERVICE_SECRET"):
        assert gone not in env
    assert env["HOME"] == "/home/j"
    (tmp_path / "node" / "bin").mkdir(parents=True)
    assert gateway_env(base, tmp_path, "", "", "")["PATH"].split(os.pathsep)[0] in (
        str(tmp_path / "node"), str(tmp_path / "node" / "bin"))


# ---- the manager ---------------------------------------------------------------------------------------------
class FakeBridge:
    url, error = "http://127.0.0.1:8771/mcp", ""

    def __init__(self, ok=True):
        self.ok, self.started = ok, 0

    def start(self):
        self.started += 1
        return self.ok

    def token(self):
        return TOKEN

    def status(self):
        return {"running": True, "url": self.url, "error": "", "calls": 0}


class FakeClient:
    def __init__(self, healthy=False, ours=False):
        self._healthy, self._ours = healthy, ours
        self.asked = []
        self.answer = "Done, Justin."

    def healthy(self):
        return self._healthy

    def ours(self):
        self.checked = getattr(self, "checked", 0) + 1
        return self._ours

    def chat(self, text, session_id, timeout=0):
        self.asked.append((text, session_id))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class FakeProc:
    def __init__(self, client, comes_up=True, dies=False):
        self.pid, self.client, self.comes_up, self.dies = 4242, client, comes_up, dies
        self.waited = self.killed = False

    def poll(self):
        if self.comes_up:
            self.client._healthy = self.client._ours = True
        return 1 if self.dies else None

    def wait(self, timeout=None):
        self.waited = True
        return 0

    def kill(self):
        self.killed = True


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def manager(tmp_path, monkeypatch, installed=True, key=ERGO_SECRET, enabled=True, client=None, proc=None, bridge=None,
            alive=True):
    client = client or FakeClient()
    started = []

    def popen(cmd, **kw):
        started.append((cmd, kw))
        return proc(client) if proc else FakeProc(client)

    ended = []
    monkeypatch.setattr(mgr, "_end", lambda pid, run: ended.append(pid))
    clock = Clock()
    m = OpenClawManager(tmp_path, lambda: key, bridge or FakeBridge(), lambda: enabled,
                      finder=lambda home: ["/opt/node", "/opt/openclaw.mjs"] if installed else None, popen=popen,
                      run=lambda *a, **k: subprocess.CompletedProcess(a, 0, "OpenClaw 2026.12.11 (15f856a)\nmore\n"),
                      client=client, clock=clock, sleep=clock.sleep, start_wait_s=20, pid_alive=lambda pid: alive)
    # Tests never inspect the real process table; individual tests can override these.
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: [])
    return m, client, started, ended


def own_gateway_cmdline(m):
    return m._gateway_cmd()


def test_gateway_command_matching_is_exact(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    own = own_gateway_cmdline(m)
    assert m._same_gateway_command(own)
    assert m._same_gateway_command([a.upper() if i == 0 else a for i, a in enumerate(own)])
    assert not m._same_gateway_command([*own, "--extra"])
    assert not m._same_gateway_command(own[:-1] + ["18790"])
    assert not m._same_gateway_command(["C:\\Windows\\system32\\not-openclaw.exe"])
    assert not m._same_gateway_command([])


def test_configure_writes_ergo_config_and_the_workspace_guide_but_no_secret(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    m.home.mkdir(parents=True)
    m.config_path.write_text(json.dumps({"agents": {"defaults": {"model": {"fallbacks": ["openai/gpt"]}}},
                                         "session": {"scope": "main"}}))
    m.configure()
    cfg = json.loads(m.config_path.read_text())
    assert cfg["agents"]["defaults"]["model"] == {"primary": f"ergo/{MODEL}", "fallbacks": []}
    assert cfg["session"] == {"scope": "main"} and cfg["gateway"]["port"] == m.port
    assert cfg["mcp"]["servers"]["jarvis"]["url"] == FakeBridge.url
    assert "openai/gpt" in (m.home / "openclaw.json.bak").read_text()
    assert "jarvis_find_tools" in (m.workspace / "AGENTS.md").read_text()
    m.config_path.write_text("{ json5: 'unreadable', }")
    m.configure()
    assert json.loads(m.config_path.read_text())["models"]["providers"]["ergo"]["baseUrl"] == ERGO_URL
    for path in m.home.rglob("*"):
        if path.is_file():
            assert ERGO_SECRET not in path.read_text(errors="replace") and TOKEN not in path.read_text(errors="replace")


def test_start_runs_the_gateway_hidden_with_the_keys_in_its_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot")
    m, client, started, ended = manager(tmp_path, monkeypatch)
    assert m.start() == {"running": True, "adopted": False}
    (cmd, kw), = started
    assert cmd == ["/opt/node", "/opt/openclaw.mjs", "gateway", "run", "--port", str(mgr.PORT), "--bind", "loopback",
                   "--auth", "token"] and kw["cwd"] == str(m.home)
    env = kw["env"]
    assert env["ERGO_API_KEY"] == ERGO_SECRET and env["OPENCLAW_HOME"] == str(m.home)
    assert env["JARVIS_BRIDGE_TOKEN"] == TOKEN and env["OPENCLAW_GATEWAY_TOKEN"] == m.api_key()
    assert "TELEGRAM_BOT_TOKEN" not in env
    if sys.platform == "win32":
        assert kw["creationflags"] & mgr.BELOW_NORMAL_PRIORITY_CLASS
    else:
        assert kw["start_new_session"]
    assert json.loads((m.home / "jarvis-gateway.json").read_text())["pid"] == 4242
    assert m.config_path.exists() and m.running
    assert m.start() == {"running": True, "adopted": False} and len(started) == 1  # already running
    m.stop()
    assert ended == [4242] and not (m.home / "jarvis-gateway.json").exists()
    client._healthy = client._ours = False
    m.stop()
    assert ended == [4242]  # nothing of Jarvis's is left to end


def test_start_adopts_a_gateway_that_takes_jarvis_key_and_stops_it_later(tmp_path, monkeypatch):
    m, client, started, ended = manager(tmp_path, monkeypatch, client=FakeClient(True, True))
    m.home.mkdir(parents=True)
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99, "port": 18799}))
    assert m.start() == {"running": True, "adopted": True} and started == []
    m.stop()
    assert ended == [99]


def test_windows_command_line_parser_reads_quoted_paths_without_crashing():
    parse = mgr._windows_argv
    assert parse('node "C:\\Program Files\\app\\x.mjs" gateway run') == [
        "node", "C:\\Program Files\\app\\x.mjs", "gateway", "run"]
    assert parse('node C:\\app\\x.mjs --port 18799') == ["node", "C:\\app\\x.mjs", "--port", "18799"]
    assert parse('"C:\\Program Files\\nodejs\\node.exe" "C:\\Jarvis Books\\openclaw.mjs"') == [
        "C:\\Program Files\\nodejs\\node.exe", "C:\\Jarvis Books\\openclaw.mjs"]
    assert parse("") == []
    # Backslash-quote escaping doesn't leave a stray quote token or crash.
    assert parse('a "b\\"c" d') == ["a", 'b"c', "d"]


def test_start_adopts_a_proven_own_orphan_when_the_saved_pid_is_dead(tmp_path, monkeypatch):
    m, client, started, ended = manager(tmp_path, monkeypatch, client=FakeClient(True, True), alive=False)
    m.home.mkdir(parents=True)
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99, "port": mgr.PORT}))
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [5804])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: own_gateway_cmdline(m))
    m.pid_alive = lambda pid: pid == 5804  # the orphan is alive; the stale PID is not
    assert m.running and client.checked >= 1  # the token proof, not just the port, says it is ours
    assert json.loads((m.home / "jarvis-gateway.json").read_text())["pid"] == 5804
    assert m.start() == {"running": True, "adopted": True} and started == []
    m.stop()
    assert ended == [5804] and not (m.home / "jarvis-gateway.json").exists()


def test_missing_state_adopts_a_proven_own_orphan(tmp_path, monkeypatch):
    m, client, started, ended = manager(tmp_path, monkeypatch, client=FakeClient(True, True))
    m.home.mkdir(parents=True)
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [5804])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: own_gateway_cmdline(m))
    assert m.running
    assert json.loads((m.home / "jarvis-gateway.json").read_text())["pid"] == 5804
    assert m.start() == {"running": True, "adopted": True} and started == []


def test_a_stale_pid_does_not_make_a_foreign_listener_ours(tmp_path, monkeypatch):
    client = FakeClient(healthy=True, ours=True)  # a different program answers on the port
    m, _, started, ended = manager(tmp_path, monkeypatch, client=client, alive=False)
    m.home.mkdir(parents=True)
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99}))
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [666])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: ["C:\\Windows\\system32\\not-openclaw.exe"])
    assert not m.running and getattr(client, "checked", 0) == 0
    with pytest.raises(OpenClawError, match="another program"):
        m.start()
    assert client.asked == [] and started == [] and ended == []
    assert json.loads((m.home / "jarvis-gateway.json").read_text())["pid"] == 99  # never rewrote it
    m.stop()
    assert ended == []


def test_a_dead_saved_pid_is_never_reused_without_the_token_proof(tmp_path, monkeypatch):
    client = FakeClient(healthy=True, ours=False)  # the port is ours-looking, but the token is refused
    m, _, started, ended = manager(tmp_path, monkeypatch, client=client, alive=False)
    m.home.mkdir(parents=True)
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99}))
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [5804])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: own_gateway_cmdline(m))
    m.pid_alive = lambda pid: pid == 5804
    assert not m.running
    with pytest.raises(OpenClawError, match="another program"):  # it never let go of the port
        m.start()
    assert started == [] and ended == [5804]  # Jarvis's own old gateway is ended, never adopted
    assert json.loads((m.home / "jarvis-gateway.json").read_text())["pid"] == 99


def test_jarvis_key_never_goes_to_a_process_jarvis_did_not_start(tmp_path, monkeypatch):
    client = FakeClient(healthy=True, ours=True)  # something else answers on OpenClaw's port
    m, _, started, ended = manager(tmp_path, monkeypatch, client=client)
    assert not m.running and getattr(client, "checked", 0) == 0
    with pytest.raises(OpenClawError, match="another program"):
        m.start()
    with pytest.raises(OpenClawError, match="another program"):
        m.ask("my private plans")
    assert client.asked == [] and getattr(client, "checked", 0) == 0 and started == []
    m.home.mkdir(parents=True, exist_ok=True)
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99}))
    m, _, _, ended = manager(tmp_path, monkeypatch, client=client, alive=False)  # that gateway is gone
    assert not m.running and getattr(client, "checked", 0) == 0
    m.stop()
    assert ended == []


def test_pid_alive():
    assert mgr._pid_alive(os.getpid()) and not mgr._pid_alive(0) and not mgr._pid_alive(2 ** 22 + 12345)


def test_start_problems_are_plain_and_nothing_is_left_running(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    with pytest.raises(OpenClawError, match="isn't installed"):
        m.start()
    m, _, started, _ = manager(tmp_path, monkeypatch, key=None)
    with pytest.raises(OpenClawError, match="Ergo"):
        m.start()
    assert started == []
    m, _, started, _ = manager(tmp_path, monkeypatch, bridge=FakeBridge(ok=False))
    with pytest.raises(OpenClawError, match="bridge"):
        m.start()
    m, _, started, _ = manager(tmp_path, monkeypatch, client=FakeClient(healthy=True, ours=False))
    with pytest.raises(OpenClawError, match="another program"):
        m.start()
    assert started == []
    m, _, _, _ = manager(tmp_path, monkeypatch, proc=lambda c: FakeProc(c, comes_up=False, dies=True))
    with pytest.raises(OpenClawError, match="stopped while starting"):
        m.start()
    assert m._proc is None and "stopped" in m.status()["error"]
    m, _, _, ended = manager(tmp_path, monkeypatch, proc=lambda c: FakeProc(c, comes_up=False))
    with pytest.raises(OpenClawError, match="in time"):
        m.start()
    assert ended == [4242] and m._proc is None


class SlowProc(FakeProc):
    """A gateway on a busy laptop: it writes a start-up step to its log every poll and answers after `up_after`."""

    def __init__(self, client, log, up_after):
        super().__init__(client, comes_up=False)
        self.log, self.polls, self.up_after = log, 0, up_after

    def poll(self):
        self.polls += 1
        with open(self.log, "a") as f:
            f.write(f"[gateway] startup phase {self.polls}\n")
        if self.polls >= self.up_after:
            self.client._healthy = self.client._ours = True
        return None


def test_a_slow_start_that_keeps_logging_is_waited_for_not_cut_off(tmp_path, monkeypatch):
    """Laptop: the gateway took 225 s at 100% CPU, so a fixed limit stopped good starts and began them again."""
    m, _, started, ended = manager(tmp_path, monkeypatch, proc=lambda c: SlowProc(c, m.gateway_log, up_after=90))
    assert m.start() == {"running": True, "adopted": False}
    assert len(started) == 1 and ended == [] and m.clock() > 1000 + m.start_wait_s
    m, _, _, ended = manager(tmp_path / "b", monkeypatch, proc=lambda c: SlowProc(c, m.gateway_log, up_after=10 ** 9))
    m.start_most_s = 100
    with pytest.raises(OpenClawError, match="in time"):
        m.start()
    assert ended == [4242] and 1000 + m.start_most_s <= m.clock() <= 1000 + m.start_most_s + 2


def test_stop_from_another_thread_ends_a_start_that_is_still_waiting(tmp_path, monkeypatch):
    """Quitting Jarvis while a slow start keeps logging doesn't wait up to 20 minutes for it."""
    m, _, _, ended = manager(tmp_path, monkeypatch, proc=lambda c: SlowProc(c, m.gateway_log, up_after=10 ** 9))
    m.sleep = lambda s: (m.clock.sleep(s), m.clock() > 1050 and m._quit.set())
    with pytest.raises(OpenClawError, match="in time"):
        m.start()
    assert ended == [4242] and m.clock() < 1060 and m._proc is None


def test_autostart_only_when_installed_turned_on_and_keyed(tmp_path, monkeypatch):
    for kw in ({"installed": False}, {"enabled": False}, {"key": None}):
        m, _, started, _ = manager(tmp_path, monkeypatch, **kw)
        m.autostart()
        assert started == []
    m, _, started, _ = manager(tmp_path, monkeypatch, proc=lambda c: FakeProc(c, comes_up=False, dies=True))
    m.autostart()  # never raises; the problem waits for the tab
    assert len(started) == 1 and "stopped" in m.error
    m, _, started, _ = manager(tmp_path, monkeypatch)
    m.autostart()
    assert len(started) == 1


def test_ask_starts_openclaw_and_keeps_the_conversation(tmp_path, monkeypatch):
    m, client, started, _ = manager(tmp_path, monkeypatch)
    assert m.ask("  write me a poem ", "telegram") == "Done, Justin."
    assert len(started) == 1 and client.asked == [("write me a poem", "jarvis-telegram")]
    assert [(h["who"], h["channel"]) for h in m.history] == [("you", "telegram"), ("openclaw", "telegram")]
    client.answer = OpenClawError("OpenClaw couldn't answer (Ergo said no)")
    with pytest.raises(OpenClawError, match="Ergo said no"):
        m.ask("again")
    assert m.history[-1]["who"] == "error"
    client.answer = ""
    assert "without a written answer" in m.ask("quiet")
    with pytest.raises(OpenClawError, match="nothing"):
        m.ask("  ")


def test_unavailable_says_why(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    assert "Install" in m.unavailable()
    with pytest.raises(OpenClawError, match="Install"):
        m.ask("hi")
    m, *_ = manager(tmp_path, monkeypatch, key=None)
    assert "Ergo" in m.unavailable()
    m, *_ = manager(tmp_path, monkeypatch, enabled=False)
    assert "turned off" in m.unavailable()
    m, *_ = manager(tmp_path, monkeypatch, enabled=False, client=FakeClient(True, True))
    m.home.mkdir(parents=True, exist_ok=True)
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99}))
    assert m.unavailable() is None  # started by hand: it still answers
    (m.home / "jarvis-gateway.json").unlink()
    m, *_ = manager(tmp_path, monkeypatch)
    assert m.unavailable() is None


def test_status_and_version(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    s = m.status()
    assert s["installed"] and s["version"] == "OpenClaw 2026.12.11 (15f856a)" and not s["running"]
    assert s["path"] == "/opt/openclaw.mjs" and s["port"] == mgr.PORT
    assert s["ergo_key"] and "Ergo 1.0, no fallback" in s["model"] and s["bridge"]["running"]
    assert ERGO_SECRET not in json.dumps(s)
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    assert m.status()["installed"] is False and m.status()["version"] == ""


def test_api_key_is_made_once_and_sealed(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    key = m.api_key()
    assert len(key) >= 32 and m.api_key() == key
    assert key.encode() not in (tmp_path / "openclaw_gateway.key").read_bytes()


class Download:
    def __init__(self, text="", body=b"", status=200):
        self.text, self.body, self.status = text, body, status

    def raise_for_status(self):
        if self.status != 200:
            raise requests.HTTPError(str(self.status))

    def iter_content(self, size):
        yield self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def node_zip(bad_path=False):
    import io
    import zipfile
    buf = io.BytesIO()
    inner = mgr.NODE_ZIP[:-4]
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{inner}/node.exe", b"MZ")
        zf.writestr(f"{inner}/npm.cmd", b"@echo off")
        if bad_path:
            zf.writestr("../escape.txt", b"x")
    return buf.getvalue()


class Http:
    def __init__(self, body, sums=None, fail=False):
        self.body, self.fail, self.got = body, fail, []
        digest = hashlib.sha256(body).hexdigest()
        self.sums = sums if sums is not None else f"{'0' * 64}  other.zip\n{digest}  {mgr.NODE_ZIP}\n"

    def get(self, url, **kw):
        self.got.append(url)
        if self.fail:
            raise requests.ConnectionError("offline")
        return Download(text=self.sums) if url.endswith("SHASUMS256.txt") else Download(body=self.body)


def test_install_checks_node_then_installs_the_pinned_package(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    monkeypatch.setattr(mgr.sys, "platform", "linux")
    with pytest.raises(OpenClawError, match="Windows"):
        m.install()
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    monkeypatch.setattr(mgr, "_hidden", lambda: {})
    ran, found = [], []
    m.finder = lambda home: found or None

    def run(cmd, **kw):
        ran.append((cmd, kw))
        if cmd[1:2] == ["install"]:
            found.extend(["node.exe", "openclaw.mjs"])
        return subprocess.CompletedProcess(cmd, 0, "OpenClaw 2026.12.11 (15f856a)\n")
    m.run, m.http = run, Http(node_zip())
    steps = []
    assert m.install(lambda p, msg: steps.append(msg)) == {"installed": True, "version": "OpenClaw 2026.12.11 (15f856a)"}
    assert m.http.got == [mgr.NODE_DIST + "SHASUMS256.txt", mgr.NODE_DIST + mgr.NODE_ZIP]
    node = m.home / "node"
    assert (node / "node.exe").read_bytes() == b"MZ" and not (m.home / mgr.NODE_ZIP).exists()
    cmd, kw = ran[0]
    assert cmd == [str(node / "npm.cmd"), "install", "--global", "--prefix", str(m.home / "npm"),
                   f"openclaw@{mgr.VERSION}", "--no-fund", "--no-audit"]
    assert kw["env"]["PATH"].startswith(str(node)) and "ERGO" not in json.dumps(steps)
    assert m.config_path.exists() and not m.installing and "Node.js" in steps[0]
    ran.clear()
    found.clear()
    m.install()  # Node.js is already there: only the package again
    assert m.http.got[2:] == [] and ran[0][0][1] == "install"


@pytest.mark.parametrize("http, said", [
    (lambda: Http(b"tampered", sums=f"{'0' * 64}  {mgr.NODE_ZIP}\n"), "checksum"),
    (lambda: Http(b"x", sums="nothing here"), "has no"),
    (lambda: Http(b"x", fail=True), "couldn't be downloaded"),
    (lambda: Http(node_zip(bad_path=True)), "outside its folder")])
def test_a_bad_node_download_is_never_used(tmp_path, monkeypatch, http, said):
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    ran = []
    m.run, m.http = (lambda cmd, **kw: ran.append(cmd)), http()
    with pytest.raises(OpenClawError, match=said):
        m.install()
    assert ran == [] and not (m.home / "node" / "node.exe").exists() and not m.installing
    assert not (m.home / mgr.NODE_ZIP).exists()


def test_install_failures_are_plain(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    monkeypatch.setattr(mgr, "_hidden", lambda: {})
    (m.home / "node").mkdir(parents=True)
    (m.home / "node" / "node.exe").write_bytes(b"MZ")
    m.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "")
    with pytest.raises(OpenClawError, match="code 1"):
        m.install()

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    m.run = slow
    with pytest.raises(OpenClawError, match="an hour"):
        m.install()
    assert not m.installing
    m.installing = True
    with pytest.raises(OpenClawError, match="already"):
        m.install()


def test_find_openclaw(tmp_path, monkeypatch):
    exe = tmp_path / "openclaw"
    exe.write_text("")
    monkeypatch.setenv("JARVIS_OPENCLAW", str(exe))
    assert find_openclaw(tmp_path) == [str(exe)]
    monkeypatch.setenv("JARVIS_OPENCLAW", str(tmp_path / "missing"))
    assert find_openclaw(tmp_path) is None
    monkeypatch.delenv("JARVIS_OPENCLAW")
    monkeypatch.setattr(mgr.shutil, "which", lambda name: None)
    assert find_openclaw(tmp_path) is None
    node = tmp_path / "node" / ("node.exe" if sys.platform == "win32" else "bin/node")
    entry = mgr.package_dir(tmp_path) / "openclaw.mjs"
    for f in (node, entry):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("")
    assert find_openclaw(tmp_path) == [str(node), str(entry)]
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    assert mgr.package_dir(tmp_path) == tmp_path / "npm" / "node_modules" / "openclaw"


# ---- the client ------------------------------------------------------------------------------------------------
class Resp:
    def __init__(self, status=200, data=None, text=None):
        self.status_code, self._data = status, data

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class Session:
    def __init__(self, *answers):
        self.answers, self.posts, self.gets = list(answers), [], []

    def post(self, url, **kw):
        self.posts.append((url, kw))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    def get(self, url, **kw):
        self.gets.append((url, kw))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_client_sends_the_session_and_key_and_reads_the_answer():
    s = Session(Resp(200, {"choices": [{"message": {"content": " Done. "}}]}))
    c = OpenClawClient(lambda: "k" * 40, 18799, session=s)
    assert c.chat("hi", "jarvis-tab") == "Done."
    url, kw = s.posts[0]
    assert url == "http://127.0.0.1:18799/v1/chat/completions"
    assert kw["headers"] == {"Authorization": "Bearer " + "k" * 40}
    assert kw["json"] == {"model": "openclaw/default", "user": "jarvis-tab",
                          "messages": [{"role": "user", "content": "hi"}]}


@pytest.mark.parametrize("answer, said", [
    (Resp(500, {"error": {"message": "Ergo is busy"}}), "Ergo is busy"),
    (Resp(502), "status 502"), (Resp(200, {"choices": []}), "couldn't read"),
    (requests.Timeout(), "too long"), (requests.ConnectionError(), "couldn't reach")])
def test_client_errors_are_plain(answer, said):
    c = OpenClawClient(lambda: "k" * 40, session=Session(answer))
    with pytest.raises(OpenClawError, match=said):
        c.chat("hi", "s")


def test_a_401_says_whose_key_was_refused(monkeypatch):
    """The gateway answers 401 both for a wrong Jarvis token and when Amazon refuses the Ergo key behind it."""
    for var in ("JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK"):
        monkeypatch.delenv(var, raising=False)
    gateway = OpenClawClient(lambda: "k" * 40, session=Session(Resp(401, {}), Resp(401)))
    with pytest.raises(OpenClawError, match="refused Jarvis's key"):
        gateway.chat("hi", "s")
    ergo = OpenClawClient(lambda: "k" * 40, session=Session(Resp(401, {}), Resp(200)))
    with pytest.raises(OpenClawError, match="Amazon refused the Ergo 1.0 key.*Settings under Ergo key"):
        ergo.chat("hi", "s")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "k" * 40)  # this key wins over Settings, so name it
    ergo = OpenClawClient(lambda: "k" * 40, session=Session(Resp(401, {}), Resp(200)))
    with pytest.raises(OpenClawError, match="AWS_BEARER_TOKEN_BEDROCK environment variable"):
        ergo.chat("hi", "s")


def test_client_health_and_ownership():
    s = Session(Resp(200), Resp(401), requests.ConnectionError(), Resp(200))
    c = OpenClawClient(lambda: "k" * 40, session=s)
    assert c.healthy() and not c.ours() and not c.healthy() and c.ours()
    assert s.gets[0][0].endswith("/healthz") and s.gets[1][0].endswith("/v1/models")
    assert s.gets[1][1]["headers"] == {"Authorization": "Bearer " + "k" * 40}


# ---- Telegram ------------------------------------------------------------------------------------------------------
def test_relay_routes_openclaw_messages_switches_and_replies(tmp_path):
    relay = TelegramRelay(tmp_path)
    assert relay.route("OpenClaw write me a poem") == (RELAY_OPENCLAW, "write me a poem")
    assert relay.route("open claw: check the news") == (RELAY_OPENCLAW, "check the news")
    assert relay.route("Open-Claw, list my books") == (RELAY_OPENCLAW, "list my books")
    assert relay.route("openclawian theory") == (BOOK, "openclawian theory")
    assert relay.route("switch to OpenClaw") == ("switch", RELAY_OPENCLAW)
    assert relay.route("what is the weather") == (RELAY_OPENCLAW, "what is the weather")
    assert relay.route("switch to book Jarvis") == ("switch", BOOK)
    relay.record(555, RELAY_OPENCLAW)
    assert relay.route("and tomorrow?", reply_to=555) == (RELAY_OPENCLAW, "and tomorrow?")
    relay.record(556, "hermes")  # a helper this Jarvis no longer has
    assert relay.route("still there?", reply_to=556) == (BOOK, "still there?")
    assert relay.listening(RELAY_OPENCLAW)


class FakeOpenClaw:
    def __init__(self, answer="Done, Justin.", why=None):
        self.answer, self.why, self.asked = answer, why, []

    def unavailable(self):
        return self.why

    def ask(self, text, channel):
        self.asked.append((text, channel))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def switch_box(library):
    tools = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    tools.openclaw = FakeOpenClaw(answer="The game Cube Run is made and its check passed.")
    return tools


def test_typed_switch_hands_the_laptop_chat_to_openclaw_and_back(switch_box, library, engine):
    from jarvis_books.assistant.agent_s_tools import OPENCLAW_NOTE, wants_jarvis, wants_openclaw
    a = Assistant(engine, library, switch_box)
    assert a.send("switch to OpenClaw").startswith("Zubzero Studio here")
    assert switch_box.active_assistant() == "openclaw" and switch_box.relay_note() == OPENCLAW_NOTE
    assert "openclaw_make_game" in OPENCLAW_NOTE  # a whole new game is built in stages, not one turn
    assert a.send("add a jump button to Cube Run") == "Zubzero Studio: The game Cube Run is made and its check passed."
    assert switch_box.openclaw.asked == [("add a jump button to Cube Run", "chat")]
    assert ToolBox(library, writer=None, index=None, jobs=switch_box.jobs,
                   gate=switch_box.gate).active_assistant() == "openclaw"  # kept across a restart
    assert a.send("switch back to Jarvis") == "Jarvis here again."
    assert switch_box.active_assistant() == "jarvis" and switch_box.relay_note() == ""
    for text in ("talk to open claw", "switch me to Open-Claw", "openclaw please"):
        assert wants_openclaw(text) and not wants_jarvis(text)
    assert not wants_openclaw("what is OpenClaw") and not wants_openclaw("have OpenClaw make a game")


def test_openclaw_problems_are_said_in_the_chat(switch_box, library, engine):
    a = Assistant(engine, library, switch_box)
    switch_box.openclaw.why = "OpenClaw isn't installed yet"
    assert a.send("talk to OpenClaw") == "Zubzero Studio can't take over: OpenClaw isn't installed yet"
    assert switch_box.active_assistant() == "jarvis"
    switch_box.openclaw.why = None
    a.send("talk to OpenClaw")
    switch_box.openclaw.answer = OpenClawError("OpenClaw didn't answer within 1800 seconds")
    assert a.send("build it") == "Zubzero Studio couldn't answer: OpenClaw didn't answer within 1800 seconds"
    assert switch_box.active_assistant() == "openclaw"


def test_a_yes_while_openclaw_has_the_chat_answers_its_question(switch_box, library, engine):
    a = Assistant(engine, library, switch_box)
    a.send("switch to OpenClaw")
    assert a.send("yes", decided={"approved": True}) == "Zubzero Studio: got your yes, carrying on."
    assert a.send("no", decided={"approved": False}) == "Zubzero Studio: okay, I won't do that."
    assert switch_box.openclaw.asked == []


def openclaw_bridge(library, tmp_path, openclaw):
    relay = TelegramRelay(tmp_path)
    b, api, gate = paired(library, relay=relay)
    b.openclaw = openclaw
    return b, api, relay


def test_telegram_openclaw_message_goes_to_openclaw_and_the_answer_comes_back(library, tmp_path):
    openclaw = FakeOpenClaw()
    b, api, relay = openclaw_bridge(library, tmp_path, openclaw)
    b.handle(api, msg("OpenClaw plan my week", uid=5))
    b.openclaw_thread.join(5)
    assert openclaw.asked == [("plan my week", "telegram")]
    assert api.texts() == ["[Zubzero Studio] Done, Justin."] and api.edits[0]["text"] == "[Zubzero Studio] Done, Justin."
    assert "typing" in api.actions
    first = api.sent[0]["message_id"]
    assert relay.route("more please", reply_to=first) == (RELAY_OPENCLAW, "more please")


def test_telegram_long_openclaw_answers_are_split_and_errors_are_plain(library, tmp_path):
    from jarvis_books.telegram import MESSAGE_LIMIT
    openclaw = FakeOpenClaw(answer="word " * 2000)
    b, api, relay = openclaw_bridge(library, tmp_path, openclaw)
    b.handle(api, msg("OpenClaw write a lot", uid=6))
    b.openclaw_thread.join(5)
    shown = api.texts()
    assert len(shown) >= 3 and all(len(t) <= MESSAGE_LIMIT for t in shown) and shown[0].startswith("[Zubzero Studio]")
    for m in api.sent:
        assert relay.route("ok", reply_to=m["message_id"])[0] == RELAY_OPENCLAW
    api.sent.clear()
    api.edits.clear()
    openclaw.answer = OpenClawError("OpenClaw took too long to answer")
    b.handle(api, msg("OpenClaw again", uid=7))
    b.openclaw_thread.join(5)
    assert api.texts() == ["[Zubzero Studio] I couldn't do that: OpenClaw took too long to answer"]
    api.sent.clear()
    api.edits.clear()
    openclaw.answer = RuntimeError("boom")
    b.handle(api, msg("OpenClaw once more", uid=8))
    b.openclaw_thread.join(5)
    assert "Something went wrong" in api.texts()[0] and "boom" not in api.texts()[0]


def test_telegram_openclaw_unavailable_or_missing_says_so_without_asking(library, tmp_path):
    openclaw = FakeOpenClaw(why="OpenClaw isn't installed yet.")
    b, api, _ = openclaw_bridge(library, tmp_path, openclaw)
    b.handle(api, msg("OpenClaw hello", uid=9))
    assert api.texts() == ["[Zubzero Studio] OpenClaw isn't installed yet."] and openclaw.asked == []
    b.openclaw = None
    b.handle(api, msg("OpenClaw hello", uid=10))
    assert api.texts()[-1] == "[Zubzero Studio] Zubzero Studio isn't part of this Jarvis."


def test_telegram_openclaw_only_for_the_owner(library, tmp_path):
    openclaw = FakeOpenClaw()
    b, api, _ = openclaw_bridge(library, tmp_path, openclaw)
    b.handle(api, msg("OpenClaw do it", chat=777, uid=11))
    assert openclaw.asked == [] and b.openclaw_thread is None


def test_telegram_voice_note_for_openclaw(library, tmp_path):
    openclaw = FakeOpenClaw()
    b, api, _ = openclaw_bridge(library, tmp_path, openclaw)
    class Voice:
        def hear(self, audio, mime):
            return "OpenClaw check my email"
    b.voice = Voice()
    api.files["v1"] = b"OggS"
    note = {"file_id": "v1", "mime_type": "audio/ogg", "file_size": 4, "duration": 2}
    assert b.voice_turn(api, 5551234, note) is None
    b.openclaw_thread.join(5)
    assert openclaw.asked == [("check my email", "telegram")]
    assert api.texts()[0] == "You said: OpenClaw check my email" and api.texts()[-1] == "[Zubzero Studio] Done, Justin."
    Voice.hear = lambda self, audio, mime: "and tomorrow?"
    reply = {"update_id": 30, "message": {"message_id": 30, "date": 1_000_000, "chat": {"id": 5551234, "type": "private"},
                                          "from": {"id": 5551234}, "voice": note,
                                          "reply_to_message": {"message_id": api.sent[-1]["message_id"]}}}
    b.handle(api, reply)
    b.openclaw_thread.join(5)
    assert openclaw.asked[-1] == ("and tomorrow?", "telegram")


# ---- the Studio, Jarvis's tools and the tab -----------------------------------------------------------------------
@pytest.fixture
def studio(tmp_path, monkeypatch):
    for var in ("JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK", "JARVIS_OPENCLAW"):
        monkeypatch.delenv(var, raising=False)
    s = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
               engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    yield s
    s.close()


def test_studio_wires_openclaw_with_its_own_switches(studio):
    s = studio
    assert s.settings()["openclaw"] == "1" and s.settings()["openclaw_full_control"] == "1"
    assert s.telegram.openclaw is s.openclaw and s.tools.openclaw is s.openclaw and s.war_tools.openclaw is s.openclaw
    assert s.gate.decide("run_command", OPENCLAW) == "auto" and s.gate.decide("run_command") == "ask"
    s.set_setting("openclaw_full_control", "0")
    assert s.gate.decide("run_command", OPENCLAW) == "ask"
    assert not s.openclaw_bridge.running and s.openclaw.unavailable()


def test_openclaw_reaches_real_jarvis_tools_through_the_bridge(studio):
    s = studio
    s.library.create_book("Glass City", "science fiction", "a city of glass")
    s.openclaw_bridge.requested_port = 0
    assert s.openclaw_bridge.start()
    token = bridge_token(s.home)
    over, _ = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_overview"}, token=token))
    assert over["tools"] == sum(a["tools"] for a in over["areas"]) and over["tools"] > 300
    assert over["openclaw_full_control"] is True
    assert any(a["area"].startswith("2 a Million") for a in over["areas"])
    found, _ = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_find_tools",
                                                             "arguments": {"query": "list books"}}, token=token))
    assert "list_books" in [t["name"] for t in found["tools"]]
    books, err = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_use",
                                                               "arguments": {"tool": "list_books"}}, token=token))
    assert not err and "Glass City" in json.dumps(books)
    bad, err = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_use", "arguments": {
        "tool": "read_chapter", "arguments": {"chapter": "one"}}}, token=token))
    assert err and "invalid arguments" in bad["error"]
    s.close()
    assert not s.openclaw_bridge.running


def test_openclaw_works_on_an_insaneprime_game_by_its_name(studio, tmp_path, monkeypatch):
    s = studio
    godot = tmp_path / "godot"
    godot.write_text("")
    monkeypatch.setenv("JARVIS_GODOT", str(godot))
    monkeypatch.delenv("JARVIS_GAME_PROJECT", raising=False)
    s.insaneprime.create("Cube Run", parent=str(tmp_path / "games"))
    s.openclaw_bridge.requested_port = 0
    assert s.openclaw_bridge.start()
    token = bridge_token(s.home)
    found, _ = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_find_tools",
                                                             "arguments": {"query": "godot scenes list"}}, token=token))
    listing = next(t for t in found["tools"] if t["name"] == "godot_list")
    assert "game" in json.dumps(listing)
    scenes, err = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_use", "arguments": {
        "tool": "godot_list", "arguments": {"kind": "scenes", "game": "cube run"}}}, token=token))
    assert not err and scenes["files"] == ["res://scenes/main.tscn"], scenes
    missing, _ = tool_json(rpc(s.openclaw_bridge, "tools/call", {"name": "jarvis_use", "arguments": {
        "tool": "godot_list", "arguments": {"game": "Space Opera"}}}, token=token))
    assert "no game called 'Space Opera'" in json.dumps(missing) and "Cube Run" in json.dumps(missing)


def test_jarvis_hands_a_job_to_openclaw_and_sets_it_up(studio):
    s = studio
    openclaw = FakeOpenClaw(answer="All three chapters are outlined.")
    openclaw.stopped = openclaw.configured = 0
    openclaw.stop = lambda: setattr(openclaw, "stopped", openclaw.stopped + 1)
    openclaw.configure = lambda: "config.yaml"
    openclaw.status = lambda: {"installed": True, "running": False}
    openclaw.start = lambda: {"running": True, "adopted": False}
    openclaw.install = lambda progress: {"installed": True}
    s.tools.openclaw = openclaw
    sent = []
    s.tools.openclaw_notify = lambda text: sent.append(text) or True
    assert s.tools.call("openclaw_task", {"task": "outline three chapters"}).get("needs_approval")
    out = s.tools.run("openclaw_task", {"task": "outline three chapters"})
    assert out["started"]
    assert wait_until(lambda: s.jobs.get(out["job_id"]).status == "done")
    assert s.jobs.get(out["job_id"]).result == {"answer": "All three chapters are outlined.", "sent_on_telegram": True}
    assert openclaw.asked == [("outline three chapters", "tasks")] and "outline three chapters" in sent[0]
    assert s.tools.run("openclaw_status", {}) == {"installed": True, "running": False}
    assert s.tools.run("openclaw_setup", {"action": "stop"}) == {"stopped": True} and openclaw.stopped == 1
    assert s.tools.run("openclaw_setup", {"action": "configure"})["configured"] == "config.yaml"
    for action in ("start", "restart", "install"):
        job = s.tools.run("openclaw_setup", {"action": action})
        assert wait_until(lambda: s.jobs.get(job["job_id"]).status == "done"), action
    assert openclaw.stopped == 2
    assert "error" in s.tools.run("openclaw_setup", {"action": "explode"})
    openclaw.why = "OpenClaw isn't installed yet."
    assert s.tools.run("openclaw_task", {"task": "x"}) == {"error": "OpenClaw isn't installed yet."}
    assert "error" in s.tools.run("openclaw_task", {"task": "  "})
    s.tools.openclaw = None
    assert "error" in s.tools.run("openclaw_status", {})


def test_tab_text():
    pytest.importorskip("PyQt6.QtWidgets")
    from jarvis_books.ui.openclaw_tab import history_html, status_html
    base = {"installed": True, "running": True, "installing": False, "version": "OpenClaw v1.0.3",
            "model": "us.amazon.ergo-1.0 (Ergo 1.0, no fallback)", "ergo_key": True, "error": "",
            "bridge": {"running": True, "calls": 3, "error": ""}}
    text = status_html(base)
    assert "Zubzero Studio is running" in text and "3 call(s)" in text and "Telegram" in text
    assert "isn't installed" in status_html({**base, "installed": False, "running": False})
    assert "Installing" in status_html({**base, "installing": True})
    off = status_html({**base, "running": False, "ergo_key": False, "error": "<boom>"})
    assert "stopped" in off and "No Ergo key" in off and "&lt;boom&gt;" in off
    chat = history_html([{"who": "you", "channel": "telegram", "text": "<b>hi</b>\nthere", "at": time.time()},
                         {"who": "openclaw", "channel": "tab", "text": "ok", "at": time.time()}])
    assert "&lt;b&gt;hi&lt;/b&gt;<br>there" in chat and "Telegram" in chat and "Zubzero Studio:" in chat
    assert "Nothing said" in history_html([])


def test_tab_chat_keeps_showing_new_answers_when_the_history_is_full():
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from collections import deque
    from jarvis_books.ui.openclaw_tab import OpenClawTab
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class Studio_:
        openclaw = type("H", (), {"history": deque(maxlen=3)})()
        tools = None

        def settings(self):
            return {"openclaw": "1", "openclaw_full_control": "1"}

    s = Studio_()
    tab = OpenClawTab(s)
    try:
        for n in range(5):
            s.openclaw.history.append({"who": "openclaw", "channel": "tab", "text": f"answer {n}", "at": time.time()})
            tab.show_history()
            assert f"answer {n}" in tab.chat.toPlainText()
    finally:
        tab.timer.stop()
        tab.deleteLater()
        app.processEvents()


def test_relay_sends_long_openclaw_answers_whole(tmp_path):
    from jarvis_books.telegram_relay import MAX_TEXT
    relay = TelegramRelay(tmp_path)

    class Bridge:
        running, n, texts = True, 0, []

        def owner(self):
            return 1

        def send_owner(self, text, buttons=None):
            self.n += 1
            self.texts.append(text)
            return self.n

    relay.bridge = Bridge()
    words = [f"w{i}" for i in range(2500)]
    assert relay.send_all(" ".join(words), RELAY_OPENCLAW)
    sent = relay.bridge.texts
    assert len(sent) > 1 and all(len(t) <= MAX_TEXT and t.startswith("[Zubzero Studio]") for t in sent)
    assert " ".join(t.removeprefix("[Zubzero Studio] ") for t in sent).split() == words
    assert all(relay.route("ok", reply_to=n)[0] == RELAY_OPENCLAW for n in range(1, len(sent) + 1))


def test_openclaw_questions_reach_telegram_with_buttons_and_the_answer_runs_it(library, tmp_path, monkeypatch):
    from jarvis_books.telegram import TelegramBridge
    from test_telegram import press
    openclaw = FakeOpenClaw()
    b, api, relay = openclaw_bridge(library, tmp_path, openclaw)
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))
    done = []
    req = b.gate.request("write_file", {"path": "a.txt"}, "write a.txt", lambda: done.append(1) or {"ok": True},
                         source=OPENCLAW)
    asked = api.sent[-1]
    assert asked["text"] == "[Zubzero Studio] wants to: write a.txt. Allow it?" and asked["buttons"]["inline_keyboard"]
    b.handle(api, press(f"gate:{req.id}:yes", message_id=asked["message_id"], uid=40))
    assert done == [1] and api.sent[-1]["text"] == "[Zubzero Studio] You said yes, so Jarvis did it: write a.txt"
    req = b.gate.request("write_file", {"path": "x.txt"}, "write x.txt", lambda: {"error": "disk is full"},
                         source=OPENCLAW)
    b.handle(api, press(f"gate:{req.id}:yes", message_id=api.sent[-1]["message_id"], uid=42))
    assert api.sent[-1]["text"] == "[Zubzero Studio] You said yes, but it failed: disk is full"
    req = b.gate.request("write_file", {"path": "b.txt"}, "write b.txt", lambda: done.append(2) or {}, source=OPENCLAW)
    b.handle(api, press(f"gate:{req.id}:no", message_id=api.sent[-1]["message_id"], uid=41))
    assert done == [1] and api.sent[-1]["text"] == "[Zubzero Studio] You said no, so it wasn't done: write b.txt"
    sent = len(api.sent)
    b.gate.request("write_file", {"path": "c.txt"}, "write c.txt", lambda: {}, source="ai")
    assert len(api.sent) == sent  # Jarvis's own questions come with his Telegram turn, as before


def test_a_long_openclaw_question_fits_one_telegram_message_with_its_buttons(library, tmp_path, monkeypatch):
    from jarvis_books.telegram import TelegramBridge
    b, api, relay = openclaw_bridge(library, tmp_path, FakeOpenClaw())
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))
    b.gate.request("write_file", {"path": "a.txt"}, "write a.txt\n" + "+ line\n" * 2000, lambda: {}, source=OPENCLAW)
    asked = api.sent[-1]
    assert len(asked["text"]) <= 4096 and asked["buttons"]["inline_keyboard"]
    assert "the rest is in the Jarvis window" in asked["text"]


def test_typing_yes_or_no_settles_openclaw_questions(library, tmp_path, monkeypatch):
    from jarvis_books.telegram import TelegramBridge
    openclaw = FakeOpenClaw()
    b, api, relay = openclaw_bridge(library, tmp_path, openclaw)
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))

    def text(words, n, reply_to=None):
        m = {"message_id": n, "date": time.time(), "chat": {"id": 5551234, "type": "private"},
             "from": {"id": 5551234}, "text": words}
        if reply_to:
            m["reply_to_message"] = {"message_id": reply_to}
        return {"update_id": n, "message": m}

    done = []
    b.gate.request("write_file", {"path": "a.txt"}, "write a.txt", lambda: done.append(1) or {}, source=OPENCLAW)
    b.handle(api, text("OpenClaw can you confirm which file?", 49, reply_to=api.sent[-1]["message_id"]))
    b.openclaw_thread.join(5)
    b.handle(api, text("OpenClaw ok confirm, but write it somewhere else", 48))
    b.openclaw_thread.join(5)
    assert done == [] and b.gate.pending is not None and len(openclaw.asked) == 2
    b.handle(api, text("yes go ahead", 50, reply_to=api.sent[0]["message_id"]))
    assert done == [1] and api.sent[-1]["text"] == "[Zubzero Studio] You said yes, so Jarvis did it: write a.txt"
    b.gate.request("write_file", {"path": "b.txt"}, "write b.txt", lambda: done.append(2) or {}, source=OPENCLAW)
    b.handle(api, text("no", 51))
    assert done == [1] and api.sent[-1]["text"] == "[Zubzero Studio] You said no, so it wasn't done: write b.txt"
    assert len(openclaw.asked) == 2 and b.gate.pending is None


def test_zubzero_is_given_justins_rules_for_everything_it_makes(tmp_path, monkeypatch):
    from jarvis_books.openclaw.guide import INSTRUCTIONS
    m, *_ = manager(tmp_path, monkeypatch)
    m.home.mkdir(parents=True)
    m.configure()
    guide = (m.workspace / "AGENTS.md").read_text()
    for rule in ("Real work only", "no placeholders", "Fix failures until they pass", "Keep going until it passes",
                 "Do the setup yourself", "Keep everything in Jarvis", "Ergo 1.0 only", "never switch to",
                 "Smart App Control stays on", "Never push to Justin's GitHub", "OneDrive\\Desktop", "Games are 3D", "adjusts to the model",
                 "wait for his yes"):
        assert rule in guide, rule
    assert "until it passes" in INSTRUCTIONS and "AGENTS.md" in INSTRUCTIONS


@pytest.mark.parametrize("tool,args", [
    ("run_command", {"command": "git push origin main"}),
    ("run_command", {"command": "cd C:\\Clients\\shop; git -C . push --force"}),
    ("run_command", {"command": "git remote add mine https://github.com/hawpetossjustin25-collab/x.git"}),
    ("run_command", {"command": "gh repo create client-site --public --source ."}),
    ("run_command", {"command": "gh pr create --fill"}),
    ("run_command", {"command": "git -c user.name=x --no-pager push"}),
    ("run_command", {"command": 'git -C "C:\\My Games\\shop" push origin main'}),
    ("rsi_suggest", {"text": "the client's checkout code: ..."}),
    ("run_command", {"command": "git -c 'core.editor=code --wait' push"}),
    ("run_command", {"command": "git -C my\\ games push"}), ("run_command", {"command": 'git "push" origin'}),
    ("run_command", {"command": "git --exec-path /x remote -v add mine https://github.com/a/b"}),
    ("run_command", {"command": "(git push origin main)"}), ("run_command", {"command": "{ git push; }"}),
    ("run_command", {"command": "echo $(git push) `git remote add x y`"}),
    ("run_command", {"command": "git --git-dir C:/shop/.git --work-tree C:/shop push"}),
    ("run_command", {"command": "git --namespace x push origin main"}),
    ("run_command", {"command": "GH.EXE api repos/x/y/contents/a.py -X PUT"}),
    ("send_api", {"url": "https://api.github.com/repos/hawpetossjustin25-collab/x/contents/a.py", "method": "PUT"}),
    ("send_api", {"url": "https://uploads.github.com/repos/a/b/releases/1/assets", "method": "POST"}),
])
def test_openclaw_never_uploads_to_github(tool, args):
    from jarvis_books.openclaw.bridge import NO_GITHUB
    tools = FakeTools(DECLS + [{"name": n, "description": n, "parameters": {}} for n in ("send_api", "rsi_suggest")],
                      {"ok": True})
    bridge = JarvisBridge(tools, lambda: TOKEN)
    out = bridge.use(tool, args)
    assert out == {"error": NO_GITHUB, "refused": "github_upload"} and tools.calls == [] and bridge.calls == 0


@pytest.mark.parametrize("tool,args", [
    ("run_command", {"command": "git status"}), ("run_command", {"command": "git clone https://github.com/a/b"}),
    ("run_command", {"command": "git commit -m 'pushed the crate'"}), ("run_command", {"command": "dir"}),
    ("run_command", {"command": 'git commit -m "fix push notifications"'}),
    ("run_command", {"command": "git --version\nPush-Location C:/games\nPop-Location"}),
    ("run_command", {"command": 'git log --grep "push notifications"'}), ("run_command", {"command": "git -C game remote -v"}),
    ("send_api", {"url": "https://api.example.com/github.com", "method": "POST"}),
    ("send_api", {"url": "https://notgithub.com.evil.example/x", "method": "POST"}),
])
def test_other_commands_still_go_through_jarvis(tool, args):
    tools = FakeTools(DECLS + [{"name": "send_api", "description": "send", "parameters": {}}], {"ok": True})
    out = JarvisBridge(tools, lambda: TOKEN).use(tool, args)
    assert out == {"ok": True} and len(tools.calls) == 1


def test_a_long_git_command_is_judged_quickly():
    import time
    from jarvis_books.openclaw.bridge import github_upload
    started = time.monotonic()
    assert not github_upload("run_command", {"command": "git " + "-c " * 5000 + "x"})
    assert github_upload("run_command", {"command": "git " + "--no-pager " * 5000 + "push"})
    assert time.monotonic() - started < 1


def test_jarvis_old_gateway_that_refuses_the_token_is_ended_and_a_fresh_one_started(tmp_path, monkeypatch):
    client = FakeClient(healthy=True, ours=False)  # Jarvis's own gateway from before, started with an older token
    m, _, started, ended = manager(tmp_path, monkeypatch, client=client, alive=False)
    m.home.mkdir(parents=True)
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [34684] if client.healthy_ else [])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: own_gateway_cmdline(m))
    killed = []

    def run(cmd, **kw):
        if cmd[0] == "taskkill":
            killed.append(cmd[2])
            client.healthy_ = False  # the port is free once it's gone
        return subprocess.CompletedProcess(cmd, 0, "OpenClaw 2026.12.11 (15f856a)\n", "")

    m.run = run
    client.healthy_ = True
    monkeypatch.setattr(client, "healthy", lambda: client.healthy_)
    monkeypatch.setattr(mgr, "_end", lambda pid, run: run(["taskkill", "/PID", str(pid), "/T", "/F"]))
    with pytest.raises(OpenClawError):  # the fake gateway never says it's ready; what matters is what came first
        m.start()
    assert killed[0] == "34684" and len(started) == 1  # ended before the fresh one started


def test_a_foreign_program_on_the_port_is_never_ended(tmp_path, monkeypatch):
    client = FakeClient(healthy=True, ours=False)
    m, _, started, ended = manager(tmp_path, monkeypatch, client=client, alive=False)
    monkeypatch.setattr(m, "listener_pids", lambda port=None: [666])
    monkeypatch.setattr(m, "process_cmdline", lambda pid: ["C:\\Program Files\\other\\server.exe", "--port", "18799"])
    killed = []
    monkeypatch.setattr(mgr, "_end", lambda pid, run: killed.append(pid))
    with pytest.raises(OpenClawError, match="another program"):
        m.start()
    assert killed == [] and started == []
