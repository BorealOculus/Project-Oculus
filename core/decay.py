"""Offense decay: how much an old offense still counts.

weight = severity_points * 0.5 ** (age_days / half_life_days)
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

DEFAULT_DECAY = {
    "severity_points": {"1": 1.0, "2": 2.0, "3": 3.0},
    "half_life_days": {"1": 30, "2": 90, "3": 180},
}


def offense_weight(severity: int, age_days: float, cfg: dict = DEFAULT_DECAY) -> float:
    key = str(severity)
    points = float(cfg["severity_points"][key])
    half_life = float(cfg["half_life_days"][key])
    return points * 0.5 ** (max(age_days, 0.0) / half_life)


def active_score(
    offenses: Iterable[tuple[int, datetime]], now: datetime, cfg: dict = DEFAULT_DECAY
) -> float:
    """offenses: (severity, created_at) pairs."""
    return sum(
        offense_weight(sev, (now - created).total_seconds() / 86400, cfg) for sev, created in offenses
    )
