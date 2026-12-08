"""Tests verifying that research findings reach the AI agents in the writing pipeline."""
from __future__ import annotations

from jarvis_books.memory.context import ContextBuilder
from jarvis_books.memory.index import StoryIndex
from jarvis_books.writer import prompts
from jarvis_books.writer.pipeline import BookWriter, WritingPipeline


class FakeEngine:
    def __init__(self):
        self.requests = []

    def get_runtime_configuration(self):
        class Config:
            words_per_call = 1500
        return Config()

    def generate(self, req):
        self.requests.append(req)
        if req.purpose == "book plan":
            return type("Resp", (), {"data": {
                "title": "Quantum Odyssey",
                "genre": "Hard Sci-Fi",
                "logline": "A physicist discovers practical time crystals.",
                "pov": "third_limited",
                "tense": "past",
                "structure": "three_act",
                "themes": ["entropy", "time"],
                "characters": [{"name": "Dr. Sarah Stone", "role": "protagonist", "summary": "Lead physicist."}],
                "locations": [{"name": "Geneva Lab", "summary": "Underground facility."}],
                "threads": [{"name": "The Chrono Anomaly", "summary": "Temporal fluctuations."}],
            }})
        elif req.purpose == "outline":
            return type("Resp", (), {"data": {
                "chapters": [
                    {"number": 1, "title": "The First Pulse", "outline": "Sarah stabilizes the time crystal array.", "target_words": 2000, "beat": "Opening"},
                    {"number": 2, "title": "Temporal Echo", "outline": "Feedback signals arrive from yesterday.", "target_words": 2000, "beat": "Inciting Incident"}
                ]
            }})
        elif req.purpose == "scene plan":
            return type("Resp", (), {"data": {
                "scenes": [
                    {"pov": "Sarah", "setting": "Geneva Cryo Chamber", "goal": "Initiate laser cooling",
                     "conflict": "Power grid fluctuates", "outcome": "Array locks in phase",
                     "beats": "Checking thermometers; engaging quantum pulse", "target_words": 1000}
                ],
                "hook": "The monitor indicates negative entropy."
            }})
        elif req.purpose == "draft":
            return type("Resp", (), {"text": "The cryostat hummed at liquid helium temperatures as Sarah engaged the laser array."})
        elif req.purpose == "review":
            return type("Resp", (), {"data": {"verdict": "accept", "issues": []}})
        elif req.purpose == "canon update":
            return type("Resp", (), {"data": {
                "summary": "Sarah successfully cooled the time crystal array.",
                "character_updates": [], "new_entities": [], "open_threads": [], "resolved_threads": []
            }})
        return type("Resp", (), {"data": {}, "text": ""})


class FakeResearcher:
    def __init__(self, findings=None):
        self.findings_data = findings or [
            {"topic": "Time Crystals", "title": "Discrete Time Crystals in 2025",
             "summary": "Floquet driving creates subharmonic oscillations without thermal dissipation.",
             "url": "https://arxiv.org/abs/fake-tc"},
            {"topic": "Laser Cooling", "title": "Cryogenic Laser Trapping",
             "summary": "Doppler cooling brings atoms to nanokelvin temperatures inside vacuum manifolds.",
             "url": "https://physics.example/cooling"}
        ]

    def search_findings(self, query: str, limit: int = 5):
        return self.findings_data[:limit]

    def findings(self, query: str = "", limit: int = 20):
        return self.findings_data[:limit]


def test_agent_prompts_instruct_research_usage():
    for prompt_text in (prompts.ARCHITECT, prompts.ARCHITECT_PROMPT,
                        prompts.OUTLINER, prompts.OUTLINER_PROMPT,
                        prompts.SCENE_PLANNER, prompts.SCENE_PLANNER_PROMPT,
                        prompts.WRITER, prompts.WRITER_PROMPT):
        assert "research" in prompt_text.lower()


def test_context_builder_research_integration(library):
    index = StoryIndex(library, None)
    researcher = FakeResearcher()
    builder = ContextBuilder(library, index, researcher=researcher)
    assert builder.researcher is researcher

    res_ctx = builder.get_research_context("time crystals")
    assert "Discrete Time Crystals" in res_ctx
    assert "Floquet" in res_ctx
    assert "https://arxiv.org/abs/fake-tc" in res_ctx

    book = library.create_book("Time Test", "Hard Sci-Fi", "Researching time crystals")
    sections = builder.build_context(book.id, 1, query="time crystals")
    titles = [s.name for s in sections]
    assert "Research findings" in titles
    res_sec = next(s for s in sections if s.name == "Research findings")
    assert "Discrete Time Crystals" in res_sec.text


def test_research_findings_reach_all_agents(library):
    engine = FakeEngine()
    index = StoryIndex(library, None)
    researcher = FakeResearcher()
    context = ContextBuilder(library, index, researcher=researcher)
    writer = BookWriter(library, engine, index, context, researcher=researcher)
    assert isinstance(writer, WritingPipeline)
    assert writer.context.researcher is researcher

    # 1. Architect (plan_book / create_book)
    book = writer.create_book("Build a book exploring time crystals and cryogenic lasers",
                              title="Quantum Odyssey", genre="Hard Sci-Fi", chapters=2)
    architect_req = next(r for r in engine.requests if r.purpose == "book plan")
    architect_blob = " ".join([architect_req.instruction] + [s.text for s in architect_req.sections])
    assert "Discrete Time Crystals" in architect_blob or "Floquet" in architect_blob
    assert "Research findings" in [s.name for s in architect_req.sections] or "Research" in architect_req.instruction

    # 2. Outliner (outline_book)
    outliner_req = next(r for r in engine.requests if r.purpose == "outline")
    outliner_blob = " ".join([outliner_req.instruction] + [s.text for s in outliner_req.sections])
    assert "Discrete Time Crystals" in outliner_blob or "Floquet" in outliner_blob
    assert "Research findings" in [s.name for s in outliner_req.sections] or "Research" in outliner_req.instruction

    # 3. ScenePlanner (plan_chapter / plan_scenes)
    chapter = writer.plan_chapter(book.id, 1)
    planner_req = next(r for r in engine.requests if r.purpose == "scene plan")
    planner_blob = " ".join([planner_req.instruction] + [s.text for s in planner_req.sections])
    assert "Discrete Time Crystals" in planner_blob or "Floquet" in planner_blob or "Cryogenic" in planner_blob
    assert any(s.name == "Research findings" for s in planner_req.sections)

    # 4. Writer (draft_chapter / write_scenes)
    writer.draft_chapter(book.id, 1)
    writer_req = next(r for r in engine.requests if r.purpose == "draft")
    writer_blob = " ".join([writer_req.instruction] + [s.text for s in writer_req.sections])
    assert "Discrete Time Crystals" in writer_blob or "Floquet" in writer_blob or "Cryogenic" in writer_blob
    assert any(s.name == "Research findings" for s in writer_req.sections)
