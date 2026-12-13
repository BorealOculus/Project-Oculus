"""Profanity lexicon with three tiers.

Source: dsojevic/profanity-list (MIT, data/lexicon/en.json). Its severity ratings are
mostly an unreviewed default, so tiers come from tags instead:
  hard   = identity slurs (tags racial / lgbtq, severity >= 2): delete + judge
  strong = other severity >= 3, and shock: a little risk, only when aimed at someone
  mild   = everything else: effectively ignored
Adjust with data/lexicon/overrides.json without touching the source list.

Matching is whole-word (plus common suffixes), never substrings, so words like
"class" or "Scunthorpe" don't trip anything. Every letter may repeat ("shiiit").
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from core.normalize import variants

LEXICON_DIR = Path(__file__).resolve().parent.parent / "data" / "lexicon"
TIERS = ("mild", "strong", "hard")
IDENTITY_TAGS = {"racial", "lgbtq"}
_SUFFIX = r"(?:s|es|ed|er|ers|ing|in|y|z)?"


@dataclass(frozen=True)
class Hit:
    term_id: str
    tier: str
    tags: tuple[str, ...]


def _compile(match: str) -> re.Pattern:
    parts = []
    for ch in match.replace("*", ""):
        if ch in " -":
            parts.append(r"[\s\-_]*")
        else:
            parts.append(re.escape(ch) + "+")
    return re.compile(r"(?<![a-z])" + "".join(parts) + _SUFFIX + r"(?![a-z])")


def tier_for(tags: list[str], severity: int) -> str:
    if set(tags) & IDENTITY_TAGS and severity >= 2:
        return "hard"
    if severity >= 3 or "shock" in tags:
        return "strong"
    return "mild"


class Lexicon:
    def __init__(self, entries: list[tuple[str, str, str, tuple[str, ...]]]) -> None:
        """entries: (term_id, match_alternative, tier, tags)."""
        self._patterns = [(_compile(alt), Hit(tid, tier, tags)) for tid, alt, tier, tags in entries]

    @classmethod
    def load(cls, directory: Path = LEXICON_DIR) -> "Lexicon":
        source = json.loads((directory / "en.json").read_text(encoding="utf-8"))
        overrides_file = directory / "overrides.json"
        overrides = json.loads(overrides_file.read_text(encoding="utf-8")) if overrides_file.exists() else {}
        ignore = set(overrides.get("ignore", []))
        set_tier = overrides.get("set_tier", {})

        entries = []
        for e in source:
            if e["id"] in ignore:
                continue
            tags = tuple(e.get("tags", []))
            tier = set_tier.get(e["id"], tier_for(list(tags), e["severity"]))
            for alt in e["match"].split("|"):
                entries.append((e["id"], alt.strip(), tier, tags))
        for extra in overrides.get("add", []):
            for alt in extra["match"].split("|"):
                entries.append((extra.get("id", alt), alt.strip(), extra["tier"], tuple(extra.get("tags", ["custom"]))))
        return cls(entries)

    def scan(self, text: str) -> list[Hit]:
        forms = variants(text)
        hits: dict[str, Hit] = {}
        for pattern, hit in self._patterns:
            if hit.term_id not in hits and any(pattern.search(f) for f in forms):
                hits[hit.term_id] = hit
        return list(hits.values())

    def __len__(self) -> int:
        return len(self._patterns)
