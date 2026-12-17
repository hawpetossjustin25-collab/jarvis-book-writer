"""OpenClaw's life inside Jarvis: install it (Node.js 24 and the pinned OpenClaw package, into Jarvis's own folder),
write its config (Ergo 1.0 only, the Jarvis bridge as an MCP server, its own shell/file/self-settings tools off),
start its gateway hidden at below-normal priority, adopt one a crashed Jarvis left running, stop it, and talk to it
through the gateway's OpenAI-style endpoint (`/v1/chat/completions` on 127.0.0.1).

Everything lives in `JarvisBooks\\openclaw` (`OPENCLAW_STATE_DIR`, `OPENCLAW_CONFIG_PATH`, `OPENCLAW_HOME`), so Jarvis
owns that config and never touches another OpenClaw setup. No secret goes into OpenClaw's files: the Ergo key, the
gateway token and the bridge token reach the gateway only through its process environment, and Telegram and other
model keys are taken out of that environment, so OpenClaw never reads the Jarvis bot (Telegram allows one reader per
bot) and has no other model to switch to.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import Callable, Optional

import requests

from jarvis_books.openclaw.guide import WORKSPACE_GUIDE
from jarvis_books.keystore import unseal, write_sealed
from jarvis_books.llm.ergo import CONTEXT_TOKENS, ENV_VARS, ERGO_URL, LABEL, MODEL, OUTPUT_TOKENS

log = logging.getLogger(__name__)

VERSION = "2026.12.11"  # the OpenClaw release Jarvis installs (stable, 11 Dec 2026)
NODE_VERSION = "24.24.0"  # OpenClaw needs Node.js >= 24.16 (its package.json "engines")
NODE_DIST = f"https://nodejs.org/dist/v{NODE_VERSION}/"
NODE_ZIP = f"node-v{NODE_VERSION}-win-x64.zip"
PORT = 18799  # not OpenClaw's usual 18789, so a separate OpenClaw on this computer keeps its port
AGENT = "openclaw/default"
PROVIDER = "ergo"
INSTALL_TIMEOUT_S = 3600
PROCESS_SCAN_TIMEOUT_S = 20
PORT_FREE_WAIT_S = 30.0
START_WAIT_S = 240.0  # measured 8 s on a fast machine; the 2-core laptop is far slower
# A start that still writes start-up steps to its log is waited for this long in all. The laptop at 100% CPU
# took 225 s and 3+ minutes, so a fixed 240 s cut good starts off and began them again.
START_MOST_S = 1200.0
ASK_TIMEOUT_S = 1800.0
KEY_ENV = "ERGO_API_KEY"
TOKEN_ENV = "JARVIS_BRIDGE_TOKEN"
GATEWAY_TOKEN_ENV = "OPENCLAW_GATEWAY_TOKEN"
CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
# OpenClaw's own tools that would go around Jarvis: its shell, its file tools, its self-settings tool (which could
# add another model), screen/browser control, chat channels and media. Jarvis has all of these behind its yes/no gate.
DENY = ("group:runtime", "group:fs", "group:automation", "group:ui", "group:nodes", "group:github",
        "group:messaging", "group:media")
# Taken out of the gateway's environment: Telegram (Jarvis reads the bot), every other model's key (Ergo only), every
# Jarvis setting, any other OpenClaw setup's settings, and anything named like a key, token or password.
STRIP_ENV = ("JARVIS_TELEGRAM_KEY", "JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK", "GEMINI_API_KEY",
             "GOOGLE_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY",
             "DEEPSEEK_API_KEY", "XAI_API_KEY", "MISTRAL_API_KEY", "HF_TOKEN", "OLLAMA_HOST",
             "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE")
STRIP_PREFIXES = ("TELEGRAM_", "OPENCLAW_", "DISCORD_", "SLACK_", "JARVIS_", "AWS_")
STRIP_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIALS")


class OpenClawError(Exception):
    """Something Justin should read, in plain words."""


def node_dir(home: Path) -> Path:
    return Path(home) / "node"


def package_dir(home: Path) -> Path:
    """Where `npm install -g --prefix` puts the package (Windows keeps node_modules in the prefix itself)."""
    prefix = Path(home) / "npm"
    return prefix / "node_modules" / "openclaw" if sys.platform == "win32" else prefix / "lib" / "node_modules" / "openclaw"


def find_openclaw(home: Path) -> Optional[list[str]]:
    """The command that runs OpenClaw: JARVIS_OPENCLAW, Jarvis's own install (its Node.js running the package's
    entry file), then `openclaw` on PATH."""
    if os.environ.get("JARVIS_OPENCLAW"):
        path = os.environ["JARVIS_OPENCLAW"]
        return [path] if Path(path).exists() else None
    node = node_dir(home) / ("node.exe" if sys.platform == "win32" else "bin/node")
    entry = package_dir(home) / "openclaw.mjs"
    if node.exists() and entry.exists():
        return [str(node), str(entry)]
    found = shutil.which("openclaw")
    return [found] if found else None


def gateway_env(base: dict, home: Path, ergo_key: str, gateway_token: str, bridge_token: str) -> dict:
    home = Path(home)
    env = {k: v for k, v in base.items() if k not in STRIP_ENV and not k.upper().startswith(STRIP_PREFIXES)
           and not k.upper().endswith(STRIP_SUFFIXES)}
    node = node_dir(home)
    if node.exists():
        env["PATH"] = os.pathsep.join([str(node if sys.platform == "win32" else node / "bin"), env.get("PATH", "")])
    env.update({"OPENCLAW_HOME": str(home), "OPENCLAW_STATE_DIR": str(home / "state"),
                "OPENCLAW_CONFIG_PATH": str(home / "openclaw.json"), KEY_ENV: ergo_key,
                GATEWAY_TOKEN_ENV: gateway_token, TOKEN_ENV: bridge_token, "NO_COLOR": "1"})
    return env


def _section(cfg: dict, key: str) -> dict:
    if not isinstance(cfg.get(key), dict):
        cfg[key] = {}
    return cfg[key]


def ergo_only(config: dict, bridge_url: str, workspace: Path, port: int = PORT) -> dict:
    """Jarvis's keys in OpenClaw's config: Ergo 1.0 as the only model with no fallback, the gateway on this computer
    only with a token, its chat endpoint on, the Jarvis bridge as an MCP server, and OpenClaw's own shell, file and
    self-settings tools off so every action goes through Jarvis's gate. Other settings are kept."""
    cfg = copy.deepcopy(config) if isinstance(config, dict) else {}
    gateway = _section(cfg, "gateway")
    gateway.update({"mode": "local", "port": port, "bind": "loopback", "auth": {"mode": "token"}})
    endpoints = _section(_section(gateway, "http"), "endpoints")
    _section(endpoints, "chatCompletions")["enabled"] = True

    models = _section(cfg, "models")
    models["providers"] = {PROVIDER: {
        "baseUrl": ERGO_URL, "apiKey": f"${{{KEY_ENV}}}", "api": "openai-completions",
        "models": [{"id": MODEL, "name": f"Amazon {LABEL}", "reasoning": False, "input": ["text"],
                    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    "contextWindow": CONTEXT_TOKENS, "maxTokens": OUTPUT_TOKENS}]}}
    agents = _section(cfg, "agents")
    defaults = _section(agents, "defaults")
    defaults["model"] = {"primary": f"{PROVIDER}/{MODEL}", "fallbacks": []}
    defaults.update({"workspace": str(workspace), "skipBootstrap": True})
    for key in ("imageModel", "pdfModel"):
        defaults.pop(key, None)
    entries = agents.get("entries")
    if isinstance(entries, dict):
        for entry in entries.values():
            if isinstance(entry, dict) and "model" in entry:
                entry["model"] = {"primary": f"{PROVIDER}/{MODEL}", "fallbacks": []}

    tools = _section(cfg, "tools")
    tools["exec"] = {"mode": "deny"}
    old = tools.get("deny") if isinstance(tools.get("deny"), list) else []
    tools["deny"] = list(dict.fromkeys([*old, *DENY]))

    servers = _section(_section(cfg, "mcp"), "servers")
    servers["jarvis"] = {"url": bridge_url, "transport": "streamable-http",
                         "headers": {"Authorization": f"Bearer ${{{TOKEN_ENV}}}"},
                         "connectionTimeoutMs": 30000, "requestTimeoutMs": 900000}
    memory = _section(_section(_section(cfg, "plugins"), "entries"), "memory-core")
    _section(_section(memory, "config"), "dreaming")["enabled"] = False  # no background Ergo calls
    channels = cfg.get("channels")
    if isinstance(channels, dict):
        channels.pop("telegram", None)
    return cfg


