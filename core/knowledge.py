"""Server knowledge: rules (with stored wordings) and the FAQ cache.

Rules: official text (yours) + a short version + an Oracle-voice explanation generated once
when the rule is added/edited. Explaining a rule never costs an API call afterwards.
FAQ: approved question/answer pairs matched locally by embedding similarity; a hit answers
instantly with no API call. Candidates suggested by Oracle wait for moderator approval.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from core.patterns import _as_array

_NUMBERED = re.compile(r"^\s*(\d{1,2})\s*[).:-]\s*(.+?)\s*$")
_INVISIBLE = re.compile(r"[⁠​‌‍﻿]")
_QUESTION_START = re.compile(r"^(can|could|is|are|am|do|does|did|what|whats|what's|how|where|when|why|who|which|"
                             r"should|may|will|would|any ?one know|is it ok|am i allowed)\b", re.IGNORECASE)
_MENTION = re.compile(r"<@[!&]?\d+>|@\S+")

RULE_WORDING_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "2-5 word label, e.g. 'No discrimination'"},
        "short": {"type": "string", "description": "one plain sentence, under 120 characters"},
        "explanation": {"type": "string",
                        "description": "Oracle explaining the rule in its own voice, 2-3 sentences, with one "
                                       "quick example of what's fine vs not. Warm, intensity 0-1, no jabs."},
    },
    "required": ["title", "short", "explanation"],
}

FAQ_STYLE_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def clean(text: str) -> str:
    return _INVISIBLE.sub("", text).strip()


def parse_rules(text: str) -> tuple[list[tuple[int, str]], str]:
    """'1) Do X' / '2. Do Y' lines -> ([(1, 'Do X'), ...], notes).

    Continuation lines join the previous rule. A "1." restarts the list (so a "1. Rule Book:" heading
    followed by "1) ..." works). A numbered line that breaks the sequence (e.g. "2. Note: ...") ends
    the list; it and anything after it are returned as notes.
    """
    rules: list[list] = []
    notes: list[str] = []
    closed = False
    for raw in clean(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        if closed:
            notes.append(line)
            continue
        m = _NUMBERED.match(line)
        if m:
            n = int(m.group(1))
            if n == 1:
                rules = [[1, m.group(2)]]          # (re)start
            elif rules and n == rules[-1][0] + 1:
                rules.append([n, m.group(2)])
            else:
                closed = True
                notes.append(re.sub(r"^\s*\d+\s*[).:-]\s*", "", line))
        elif rules:
            rules[-1][1] += " " + line
    return [(n, body.strip()) for n, body in rules if len(body.strip()) > 3], " ".join(notes).strip()


def is_question(text: str) -> bool:
    t = text.strip()
    return "?" in t or bool(_QUESTION_START.match(t))


def question_norm(text: str) -> str:
    """Strip mentions/names so cached questions don't carry anyone's identity."""
    return re.sub(r"\s+", " ", _MENTION.sub("", text)).strip()[:300]


@dataclass(frozen=True)
class RuleHit:
    rule_no: int
    title: str
    short: str
    similarity: float


@dataclass(frozen=True)
class FaqHit:
    faq_id: int
    answer: str
    similarity: float


class KnowledgeIndex:
    def __init__(self) -> None:
        self.rules: list[dict] = []
        self._rule_m = np.zeros((0, 384), dtype=np.float32)
        self.faq: list[dict] = []
        self._faq_m = np.zeros((0, 384), dtype=np.float32)

    @staticmethod
    def _matrix(rows) -> np.ndarray:
        if not rows:
            return np.zeros((0, 384), dtype=np.float32)
        m = np.stack([_as_array(r["embedding"]) for r in rows]).astype(np.float32)
        return m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)

    def load(self, rule_rows, faq_rows) -> None:
        self.rules = [dict(r) for r in rule_rows if r["embedding"] is not None]
        self._rule_m = self._matrix(self.rules)
        self.faq = [dict(r) for r in faq_rows if r["embedding"] is not None]
        self._faq_m = self._matrix(self.faq)

    def relevant_rules(self, vector: np.ndarray, *, threshold: float, limit: int) -> list[RuleHit]:
        if not self.rules:
            return []
        sims = self._rule_m @ vector
        order = np.argsort(-sims)[:limit]
        out = []
        for i in order:
            if sims[i] < threshold:
                break
            r = self.rules[i]
            wording = r["wording"] or {}
            out.append(RuleHit(r["rule_no"], wording.get("title") or f"Rule {r['rule_no']}",
                               wording.get("short") or r["body"], float(sims[i])))
        return out

    def faq_match(self, vector: np.ndarray, *, threshold: float) -> FaqHit | None:
        if not self.faq:
            return None
        sims = self._faq_m @ vector
        i = int(np.argmax(sims))
        if sims[i] < threshold:
            return None
        row = self.faq[i]
        return FaqHit(row["faq_id"], row["answer_styled"] or row["answer"], float(sims[i]))

    def rule_titles(self) -> str:
        """Compact list for the judge prompt."""
        return "\n".join(f"{r['rule_no']}. {(r['wording'] or {}).get('title') or r['title']}: "
                         f"{(r['wording'] or {}).get('short') or r['body'][:120]}" for r in self.rules)
