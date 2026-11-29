"""Jarvis's GitHub scout: finds projects that would make Jarvis better, takes just the parts he needs (licence
permitting), deletes the download, and keeps every part in a searchable catalog for later projects."""
from jarvis_books.scout.catalog import PartsCatalog
from jarvis_books.scout.scout import PERMISSIVE, GitHubScout, ScoutClock, ScoutError, score_repo

__all__ = ["PERMISSIVE", "GitHubScout", "PartsCatalog", "ScoutClock", "ScoutError", "score_repo"]
