import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakes import FakeGemini, FakeOllama  # noqa: E402
from jarvis_books.llm.engine import AdaptiveLLMEngine  # noqa: E402
from jarvis_books.llm.models import HardwareProfile  # noqa: E402
from jarvis_books.llm.store import EngineStore  # noqa: E402
from jarvis_books.storage.db import Database  # noqa: E402
from jarvis_books.storage.library import Library  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_ollama(monkeypatch):
    """Tests never start, query or download into the real Ollama on this computer."""
    monkeypatch.setattr("jarvis_books.studio.OllamaClient", lambda *a, **k: FakeOllama(online=False))


@pytest.fixture(autouse=True)
def no_real_github(monkeypatch):
    """Tests never read the real GitHub login from Git Credential Manager (a refused fake token would make the
    Suggestions sync erase it) and never reach the real GitHub."""
    from jarvis_books import suggestions

    def offline(*a, **kw):
        raise OSError("tests never reach the real GitHub")
    monkeypatch.delenv("JARVIS_GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(suggestions, "git_token", lambda *a, **kw: None)
    monkeypatch.setattr(suggestions, "http", offline)


@pytest.fixture(autouse=True)
def no_tool_brain_training(monkeypatch):
    """The Studio doesn't train the quick tool brain in the background during tests (test_tool_brain does)."""
    monkeypatch.setattr("jarvis_books.studio.TOOL_BRAIN_AUTOBUILD", False)
    monkeypatch.setattr("jarvis_books.studio.LAB_AUTOSTART", False)
    monkeypatch.setattr("jarvis_books.studio.SCOUT_AUTOSTART", False)  # no daily GitHub scan
    monkeypatch.setattr("jarvis_books.studio.MILLION_AUTOSTART", False)  # no 2 a Million rounds
    monkeypatch.setattr("jarvis_books.studio.MILLION_SYNC_AUTOSTART", False)  # never touch the real GitHub copy
    monkeypatch.setattr("jarvis_books.studio.BETTING_AUTOSTART", False)  # no daily Kalshi/MLB learning
    monkeypatch.setattr("jarvis_books.studio.NEXUS_API_AUTOSTART", False)  # no local API port in tests
    monkeypatch.setattr("jarvis_books.studio.COLLECTIVE_AUTOSTART", False)  # no background worker loop
    monkeypatch.setattr("jarvis_books.studio.PHONE_AUTOSTART", False)  # no phone server or cloudflared download
    monkeypatch.setattr("jarvis_books.studio.OPENCLAW_AUTOSTART", False)  # never start a real OpenClaw gateway
    monkeypatch.setattr("jarvis_books.studio.MATTER_AUTOSTART", False)  # no background world clock


@pytest.fixture
def library(tmp_path):
    db = Database(tmp_path / "library.db")
    yield Library(db)
    db.close()


def hardware():
    return HardwareProfile(total_ram_bytes=16 * 1024 ** 3, available_ram_bytes=6 * 1024 ** 3, cpu_count=2,
                           gpu_available=False, gpu_name=None, disk_free_bytes=10 ** 12, audio_inputs=["mic"],
                           audio_outputs=["spk"], network_latency_ms=30.0, detection_warnings=[], sources={},
                           measured_at=0.0)


@pytest.fixture
def fake():
    return FakeGemini()


class FakeClock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def make_engine(tmp_path, clock):
    def build(client, probe=True, **kw):
        engine = AdaptiveLLMEngine(client, EngineStore(tmp_path / "engine.db"), hardware_probe=hardware,
                                   sleep=clock.sleep, clock=clock, **kw)
        engine.initialize(probe=probe)
        return engine
    return build


@pytest.fixture
def engine(make_engine, fake):
    return make_engine(fake)

import gc as _gc
import pytest as _pytest


@_pytest.fixture(autouse=True, scope="session")
def _gc_only_on_the_main_thread():
    """An automatic collection can run on any thread, and freeing a Qt object from a worker thread (say an
    InsanePrime tab refresh) crashes Windows with an access violation; collect only between tests instead."""
    _gc.disable()
    yield
    _gc.enable()


@_pytest.fixture(autouse=True)
def _gc_between_tests():
    """Free Qt/native objects between tests so teardown can't crash the next test."""
    yield
    _gc.collect()
