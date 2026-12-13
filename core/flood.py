"""Rule 8 (no spam/flooding): local, no API calls. Pure logic; the moderation cog acts on it."""
from __future__ import annotations

import hashlib
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.normalize import normalize

BURST = "burst"
DUPLICATE = "duplicate"
MENTIONS = "mention_spam"
CROSS_CHANNEL = "cross_channel"


@dataclass(frozen=True)
class FloodSignal:
    kind: str
    copies: tuple[tuple[int, int], ...] = ()   # (channel_id, message_id) of repeated copies, for cleanup


@dataclass
class _Entry:
    at: datetime
    channel_id: int
    message_id: int
    digest: str


def _digest(text: str) -> str:
    # Only for spotting repeated messages (not security), but SHA-256 costs nothing extra.
    return hashlib.sha256(normalize(text).encode()).hexdigest() if text.strip() else ""


@dataclass
class FloodDetector:
    cfg: dict
    _users: dict[int, deque[_Entry]] = field(default_factory=dict)
    _channels: dict[int, deque[tuple[datetime, int]]] = field(default_factory=dict)
    _strikes: dict[int, deque[datetime]] = field(default_factory=dict)

    def observe(self, *, user_id: int, channel_id: int, message_id: int, text: str, mentions: int,
                now: datetime) -> FloodSignal | None:
        c = self.cfg
        keep = timedelta(seconds=max(c["duplicate_seconds"], c["burst_seconds"]))
        entries = self._users.setdefault(user_id, deque(maxlen=50))
        while entries and now - entries[0].at > keep:
            entries.popleft()
        digest = _digest(text)
        entries.append(_Entry(now, channel_id, message_id, digest))

        if mentions >= c["mention_limit"]:
            return FloodSignal(MENTIONS, ((channel_id, message_id),))

        if digest:
            window = timedelta(seconds=c["duplicate_seconds"])
            same = [e for e in entries if e.digest == digest and now - e.at <= window]
            channels = {e.channel_id for e in same}
            if len(channels) >= c["cross_channel_count"]:
                return FloodSignal(CROSS_CHANNEL, tuple((e.channel_id, e.message_id) for e in same))
            if len(same) >= c["duplicate_count"]:
                return FloodSignal(DUPLICATE, tuple((e.channel_id, e.message_id) for e in same[1:]))

        burst_window = timedelta(seconds=c["burst_seconds"])
        recent = [e for e in entries if e.channel_id == channel_id and now - e.at <= burst_window]
        if len(recent) >= c["burst_count"]:
            return FloodSignal(BURST)
        return None

    def strike(self, user_id: int, now: datetime) -> int:
        """Record a strike; returns how many this user has within the strike window (incl. this one)."""
        strikes = self._strikes.setdefault(user_id, deque(maxlen=20))
        window = timedelta(minutes=self.cfg["strike_window_minutes"])
        while strikes and now - strikes[0] > window:
            strikes.popleft()
        strikes.append(now)
        return len(strikes)

    def reset_user(self, user_id: int) -> None:
        """After acting, start their message history fresh so one flood isn't punished twice."""
        self._users.pop(user_id, None)

    def channel_burst(self, channel_id: int, user_id: int, now: datetime) -> bool:
        c = self.cfg
        events = self._channels.setdefault(channel_id, deque(maxlen=200))
        window = timedelta(seconds=c["channel_burst_seconds"])
        while events and now - events[0][0] > window:
            events.popleft()
        events.append((now, user_id))
        return len(events) >= c["channel_burst_count"] and len({u for _, u in events}) >= c["channel_burst_users"]
