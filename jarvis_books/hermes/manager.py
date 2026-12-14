"""Hermes Agent's life inside Jarvis: find or install it, write its config (Ergo 1.0 only, the Jarvis bridge as an
MCP server), start its gateway hidden at below-normal priority, adopt one a crashed Jarvis left running, stop it,
and talk to it through its local API server (`/v1/chat/completions` on 127.0.0.1).

Hermes keeps its data in `JarvisBooks\\hermes` (`HERMES_HOME`), so Jarvis owns that config and never touches another
Hermes setup. No secret goes into Hermes' files: the Ergo key, the API server key and the bridge token reach the
gateway only through its process environment, and Telegram and other model keys are taken out of that environment,
so Hermes never reads the Jarvis bot (Telegram allows one reader per bot) and has no other model to switch to.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional

import requests

from jarvis_books.hermes.guide import SKILL
from jarvis_books.keystore import unseal, write_sealed
from jarvis_books.llm.ergo import CONTEXT_TOKENS, ERGO_URL, MODEL

log = logging.getLogger(__name__)

API_PORT = 8642
INSTALL_URL = "https://hermesagent.com/install.ps1"
INSTALL_TIMEOUT_S = 3600
START_WAIT_S = 120.0
ASK_TIMEOUT_S = 1800.0
KEY_ENV = "ERGO_API_KEY"
TOKEN_ENV = "JARVIS_BRIDGE_TOKEN"
CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
# Taken out of the gateway's environment: Telegram (Jarvis reads the bot) and every other model's key (Ergo only).
STRIP_ENV = ("JARVIS_TELEGRAM_KEY", "JARVIS_ERGO_KEY", "AWS_BEARER_TOKEN_BEDROCK", "GEMINI_API_KEY",
             "GOOGLE_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY",
             "NOUS_API_KEY", "DEEPSEEK_API_KEY", "XAI_API_KEY", "MISTRAL_API_KEY", "HF_TOKEN",
             "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE")
STRIP_PREFIXES = ("TELEGRAM_",)
OWN_PROVIDERS = (None, "", "auto", "main")


class HermesError(Exception):
    """Something Justin should read, in plain words."""


def find_hermes() -> Optional[str]:
    """The Hermes command: JARVIS_HERMES, the Windows installer's launcher, then PATH."""
    if os.environ.get("JARVIS_HERMES"):
        path = os.environ["JARVIS_HERMES"]
        return path if Path(path).exists() else None
    if sys.platform == "win32":
        bin_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "bin"
        for name in ("hermes.exe", "hermes.cmd", "hermes.bat", "hermes.ps1"):
            if (bin_dir / name).exists():
                return str(bin_dir / name)
    return shutil.which("hermes")


def gateway_env(base: dict, home: Path, ergo_key: str, api_key: str, token: str, port: int = API_PORT) -> dict:
    env = {k: v for k, v in base.items() if k not in STRIP_ENV and not k.startswith(STRIP_PREFIXES)}
    env.update({"HERMES_HOME": str(home), KEY_ENV: ergo_key, "API_SERVER_KEY": api_key,
                "API_SERVER_HOST": "127.0.0.1", "API_SERVER_PORT": str(port), TOKEN_ENV: token,
                "PYTHONIOENCODING": "utf-8"})
    return env


