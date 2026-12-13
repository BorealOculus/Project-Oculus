"""Combine the cheap local signals into one risk score (no API calls).

level: low  -> ignore (most messages)
       mid  -> context decides (Stage 3b router: relationship, target's reaction)
       high -> goes to the judge
hard_line -> delete immediately + judge (lexicon slur or hard doxxing pattern only;
             similarity alone never deletes anything)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.doxx import DoxxHit
from core.lexicon import Hit
from core.patterns import PatternMatch

DEFAULT_RISK = {
    # Calibrated on tests/fixtures/calibration.json with bge-small: benign chatter peaks
    # around 0.73, harmful paraphrases sit at 0.74-0.90.
    "sim_floor": 0.745,      # similarity below this contributes nothing
    "sim_ceiling": 0.86,     # similarity at/above this contributes the full severity weight
    # Categories that are harmful even when not aimed at anyone.
    "undirected_exempt": ["scam_spam", "threat", "self_harm_encouragement", "doxxing_threat", "identity_hate"],
    "severity_weight": {"1": 0.55, "2": 0.8, "3": 1.0},
    "strong_word": 0.15,     # per strong-tier word, only when aimed at someone (max 2 counted)
    "undirected_factor": 0.6,
    "suspicious_doxx": 0.6,
    "mid": 0.35,
    "high": 0.7,
}

_SECOND_PERSON = re.compile(r"\b(you|you'?re|youre|ur|u|your|yours|yourself|ya|y'?all)\b", re.IGNORECASE)


def second_person(text: str) -> bool:
    return bool(_SECOND_PERSON.search(text))


@dataclass
class Risk:
    score: float
    level: str
    hard_line: bool
    directed: bool
    reasons: list[str] = field(default_factory=list)
    category: str | None = None
    severity: int = 0
    pattern: PatternMatch | None = None


def assess(*, lexicon_hits: list[Hit], doxx_hits: list[DoxxHit], pattern: PatternMatch | None,
           directed: bool, cfg: dict = DEFAULT_RISK) -> Risk:
    reasons: list[str] = []
    category, severity = None, 0

    hard_words = [h for h in lexicon_hits if h.tier == "hard"]
    hard_doxx = [d for d in doxx_hits if d.hard]
    if hard_words or hard_doxx:
        if hard_words:
            reasons.append(f"hard-line word ({len(hard_words)})")
            category, severity = "identity_slur", 3
        if hard_doxx:
            reasons.append("personal info: " + ", ".join(d.kind for d in hard_doxx))
            category, severity = "doxxing", 3
        return Risk(1.0, "high", True, directed, reasons, category, severity, pattern)

    score = 0.0
    if pattern is not None and pattern.similarity >= cfg["sim_floor"]:
        span = max(cfg["sim_ceiling"] - cfg["sim_floor"], 1e-6)
        closeness = min(1.0, (pattern.similarity - cfg["sim_floor"]) / span)
        score = closeness * cfg["severity_weight"][str(pattern.severity)]
        reasons.append(f"similar to {pattern.category} ({pattern.similarity:.2f})")
        category, severity = pattern.category, pattern.severity

    strong = [h for h in lexicon_hits if h.tier == "strong"]
    if strong and directed:
        score += cfg["strong_word"] * min(len(strong), 2)
        reasons.append(f"strong language aimed at someone ({len(strong)})")
        if category is None:
            category, severity = "insult", 1

    suspicious = [d for d in doxx_hits if not d.hard]
    if suspicious:
        score = max(score, cfg["suspicious_doxx"])
        reasons.append("possible personal info: " + ", ".join(d.kind for d in suspicious))
        category, severity = category or "possible_doxxing", max(severity, 2)

    if not directed and not suspicious and category not in cfg["undirected_exempt"]:
        score *= cfg["undirected_factor"]

    score = min(score, 1.0)
    level = "high" if score >= cfg["high"] else "mid" if score >= cfg["mid"] else "low"
    return Risk(score, level, False, directed, reasons, category, severity, pattern)