def ergo_refused() -> str:
    """What to do when Amazon refuses the Ergo key, naming where that key really comes from."""
    var = next((v for v in ENV_VARS if os.environ.get(v)), None)  # load_ergo_key prefers these over Settings
    where = f"the {var} environment variable on this computer" if var else "Jarvis's Settings under Ergo key"
    return (f"Amazon refused the Ergo 1.0 key (it has probably expired); save a new key in {where}, "
            "then restart OpenClaw from the OpenClaw tab")


class OpenClawClient:
    """The gateway's OpenAI-style endpoint."""

    def __init__(self, key: Callable[[], str], port: int = PORT, session: Optional[requests.Session] = None):
        self.key, self.port = key, port
        self.session = session or requests.Session()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def healthy(self) -> bool:
        try:
            return self.session.get(self.base + "/healthz", timeout=3).status_code == 200
        except requests.RequestException:
            return False

    def ours(self) -> bool:
        """True when the gateway there accepts Jarvis's token (so it's the gateway Jarvis started)."""
        try:
            return self.session.get(self.base + "/v1/models", headers=self._auth(), timeout=5).status_code == 200
        except requests.RequestException:
            return False

    def chat(self, text: str, session_id: str, timeout: float = ASK_TIMEOUT_S) -> str:
        try:
            resp = self.session.post(self.base + "/v1/chat/completions", timeout=timeout, headers=self._auth(),
                                     json={"model": AGENT, "user": session_id,
                                           "messages": [{"role": "user", "content": text}]})
        except requests.Timeout:
            raise OpenClawError("OpenClaw took too long to answer") from None
        except requests.RequestException:
            raise OpenClawError("Jarvis couldn't reach OpenClaw on this computer") from None
        if resp.status_code == 401:
            if self.ours():  # the gateway still takes Jarvis's token, so the refusal came from Amazon
                raise OpenClawError(ergo_refused())
            raise OpenClawError("OpenClaw refused Jarvis's key; restart OpenClaw from the OpenClaw tab")
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200:
            err = body.get("error") if isinstance(body, dict) else None
            why = (err.get("message") if isinstance(err, dict) else err) or f"status {resp.status_code}"
            raise OpenClawError(f"OpenClaw couldn't answer ({str(why)[:300]})")
        try:
            return str(body["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError):
            raise OpenClawError("OpenClaw sent an answer Jarvis couldn't read") from None

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.key()}"}


class OpenClawManager:
    def __init__(self, home: Path, ergo_key: Callable[[], Optional[str]], bridge, enabled: Callable[[], bool],
                 finder: Callable[[Path], Optional[list[str]]] = find_openclaw, popen=subprocess.Popen,
                 run=subprocess.run, http=requests, client: Optional[OpenClawClient] = None, port: int = PORT,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 start_wait_s: float = START_WAIT_S, pid_alive: Callable[[int], bool] = None,
                 start_most_s: float = START_MOST_S):
        self.root = Path(home)
        self.home = self.root / "openclaw"
        self.ergo_key, self.bridge, self.enabled = ergo_key, bridge, enabled
        self.finder, self.popen, self.run, self.http = finder, popen, run, http
        self.port, self.clock, self.sleep, self.start_wait_s = port, clock, sleep, start_wait_s
        self.start_most_s = start_most_s
        self.client = client or OpenClawClient(self.api_key, port)
        self.pid_alive = pid_alive or _pid_alive
        self.history: deque = deque(maxlen=200)
        self.error = ""
        self.installing = False
        self._proc: Optional[subprocess.Popen] = None
        self._version: Optional[str] = None
        self._lock = threading.RLock()
        self._quit = threading.Event()  # stop() asks a start that's waiting (on another thread) to give up

    # ---- keys and files ------------------------------------------------------------------------------------
    def api_key(self) -> str:
        """The gateway's shared token, sealed for this Windows user."""
        path = self.root / "openclaw_gateway.key"
        if path.exists():
            try:
                key = unseal(path.read_bytes()).decode().strip()
                if len(key) >= 32:
                    return key
            except Exception:
                log.warning("openclaw: the saved gateway token couldn't be read; making a new one")
        key = secrets.token_urlsafe(32)
        write_sealed(path, key.encode())
        return key

    @property
    def config_path(self) -> Path:
        return self.home / "openclaw.json"

    @property
    def workspace(self) -> Path:
        return self.home / "workspace"

    @property
    def gateway_log(self) -> Path:
        return self.home / "jarvis-gateway.log"

    @property
    def _state_path(self) -> Path:
        return self.home / "jarvis-gateway.json"

    def configure(self) -> Path:
        """Merge Jarvis's keys into OpenClaw's config (the old one is kept as openclaw.json.bak) and write the
        workspace guide that teaches OpenClaw how to use Jarvis."""
        self.home.mkdir(parents=True, exist_ok=True)
        old: dict = {}
        if self.config_path.exists():
            text = self.config_path.read_text(encoding="utf-8")
            try:
                old = json.loads(text)
            except ValueError:
                log.warning("openclaw: openclaw.json unreadable; starting it again (kept as openclaw.json.bak)")
            (self.home / "openclaw.json.bak").write_text(text, encoding="utf-8")
        cfg = ergo_only(old if isinstance(old, dict) else {}, self.bridge.url, self.workspace, self.port)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.config_path)
        self.workspace.mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text(WORKSPACE_GUIDE, encoding="utf-8")
        return self.config_path

    # ---- install --------------------------------------------------------------------------------------------
    def installed(self) -> Optional[list[str]]:
        return self.finder(self.home)

    def version(self) -> str:
        cmd = self.installed()
        if not cmd:
            return ""
        if self._version is None:
            try:
                out = self.run([*cmd, "--version"], capture_output=True, text=True, timeout=120,
                               env=gateway_env(dict(os.environ), self.home, "", "", ""), **_hidden())
                self._version = (out.stdout or "").strip().splitlines()[0] if out.stdout else ""
            except (OSError, subprocess.SubprocessError, IndexError):
                self._version = ""
        return self._version

    def install(self, progress: Callable[[float, str], None] = lambda p, m: None) -> dict:
        """Node.js (checked against nodejs.org's SHA-256 list) and the pinned OpenClaw package from npm, both into
        `JarvisBooks\\openclaw`, without admin rights. npm's output goes to openclaw\\install.log."""
        if sys.platform != "win32":
            raise OpenClawError("Jarvis installs OpenClaw on Windows. Here, install it yourself "
                                f"(npm install -g openclaw@{VERSION}) and put `openclaw` on PATH (or set JARVIS_OPENCLAW).")
        with self._lock:
            if self.installing:
                raise OpenClawError("OpenClaw is already being installed")
            self.installing = True
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            node = node_dir(self.home)
            if not (node / "node.exe").exists():
                progress(0.05, f"Downloading Node.js {NODE_VERSION}")
                self._install_node(node)
            progress(0.4, f"Installing OpenClaw {VERSION}")
            npm = node / "npm.cmd"
            env = gateway_env(dict(os.environ), self.home, "", "", "")
            try:
                with open(self.home / "install.log", "w", encoding="utf-8", errors="replace") as logf:
                    done = self.run([str(npm), "install", "--global", "--prefix", str(self.home / "npm"),
                                     f"openclaw@{VERSION}", "--no-fund", "--no-audit"],
                                    stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                    cwd=str(self.home), timeout=INSTALL_TIMEOUT_S, **_hidden())
            except subprocess.TimeoutExpired:
                raise OpenClawError("installing OpenClaw ran for an hour without finishing "
                                    "(see openclaw\\install.log)") from None
            self._version = None
            if done.returncode != 0 or not self.installed():
                raise OpenClawError(f"installing OpenClaw failed (code {done.returncode}); see openclaw\\install.log")
        finally:
            self.installing = False
        progress(0.9, "Setting OpenClaw up for Ergo 1.0 and Jarvis")
        self.configure()
        return {"installed": True, "version": self.version()}

    def _install_node(self, target: Path) -> None:
        try:
            sums = self.http.get(NODE_DIST + "SHASUMS256.txt", timeout=60)
            sums.raise_for_status()
            want = next((line.split()[0] for line in sums.text.splitlines()
                         if line.strip().endswith("  " + NODE_ZIP)), None)
            if not want:
                raise OpenClawError(f"nodejs.org's checksum list has no {NODE_ZIP}")
            zip_path = self.home / NODE_ZIP
            digest = hashlib.sha256()
            with self.http.get(NODE_DIST + NODE_ZIP, timeout=120, stream=True) as resp:
                resp.raise_for_status()
                with open(zip_path, "wb") as f:
                    for chunk in resp.iter_content(1 << 20):
                        digest.update(chunk)
                        f.write(chunk)
        except requests.RequestException as exc:
            raise OpenClawError(f"Node.js couldn't be downloaded ({type(exc).__name__})") from None
        try:
            if digest.hexdigest() != want:
                raise OpenClawError("the Node.js download didn't match nodejs.org's checksum, so it wasn't used")
            tmp = self.home / "node.tmp"
            shutil.rmtree(tmp, ignore_errors=True)
            with zipfile.ZipFile(zip_path) as zf:
                root = tmp.resolve()
                for name in zf.namelist():
                    if not (tmp / name).resolve().is_relative_to(root):
                        raise OpenClawError("the Node.js download has a file outside its folder, so it wasn't used")
                zf.extractall(tmp)
            inner = tmp / NODE_ZIP[:-4]
            if not (inner / "node.exe").exists():
                raise OpenClawError("the Node.js download has no node.exe")
            shutil.rmtree(target, ignore_errors=True)
            inner.replace(target)
            shutil.rmtree(tmp, ignore_errors=True)
        finally:
            zip_path.unlink(missing_ok=True)

    # ---- running --------------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        """Jarvis's gateway answers. Jarvis's token and prompts only ever go to a process Jarvis started (this run, or
        the one its state file names, or a proven-own orphan reclaimed after a restart), never to whatever else
        might be listening on the port."""
        if self._owned_pid() is None:
            self.adopt()
        return self._owned_pid() is not None and self.client.healthy() and self.client.ours()

    def _owned_pid(self) -> Optional[int]:
        if self._proc is not None:
            return self._proc.pid if self._proc.poll() is None else None
        pid = self._saved_pid()
        return pid if pid and self.pid_alive(pid) else None

    def unavailable(self) -> Optional[str]:
        """Why OpenClaw can't take a message right now, or None."""
        if not self.installed():
            return ("OpenClaw isn't installed yet. Press Install in Jarvis's OpenClaw tab, or tell Jarvis "
                    "\"install OpenClaw\".")
        if not self.ergo_key():
            return "OpenClaw runs only on Ergo 1.0, and there's no Ergo key saved in Jarvis."
        if not self.enabled() and not self.running:
            return "OpenClaw is turned off. Turn on \"Start OpenClaw with Jarvis\" in the OpenClaw tab."
        return None

    def start(self) -> dict:
        with self._lock:
            cmd = self.installed()
            if not cmd:
                raise OpenClawError("OpenClaw isn't installed yet")
            key = self.ergo_key()
            if not key:
                raise OpenClawError("OpenClaw runs only on Ergo 1.0, and there's no Ergo key saved in Jarvis")
            if not self.bridge.start():
                raise OpenClawError(f"the Jarvis bridge couldn't start ({self.bridge.error})")
            self.configure()
            adopted = self._proc is None
            if self.running:
                return {"running": True, "adopted": adopted}
            if self.client.healthy() and not self._end_stale_own_gateway():
                raise OpenClawError(f"another program is using OpenClaw's port {self.port}; close it and try again")
            env = gateway_env(dict(os.environ), self.home, key, self.api_key(), self.bridge.token())
            logf = open(self.gateway_log, "a", encoding="utf-8", errors="replace")
            try:
                kw = ({"creationflags": CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS} if sys.platform == "win32"
                      else {"start_new_session": True})
                self._proc = self.popen([*cmd, "gateway", "run", "--port", str(self.port), "--bind", "loopback",
                                         "--auth", "token"], env=env, cwd=str(self.home), stdout=logf,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
            finally:
                logf.close()
            self._state_path.write_text(json.dumps({"pid": self._proc.pid, "port": self.port,
                                                    "started": self.clock()}), encoding="utf-8")
            begun = self.clock()
            deadline, size = begun + self.start_wait_s, _size(self.gateway_log)
            self._quit.clear()
            while self.clock() < deadline and not self._quit.is_set():
                if self._proc.poll() is not None:
                    self._proc, self.error = None, "OpenClaw stopped while starting (see openclaw\\jarvis-gateway.log)"
                    self._state_path.unlink(missing_ok=True)
                    raise OpenClawError(self.error)
                if self.running:
                    self.error = ""
                    log.info("openclaw: gateway running (pid %s)", self._proc.pid)
                    return {"running": True, "adopted": False}
                self.sleep(1.0)
                grown = _size(self.gateway_log)
                if grown != size:  # still writing start-up steps: a busy computer, not a stuck gateway
                    size = grown
                    deadline = min(max(deadline, self.clock() + self.start_wait_s), begun + self.start_most_s)
            self.stop()
            self.error = "OpenClaw didn't start in time (see openclaw\\jarvis-gateway.log)"
            raise OpenClawError(self.error)

    def stop(self) -> None:
        self._quit.set()
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is not None:
                pid = proc.pid
            elif self.running:
                pid = self._saved_pid()
            else:
                # A gateway Jarvis started before a restart may still be there with a stale/missing state file.
                pid = self._saved_pid() if self.adopt() else None
            if pid:
                _end(pid, self.run)
            if proc is not None:
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self._state_path.unlink(missing_ok=True)

    def _saved_pid(self) -> Optional[int]:
        try:
            return int(json.loads(self._state_path.read_text(encoding="utf-8"))["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_state(self, pid: int) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"pid": int(pid), "port": self.port, "started": self.clock()}),
                       encoding="utf-8")
        tmp.replace(self._state_path)

    # ---- reclaiming a gateway Jarvis started before a restart ------------------------------------------
    def _gateway_cmd(self) -> list[str]:
        """The exact command line Jarvis uses to start its own gateway."""
        cmd = self.installed()
        if not cmd:
            return []
        return [*cmd, "gateway", "run", "--port", str(self.port), "--bind", "loopback", "--auth", "token"]

    @staticmethod
    def _norm_arg(arg: str) -> str:
        text = str(arg or "").strip().strip('"')
        if "\\" in text or "/" in text:
            text = os.path.normpath(text)
        return os.path.normcase(text).lower()

    def _same_gateway_command(self, cmdline) -> bool:
        """True when `cmdline` is Jarvis's own gateway, not another program on the same port."""
        want = self._gateway_cmd()
        if not want or not isinstance(cmdline, (list, tuple)) or len(cmdline) != len(want):
            return False
        return all(self._norm_arg(a) == self._norm_arg(b) for a, b in zip(cmdline, want))

    def listener_pids(self, port: Optional[int] = None) -> list[int]:
        """PIDs listening on the gateway's loopback port (Windows only, one bounded query)."""
        if sys.platform != "win32":
            return []
        port = int(port or self.port)
        script = (f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | "
                  "Select-Object -ExpandProperty OwningProcess")
        try:
            done = self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=PROCESS_SCAN_TIMEOUT_S,
                            encoding="utf-8", errors="replace", **_hidden())
        except (OSError, subprocess.SubprocessError):
            return []
        pids = []
        for line in (done.stdout or "").splitlines():
            try:
                pid = int(line.strip())
            except ValueError:
                continue
            if pid > 0 and pid not in pids:
                pids.append(pid)
        return pids

    def process_cmdline(self, pid: int) -> list[str]:
        """The process's command line as an argument list, or [] when it can't be read."""
        if sys.platform != "win32" or pid <= 0:
            return []
        script = (f"Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\" | "
                  "Select-Object -ExpandProperty CommandLine")
        try:
            done = self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=PROCESS_SCAN_TIMEOUT_S,
                            encoding="utf-8", errors="replace", **_hidden())
        except (OSError, subprocess.SubprocessError):
            return []
        text = (done.stdout or "").strip()
        return _windows_argv(text) if text else []

    def _matches_own_gateway(self, pid: int) -> bool:
        return self._same_gateway_command(self.process_cmdline(pid))

    def adopt(self) -> bool:
        """Make a gateway Jarvis started before (a crash/restart left it running) Jarvis's own again.

        The saved PID is the first record. When it is dead or missing, a listener on Jarvis's port is only
        adopted when its command line is exactly Jarvis's own gateway command **and** it accepts Jarvis's
        sealed gateway token. A foreign listener is never sent the token and never stopped.
        """
        if self._proc is not None:
            return True
        pid = self._saved_pid()
        if pid and self.pid_alive(pid):
            return True
        if not self.client.healthy():
            return False
        for candidate in self.listener_pids(self.port):
            if candidate == pid or not self._matches_own_gateway(candidate):
                continue
            if not self.client.ours():
                return False
            self._write_state(candidate)
            log.info("openclaw: adopted Jarvis's own gateway (pid %s)", candidate)
            return True
        return False

    def _end_stale_own_gateway(self) -> bool:
        """Ends Jarvis's own old gateway when it holds the port but no longer takes Jarvis's token (it was started
        with an older one). Only a process whose command line is exactly Jarvis's gateway command is ended."""
        own = [pid for pid in self.listener_pids(self.port) if self._matches_own_gateway(pid)]
        if not own:
            return False
        for pid in own:
            log.info("openclaw: ending Jarvis's old gateway (pid %s) that holds port %s", pid, self.port)
            _end(pid, self.run)
        deadline = self.clock() + PORT_FREE_WAIT_S
        while self.clock() < deadline:
            if not self.client.healthy():
                self._state_path.unlink(missing_ok=True)
                return True
            self.sleep(1.0)
        return False

    def autostart(self) -> None:
        """Start with Jarvis when it's installed and turned on; problems are kept for the tab, never raised."""
        if not self.enabled() or not self.installed() or not self.ergo_key():
            return
        try:
            self.start()
        except OpenClawError as exc:
            self.error = str(exc)
            log.warning("openclaw: %s", exc)

    # ---- talking --------------------------------------------------------------------------------------------
    def ask(self, text: str, channel: str = "jarvis") -> str:
        """Send OpenClaw one message (its session per channel keeps the conversation) and return its answer."""
        text = (text or "").strip()
        if not text:
            raise OpenClawError("there's nothing to send to OpenClaw")
        why = self.unavailable()
        if why:
            raise OpenClawError(why)
        if not self.running:
            self.start()
        self.history.append({"who": "you", "channel": channel, "text": text, "at": self.clock()})
        try:
            answer = self.client.chat(text, f"jarvis-{channel}")
        except OpenClawError as exc:
            self.history.append({"who": "error", "channel": channel, "text": str(exc), "at": self.clock()})
            raise
        self.history.append({"who": "openclaw", "channel": channel, "text": answer, "at": self.clock()})
        return answer or "(OpenClaw finished without a written answer.)"

    def status(self) -> dict:
        cmd = self.installed()
        running = bool(cmd) and self.running
        return {"installed": bool(cmd), "path": cmd[-1] if cmd else "", "version": self.version() if cmd else "",
                "running": running, "installing": self.installing, "model": f"{MODEL} (Ergo 1.0, no fallback)",
                "ergo_key": bool(self.ergo_key()), "enabled": bool(self.enabled()), "error": self.error,
                "bridge": self.bridge.status(), "home": str(self.home), "port": self.port}


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return -1


