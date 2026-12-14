"""Hermes Agent inside Jarvis: the bridge (MCP over HTTP), the gate's Hermes full control, the Ergo-only config,
the gateway's life, the Telegram route ("Hermes ..."), Jarvis's hermes_* tools and the Hermes tab. No real Hermes,
Ergo or Telegram is reached: Hermes' process and HTTP are fakes."""
import json
import os
import subprocess
import sys
import time

import pytest
import requests
import yaml

from conftest import hardware
from fakes import FakeGemini
from jarvis_books.assistant.permissions import ALWAYS_ASK, HERMES, PermissionGate
from jarvis_books.hermes import manager as mgr
from jarvis_books.hermes.bridge import BRIDGE_TOOLS, MAX_RESULT_CHARS, JarvisBridge, bridge_token
from jarvis_books.hermes.manager import (HermesClient, HermesError, HermesManager, ergo_only, find_hermes,
                                         gateway_env)
from jarvis_books.keystore import unseal
from jarvis_books.llm.ergo import ERGO_URL, MODEL
from jarvis_books.studio import Studio
from jarvis_books.telegram_relay import BOOK, HERMES as RELAY_HERMES, TelegramRelay
from test_telegram import FakeTelegram, msg, paired, wait_until

TOKEN = "t" * 43
ERGO_SECRET = "ergo-secret-value-never-written"


# ---- the gate ---------------------------------------------------------------------------------------------
def test_hermes_full_control_only_covers_hermes_calls_and_never_the_always_ask_tools():
    gate = PermissionGate()
    on = {"v": False}
    gate.hermes_control = lambda: on["v"]
    assert gate.decide("run_command", HERMES) == "ask"
    on["v"] = True
    assert gate.decide("run_command", HERMES) == "auto"
    assert gate.decide("run_command") == "ask" and gate.decide("run_command", "telegram") == "ask"
    for tool in ALWAYS_ASK:
        assert gate.decide(tool, HERMES) == "ask"
    assert gate.decide("list_books", HERMES) == "free"


def test_a_broken_hermes_switch_means_ask():
    gate = PermissionGate()
    gate.hermes_control = lambda: 1 / 0
    assert gate.decide("write_file", HERMES) == "ask"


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
    {"name": "hermes_task", "description": "Hand a job to Hermes.",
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
                                      "clientInfo": {"name": "hermes", "version": "1.0.3"}}).json()["result"]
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


def test_find_returns_real_schemas_and_hides_hermes_own_tools(served):
    bridge, _ = served
    found, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools",
                                                      "arguments": {"query": "write the next chapters"}}))
    assert not err and found["tools"][0]["name"] == "write_chapters"
    assert found["tools"][0]["arguments"] == {"type": "object", "properties": {"book": {"type": "string"},
                                                                               "count": {"type": "integer"}}}
    assert found["tools"][0]["permission"] == "Change"
    by_name, _ = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools",
                                                      "arguments": {"names": ["run_command", "hermes_task", "x"]}}))
    assert [t["name"] for t in by_name["tools"]] == ["run_command"] and by_name["unknown"] == ["hermes_task", "x"]
    hermes, _ = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools", "arguments": {"query": "hermes"}}))
    assert all(not t["name"].startswith("hermes_") for t in hermes["tools"])
    empty, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_find_tools", "arguments": {}}))
    assert err and "query" in empty["error"]


def test_use_runs_the_tool_through_the_gate_as_hermes(served):
    bridge, tools = served
    out, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_use", "arguments": {
        "tool": "add_reminder", "arguments": {"text": "call mom"}}}))
    assert not err and out == {"ok": "add_reminder"}
    assert tools.calls == [("add_reminder", {"text": "call mom"}, HERMES)] and bridge.calls == 1
    for args in ({"tool": "hermes_task", "arguments": {"task": "x"}}, {"tool": "made_up"}, {"tool": ""},
                 {"tool": "add_reminder", "arguments": "text"}):
        out, err = tool_json(rpc(bridge, "tools/call", {"name": "jarvis_use", "arguments": args}))
        assert err and out["error"]
    assert len(tools.calls) == 1


