"""Cheap gate for unprompted interjections. The model is only called after this passes."""
from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from typing import Callable

from core.defaults import INTERJECT

TOPIC_WORDS = frozenset("""
game games gaming ranked rank elo lag ping fps meta nerf buff patch update mod mods modding steam
console pc gpu cpu ram ssd build rig keyboard mouse monitor wifi router internet server servers
linux windows mac code coding bug bugs debug python java javascript hack hacker hacking crash crashed
lag lagging noob tryhard speedrun boss raid loot grind patch notes respawn tilt tilted carry carried
""".split())
TOPIC_PHRASES = ("hot take", "unpopular opinion", "skill issue", "touch grass", "ratio")

_WORD = re.compile(r"[a-z]+")


def topic_matches(text: str) -> bool:
    lower = text.lower()
    if any(p in lower for p in TOPIC_PHRASES):
        return True
    return not TOPIC_WORDS.isdisjoint(_WORD.findall(lower))


class InterjectGate:
    def __init__(self, cfg: dict = INTERJECT, rng: Callable[[], float] = random.random) -> None:
        self.cfg = cfg
        self._rng = rng
        self._last: dict[int, datetime] = {}

    def should_try(self, channel_id: int, text: str, now: datetime) -> bool:
        """Cheap checks only (no DB, no API). The caller then requires the author to be Friend tier."""
        if not self.cfg["enabled"]:
            return False
        last = self._last.get(channel_id)
        if last and now - last < timedelta(minutes=self.cfg["channel_cooldown_minutes"]):
            return False
        if self.cfg.get("topic_filter", True) and not topic_matches(text):
            return False
        return self._rng() < self.cfg["chance"]

    def mark(self, channel_id: int, now: datetime) -> None:
        """Called whenever the model is consulted, posted or not, so a 'no' also cools down."""
        self._last[channel_id] = now

    def accept(self, data: dict) -> bool:
        return bool(data.get("post")) and float(data.get("fit", 0)) >= self.cfg["min_fit"] \
            and bool(str(data.get("line", "")).strip())
