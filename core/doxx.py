"""Personal-information patterns. 'hard' kinds are deleted immediately; 'suspicious' kinds
go to the judge first (IPs and emails come up in normal tech talk)."""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass

from core.normalize import _strip_invisible


@dataclass(frozen=True)
class DoxxHit:
    kind: str
    hard: bool


_PHONE = re.compile(r"(?<![\d\w])(\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\d\w])")
_STREET = re.compile(
    r"\b\d{1,5}\s+(?:[A-Za-z]+\s+){1,3}"
    r"(?:street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|drive|dr|court|ct|way|place|pl|terrace|crescent)\b\.?",
    re.IGNORECASE)
_COORDS = re.compile(r"(?<![\d.])-?\d{1,2}\.\d{4,},\s*-?\d{1,3}\.\d{4,}(?![\d.])")
_IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.])")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")


def _public_ip(candidate: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(candidate)
    except ValueError:
        return False
    return ip.is_global


def scan(text: str) -> list[DoxxHit]:
    # Same evasion-proofing as the profanity filter: drop invisible characters, fold look-alike and
    # fullwidth digits/letters (e.g. "１２３") to plain ASCII before matching.
    text = unicodedata.normalize("NFKC", _strip_invisible(text))
    hits: list[DoxxHit] = []
    for m in _PHONE.finditer(text):
        formatted = m.group(1) is not None or bool(re.search(r"[\s.()-]", m.group()))
        hits.append(DoxxHit("phone", hard=formatted))
    if _STREET.search(text):
        hits.append(DoxxHit("street_address", hard=True))
    if _COORDS.search(text):
        hits.append(DoxxHit("coordinates", hard=True))
    if any(_public_ip(m.group(1)) for m in _IPV4.finditer(text)):
        hits.append(DoxxHit("ip_address", hard=False))
    if _EMAIL.search(text):
        hits.append(DoxxHit("email", hard=False))
    return hits
