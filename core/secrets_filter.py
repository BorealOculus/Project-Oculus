"""Never store credentials or secrets as facts or memory notes, even if asked to."""
from __future__ import annotations

import re

_SECRET = re.compile(
    r"\b(pass(word|wd|phrase)?|pwd|pin( code)?|api[ _-]?key|token|secret|2fa|otp|recovery code|seed phrase|"
    r"private key|credit card|card number|cvv|ssn|social security|bank account|login (is|=))\b"
    r"|\b[A-Za-z0-9_\-]{24,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{20,}\b"   # Discord-style tokens
    r"|\b(sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9]{16,}\b",                  # common API key prefixes
    re.IGNORECASE)


def looks_secret(text: str) -> bool:
    return bool(_SECRET.search(text or ""))
