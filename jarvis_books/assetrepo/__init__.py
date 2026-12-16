"""Zubzero Games' asset repository (every game's pictures, models, sounds and scenes, kept once with their
licence, versions, checks and where they're used) and the asset factory that fills requests from it."""
from jarvis_books.assetrepo.repo import AssetRepository, AssetRepoError

__all__ = ["AssetRepository", "AssetRepoError"]
