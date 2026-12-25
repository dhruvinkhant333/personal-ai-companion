"""SQLite + FTS5 local memory store package."""

from .hints import detect_memory_candidate
from .store import CATEGORIES, MemoryStore

__all__ = ["CATEGORIES", "MemoryStore", "detect_memory_candidate"]