def test_use_explains_a_question_to_justin_and_cuts_huge_results():
    tools = FakeTools(DECLS, {"needs_approval": True, "request_id": 5, "summary": "run a command"})
    bridge = JarvisBridge(tools, lambda: TOKEN)
    out = bridge.use("run_command", {"command": "dir"})
    assert out["needs_approval"] and "don't call it again" in out["for_hermes"]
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
    raw = (tmp_path / "hermes_bridge.key").read_bytes()
    assert token.encode() not in raw and unseal(raw).decode() == token
    (tmp_path / "hermes_bridge.key").write_bytes(b"plain:!!")
    assert bridge_token(tmp_path) != token


# ---- Ergo-only config ----------------------------------------------------------------------------------------
def test_config_is_ergo_only_with_no_fallback_and_keeps_other_settings():
    old = {"model": {"default": "anthropic/claude", "provider": "openrouter"},
           "fallback_providers": [{"provider": "openrouter", "model": "x"}], "fallback_model": {"provider": "nous"},
           "auxiliary": {"vision": {"provider": "openrouter", "model": "gpt", "timeout": 30},
                         "compression": {"provider": "auto"}},
           "delegation": {"provider": "gemini", "model": "g", "max_iterations": 9},
           "mcp_servers": {"github": {"command": "npx"}}, "approvals": {"mode": "smart"}, "agent": {"max_turns": 60}}
    cfg = ergo_only(old, "http://127.0.0.1:8771/mcp")
    assert cfg["model"] == {"default": MODEL, "provider": "custom", "base_url": ERGO_URL, "key_env": "ERGO_API_KEY",
                            "api_mode": "chat_completions", "context_length": 1_000_000}
    assert "fallback_providers" not in cfg and "fallback_model" not in cfg
    assert cfg["auxiliary"]["vision"] == {"timeout": 30, "provider": "auto"}
    assert cfg["auxiliary"]["compression"] == {"provider": "auto"}
    assert cfg["delegation"] == {"max_iterations": 9, "provider": "auto"}
    assert cfg["mcp_servers"]["github"] == {"command": "npx"}
    assert cfg["mcp_servers"]["jarvis"]["url"] == "http://127.0.0.1:8771/mcp"
    assert cfg["mcp_servers"]["jarvis"]["headers"] == {"Authorization": "Bearer ${JARVIS_BRIDGE_TOKEN}"}
    assert cfg["approvals"] == {"mode": "smart", "unattended_mode": "deny"} and cfg["agent"] == {"max_turns": 60}


def test_gateway_environment_has_ergo_and_no_telegram_or_other_model_keys(tmp_path):
    base = {"PATH": "/bin", "TELEGRAM_BOT_TOKEN": "bot", "TELEGRAM_ALLOWED_USERS": "1", "GEMINI_API_KEY": "g",
            "AWS_BEARER_TOKEN_BEDROCK": "b", "JARVIS_ERGO_KEY": "j", "OPENROUTER_API_KEY": "o", "GROQ_API_KEY": "q"}
    env = gateway_env(base, tmp_path, ERGO_SECRET, "api" * 12, TOKEN, 8642)
    assert env["PATH"] == "/bin" and env["ERGO_API_KEY"] == ERGO_SECRET and env["HERMES_HOME"] == str(tmp_path)
    assert env["API_SERVER_HOST"] == "127.0.0.1" and env["API_SERVER_PORT"] == "8642"
    assert env["JARVIS_BRIDGE_TOKEN"] == TOKEN and env["API_SERVER_KEY"] == "api" * 12
    for gone in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USERS", "GEMINI_API_KEY", "AWS_BEARER_TOKEN_BEDROCK",
                 "JARVIS_ERGO_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY"):
        assert gone not in env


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
    m = HermesManager(tmp_path, lambda: key, bridge or FakeBridge(), lambda: enabled,
                      finder=lambda: "/opt/hermes/bin/hermes" if installed else None, popen=popen,
                      run=lambda *a, **k: subprocess.CompletedProcess(a, 0, "Hermes Agent v1.0.3 (2026.9.24)\nmore\n"),
                      client=client, clock=clock, sleep=clock.sleep, start_wait_s=20, pid_alive=lambda pid: alive)
    return m, client, started, ended


