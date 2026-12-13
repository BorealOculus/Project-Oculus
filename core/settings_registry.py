"""Every tunable setting: its defaults and the module that must be reloaded to apply a change."""
from __future__ import annotations

import copy
import json

from core import defaults, retention
from core.decay import DEFAULT_DECAY
from core.risk import DEFAULT_RISK

# key -> (defaults, module to /dev reload, one-line description)
REGISTRY: dict[str, tuple[dict, str, str]] = {
    "moderation": (defaults.MODERATION, "cogs.moderation", "router, ladder, auto-ban, heat/nudges, staff exemption"),
    "risk": (DEFAULT_RISK, "cogs.moderation", "local risk scoring thresholds"),
    "flood": (defaults.FLOOD, "cogs.moderation", "rule 8 flood detection"),
    "decay": (DEFAULT_DECAY, "cogs.moderation", "how fast offenses stop counting"),
    "cases": (defaults.CASES, "cogs.moderation", "case pings, suggest-mode auto-intervention"),
    "reports": (defaults.REPORTS, "cogs.casework", "report rate limit and reporter trust"),
    "rapport": (defaults.RAPPORT, "cogs.chat", "tiers, intensity caps, jab chance, rapport growth"),
    "pings": (defaults.PINGS, "cogs.chat", "when replies ping"),
    "conversation": (defaults.CONVERSATION, "cogs.chat", "follow-up window and debounce"),
    "interject": (defaults.INTERJECT, "cogs.chat", "unprompted interjections"),
    "context": (defaults.CONTEXT, "cogs.chat", "conversation buffer size"),
    "knowledge": (defaults.KNOWLEDGE, "cogs.knowledge", "FAQ and rule matching thresholds"),
    "images": (defaults.IMAGES, "cogs.images", "image limits and how often Oracle attaches one"),
    "signature_gif": (defaults.SIGNATURE_GIF, "cogs.fun", "the signature GIF"),
    "quota": (defaults.QUOTA, "restart", "free-tier request limits per model"),
    "retention": (retention.DEFAULT_POLICY, "none (read at each purge)", "how long data is kept"),
}


def effective(key: str, stored: dict | None) -> dict:
    return defaults.merged(REGISTRY[key][0], stored)


def set_path(current: dict, dotted: str, raw_value: str) -> dict:
    """Return a copy of `current` with `a.b.c` set to the JSON-parsed value. Only existing paths, same type."""
    try:
        value = json.loads(raw_value)
    except json.JSONDecodeError:
        value = raw_value  # bare strings like gemini-3.5-flash
    updated = copy.deepcopy(current)
    node = updated
    parts = dotted.split(".")
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            raise KeyError(dotted)
        node = node[part]
    leaf = parts[-1]
    if not isinstance(node, dict) or leaf not in node:
        raise KeyError(dotted)
    old = node[leaf]
    if isinstance(old, bool) != isinstance(value, bool) or (
            isinstance(old, (int, float)) and not isinstance(old, bool)
            and not (isinstance(value, (int, float)) and not isinstance(value, bool))):
        raise TypeError(f"{dotted} expects {type(old).__name__}, got {type(value).__name__}")
    if isinstance(old, (dict, list)) and type(old) is not type(value):
        raise TypeError(f"{dotted} expects {type(old).__name__}")
    node[leaf] = value
    return updated


def paths(d: dict, prefix: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        p = f"{prefix}{k}"
        if isinstance(v, dict):
            out.extend(paths(v, p + "."))
        else:
            out.append(p)
    return out
