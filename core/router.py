"""Decide what happens to a scored message, and read the target's reaction. Pure logic."""
from __future__ import annotations

import re
from dataclasses import dataclass

from core.relationships import is_conflict_marker
from core.risk import Risk

IGNORE = "ignore"
WAIT = "wait_for_reaction"
JUDGE = "judge_now"
DELETE_AND_JUDGE = "delete_and_judge"

# Categories that are a problem with or without a target / friendship.
NEVER_BANTER = {"threat", "self_harm_encouragement", "doxxing_threat", "identity_hate", "sexual_harassment",
                "scam_spam", "possible_doxxing", "identity_slur", "doxxing"}


@dataclass(frozen=True)
class PairContext:
    affinity: float = 0.0
    conflict: float = 0.0
    target_banter_opt_out: bool = False


@dataclass(frozen=True)
class ChannelContext:
    auto_mode: str = "auto"          # auto | suggest | off
    strictness: int = 2              # 1 lenient .. 3 strict
    banter_tolerance: int = 2        # 1 low .. 3 high
    takeover: bool = False


def route(risk: Risk, *, has_target: bool, pair: PairContext, channel: ChannelContext, cfg: dict) -> str:
    if channel.auto_mode == "off" or channel.takeover:
        return IGNORE
    if risk.hard_line:
        return DELETE_AND_JUDGE
    if risk.level == "high":
        return JUDGE
    if risk.level != "mid":
        return IGNORE

    if risk.category in NEVER_BANTER:
        return JUDGE
    if not has_target:
        return IGNORE  # undirected mid-risk language: not aimed at anyone

    # Banter tolerance shifts how much friendship is needed (high tolerance -> less).
    needed = cfg["friend_affinity"] * {1: 1.5, 2: 1.0, 3: 0.6}[channel.banter_tolerance]
    friends = (pair.affinity >= needed and pair.conflict < cfg["friend_max_conflict"]
               and not pair.target_banter_opt_out)
    if friends:
        return IGNORE
    if channel.strictness >= 3 or pair.target_banter_opt_out:
        return JUDGE
    return WAIT


# ------------------------------------------------------------ target reaction

POSITIVE = "positive"      # laughing / playing along -> banter
NEGATIVE = "negative"      # asking to stop, upset -> escalate
NEUTRAL = "neutral"

_LAUGH = re.compile(r"\b(lol+|lmao+|lmfao|haha+|hehe+|xd+|rofl|kek|ded|dead|i'?m crying|bruh)\b|😂|🤣|💀|😭|😆",
                    re.IGNORECASE)
_HURT = re.compile(r"\b(why are you like this|that hurt|that'?s mean|rude|wow ok(ay)?|seriously\?|"
                   r"i'?m leaving|bye|ok(ay)? then|whatever)\b|😢|😞|😔|💔", re.IGNORECASE)
_COMEBACK = re.compile(r"\b(you'?re|ur|you)\b.*\b(trash|bad|worse|noob|clown|cope|seethe|mald|skill issue)\b",
                       re.IGNORECASE)


def classify_reaction(texts: list[str]) -> str:
    """Target's messages after the flagged one (oldest first). Negative wins over positive:
    a laugh followed by 'stop' means stop."""
    verdict = NEUTRAL
    for text in texts:
        if is_conflict_marker(text) or _HURT.search(text):
            return NEGATIVE
        if _LAUGH.search(text) or _COMEBACK.search(text):
            verdict = POSITIVE
    return verdict
