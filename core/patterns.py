"""Known-bad example messages, compared to incoming messages by cosine similarity.

The rows live in flag_patterns (pgvector); a copy is held in memory as a matrix because
one dot product per message is faster than a DB round trip at this scale.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SEED_FILE = Path(__file__).resolve().parent.parent / "data" / "seed_patterns.json"


@dataclass(frozen=True)
class PatternMatch:
    pattern_id: int
    category: str
    severity: int
    hard_line: bool
    similarity: float


class PatternIndex:
    def __init__(self) -> None:
        self._matrix = np.zeros((0, 384), dtype=np.float32)
        self._meta: list[tuple[int, str, int, bool]] = []

    def __len__(self) -> int:
        return len(self._meta)

    def load(self, rows) -> None:
        """rows: records with pattern_id, category, severity, hard_line, embedding."""
        rows = [r for r in rows if r["embedding"] is not None]
        self._meta = [(r["pattern_id"], r["category"], r["severity"], r["hard_line"]) for r in rows]
        if rows:
            m = np.stack([_as_array(r["embedding"]) for r in rows]).astype(np.float32)
            self._matrix = m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)
        else:
            self._matrix = np.zeros((0, 384), dtype=np.float32)

    def best(self, vector: np.ndarray) -> PatternMatch | None:
        if not self._meta:
            return None
        sims = self._matrix @ vector
        i = int(np.argmax(sims))
        pid, category, severity, hard = self._meta[i]
        return PatternMatch(pid, category, severity, hard, float(sims[i]))


def _as_array(value) -> np.ndarray:
    # pgvector returns a Vector object; tests may pass lists/arrays.
    return value.to_numpy() if hasattr(value, "to_numpy") else np.asarray(value, dtype=np.float32)


def load_seeds(path: Path = SEED_FILE) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for category, spec in data["categories"].items():
        for example in spec["examples"]:
            out.append({"category": category, "severity": spec["severity"],
                        "hard_line": spec["hard_line"], "example": example})
    return out
