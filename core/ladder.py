"""Intervention ladder: verdict + history -> what to do. Pure logic.

Talk first, punish second, ban last. History (active offense score) sizes the action;
it never decides guilt.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.decay import DEFAULT_DECAY
from core.judge import Verdict

NONE = "none"
CASE_ONLY = "case_only"        # humans decide
DEESCALATE = "deescalate"      # talk, no offense recorded
WARN = "warn"
TIMEOUT = "timeout"
BAN = "ban"

TIER_BY_SEVERITY = {0: "false_positive", 1: "minor", 2: "moderate", 3: "severe"}

# Content involving minors is out of scope for Oracle: it never stores it and never acts on
# it automatically. Humans handle it and report it through Discord.
HANDS_OFF = {"csam"}
NO_STORE = "no_store"


@dataclass(frozen=True)
class ActionPlan:
    kind: str
    minutes: int = 0
    record_offense: bool = False
    review: bool = False            # post to moderators
    recommend_ban: bool = False
    content_tier: str = "minor"     # retention tier for the stored evidence
    reason: str = ""


def decide(verdict: Verdict | None, *, active_score: float, hard_line_deleted: bool, channel_mode: str,
           staff: bool, cfg: dict, decay_cfg: dict = DEFAULT_DECAY, recent_deescalations: int = 0) -> ActionPlan:
    if verdict is None:  # judge unavailable (quota/outage)
        return ActionPlan(CASE_ONLY, review=True, content_tier="moderate", reason="judge unavailable")

    if verdict.category in HANDS_OFF:
        return ActionPlan(CASE_ONLY, review=True, content_tier=NO_STORE,
                          reason="out of scope: nothing stored, report through Discord")

    if not verdict.violation or (verdict.is_banter and verdict.severity < 3):
        return ActionPlan(NONE, review=hard_line_deleted, content_tier="false_positive",
                          reason="not a violation" + (" (message was already deleted)" if hard_line_deleted else ""))

    tier = TIER_BY_SEVERITY.get(verdict.severity, "minor") if verdict.severity else "minor"
    severe = verdict.severity >= 3

    if verdict.confidence < cfg["min_confidence"]:
        return ActionPlan(CASE_ONLY, review=True, content_tier=tier, reason="low confidence")
    if channel_mode == "suggest":
        return ActionPlan(CASE_ONLY, review=True, content_tier=tier, reason="suggest-mode channel")
    if staff:
        return ActionPlan(CASE_ONLY, review=True, content_tier=tier, reason="staff member")

    auto_ban = cfg["auto_ban"]
    needs_local = verdict.category in auto_ban.get("require_local_signal", [])
    if (severe and verdict.confidence >= auto_ban["min_confidence"] and verdict.category in auto_ban["categories"]
            and (not needs_local or hard_line_deleted)):
        return ActionPlan(BAN, record_offense=True, review=True, content_tier="ban", reason="hard line, certain")

    if verdict.severity <= 1 and active_score < 1 and not hard_line_deleted:
        if recent_deescalations == 0:
            return ActionPlan(DEESCALATE, content_tier=tier, reason="first minor incident")
        return ActionPlan(WARN, record_offense=True, content_tier=tier,
                          reason="already talked to this week: warning")
    if not severe and active_score < 0.5:
        # Clean record: a warning comes before any timeout.
        return ActionPlan(WARN, record_offense=True, content_tier=tier, reason="first offense: warning first")

    points = float(decay_cfg["severity_points"][str(max(verdict.severity, 1))])
    after = active_score + points
    for step in cfg["ladder"]:
        if after < step["below"]:
            review = bool(step.get("review")) or severe
            kind, minutes = step["action"], int(step.get("minutes", 0))
            if severe:  # real threats, slurs, doxxing: a meaningful pause while humans look at it
                kind, minutes = TIMEOUT, max(minutes, int(cfg.get("severe_min_timeout_minutes", 0)))
            return ActionPlan(kind, minutes=minutes, record_offense=True,
                              review=review, recommend_ban=severe and after >= 6, content_tier=tier,
                              reason=f"active score {active_score:.1f} -> {after:.1f}")
    return ActionPlan(CASE_ONLY, review=True, content_tier=tier, reason="ladder misconfigured")
