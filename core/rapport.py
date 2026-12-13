"""Oracle <-> user rapport: score -> tier -> maximum troll intensity."""
from __future__ import annotations

from datetime import datetime, timedelta

from core.defaults import RAPPORT

TIERS = ("stranger", "acquaintance", "regular", "friend")
TIER_MAX_INTENSITY = {"stranger": 1, "acquaintance": 2, "regular": 3, "friend": 4}
MOODS = ("fine", "upset", "hostile")


def tier_for(score: float, first_interaction: datetime | None, now: datetime, cfg: dict = RAPPORT) -> str:
    tier = "stranger"
    for name in TIERS:
        if score >= cfg["tiers"][name]:
            tier = name
    if tier == "friend":
        known_for = now - first_interaction if first_interaction else timedelta(0)
        if known_for < timedelta(days=cfg["min_friend_days"]):
            tier = "regular"
    return tier


def at_least(tier: str, floor: str | None) -> str:
    if floor is None:
        return tier
    return max(tier, floor, key=TIERS.index)


def effective_intensity(tier: str, *, channel_troll: bool, roast_opt_out: bool,
                        last_mood: str | None = None, role_cap: int | None = None) -> int:
    """Upper bound for this reply. The model may still go lower (and drops to 0 if it
    sees the user is upset in the current message). role_cap limits recognised people."""
    if last_mood == "upset" or not channel_troll:
        return 0
    cap = TIER_MAX_INTENSITY[tier]
    if roast_opt_out:
        cap = min(cap, 1)
    if role_cap is not None:
        cap = min(cap, role_cap)
    return cap


def jab_allowed(chance: float | None, last_was_jab: bool, roll: float) -> bool:
    """chance None = no frequency limit. Otherwise roll < chance, and never twice in a row."""
    if chance is None:
        return True
    if last_was_jab:
        return False
    return roll < chance


def apply_delta(score: float, delta: int, gained_today: float, cfg: dict = RAPPORT) -> tuple[float, float]:
    """Returns (new_score, new_gained_today). Gains are capped per day; losses aren't."""
    delta = max(-2, min(2, int(delta)))
    if delta > 0:
        room = max(0.0, cfg["daily_gain_cap"] - gained_today)
        gain = min(delta, room)
        return score + gain, gained_today + gain
    return max(0.0, score + delta), gained_today


def faded(score: float, last_interaction: datetime | None, now: datetime, cfg: dict = RAPPORT) -> float:
    if last_interaction is None:
        return score
    idle_days = (now - last_interaction).total_seconds() / 86400 - cfg["fade_after_days"]
    if idle_days <= 0:
        return score
    return max(0.0, score - idle_days * cfg["fade_per_day"])
