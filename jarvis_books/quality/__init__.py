"""The Universal Quality Intelligence Engine (UQIE) for Jarvis's games: test profiles, test modules, evidence,
repair and reports. Step 1 covers the Jarvis program and the Matter Compiler's world."""
from jarvis_books.quality.coordinator import SCOPES, QualityEngine
from jarvis_books.quality.profiles import STATES, TEMPLATES, TestProfile
from jarvis_books.quality.store import QualityStore

__all__ = ["SCOPES", "STATES", "TEMPLATES", "QualityEngine", "QualityStore", "TestProfile"]
