"""Runs Agent S3 tasks for Jarvis: screenshot, ask Agent S for the next action, run it, repeat until it says done.

Agent S's own command-line loop (gui_agents/s3/cli_app.py) execs every action with no question on Windows and
stops after 15 steps. Here the whole task waits for the author's yes through Jarvis's gate before it starts (or
runs straight away in Full control), can be stopped at any step, and code it runs goes through the Windows
controller in windows.py, which keeps Jarvis's refusal list for commands that could wipe a drive or break Windows."""
from __future__ import annotations

import importlib.util
import io
import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.computer.terminal import assess

log = logging.getLogger(__name__)

DEFAULT_MODEL = "openai/gpt-4.1-mini"
DEFAULT_GROUND_MODEL = "bytedance/ui-tars-1.5-7b"
MAX_STEPS = 30
MAX_SCREEN = 2400
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def installed() -> bool:
    return importlib.util.find_spec("gui_agents") is not None


def agent_platform(platform: str = sys.platform) -> str:
    return "windows" if platform.startswith("win") else "darwin" if platform == "darwin" else "linux"


@dataclass
class AgentSConfig:
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    ground_model: str = DEFAULT_GROUND_MODEL
    ground_width: int = 1920
    ground_height: int = 1080
    screen_width: int = 1920
    screen_height: int = 1080
    max_steps: int = MAX_STEPS

    @classmethod
    def from_pool(cls, pool, settings: Optional[dict] = None) -> "AgentSConfig":
        """Uses the first OpenRouter key in Jarvis's key switcher that is ready (OpenRouter serves both the main
        model and the UI-TARS grounding model Agent S needs to find things on screen)."""
        s = settings or {}
        entries = []
        if pool is not None:
            try:
                entries = [e for e in pool.ready() if e.get("provider") == "openrouter"]
            except Exception:
                log.exception("key pool unavailable for Agent S")
        e = entries[0] if entries else {}
        return cls(api_key=e.get("key", ""), base_url=e.get("base_url") or DEFAULT_BASE_URL,
                   model=s.get("agent_s_model") or DEFAULT_MODEL,
                   ground_model=s.get("agent_s_ground_model") or DEFAULT_GROUND_MODEL)

    def engine_params(self) -> dict:
        return {"engine_type": "open_router", "model": self.model, "base_url": self.base_url, "api_key": self.api_key}

    def ground_params(self) -> dict:
        return {"engine_type": "open_router", "model": self.ground_model, "base_url": self.base_url,
                "api_key": self.api_key, "grounding_width": self.ground_width, "grounding_height": self.ground_height}


@dataclass
class TaskState:
    task: str = ""
    status: str = "idle"  # idle, working, done, failed, stopped
    steps: list = field(default_factory=list)
    message: str = ""
    started: float = 0.0


def _scaled(w: int, h: int) -> tuple[int, int]:
    scale = min(MAX_SCREEN / w, MAX_SCREEN / h, 1)
    return int(w * scale), int(h * scale)


def _default_screen_size() -> tuple[int, int]:
    import pyautogui
    return _scaled(*pyautogui.size())


def _default_screenshot() -> bytes:
    import pyautogui
    from PIL import Image
    shot = pyautogui.screenshot()
    shot = shot.resize(_scaled(*shot.size), Image.LANCZOS)
    buf = io.BytesIO()
    shot.save(buf, format="PNG")
    return buf.getvalue()


def _default_execute(code: str) -> None:
    exec(code, {"__name__": "agent_s_action"})