def test_configure_writes_ergo_config_and_the_jarvis_skill_but_no_secret(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    m.home.mkdir(parents=True)
    m.config_path.write_text("fallback_providers:\n- provider: openrouter\nagent:\n  max_turns: 40\n")
    (m.home / ".env").write_text("TELEGRAM_BOT_TOKEN=abc\nexport TELEGRAM_ALLOWED_USERS=1\nOTHER=1\n")
    m.configure()
    cfg = yaml.safe_load(m.config_path.read_text())
    assert cfg["model"]["default"] == MODEL and "fallback_providers" not in cfg and cfg["agent"]["max_turns"] == 40
    assert "fallback_providers" in (m.home / "config.yaml.bak").read_text()
    assert "name: jarvis" in (m.home / "skills" / "jarvis" / "SKILL.md").read_text()
    assert (m.home / ".env").read_text() == "OTHER=1\n"
    m.config_path.write_text("model: [unclosed\n")
    m.configure()
    assert yaml.safe_load(m.config_path.read_text())["model"]["provider"] == "custom"
    for path in m.home.rglob("*"):
        if path.is_file():
            assert ERGO_SECRET not in path.read_text(errors="replace") and TOKEN not in path.read_text(errors="replace")


def test_start_runs_the_gateway_hidden_with_the_keys_in_its_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot")
    m, client, started, ended = manager(tmp_path, monkeypatch)
    assert m.start() == {"running": True, "adopted": False}
    (cmd, kw), = started
    assert cmd == ["/opt/hermes/bin/hermes", "gateway", "run"] and kw["cwd"] == str(m.home)
    env = kw["env"]
    assert env["ERGO_API_KEY"] == ERGO_SECRET and env["HERMES_HOME"] == str(m.home)
    assert env["JARVIS_BRIDGE_TOKEN"] == TOKEN and len(env["API_SERVER_KEY"]) >= 32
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
    (m.home / "jarvis-gateway.json").write_text(json.dumps({"pid": 99, "port": 8642}))
    assert m.start() == {"running": True, "adopted": True} and started == []
    m.stop()
    assert ended == [99]


def test_jarvis_key_never_goes_to_a_process_jarvis_did_not_start(tmp_path, monkeypatch):
    client = FakeClient(healthy=True, ours=True)  # something else answers on Hermes' port
    m, _, started, ended = manager(tmp_path, monkeypatch, client=client)
    assert not m.running and getattr(client, "checked", 0) == 0
    with pytest.raises(HermesError, match="another program"):
        m.start()
    with pytest.raises(HermesError, match="another program"):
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
    with pytest.raises(HermesError, match="isn't installed"):
        m.start()
    m, _, started, _ = manager(tmp_path, monkeypatch, key=None)
    with pytest.raises(HermesError, match="Ergo"):
        m.start()
    assert started == []
    m, _, started, _ = manager(tmp_path, monkeypatch, bridge=FakeBridge(ok=False))
    with pytest.raises(HermesError, match="bridge"):
        m.start()
    m, _, started, _ = manager(tmp_path, monkeypatch, client=FakeClient(healthy=True, ours=False))
    with pytest.raises(HermesError, match="another program"):
        m.start()
    assert started == []
    m, _, _, _ = manager(tmp_path, monkeypatch, proc=lambda c: FakeProc(c, comes_up=False, dies=True))
    with pytest.raises(HermesError, match="stopped while starting"):
        m.start()
    assert m._proc is None and "stopped" in m.status()["error"]
    m, _, _, ended = manager(tmp_path, monkeypatch, proc=lambda c: FakeProc(c, comes_up=False))
    with pytest.raises(HermesError, match="in time"):
        m.start()
    assert ended == [4242] and m._proc is None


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


def test_ask_starts_hermes_and_keeps_the_conversation(tmp_path, monkeypatch):
    m, client, started, _ = manager(tmp_path, monkeypatch)
    assert m.ask("  write me a poem ", "telegram") == "Done, Justin."
    assert len(started) == 1 and client.asked == [("write me a poem", "jarvis-telegram")]
    assert [(h["who"], h["channel"]) for h in m.history] == [("you", "telegram"), ("hermes", "telegram")]
    client.answer = HermesError("Hermes couldn't answer (Ergo said no)")
    with pytest.raises(HermesError, match="Ergo said no"):
        m.ask("again")
    assert m.history[-1]["who"] == "error"
    client.answer = ""
    assert "without a written answer" in m.ask("quiet")
    with pytest.raises(HermesError, match="nothing"):
        m.ask("  ")


def test_unavailable_says_why(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    assert "Install" in m.unavailable()
    with pytest.raises(HermesError, match="Install"):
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
    assert s["installed"] and s["version"] == "Hermes Agent v1.0.3 (2026.9.24)" and not s["running"]
    assert s["ergo_key"] and "Ergo 1.0, no fallback" in s["model"] and s["bridge"]["running"]
    assert ERGO_SECRET not in json.dumps(s)
    m, *_ = manager(tmp_path, monkeypatch, installed=False)
    assert m.status()["installed"] is False and m.status()["version"] == ""


def test_api_key_is_made_once_and_sealed(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    key = m.api_key()
    assert len(key) >= 32 and m.api_key() == key
    assert key.encode() not in (tmp_path / "hermes_api.key").read_bytes()


def test_install_uses_the_official_windows_installer(tmp_path, monkeypatch):
    m, *_ = manager(tmp_path, monkeypatch)
    monkeypatch.setattr(mgr.sys, "platform", "linux")
    with pytest.raises(HermesError, match="Windows"):
        m.install()
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    ran = []

    def run(cmd, **kw):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Hermes Agent v1.0.3\n")
    m.run = run
    assert m.install() == {"installed": True, "version": "Hermes Agent v1.0.3"}
    assert ran[0][0] == "powershell" and "install.ps1" in ran[0][-1] and "-NonInteractive" in ran[0][-1]
    assert m.config_path.exists() and not m.installing
    m.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "")
    with pytest.raises(HermesError, match="code 1"):
        m.install()

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    m.run = slow
    with pytest.raises(HermesError, match="an hour"):
        m.install()
    assert not m.installing


def test_find_hermes(tmp_path, monkeypatch):
    exe = tmp_path / "hermes"
    exe.write_text("")
    monkeypatch.setenv("JARVIS_HERMES", str(exe))
    assert find_hermes() == str(exe)
    monkeypatch.setenv("JARVIS_HERMES", str(tmp_path / "missing"))
    assert find_hermes() is None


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
    c = HermesClient(lambda: "k" * 40, 8642, session=s)
    assert c.chat("hi", "jarvis-tab") == "Done."
    url, kw = s.posts[0]
    assert url == "http://127.0.0.1:8642/v1/chat/completions"
    assert kw["headers"] == {"Authorization": "Bearer " + "k" * 40, "X-Hermes-Session-Id": "jarvis-tab"}
    assert kw["json"]["messages"] == [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("answer, said", [
    (Resp(401, {}), "refused"), (Resp(500, {"error": {"message": "Ergo is busy"}}), "Ergo is busy"),
    (Resp(502), "status 502"), (Resp(200, {"choices": []}), "couldn't read"),
    (requests.Timeout(), "too long"), (requests.ConnectionError(), "couldn't reach")])
def test_client_errors_are_plain(answer, said):
    c = HermesClient(lambda: "k" * 40, session=Session(answer))
    with pytest.raises(HermesError, match=said):
        c.chat("hi", "s")


def test_client_health_and_ownership():
    s = Session(Resp(200), Resp(401), requests.ConnectionError(), Resp(200))
    c = HermesClient(lambda: "k" * 40, session=s)
    assert c.healthy() and not c.ours() and not c.healthy() and c.ours()
    assert s.gets[1][1]["headers"] == {"Authorization": "Bearer " + "k" * 40}


# ---- Telegram ------------------------------------------------------------------------------------------------------
def test_relay_routes_hermes_messages_switches_and_replies(tmp_path):
    relay = TelegramRelay(tmp_path)
    assert relay.route("Hermes write me a poem") == (RELAY_HERMES, "write me a poem")
    assert relay.route("hermes agent: check the news") == (RELAY_HERMES, "check the news")
    assert relay.route("hermesian theory") == (BOOK, "hermesian theory")
    assert relay.route("switch to Hermes") == ("switch", RELAY_HERMES)
    assert relay.route("what is the weather") == (RELAY_HERMES, "what is the weather")
    assert relay.route("switch to book Jarvis") == ("switch", BOOK)
    relay.record(555, RELAY_HERMES)
    assert relay.route("and tomorrow?", reply_to=555) == (RELAY_HERMES, "and tomorrow?")
    assert relay.listening(RELAY_HERMES)


class FakeHermes:
    def __init__(self, answer="Done, Justin.", why=None):
        self.answer, self.why, self.asked = answer, why, []

    def unavailable(self):
        return self.why

    def ask(self, text, channel):
        self.asked.append((text, channel))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def hermes_bridge(library, tmp_path, hermes):
    relay = TelegramRelay(tmp_path)
    b, api, gate = paired(library, relay=relay)
    b.hermes = hermes
    return b, api, relay


def test_telegram_hermes_message_goes_to_hermes_and_the_answer_comes_back(library, tmp_path):
    hermes = FakeHermes()
    b, api, relay = hermes_bridge(library, tmp_path, hermes)
    b.handle(api, msg("Hermes plan my week", uid=5))
    b.hermes_thread.join(5)
    assert hermes.asked == [("plan my week", "telegram")]
    assert api.texts() == ["[Hermes] Done, Justin."] and api.edits[0]["text"] == "[Hermes] Done, Justin."
    assert "typing" in api.actions
    first = api.sent[0]["message_id"]
    assert relay.route("more please", reply_to=first) == (RELAY_HERMES, "more please")


def test_telegram_long_hermes_answers_are_split_and_errors_are_plain(library, tmp_path):
    from jarvis_books.telegram import MESSAGE_LIMIT
    hermes = FakeHermes(answer="word " * 2000)
    b, api, relay = hermes_bridge(library, tmp_path, hermes)
    b.handle(api, msg("Hermes write a lot", uid=6))
    b.hermes_thread.join(5)
    shown = api.texts()
    assert len(shown) >= 3 and all(len(t) <= MESSAGE_LIMIT for t in shown) and shown[0].startswith("[Hermes]")
    for m in api.sent:
        assert relay.route("ok", reply_to=m["message_id"])[0] == RELAY_HERMES
    api.sent.clear()
    api.edits.clear()
    hermes.answer = HermesError("Hermes took too long to answer")
    b.handle(api, msg("Hermes again", uid=7))
    b.hermes_thread.join(5)
    assert api.texts() == ["[Hermes] I couldn't do that: Hermes took too long to answer"]
    api.sent.clear()
    api.edits.clear()
    hermes.answer = RuntimeError("boom")
    b.handle(api, msg("Hermes once more", uid=8))
    b.hermes_thread.join(5)
    assert "Something went wrong" in api.texts()[0] and "boom" not in api.texts()[0]


def test_telegram_hermes_unavailable_or_missing_says_so_without_asking(library, tmp_path):
    hermes = FakeHermes(why="Hermes isn't installed yet.")
    b, api, _ = hermes_bridge(library, tmp_path, hermes)
    b.handle(api, msg("Hermes hello", uid=9))
    assert api.texts() == ["[Hermes] Hermes isn't installed yet."] and hermes.asked == []
    b.hermes = None
    b.handle(api, msg("Hermes hello", uid=10))
    assert api.texts()[-1] == "[Hermes] Hermes isn't part of this Jarvis."


def test_telegram_hermes_only_for_the_owner(library, tmp_path):
    hermes = FakeHermes()
    b, api, _ = hermes_bridge(library, tmp_path, hermes)
    b.handle(api, msg("Hermes do it", chat=777, uid=11))
    assert hermes.asked == [] and b.hermes_thread is None


def test_telegram_voice_note_for_hermes(library, tmp_path):
    hermes = FakeHermes()
    b, api, _ = hermes_bridge(library, tmp_path, hermes)
    class Voice:
        def hear(self, audio, mime):
            return "Hermes check my email"
    b.voice = Voice()
    api.files["v1"] = b"OggS"
    note = {"file_id": "v1", "mime_type": "audio/ogg", "file_size": 4, "duration": 2}
    assert b.voice_turn(api, 5551234, note) is None
    b.hermes_thread.join(5)
    assert hermes.asked == [("check my email", "telegram")]
    assert api.texts()[0] == "You said: Hermes check my email" and api.texts()[-1] == "[Hermes] Done, Justin."
    Voice.hear = lambda self, audio, mime: "and tomorrow?"
    reply = {"update_id": 30, "message": {"message_id": 30, "date": 1_000_000, "chat": {"id": 5551234, "type": "private"},
                                          "from": {"id": 5551234}, "voice": note,
                                          "reply_to_message": {"message_id": api.sent[-1]["message_id"]}}}
    b.handle(api, reply)
    b.hermes_thread.join(5)
    assert hermes.asked[-1] == ("and tomorrow?", "telegram")


# ---- the Studio, Jarvis's tools and the tab -----------------------------------------------------------------------
@pytest.fixture
def studio(tmp_path, monkeypatch):
    for var in ("JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK", "JARVIS_HERMES"):
        monkeypatch.delenv(var, raising=False)
    s = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
               engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    yield s
    s.close()


def test_studio_wires_hermes_with_its_own_switches(studio):
    s = studio
    assert s.settings()["hermes"] == "1" and s.settings()["hermes_full_control"] == "1"
    assert s.telegram.hermes is s.hermes and s.tools.hermes is s.hermes and s.war_tools.hermes is s.hermes
    assert s.gate.decide("run_command", HERMES) == "auto" and s.gate.decide("run_command") == "ask"
    s.set_setting("hermes_full_control", "0")
    assert s.gate.decide("run_command", HERMES) == "ask"
    assert not s.hermes_bridge.running and s.hermes.unavailable()


def test_hermes_reaches_real_jarvis_tools_through_the_bridge(studio):
    s = studio
    s.library.create_book("Glass City", "science fiction", "a city of glass")
    s.hermes_bridge.requested_port = 0
    assert s.hermes_bridge.start()
    token = bridge_token(s.home)
    over, _ = tool_json(rpc(s.hermes_bridge, "tools/call", {"name": "jarvis_overview"}, token=token))
    assert over["tools"] == sum(a["tools"] for a in over["areas"]) and over["tools"] > 300
    assert over["hermes_full_control"] is True
    assert any(a["area"].startswith("2 a Million") for a in over["areas"])
    found, _ = tool_json(rpc(s.hermes_bridge, "tools/call", {"name": "jarvis_find_tools",
                                                             "arguments": {"query": "list books"}}, token=token))
    assert "list_books" in [t["name"] for t in found["tools"]]
    books, err = tool_json(rpc(s.hermes_bridge, "tools/call", {"name": "jarvis_use",
                                                               "arguments": {"tool": "list_books"}}, token=token))
    assert not err and "Glass City" in json.dumps(books)
    bad, err = tool_json(rpc(s.hermes_bridge, "tools/call", {"name": "jarvis_use", "arguments": {
        "tool": "read_chapter", "arguments": {"chapter": "one"}}}, token=token))
    assert err and "invalid arguments" in bad["error"]
    s.close()
    assert not s.hermes_bridge.running


def test_jarvis_hands_a_job_to_hermes_and_sets_it_up(studio):
    s = studio
    hermes = FakeHermes(answer="All three chapters are outlined.")
    hermes.stopped = hermes.configured = 0
    hermes.stop = lambda: setattr(hermes, "stopped", hermes.stopped + 1)
    hermes.configure = lambda: "config.yaml"
    hermes.status = lambda: {"installed": True, "running": False}
    hermes.start = lambda: {"running": True, "adopted": False}
    hermes.install = lambda progress: {"installed": True}
    s.tools.hermes = hermes
    sent = []
    s.tools.hermes_notify = lambda text: sent.append(text) or True
    assert s.tools.call("hermes_task", {"task": "outline three chapters"}).get("needs_approval")
    out = s.tools.run("hermes_task", {"task": "outline three chapters"})
    assert out["started"]
    assert wait_until(lambda: s.jobs.get(out["job_id"]).status == "done")
    assert s.jobs.get(out["job_id"]).result == {"answer": "All three chapters are outlined.", "sent_on_telegram": True}
    assert hermes.asked == [("outline three chapters", "tasks")] and "outline three chapters" in sent[0]
    assert s.tools.run("hermes_status", {}) == {"installed": True, "running": False}
    assert s.tools.run("hermes_setup", {"action": "stop"}) == {"stopped": True} and hermes.stopped == 1
    assert s.tools.run("hermes_setup", {"action": "configure"})["configured"] == "config.yaml"
    for action in ("start", "restart", "install"):
        job = s.tools.run("hermes_setup", {"action": action})
        assert wait_until(lambda: s.jobs.get(job["job_id"]).status == "done"), action
    assert hermes.stopped == 2
    assert "error" in s.tools.run("hermes_setup", {"action": "explode"})
    hermes.why = "Hermes isn't installed yet."
    assert s.tools.run("hermes_task", {"task": "x"}) == {"error": "Hermes isn't installed yet."}
    assert "error" in s.tools.run("hermes_task", {"task": "  "})
    s.tools.hermes = None
    assert "error" in s.tools.run("hermes_status", {})


def test_tab_text():
    pytest.importorskip("PyQt6.QtWidgets")
    from jarvis_books.ui.hermes_tab import history_html, status_html
    base = {"installed": True, "running": True, "installing": False, "version": "Hermes Agent v1.0.3",
            "model": "us.amazon.ergo-1.0 (Ergo 1.0, no fallback)", "ergo_key": True, "error": "",
            "bridge": {"running": True, "calls": 3, "error": ""}}
    text = status_html(base)
    assert "Hermes is running" in text and "3 call(s)" in text and "Telegram" in text
    assert "isn't installed" in status_html({**base, "installed": False, "running": False})
    assert "Installing" in status_html({**base, "installing": True})
    off = status_html({**base, "running": False, "ergo_key": False, "error": "<boom>"})
    assert "stopped" in off and "No Ergo key" in off and "&lt;boom&gt;" in off
    chat = history_html([{"who": "you", "channel": "telegram", "text": "<b>hi</b>\nthere", "at": time.time()},
                         {"who": "hermes", "channel": "tab", "text": "ok", "at": time.time()}])
    assert "&lt;b&gt;hi&lt;/b&gt;<br>there" in chat and "Telegram" in chat and "Hermes:" in chat
    assert "Nothing said" in history_html([])


def test_tab_chat_keeps_showing_new_answers_when_the_history_is_full():
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from collections import deque
    from jarvis_books.ui.hermes_tab import HermesTab
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class Studio_:
        hermes = type("H", (), {"history": deque(maxlen=3)})()
        tools = None

        def settings(self):
            return {"hermes": "1", "hermes_full_control": "1"}

    s = Studio_()
    tab = HermesTab(s)
    try:
        for n in range(5):
            s.hermes.history.append({"who": "hermes", "channel": "tab", "text": f"answer {n}", "at": time.time()})
            tab.show_history()
            assert f"answer {n}" in tab.chat.toPlainText()
    finally:
        tab.timer.stop()
        tab.deleteLater()
        app.processEvents()


def test_relay_sends_long_hermes_answers_whole(tmp_path):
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
    assert relay.send_all(" ".join(words), RELAY_HERMES)
    sent = relay.bridge.texts
    assert len(sent) > 1 and all(len(t) <= MAX_TEXT and t.startswith("[Hermes]") for t in sent)
    assert " ".join(t.removeprefix("[Hermes] ") for t in sent).split() == words
    assert all(relay.route("ok", reply_to=n)[0] == RELAY_HERMES for n in range(1, len(sent) + 1))


def test_hermes_questions_reach_telegram_with_buttons_and_the_answer_runs_it(library, tmp_path, monkeypatch):
    from jarvis_books.telegram import TelegramBridge
    from test_telegram import press
    hermes = FakeHermes()
    b, api, relay = hermes_bridge(library, tmp_path, hermes)
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))
    done = []
    req = b.gate.request("write_file", {"path": "a.txt"}, "write a.txt", lambda: done.append(1) or {"ok": True},
                         source=HERMES)
    asked = api.sent[-1]
    assert asked["text"] == "[Hermes] wants to: write a.txt. Allow it?" and asked["buttons"]["inline_keyboard"]
    b.handle(api, press(f"gate:{req.id}:yes", message_id=asked["message_id"], uid=40))
    assert done == [1] and api.sent[-1]["text"] == "[Hermes] You said yes, so Jarvis did it: write a.txt"
    req = b.gate.request("write_file", {"path": "x.txt"}, "write x.txt", lambda: {"error": "disk is full"},
                         source=HERMES)
    b.handle(api, press(f"gate:{req.id}:yes", message_id=api.sent[-1]["message_id"], uid=42))
    assert api.sent[-1]["text"] == "[Hermes] You said yes, but it failed: disk is full"
    req = b.gate.request("write_file", {"path": "b.txt"}, "write b.txt", lambda: done.append(2) or {}, source=HERMES)
    b.handle(api, press(f"gate:{req.id}:no", message_id=api.sent[-1]["message_id"], uid=41))
    assert done == [1] and api.sent[-1]["text"] == "[Hermes] You said no, so it wasn't done: write b.txt"
    sent = len(api.sent)
    b.gate.request("write_file", {"path": "c.txt"}, "write c.txt", lambda: {}, source="ai")
    assert len(api.sent) == sent  # Jarvis's own questions come with his Telegram turn, as before


def test_a_long_hermes_question_fits_one_telegram_message_with_its_buttons(library, tmp_path, monkeypatch):
    from jarvis_books.telegram import TelegramBridge
    b, api, relay = hermes_bridge(library, tmp_path, FakeHermes())
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))
    b.gate.request("write_file", {"path": "a.txt"}, "write a.txt\n" + "+ line\n" * 2000, lambda: {}, source=HERMES)
    asked = api.sent[-1]
    assert len(asked["text"]) <= 4096 and asked["buttons"]["inline_keyboard"]
    assert "the rest is in the Jarvis window" in asked["text"]


