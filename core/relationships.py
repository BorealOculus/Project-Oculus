"""Pair relationship statistics (counts only, never message text).

Interactions are counted in memory and flushed to the relationships table periodically.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

POSITIVE_EMOJI = {"😂", "🤣", "💀", "😭", "😆", "😹", "😄", "😁", "🔥", "❤️", "♥️", "👍", "🫶", "🙏"}
POSITIVE_CUSTOM_HINTS = ("lol", "lmao", "kek", "skull", "laugh", "pog", "heart")

# Signals that the target is NOT enjoying it.
_CONFLICT = re.compile(
    r"\b(stop( it)?|cut it out|knock it off|not funny|leave me alone|back off|that'?s not ok(ay)?|"
    r"that'?s too far|too far|wtf is wrong with you|i'?m serious|not cool|enough)\b",
    re.IGNORECASE)


def is_conflict_marker(text: str) -> bool:
    return bool(_CONFLICT.search(text))


def is_positive_reaction(emoji: str, custom_name: str | None = None) -> bool:
    if custom_name:
        name = custom_name.lower()
        return any(h in name for h in POSITIVE_CUSTOM_HINTS)
    return emoji in POSITIVE_EMOJI


def affinity(msgs_lh: int, msgs_hl: int, positive_lh: int, positive_hl: int) -> float:
    """Mutual, sustained interaction scores high; one-sided interaction scores ~0.

    volume * reciprocity + a bonus for positive reactions.
    e.g. 200/200 messages -> ~6.0; 200/5 -> ~0.15.
    """
    total = msgs_lh + msgs_hl
    if total == 0:
        reciprocity = 0.0
    else:
        reciprocity = min(msgs_lh, msgs_hl) / max(msgs_lh, msgs_hl)
    return math.log1p(total) * reciprocity + 0.5 * math.log1p(positive_lh + positive_hl)


def pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


@dataclass
class PairDelta:
    msgs_lh: int = 0
    msgs_hl: int = 0
    positive_lh: int = 0
    positive_hl: int = 0
    conflict_events: int = 0
    last_seen: datetime | None = None


@dataclass
class RelationshipTracker:
    adjacency_seconds: float = 60
    _pending: dict[tuple[int, int], PairDelta] = field(default_factory=dict)
    _last_speaker: dict[int, tuple[int, datetime]] = field(default_factory=dict)

    def targets_for(self, channel_id: int, author_id: int, explicit: list[int], now: datetime) -> list[int]:
        """Explicit targets (reply/mentions) or, failing that, whoever spoke just before."""
        targets = [t for t in dict.fromkeys(explicit) if t != author_id]
        if not targets:
            last = self._last_speaker.get(channel_id)
            if last and last[0] != author_id and now - last[1] <= timedelta(seconds=self.adjacency_seconds):
                targets = [last[0]]
        return targets

    def observe_message(self, channel_id: int, author_id: int, targets: list[int], now: datetime,
                        conflict: bool = False) -> None:
        for target in targets:
            d = self._delta(author_id, target, now)
            if author_id < target:
                d.msgs_lh += 1
            else:
                d.msgs_hl += 1
            if conflict:
                d.conflict_events += 1
        self._last_speaker[channel_id] = (author_id, now)

    def observe_reaction(self, reactor_id: int, author_id: int, now: datetime) -> None:
        if reactor_id == author_id:
            return
        d = self._delta(reactor_id, author_id, now)
        if reactor_id < author_id:
            d.positive_lh += 1
        else:
            d.positive_hl += 1

    def _delta(self, a: int, b: int, now: datetime) -> PairDelta:
        d = self._pending.setdefault(pair(a, b), PairDelta())
        d.last_seen = now
        return d

    def drain(self) -> dict[tuple[int, int], PairDelta]:
        pending, self._pending = self._pending, {}
        return pending

    async def flush(self, pool) -> int:
        pending = self.drain()
        if not pending:
            return 0
        async with pool.acquire() as conn:
            async with conn.transaction():
                for (low, high), d in pending.items():
                    row = await conn.fetchrow(
                        """
                        INSERT INTO relationships AS r (user_low, user_high, msgs_lh, msgs_hl, positive_lh,
                                                        positive_hl, conflict_events, last_seen)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                        ON CONFLICT (user_low, user_high) DO UPDATE SET
                            msgs_lh = r.msgs_lh + EXCLUDED.msgs_lh,
                            msgs_hl = r.msgs_hl + EXCLUDED.msgs_hl,
                            positive_lh = r.positive_lh + EXCLUDED.positive_lh,
                            positive_hl = r.positive_hl + EXCLUDED.positive_hl,
                            conflict_events = r.conflict_events + EXCLUDED.conflict_events,
                            last_seen = greatest(r.last_seen, EXCLUDED.last_seen)
                        RETURNING msgs_lh, msgs_hl, positive_lh, positive_hl, conflict_events
                        """,
                        low, high, d.msgs_lh, d.msgs_hl, d.positive_lh, d.positive_hl, d.conflict_events,
                        d.last_seen)
                    await conn.execute(
                        "UPDATE relationships SET affinity = $3, conflict = $4 WHERE user_low = $1 AND user_high = $2",
                        low, high,
                        affinity(row["msgs_lh"], row["msgs_hl"], row["positive_lh"], row["positive_hl"]),
                        float(row["conflict_events"]))
        return len(pending)
