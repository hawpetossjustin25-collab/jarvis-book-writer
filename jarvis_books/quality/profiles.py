"""Test profiles and the official test states of the Universal Quality Intelligence Engine. Every object or
system gets a profile, and its object type picks its tests: a world economy gets accounting tests, a research
program gets evidence-order tests, the Jarvis program gets its software test suite."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

STATES = ("NOT TESTED", "TESTING", "PASSED", "PASSED WITH LIMITATIONS", "FAILED", "BLOCKED",
          "REQUIRES HUMAN REVIEW", "APPROVED FOR GAME RELEASE", "INDEPENDENTLY VALIDATED")
NEEDS_ATTENTION = ("FAILED", "BLOCKED", "REQUIRES HUMAN REVIEW")

# object type -> the test modules that apply to it (registered in checks.py)
TEMPLATES: dict[str, tuple[str, ...]] = {
    "jarvis software": ("software.suite",),
    "civilization": ("population.accounting", "population.consistency", "people.named", "time.calendar",
                     "time.save_restore", "time.catch_up_matches", "time.no_duplicate_events"),
    "economy": ("economy.gdp_identity", "economy.trade_balance", "economy.prices", "economy.growth_bounds",
                "economy.government", "business.accounting"),
    "matter compiler": ("compiler.knowledge_memory", "compiler.failures_kept", "compiler.evidence_levels",
                        "compiler.bounded_gains"),
    "research program": ("research.stage_order",),
    "invention": ("invention.fields", "invention.evidence"),
    "long run": ("time.long_run",),
    "world model": ("model.integrity",),
    "building": ("structure.geometry",),
    "bridge": ("structure.geometry",),
    "3d model": ("mesh.geometry", "mesh.export", "mesh.animation"),
    "texture": ("texture.image",),
    "artwork": ("artwork.layers",),
    "material": ("material.graph",),
    "game scene": ("scene.references",),
    "studio app": ("app.integration",),
    "asset pipeline": ("pipeline.transfer",),
}


@dataclass
class TestProfile:
    __test__ = False  # a data class, not a pytest test class
    object_id: str
    object_type: str
    source: str
    application: str
    version: str
    purpose: str
    capabilities: list[str] = field(default_factory=list)
    specs: dict = field(default_factory=dict)
    dependencies: list[str] = field(default_factory=list)
    performance: dict = field(default_factory=dict)
    safety: list[str] = field(default_factory=list)
    criteria: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    status: str = "NOT TESTED"

    def __post_init__(self):
        if self.object_type not in TEMPLATES:
            raise ValueError(f"no test template for object type {self.object_type!r}")
        if self.status not in STATES:
            raise ValueError(f"unknown test state {self.status!r}")
        if not self.criteria:
            self.criteria = list(TEMPLATES[self.object_type])

    @property
    def tests(self) -> tuple[str, ...]:
        return TEMPLATES[self.object_type]

    def to_dict(self) -> dict:
        return asdict(self)
