"""Text normalisation so evasions still match: accents, leetspeak, s p a c i n g, f.u.n.k.y dots."""
from __future__ import annotations

import re
import unicodedata

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t",
                       "@": "a", "$": "s", "!": "i", "|": "i", "+": "t"})
_NON_TEXT = re.compile(r"[^a-z'\s-]+")
_SPACES = re.compile(r"\s+")
# Runs of 3+ single letters separated by spaces/dots/dashes/underscores/asterisks: "f u c k", "s.h.i.t"
_SPACED_LETTERS = re.compile(r"(?<![a-z])(?:[a-z][\s.\-_*]+){2,}[a-z](?![a-z])")
_SEPARATORS = re.compile(r"[\s.\-_*]")
# Discord mentions/channels/custom emoji and URLs: their digits would otherwise turn into leet letters.
_DISCORD_TOKENS = re.compile(r"<(?:@[!&]?|#|a?:\w+:)\d+>|https?://\S+")
# '!' and '|' only count as 'i' inside a word (sh!t), not as punctuation ("damn!!").
_LOOSE_BANG = re.compile(r"(?<![a-z0-9])[!|]+|[!|]+(?![a-z0-9])")


# Letters from other alphabets that look identical to Latin ones ("rеtаrd" with Cyrillic е/а).
# Mapped before matching so they can't sneak words past the filter. Turkish letters are unaffected:
# ş/ç/ğ/ö/ü lose their accents via NFKD anyway, and dotless ı -> i is what a reader sees.
_CONFUSABLES = str.maketrans({
    # Cyrillic
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c",
    "т": "t", "у": "y", "х": "x", "ѕ": "s", "і": "i", "ї": "i", "ј": "j", "ԛ": "q", "ԝ": "w", "һ": "h",
    "ь": "b", "г": "r", "п": "n", "д": "d",
    "А": "a", "В": "b", "Е": "e", "К": "k", "М": "m", "Н": "h", "О": "o", "Р": "p", "С": "c", "Т": "t",
    "У": "y", "Х": "x", "Ѕ": "s", "І": "i", "Ј": "j",
    # Greek
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u",
    "χ": "x", "ω": "w", "η": "n", "μ": "u", "γ": "y",
    "Α": "a", "Β": "b", "Ε": "e", "Ζ": "z", "Η": "h", "Ι": "i", "Κ": "k", "Μ": "m", "Ν": "n", "Ο": "o",
    "Ρ": "p", "Τ": "t", "Υ": "y", "Χ": "x",
    # Other look-alikes
    "ı": "i", "ɡ": "g", "ℓ": "l", "ꞵ": "b",
})


def _strip_invisible(text: str) -> str:
    """Remove zero-width/format characters (Unicode category Cf: zero-width space/joiner, soft hyphen,
    direction marks...) entirely, so 'ret​ard' becomes 'retard' instead of two harmless halves."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def _prepare(text: str) -> str:
    t = _DISCORD_TOKENS.sub(" ", text)
    t = _strip_invisible(t).translate(_CONFUSABLES)
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return _LOOSE_BANG.sub(" ", t)


def normalize(text: str) -> str:
    t = _prepare(text).translate(_LEET)
    t = _NON_TEXT.sub(" ", t)
    return _SPACES.sub(" ", t).strip()


def despace(normalized: str) -> str:
    """Join spaced-out single letters: 'f u c k off' -> 'fuck off'."""
    return _SPACED_LETTERS.sub(lambda m: _SEPARATORS.sub("", m.group()), normalized)


def variants(text: str) -> list[str]:
    """Normalised forms to scan. Dots/asterisks are kept long enough for despace to see them."""
    lowered = _prepare(text).translate(_LEET)
    spaced = despace(re.sub(r"[^a-z\s.\-_*']+", " ", lowered))
    base = normalize(text)
    out = [base]
    joined = normalize(spaced)
    if joined != base:
        out.append(joined)
    return out
