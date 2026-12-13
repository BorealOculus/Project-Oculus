"""Reporter trust and rate limiting. Pure logic."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta


def low_trust(upheld: int, rejected: int, cfg: dict) -> bool:
    """Many rejected reports and few upheld ones -> their reports get low priority (never ignored)."""
    if rejected < cfg["low_trust_after_rejected"]:
        return False
    return (upheld + 1) / (upheld + rejected + 2) < cfg["low_trust_ratio"]


class ReportLimiter:
    def __init__(self, per_hour: int) -> None:
        self.per_hour = per_hour
        self._times: dict[int, deque[datetime]] = {}

    def allow(self, user_id: int, now: datetime) -> bool:
        times = self._times.setdefault(user_id, deque())
        while times and now - times[0] > timedelta(hours=1):
            times.popleft()
        if len(times) >= self.per_hour:
            return False
        times.append(now)
        return True
