"""2 a Million: 8 business plans to $1 million for each of 3 money tiers, researched forever and worked with practice
money under real rules."""
from jarvis_books.million.engine import ALL_SLOTS, SLOTS, TIER_RULES, TIERS, Million, MillionClock, Refused
from jarvis_books.million.store import MillionStore, tier_of, tier_slots

__all__ = ["ALL_SLOTS", "SLOTS", "TIER_RULES", "TIERS", "Million", "MillionClock", "MillionStore", "Refused", "tier_of",
           "tier_slots"]
