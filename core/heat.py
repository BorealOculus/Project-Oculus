"""Channel heat: rising tension before anything is a violation -> a nudge (no offense)."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta


class HeatMeter:
    def __init__(self, window_minutes: float = 5, threshold: float = 2.0, cooldown_minutes: float = 10) -> None:
        self.window = timedelta(minutes=window_minutes)
        self.threshold = threshold
        self.cooldown = timedelta(minutes=cooldown_minutes)
        self._events: dict[int, deque[tuple[datetime, float]]] = {}
        self._last_nudge: dict[int, datetime] = {}

    def add(self, channel_id: int, weight: float, now: datetime) -> None:
        self._events.setdefault(channel_id, deque(maxlen=100)).append((now, weight))

    def heat(self, channel_id: int, now: datetime) -> float:
        events = self._events.get(channel_id)
        if not events:
            return 0.0
        while events and now - events[0][0] > self.window:
            events.popleft()
        return sum(w for _, w in events)

    def should_nudge(self, channel_id: int, now: datetime) -> bool:
        last = self._last_nudge.get(channel_id)
        if last and now - last < self.cooldown:
            return False
        return self.heat(channel_id, now) >= self.threshold

    def mark_nudged(self, channel_id: int, now: datetime) -> None:
        self._last_nudge[channel_id] = now
        self._events.pop(channel_id, None)  # start fresh after a nudge