def ergo_only(config: dict, bridge_url: str) -> dict:
    """Jarvis's keys in Hermes' config: Ergo 1.0 as the model with no fallback, every side task on that model, the
    Jarvis bridge as an MCP server, and Hermes' own dangerous shell commands refused when nobody can answer."""
    cfg = dict(config or {})
    cfg["model"] = {"default": MODEL, "provider": "custom", "base_url": ERGO_URL, "key_env": KEY_ENV,
                    "api_mode": "chat_completions", "context_length": CONTEXT_TOKENS}
    for key in ("fallback_providers", "fallback_model"):
        cfg.pop(key, None)
    aux = cfg.get("auxiliary")
    if isinstance(aux, dict):
        for task, val in aux.items():
            if isinstance(val, dict) and val.get("provider") not in OWN_PROVIDERS:
                aux[task] = {k: v for k, v in val.items() if k not in ("model", "base_url", "api_key", "key_env")}
                aux[task]["provider"] = "auto"
    deleg = cfg.get("delegation")
    if isinstance(deleg, dict) and deleg.get("provider") not in OWN_PROVIDERS:
        cfg["delegation"] = {k: v for k, v in deleg.items() if k not in ("model", "base_url", "api_key", "key_env")}
        cfg["delegation"]["provider"] = "auto"
    servers = cfg.get("mcp_servers") if isinstance(cfg.get("mcp_servers"), dict) else {}
    servers["jarvis"] = {"url": bridge_url, "headers": {"Authorization": f"Bearer ${{{TOKEN_ENV}}}"},
                         "timeout": 900, "connect_timeout": 30}
    cfg["mcp_servers"] = servers
    approvals = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
    approvals["unattended_mode"] = "deny"
    cfg["approvals"] = approvals
    return cfg