class AgentSSession:
    """One Agent S for Jarvis. `factory(config, controller, platform)` builds the agent (gui_agents by default)."""

    def __init__(self, work_dir: Path, config: Callable[[], AgentSConfig], factory: Optional[Callable] = None,
                 screenshot: Callable[[], bytes] = _default_screenshot,
                 execute: Callable[[str], None] = _default_execute, platform: str = sys.platform,
                 sleep: Callable[[float], None] = time.sleep,
                 screen_size: Callable[[], tuple[int, int]] = _default_screen_size):
        from jarvis_books.agent_s.windows import WindowsController
        self.config = config
        self.factory = factory or self._gui_agents
        self.screenshot = screenshot
        self.execute = execute
        self.platform = agent_platform(platform)
        self.sleep = sleep
        self.screen_size = screen_size
        self.controller = WindowsController(Path(work_dir), platform=platform)
        self.state = TaskState()
        self._lock = threading.Lock()

    @staticmethod
    def _gui_agents(config: AgentSConfig, controller, platform: str):
        from gui_agents.s3.agents.agent_s import AgentS3
        from gui_agents.s3.agents.grounding import OSWorldACI
        from jarvis_books.agent_s.windows import LocalEnv, fix_for_windows
        aci = OSWorldACI(env=LocalEnv(controller), platform=platform, engine_params_for_generation=config.engine_params(),
                         engine_params_for_grounding=config.ground_params(), width=config.screen_width,
                         height=config.screen_height)
        fix_for_windows(aci)
        return AgentS3(config.engine_params(), aci, platform=platform)

    def ready(self) -> dict:
        """{ok, why}: whether Agent S can run (package installed, OpenRouter key present)."""
        if self.factory is self._gui_agents and not installed():
            return {"ok": False, "why": "the Agent S package (gui-agents) isn't installed"}
        if not self.config().api_key:
            return {"ok": False, "why": "Agent S needs an OpenRouter key in Jarvis's key switcher"}
        return {"ok": True, "why": ""}

    def status(self) -> dict:
        s = self.state
        return {"task": s.task, "status": s.status, "steps": len(s.steps), "message": s.message,
                "last_steps": s.steps[-3:], "platform": self.platform}

    def run(self, task: str, progress: Callable[[float, str], None] = lambda p, m: None,
            cancel: Optional[threading.Event] = None, context: str = "") -> dict:
        """context (the Studio API and app guides) goes in front of the task Agent S is given."""
        cancel = cancel or threading.Event()
        with self._lock:
            ok = self.ready()
            if not ok["ok"]:
                self.state = TaskState(task, "failed", [], ok["why"], time.time())
                return self.status()
            cfg = self.config()
            cfg.screen_width, cfg.screen_height = self.screen_size()  # Agent S scales clicks to the real screen
            self.controller.cancel = cancel  # a stopped task's code agent can't start more scripts
            self.state = TaskState(task, "working", [], "", time.time())
            agent = self.factory(cfg, self.controller, self.platform)
            for n in range(1, cfg.max_steps + 1):
                if cancel.is_set():
                    return self._end("stopped", "Stopped before finishing.")
                progress(n / cfg.max_steps, f"Agent S step {n}")
                info, actions = agent.predict(instruction=f"{context}\n\nTask: {task}" if context else task, observation={"screenshot": self.screenshot()})
                if cancel.is_set():
                    return self._end("stopped", "Stopped before finishing.")
                code = (actions or [""])[0] or ""
                plan = str((info or {}).get("executor_plan", ""))[:400]
                low = code.strip().lower()
                step = {"n": n, "plan": plan, "code": code[:600]}
                self.state.steps.append(step)
                if low.startswith("done") or "agent.done" in low:
                    return self._end("done", plan or "Done.")
                if low.startswith("fail") or "agent.fail" in low:
                    return self._end("failed", plan or "Agent S couldn't do it.")
                if low.startswith("wait"):
                    self.sleep(5)
                    continue
                if low.startswith("next") or not low:
                    continue
                why, _ = assess(code)
                if why:
                    step["refused"] = why
                    return self._end("failed", f"Jarvis stopped Agent S: that action {why}.")
                try:
                    self.execute(code)
                except Exception as exc:
                    step["error"] = f"{type(exc).__name__}: {exc}"
                    log.warning("Agent S action failed: %s", step["error"])
                self.sleep(1.0)
            return self._end("failed", f"Stopped after {cfg.max_steps} steps without finishing.")

    def _end(self, status: str, message: str) -> dict:
        self.state.status = status
        self.state.message = message
        return self.status()