def test_typing_yes_or_no_settles_hermes_questions(library, tmp_path, monkeypatch):
    from jarvis_books.telegram import TelegramBridge
    hermes = FakeHermes()
    b, api, relay = hermes_bridge(library, tmp_path, hermes)
    monkeypatch.setattr(TelegramBridge, "running", property(lambda self: True))

    def text(words, n, reply_to=None):
        m = {"message_id": n, "date": time.time(), "chat": {"id": 5551234, "type": "private"},
             "from": {"id": 5551234}, "text": words}
        if reply_to:
            m["reply_to_message"] = {"message_id": reply_to}
        return {"update_id": n, "message": m}

    done = []
    b.gate.request("write_file", {"path": "a.txt"}, "write a.txt", lambda: done.append(1) or {}, source=HERMES)
    b.handle(api, text("Hermes can you confirm which file?", 49, reply_to=api.sent[-1]["message_id"]))
    b.hermes_thread.join(5)
    b.handle(api, text("Hermes ok confirm, but write it somewhere else", 48))
    b.hermes_thread.join(5)
    assert done == [] and b.gate.pending is not None and len(hermes.asked) == 2
    b.handle(api, text("yes go ahead", 50, reply_to=api.sent[0]["message_id"]))
    assert done == [1] and api.sent[-1]["text"] == "[Hermes] You said yes, so Jarvis did it: write a.txt"
    b.gate.request("write_file", {"path": "b.txt"}, "write b.txt", lambda: done.append(2) or {}, source=HERMES)
    b.handle(api, text("no", 51))
    assert done == [1] and api.sent[-1]["text"] == "[Hermes] You said no, so it wasn't done: write b.txt"
    assert len(hermes.asked) == 2 and b.gate.pending is None
