"""Amazon Ergo 1.0: the engine, the key, Ergo in the brain, the researcher and 2 a Million, and the GitHub job."""
import json
from dataclasses import replace

import pytest
from conftest import hardware
from fakes import FakeGemini, FakeOllama

from jarvis_books.llm.brain import ERGO, GEMINI, GROQ, LOCAL, Brain
from jarvis_books.llm.ergo import (ENV_VARS, ERGO_URL, MIN_INPUT_TOKENS, MODEL, REGION, ErgoEngine, load_ergo_key,
                                   save_ergo_key)
from jarvis_books.llm.errors import LLMError
from jarvis_books.llm.groq import MAX_TOOLS, GroqEngine
from jarvis_books.llm.models import LLMRequest, LLMResponse
from jarvis_books.studio import Studio


class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = json.dumps(body)

    def json(self):
        return self._body


class Session:
    def __init__(self, *replies):
        self.replies, self.posts = list(replies), []

    def post(self, url, json=None, timeout=None, headers=None):
        self.posts.append({"url": url, "json": json, "headers": headers})
        return self.replies.pop(0)


def ok(content="", calls=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": f} for i, f in enumerate(calls)]
    return Resp(200, {"choices": [{"message": msg, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 70, "completion_tokens": 31}})


TOO_LONG = Resp(400, {"error": {"message": "Your input exceeds the context window of this model.",
                                "code": "context_length_exceeded"}})


@pytest.fixture(autouse=True)
def no_ergo_env(monkeypatch):
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_ergo_is_asked_in_us_east_2_with_the_bearer_key_and_answers_like_gemini():
    session = Session(ok("", calls=[{"name": "battery", "arguments": "{}"}]))
    e = ErgoEngine(lambda: "ABSK-test", session=session)
    req = LLMRequest(role="chat", instruction="battery?", tools=[{"name": "battery", "description": "Battery level"}])
    resp = e.generate(req)
    sent = session.posts[0]
    assert sent["url"] == ERGO_URL + "/chat/completions" and REGION == "us-east-2" and REGION in ERGO_URL
    assert sent["json"]["model"] == MODEL == "us.amazon.ergo-1.0"
    assert sent["headers"] == {"Authorization": "Bearer ABSK-test"}
    assert sent["json"]["tools"][0]["function"]["name"] == "battery"
    assert resp.function_calls == [{"name": "battery", "args": {}}] and resp.model == f"Ergo 1.0 ({MODEL})"
    assert e.get_runtime_configuration().reason == "Amazon Ergo 1.0 in us-east-2"
    assert e.status()["ready"] and e.status()["region"] == "us-east-2"


def test_json_answers_and_a_too_long_prompt_shrinks_the_budget_and_retries():
    session = Session(TOO_LONG, ok('{"a": 1}'))
    e = ErgoEngine(lambda: "k", session=session, context_tokens=100_000)
    start = e.input_tokens
    data = e.generate(LLMRequest(role="summarizer", instruction="give a", json_schema={
        "type": "OBJECT", "properties": {"a": {"type": "INTEGER"}}, "required": ["a"]})).data
    assert data == {"a": 1} and e.input_tokens == start // 2 and len(session.posts) == 2
    floor = ErgoEngine(lambda: "k", session=Session(TOO_LONG), context_tokens=MIN_INPUT_TOKENS * 5)
    with pytest.raises(LLMError, match="context window"):
        floor.generate(LLMRequest(role="chat", instruction="x"))


@pytest.mark.parametrize("status, kind", [(403, "unavailable"), (429, "rate"), (503, "overload")])
def test_refusals_say_ergo_and_are_classified(status, kind):
    e = ErgoEngine(lambda: "k", session=Session(Resp(status, {"error": {"message": "no"}})))
    with pytest.raises(LLMError) as err:
        e.generate(LLMRequest(role="chat", instruction="hi"))
    assert err.value.kind == kind and ("Ergo 1.0" in str(err.value))


def test_without_a_key_ergo_asks_nothing_and_says_so():
    e = ErgoEngine(lambda: None, session=Session())
    assert not e.available and not e.initialize() and "no Ergo 1.0 key" in e.problem
    with pytest.raises(LLMError, match="no Ergo 1.0 key is saved"):
        e.generate(LLMRequest(role="chat", instruction="hi"))


def test_the_key_is_saved_sealed_and_the_environment_wins(tmp_path, monkeypatch):
    assert load_ergo_key(tmp_path) is None and load_ergo_key(None) is None
    path = save_ergo_key("  ABSK-secret  ", tmp_path)
    assert b"ABSK-secret" not in path.read_bytes() and load_ergo_key(tmp_path) == "ABSK-secret"
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "ABSK-env")
    assert load_ergo_key(tmp_path) == "ABSK-env" and load_ergo_key(None) == "ABSK-env"
    with pytest.raises(ValueError):
        save_ergo_key(" ", tmp_path)


class Stub:
    def __init__(self, name, fail=None, available=True):
        self.name, self.fail, self.available, self.calls = name, fail, available, []

    def status(self):
        return {"ready": self.available}

    def generate(self, req):
        self.calls.append(req)
        if self.fail:
            raise LLMError(self.fail, kind="rate")
        return LLMResponse(text=self.name, model=self.name)


def brain(settings, ergo, gemini=None, groq=None, local=None):
    return Brain(gemini or Stub("gemini"), local or Stub("local"), lambda: settings, groq=groq or Stub("groq"),
                 ergo=ergo, clock=lambda: 0.0)


def test_ergo_answers_only_when_picked_and_never_stands_in_by_itself():
    ergo = Stub("ergo")
    for first in (GEMINI, GROQ, LOCAL):
        assert ERGO not in brain({"brain": first, "brain_auto": "1"}, ergo).order()
    b = brain({"brain": GEMINI, "brain_auto": "1"}, ergo, gemini=Stub("gemini", fail="quota"))
    assert b.generate(LLMRequest(role="chat", instruction="hi")).text == "groq" and not ergo.calls
    picked = brain({"brain": ERGO, "brain_auto": "1"}, ergo)
    assert picked.order() == [ERGO]  # no automatic fallback from Ergo, even with the switch on
    assert picked.generate(LLMRequest(role="chat", instruction="hi")).text == "ergo"
    assert picked.status()["first_choice"] == "Ergo 1.0" and picked.status()["ergo"] == "ready"


@pytest.mark.parametrize("auto", ["0", "1"])
def test_a_failing_ergo_never_hands_over_to_another_brain(auto):
    gemini, groq, local = Stub("gemini"), Stub("groq"), Stub("local")
    b = brain({"brain": ERGO, "brain_auto": auto}, Stub("ergo", fail="throttled"), gemini=gemini, groq=groq, local=local)
    assert b.order() == [ERGO]
    with pytest.raises(LLMError):
        b.generate(LLMRequest(role="chat", instruction="hi"))
    assert not gemini.calls and not groq.calls and not local.calls
    assert b.status()["ergo"].startswith("resting")
    assert brain({"brain": ERGO, "brain_auto": "0"}, Stub("ergo", available=False)).ready() is False
    assert brain({"brain": ERGO}, None).status()["ergo"] == "no key"
    req = LLMRequest(role="chat", tools=[{"name": "a"}, {"name": "b"}], local_tools=[{"name": "a"}])
    e = Stub("ergo")
    brain({"brain": ERGO}, e).generate(req)
    assert len(e.calls[0].tools) == 2  # Ergo reads the full tool list


def test_ready_counts_only_the_brains_that_may_answer():
    off = dict(gemini=Stub("gemini"), groq=Stub("groq", available=False), local=Stub("local", available=False))
    assert brain({"brain": ERGO, "brain_auto": "1"}, Stub("ergo", available=False), **off).ready() is False
    assert brain({"brain": GEMINI, "brain_auto": "1"}, Stub("ergo"), **off).ready() is False  # Ergo never stands in
    assert brain({"brain": ERGO, "brain_auto": "1"}, Stub("ergo"), **off).ready() is True


def test_ergo_gets_the_whole_tool_list_not_groqs_short_one():
    e = ErgoEngine(lambda: "k", session=Session())
    req = LLMRequest(role="chat", instruction="make it kindle-ready",
                     tools=[{"name": "battery", "description": "b"}, {"name": "export_kindle", "description": "k"}],
                     local_tools=[{"name": "battery", "description": "b"}])
    assert [t["function"]["name"] for t in e.build(req)["tools"]] == ["battery", "export_kindle"]


def test_ergo_reads_every_tool_past_groqs_cap():
    e = ErgoEngine(lambda: "k", session=Session())
    every = [{"name": f"tool_{i}", "description": "x"} for i in range(MAX_TOOLS + 50)]
    every.insert(78, {"name": "show_planner", "description": "planner"})
    every.append({"name": "million_learn", "description": "2 a Million studies a topic"})
    req = LLMRequest(role="chat", instruction="which meetings concern the gold research?", tools=every,
                     local_tools=[{"name": "million_learn", "description": "2 a Million studies a topic"}])
    names = [t["function"]["name"] for t in e.build(req)["tools"]]
    assert names[0] == "million_learn" and "show_planner" in names and len(names) == len(every)
    assert len(GroqEngine(lambda: "k", session=Session(), input_tokens=200_000).build(replace(req, local_tools=None))["tools"]) == MAX_TOOLS


@pytest.fixture
def studio(tmp_path):
    s = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(), local_client=FakeOllama(),
               engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    s.start(probe=False)
    yield s
    s.close()


def test_studio_switches_to_ergo_by_asking_jarvis_and_research_can_use_it(studio):
    assert studio.brain.ergo is studio.ergo is studio.researcher.ergo and not studio.ergo.available
    out = studio.tools.run("switch_brain", {"use": "ergo"})
    assert studio.settings()["brain"] == "ergo" and "no Ergo 1.0 key" in out["warning"]
    studio.set_ergo_key("ABSK-x")
    assert studio.ergo.available and studio.brain.status()["ergo"] == "ready"
    assert studio.tools.run("brain_status", {})["first_choice"] == "Ergo 1.0"
    assert studio.tools.run("change_setting", {"key": "research_brain", "value": "ergo"})["value"] == "ergo"
    assert "Ergo 1.0" in studio.researcher.status()["thinks_with"]
    studio.tools.run("undo_last_change", {})
    assert studio.settings()["research_brain"] == "local"


def test_research_on_ergo_never_hands_over_to_the_local_model(studio):
    class Down:
        available, model, problem = True, MODEL, ""

        def generate(self, req):
            raise LLMError("throttled", kind="rate")
    studio.tools.run("change_setting", {"key": "research_brain", "value": "ergo"})
    used = []
    for e in (studio.researcher.local, studio.researcher.backup, studio.researcher.cloud):
        if e is not None:
            e.generate = lambda req, _used=used: _used.append(req) or pytest.fail("another model researched")
    studio.researcher.ergo = Down()
    with pytest.raises(LLMError, match="throttled"):
        studio.researcher._think("s", "a", {}, "research")
    assert not used


def test_two_a_million_thinks_with_ergo_only_and_a_failed_round_never_uses_another_brain(studio):
    asked = []

    class Ergo:
        available, model = True, MODEL

        def __init__(self, fail=None):
            self.fail = fail

        def generate(self, req):
            asked.append(req.purpose)
            if self.fail:
                raise LLMError("throttled", kind="rate")
            return LLMResponse(text="", model="ergo", data={"plan": "ergo"})
    research = []
    studio.researcher._think = lambda *a: research.append(a[3]) or {"plan": "research"}
    assert studio.million.think.__func__ is type(studio.researcher).think_ergo_first
    studio.researcher.ergo = Ergo()
    assert studio.million.think("s", "a", {}, "million plan") == {"plan": "ergo"} and not research
    studio.researcher.ergo = Ergo(fail=True)
    with pytest.raises(LLMError):
        studio.million.think("s", "a", {}, "million plan")
    assert not research and "Ergo 1.0 can't answer" in studio.researcher.problem
    studio.researcher.ergo = None
    assert studio.million.think("s", "a", {}, "million verify") == {"plan": "research"}
    assert asked == ["million plan", "million plan"]


def test_the_github_job_thinks_with_ergo_first(monkeypatch):
    from jarvis_books.million import cloud
    seen = {}
    monkeypatch.setattr(cloud, "think_with", lambda engines, request: seen.setdefault("engines", engines))
    for var in ("MILLION_GEMINI_KEY", "GEMINI_API_KEY", "GEMINI_API_KEY_2", "GROQ_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "ABSK-job")
    monkeypatch.setenv("GROQ_API_KEY", "gsk")
    cloud.cloud_think(".")
    kinds = [type(e).__name__ for e in seen["engines"]]
    assert kinds == ["ErgoEngine"] and seen["engines"][0].model == MODEL  # Ergo alone: no fallback to Groq
    monkeypatch.delenv("AWS_BEARER_TOKEN_BEDROCK")
    seen.clear()
    cloud.cloud_think(".")
    assert [type(e).__name__ for e in seen["engines"]] == ["GroqEngine"]


def test_the_workflows_pass_the_ergo_secret():
    import yaml
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((root / ".github/workflows/two-a-million.yml").read_text())
    steps = [s for job in wf["jobs"].values() for s in job["steps"]]
    run = next(s for s in steps if "million.cloud run" in str(s.get("run", "")))
    assert run["env"]["AWS_BEARER_TOKEN_BEDROCK"] == "${{ secrets.AWS_BEARER_TOKEN_BEDROCK }}"
    rsi = yaml.safe_load((root / ".github/workflows/jarvis-rsi.yml").read_text())
    env = next(s for s in rsi["jobs"]["improve"]["steps"] if s.get("id") == "rsi")["env"]
    assert env["AWS_BEARER_TOKEN_BEDROCK"] == "${{ secrets.AWS_BEARER_TOKEN_BEDROCK }}"


class Throttled:
    available, model, problem = True, MODEL, ""

    def generate(self, req):
        raise LLMError("throttled", kind="rate")


def test_research_set_to_gemini_never_sends_paid_ergo_calls_when_chat_uses_ergo(studio):
    studio.set_ergo_key("ABSK-x")
    studio.tools.run("switch_brain", {"use": "ergo"})
    studio.tools.run("change_setting", {"key": "research_brain", "value": "gemini"})
    studio.ergo.generate = lambda req: pytest.fail("research went to paid Ergo")
    asked = []
    studio.brain.gemini.generate = lambda req: asked.append(req.purpose) or LLMResponse(text="", model="g", data={"a": 1})
    assert studio.researcher._think("s", "a", {}, "research") == {"a": 1} and asked == ["research"]


def test_a_learn_about_request_survives_a_round_ergo_could_not_answer(studio):
    m = studio.million
    m.store.put("focus", ["gold in Mexico", "oil"])
    m._pages = lambda query: [{"url": "https://example.com/a", "title": "A", "text": "case"}]
    studio.researcher.ergo = Throttled()
    with pytest.raises(LLMError):
        m._discover()
    assert m.store.get("focus", []) == ["gold in Mexico", "oil"]