class HermesClient:
    """Hermes' local API server."""

    def __init__(self, key: Callable[[], str], port: int = API_PORT, session: Optional[requests.Session] = None):
        self.key, self.port = key, port
        self.session = session or requests.Session()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def healthy(self) -> bool:
        try:
            return self.session.get(self.base + "/health", timeout=3).status_code == 200
        except requests.RequestException:
            return False

    def ours(self) -> bool:
        """True when the server there accepts Jarvis's key (so it's the gateway Jarvis started)."""
        try:
            resp = self.session.get(self.base + "/v1/models", headers=self._auth(), timeout=5)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def chat(self, text: str, session_id: str, timeout: float = ASK_TIMEOUT_S) -> str:
        try:
            resp = self.session.post(self.base + "/v1/chat/completions", timeout=timeout,
                                     headers={**self._auth(), "X-Hermes-Session-Id": session_id},
                                     json={"model": "hermes-agent", "messages": [{"role": "user", "content": text}]})
        except requests.Timeout:
            raise HermesError("Hermes took too long to answer") from None
        except requests.RequestException:
            raise HermesError("Jarvis couldn't reach Hermes on this computer") from None
        if resp.status_code == 401:
            raise HermesError("Hermes refused Jarvis's key; restart Hermes from the Hermes tab")
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200:
            err = body.get("error") if isinstance(body, dict) else None
            why = (err.get("message") if isinstance(err, dict) else err) or f"status {resp.status_code}"
            raise HermesError(f"Hermes couldn't answer ({str(why)[:300]})")
        try:
            return str(body["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError):
            raise HermesError("Hermes sent an answer Jarvis couldn't read") from None

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.key()}"}


class HermesManager:
    def __init__(self, home: Path, ergo_key: Callable[[], Optional[str]], bridge, enabled: Callable[[], bool],
                 finder: Callable[[], Optional[str]] = find_hermes, popen=subprocess.Popen, run=subprocess.run,
                 client: Optional[HermesClient] = None, port: int = API_PORT, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, start_wait_s: float = START_WAIT_S,
                 pid_alive: Callable[[int], bool] = None):
        self.root = Path(home)
        self.home = self.root / "hermes"
        self.ergo_key, self.bridge, self.enabled = ergo_key, bridge, enabled
        self.finder, self.popen, self.run = finder, popen, run
        self.port, self.clock, self.sleep, self.start_wait_s = port, clock, sleep, start_wait_s
        self.client = client or HermesClient(self.api_key, port)
        self.pid_alive = pid_alive or _pid_alive
        self.history: deque = deque(maxlen=200)
        self.error = ""
        self.installing = False
        self._proc: Optional[subprocess.Popen] = None
        self._version: Optional[str] = None
        self._lock = threading.RLock()

    # ---- keys and files ------------------------------------------------------------------------------------
    def api_key(self) -> str:
        path = self.root / "hermes_api.key"
        if path.exists():
            try:
                key = unseal(path.read_bytes()).decode().strip()
                if len(key) >= 32:
                    return key
            except Exception:
                log.warning("hermes: the saved API key couldn't be read; making a new one")
        key = secrets.token_urlsafe(32)
        write_sealed(path, key.encode())
        return key

    @property
    def config_path(self) -> Path:
        return self.home / "config.yaml"

    @property
    def _state_path(self) -> Path:
        return self.home / "jarvis-gateway.json"

    def configure(self) -> Path:
        """Merge Jarvis's keys into Hermes' config.yaml (the old one is kept as config.yaml.bak) and write the
        jarvis skill. Hermes' .env in this home may never hold a Telegram key."""
        import yaml

        self.home.mkdir(parents=True, exist_ok=True)
        old = {}
        if self.config_path.exists():
            text = self.config_path.read_text(encoding="utf-8")
            try:
                old = yaml.safe_load(text) or {}
            except yaml.YAMLError:
                log.warning("hermes: config.yaml unreadable; starting it again (kept as config.yaml.bak)")
            (self.home / "config.yaml.bak").write_text(text, encoding="utf-8")
        cfg = ergo_only(old if isinstance(old, dict) else {}, self.bridge.url)
        tmp = self.config_path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
        tmp.replace(self.config_path)
        skill = self.home / "skills" / "jarvis" / "SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(SKILL, encoding="utf-8")
        env_file = self.home / ".env"
        if env_file.exists():
            lines = env_file.read_text(encoding="utf-8").splitlines()
            kept = [ln for ln in lines if not re.match(r"\s*(export\s+)?TELEGRAM_", ln)]
            if len(kept) != len(lines):
                env_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
        return self.config_path

    # ---- install --------------------------------------------------------------------------------------------
    def installed(self) -> Optional[str]:
        return self.finder()

    def version(self) -> str:
        exe = self.installed()
        if not exe:
            return ""
        if self._version is None:
            try:
                out = self.run([exe, "--version"], capture_output=True, text=True, timeout=60,
                               env={**os.environ, "HERMES_HOME": str(self.home)}, **_hidden())
                self._version = (out.stdout or "").strip().splitlines()[0] if out.stdout else ""
            except (OSError, subprocess.SubprocessError, IndexError):
                self._version = ""
        return self._version

    def install(self, progress: Callable[[float, str], None] = lambda p, m: None) -> dict:
        """Hermes' official Windows installer, without questions, the browser or computer-use drivers (Jarvis has
        its own). Its output goes to hermes\\install.log."""
        if sys.platform != "win32":
            raise HermesError("Jarvis installs Hermes on Windows. Here, install it yourself and put `hermes` on PATH "
                              "(or set JARVIS_HERMES).")
        with self._lock:
            if self.installing:
                raise HermesError("Hermes is already being installed")
            self.installing = True
        self.home.mkdir(parents=True, exist_ok=True)
        script = (f"& ([scriptblock]::Create((Invoke-RestMethod '{INSTALL_URL}'))) "
                  "-NonInteractive -SkipBrowser -SkipComputerUse")
        progress(0.05, "Downloading and installing Hermes Agent")
        try:
            with open(self.home / "install.log", "w", encoding="utf-8", errors="replace") as logf:
                done = self.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                                stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                timeout=INSTALL_TIMEOUT_S, **_hidden())
        except subprocess.TimeoutExpired:
            raise HermesError("Hermes' installer ran for an hour without finishing (see hermes\\install.log)") from None
        finally:
            self.installing = False
        self._version = None
        if done.returncode != 0 or not self.installed():
            raise HermesError(f"Hermes' installer failed (code {done.returncode}); see hermes\\install.log")
        progress(0.9, "Setting Hermes up for Ergo 1.0 and Jarvis")
        self.configure()
        return {"installed": True, "version": self.version()}

    # ---- running --------------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        """Jarvis's gateway answers. Jarvis's key and prompts only ever go to a process Jarvis started (this run, or
        the one its state file names), never to whatever else might be listening on the port."""
        return self._owned_pid() is not None and self.client.healthy() and self.client.ours()

    def _owned_pid(self) -> Optional[int]:
        if self._proc is not None:
            return self._proc.pid if self._proc.poll() is None else None
        pid = self._saved_pid()
        return pid if pid and self.pid_alive(pid) else None

    def unavailable(self) -> Optional[str]:
        """Why Hermes can't take a message right now, or None."""
        if not self.installed():
            return "Hermes isn't installed yet. Press Install in Jarvis's Hermes tab, or tell Jarvis \"install Hermes\"."
        if not self.ergo_key():
            return "Hermes runs only on Ergo 1.0, and there's no Ergo key saved in Jarvis."
        if not self.enabled() and not self.running:
            return "Hermes is turned off. Turn on \"Start Hermes with Jarvis\" in the Hermes tab."
        return None

    def start(self) -> dict:
        with self._lock:
            exe = self.installed()
            if not exe:
                raise HermesError("Hermes isn't installed yet")
            key = self.ergo_key()
            if not key:
                raise HermesError("Hermes runs only on Ergo 1.0, and there's no Ergo key saved in Jarvis")
            if not self.bridge.start():
                raise HermesError(f"the Jarvis bridge couldn't start ({self.bridge.error})")
            self.configure()
            if self.running:
                return {"running": True, "adopted": self._proc is None}
            if self.client.healthy():
                raise HermesError(f"another program is using Hermes' port {self.port}; close it and try again")
            self.home.mkdir(parents=True, exist_ok=True)
            env = gateway_env(dict(os.environ), self.home, key, self.api_key(), self.bridge.token(), self.port)
            logf = open(self.home / "jarvis-gateway.log", "a", encoding="utf-8", errors="replace")
            try:
                kw = ({"creationflags": CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS} if sys.platform == "win32"
                      else {"start_new_session": True})
                self._proc = self.popen([exe, "gateway", "run"], env=env, cwd=str(self.home), stdout=logf,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
            finally:
                logf.close()
            self._state_path.write_text(json.dumps({"pid": self._proc.pid, "port": self.port,
                                                    "started": self.clock()}), encoding="utf-8")
            deadline = self.clock() + self.start_wait_s
            while self.clock() < deadline:
                if self._proc.poll() is not None:
                    self._proc, self.error = None, "Hermes stopped while starting (see hermes\\jarvis-gateway.log)"
                    raise HermesError(self.error)
                if self.running:
                    self.error = ""
                    log.info("hermes: gateway running (pid %s)", self._proc.pid)
                    return {"running": True, "adopted": False}
                self.sleep(1.0)
            self.stop()
            self.error = "Hermes didn't start in time (see hermes\\jarvis-gateway.log)"
            raise HermesError(self.error)

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            pid = proc.pid if proc is not None else (self._saved_pid() if self.running else None)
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

    def autostart(self) -> None:
        """Start with Jarvis when it's installed and turned on; problems are kept for the tab, never raised."""
        if not self.enabled() or not self.installed() or not self.ergo_key():
            return
        try:
            self.start()
        except HermesError as exc:
            self.error = str(exc)
            log.warning("hermes: %s", exc)

    # ---- talking --------------------------------------------------------------------------------------------
    def ask(self, text: str, channel: str = "jarvis") -> str:
        """Send Hermes one message (its session per channel keeps the conversation) and return its answer."""
        text = (text or "").strip()
        if not text:
            raise HermesError("there's nothing to send to Hermes")
        why = self.unavailable()
        if why:
            raise HermesError(why)
        if not self.running:
            self.start()
        self.history.append({"who": "you", "channel": channel, "text": text, "at": self.clock()})
        try:
            answer = self.client.chat(text, f"jarvis-{channel}")
        except HermesError as exc:
            self.history.append({"who": "error", "channel": channel, "text": str(exc), "at": self.clock()})
            raise
        self.history.append({"who": "hermes", "channel": channel, "text": answer, "at": self.clock()})
        return answer or "(Hermes finished without a written answer.)"

    def status(self) -> dict:
        exe = self.installed()
        running = bool(exe) and self.running
        return {"installed": bool(exe), "path": exe or "", "version": self.version() if exe else "",
                "running": running, "installing": self.installing, "model": f"{MODEL} (Ergo 1.0, no fallback)",
                "ergo_key": bool(self.ergo_key()), "enabled": bool(self.enabled()), "error": self.error,
                "bridge": self.bridge.status(), "home": str(self.home)}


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
        log.info("hermes: gateway %s was already gone", pid)