def _windows_argv(text: str) -> list[str]:
    """Split a Windows command line into its arguments (the same rules as CommandLineToArgvW).

    Pure Python on purpose: calling the shell32 API through ctypes with the wrong signature crashes the
    whole process on Windows, which is not an acceptable risk for an ownership check.
    """
    if not text:
        return []
    args: list[str] = []
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i] in " \t":
            i += 1
        if i >= n:
            break
        out: list[str] = []
        in_quotes = False
        while i < n:
            ch = text[i]
            if ch == "\\":
                j = i
                while i < n and text[i] == "\\":
                    i += 1
                slashes = i - j
                if i < n and text[i] == '"':
                    out.append("\\" * (slashes // 2))
                    if slashes % 2:
                        out.append('"')
                    else:
                        in_quotes = not in_quotes
                    i += 1
                else:
                    out.append("\\" * slashes)
                continue
            if ch == '"':
                in_quotes = not in_quotes
                i += 1
                continue
            if ch in " \t" and not in_quotes:
                break
            out.append(ch)
            i += 1
        args.append("".join(out))
    return args


def _hidden() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def _pid_alive(pid: int) -> bool:
    """Whether a process of this user with that id is running."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:  # gone, or another user's process (never Jarvis's gateway)
        return False
    return True


def _end(pid: int, run) -> None:
    """End the gateway and everything it started."""
    try:
        if sys.platform == "win32":
            run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30, **_hidden())
        else:
            os.killpg(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        log.info("openclaw: gateway %s was already gone", pid)
