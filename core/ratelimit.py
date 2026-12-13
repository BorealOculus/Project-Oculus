"""Free-tier quota guard, per MODEL: requests per minute and per day.

The day boundary is midnight Pacific time, matching when Google resets free-tier daily quotas.
The daily counts are snapshotted to the settings table so restarts don't reset them.
"""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")


def _pacific_day() -> str:
    return datetime.now(PACIFIC).date().isoformat()


def seconds_until_reset(now: datetime | None = None) -> float:
    now = (now or datetime.now(timezone.utc)).astimezone(PACIFIC)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return (tomorrow - now).total_seconds()


class QuotaGuard:
    def __init__(self, limits: dict, *, clock: Callable[[], float] = time.time,
                 day: Callable[[], str] = _pacific_day) -> None:
        self.limits = limits
        self._clock = clock
        self._day_fn = day
        self._minute: dict[str, deque[float]] = {}
        self._day = day()
        self._daily: dict[str, int] = {}
        self._blocked_until: dict[str, float] = {}

    def limit(self, model: str) -> dict:
        return self.limits.get("models", {}).get(model) or self.limits.get("default", {"rpm": 5, "rpd": 20})

    # ----------------------------------------------------------- persistence

    def load(self, snapshot: dict | None) -> None:
        if snapshot and snapshot.get("date") == self._day_fn():
            self._day = snapshot["date"]
            self._daily = {k: int(v) for k, v in snapshot.get("counts", {}).items()}

    def snapshot(self) -> dict:
        self._roll_day()
        return {"date": self._day, "counts": dict(self._daily)}

    # ---------------------------------------------------------------- checks

    def _roll_day(self) -> None:
        today = self._day_fn()
        if today != self._day:
            self._day, self._daily = today, {}

    def _window(self, model: str) -> deque[float]:
        window = self._minute.setdefault(model, deque())
        cutoff = self._clock() - 60
        while window and window[0] <= cutoff:
            window.popleft()
        return window

    def daily_cap(self, model: str, *, priority: bool = False) -> int:
        rpd = self.limit(model)["rpd"]
        return rpd if priority else int(rpd * (1 - self.limits.get("reserve", 0)))

    def available(self, model: str, *, priority: bool = False, ignore_bench: bool = False) -> bool:
        """priority=True may use the reserved slice of the daily limit (moderation).
        ignore_bench=True skips short overload benches (the router's second round); limits still apply."""
        self._roll_day()
        if not ignore_bench and self._blocked_until.get(model, 0) > self._clock():
            return False
        if self._daily.get(model, 0) >= self.limit(model)["rpd"]:
            return False
        if len(self._window(model)) >= self.limit(model)["rpm"]:
            return False
        return self._daily.get(model, 0) < self.daily_cap(model, priority=priority)

    def record(self, model: str) -> None:
        self._roll_day()
        self._window(model).append(self._clock())
        self._daily[model] = self._daily.get(model, 0) + 1

    def block(self, model: str, seconds: float) -> None:
        """Back off (API said 429/503, or a call timed out)."""
        self._blocked_until[model] = self._clock() + seconds

    def only_benched(self, model: str, *, priority: bool = False) -> bool:
        """Unavailable just because of a short overload bench (limits themselves are fine)."""
        return (self._blocked_until.get(model, 0) > self._clock()
                and self.available(model, priority=priority, ignore_bench=True))

    def refund(self, model: str) -> None:
        """A call Google turned away (503/504/timeout) did no work: don't count it against today."""
        if self._daily.get(model, 0) > 0:
            self._daily[model] -= 1

    def unblock(self, model: str) -> None:
        self._blocked_until.pop(model, None)

    def exhaust_for_today(self, model: str) -> None:
        """Google says the daily quota is gone: mark it used up until the Pacific reset."""
        self._roll_day()
        self._daily[model] = max(self._daily.get(model, 0), self.limit(model)["rpd"])
        self.block(model, seconds_until_reset())

    def headroom(self, models: list[str]) -> float:
        """Fraction of today's non-reserved allowance left across a pool (0..1)."""
        self._roll_day()
        caps = [self.daily_cap(m) for m in models]
        total = sum(caps)
        if total <= 0:
            return 0.0
        used = sum(min(self._daily.get(m, 0), cap) for m, cap in zip(models, caps))
        return max(0.0, (total - used) / total)

    def usage(self, models: list[str]) -> list[str]:
        self._roll_day()
        out = []
        for m in models:
            lim = self.limit(m)
            benched = self._blocked_until.get(m, 0) - self._clock()
            note = f" · benched {int(benched // 60)}m" if benched > 60 else (f" · benched {int(benched)}s" if benched > 0 else "")
            out.append(f"`{m}` {self._daily.get(m, 0)}/{lim['rpd']} today, "
                       f"{len(self._window(m))}/{lim['rpm']} this min{note}")
        return out
