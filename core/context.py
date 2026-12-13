"""In-memory conversation buffer per channel. Never written to disk."""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class BufferedMessage:
    message_id: int
    author_id: int
    author_name: str
    content: str
    created_at: datetime
    reply_to_id: int | None = None
    is_oracle: bool = False
    tag: str | None = None   # system-assigned identity label, e.g. "developer", "server owner"


_NON_ENGLISH_CHARS = re.compile(r"[ğĞşŞıİçÇöÖüÜâäßéèêñ]")
_TURKISH_WORDS = re.compile(r"\b(ve|ama|abi|bir|bu|şu|çok|sanki|lazım|olmuş|değil|yani|evet|hayır|niye|neden|"
                            r"nasıl|tamam|kanka|bence|gibi|daha|için|ile|mı|mi|mu|mü|da|de)\b", re.IGNORECASE)


_BOT_COMMAND = re.compile(r"^\s*[!?$%.\-+>;~,=&^]+[a-zA-Z]")


def is_bot_command(text: str) -> bool:
    """'!forage', '?rank', '$balance', '.play': a command for some other bot, never chat for Oracle."""
    return bool(_BOT_COMMAND.match(text))


def likely_english(text: str) -> bool:
    """Cheap check: Oracle only speaks English, so a non-English message is aimed at people.
    (Only used for follow-ups; an explicit @mention or reply is always answered.)"""
    if _NON_ENGLISH_CHARS.search(text):
        return False
    return len(_TURKISH_WORDS.findall(text)) < 2


_NOT_THE_BOT = (r"database|db|cloud|sql|corp|corporation|java|jdk|linux|vm|virtualbox|apex|labs?|"
                r"fusion|netsuite|server|instance|cert(ification)?|exam|park|arena|of delphi")
_GREETING = r"(?:hey|hi|yo|oi|ok|okay|sup|hello|so|well|and|but|dear|pls|please)"


def addresses_by_name(text: str, names: list[str]) -> bool:
    """Is someone talking TO the bot by name (not about it, not about Oracle the company/database)?

    Counts: name at the start ("oracle, ...", "hey oracle ..."), at the end ("..., oracle?"), or set off
    by commas mid-sentence ("so, oracle, ..."). Not: "oracle is broken", "the oracle database".
    """
    t = text.strip().lower()
    for name in names:
        n = re.escape(name.lower())
        tech = rf"\b{n}\s+(?:{_NOT_THE_BOT})\b"
        if re.search(tech, t):
            continue
        if re.search(rf"\bthe\s+{n}\b", t):
            continue
        patterns = (
            rf"^\W*(?:{_GREETING}\W+)?{n}\b(?!\s+(?:is|was|isn'?t|wasn'?t|has|had|will|would|can'?t|cannot|"
            rf"doesn'?t|did|didn'?t|said|says|just|keeps|seems|got|gets|went)\b)",
            rf"[\s,]{n}\W*$",
            rf",\s*{n}\s*[,?!.]",
        )
        if any(re.search(p, t) for p in patterns):
            return True
    return False


def is_follow_up(*, window_open: bool, replies_to_oracle: bool, replies_to_other: bool,
                 mentions_others: bool, oracle_spoke_last: bool = True, english: bool = True) -> bool:
    """Should a message with no @Oracle mention still count as talking to Oracle?

    In a group chat, a message right after someone ELSE spoke is answering them, not Oracle, so a
    follow-up needs Oracle to be the last other speaker. Non-English messages are for people.
    """
    if replies_to_oracle:
        return True
    if not window_open or replies_to_other or mentions_others:
        return False
    return oracle_spoke_last and english


class ConversationWindows:
    """Tracks who Oracle is currently talking with, per channel."""

    def __init__(self, seconds: float) -> None:
        self.length = timedelta(seconds=seconds)
        self._until: dict[tuple[int, int], datetime] = {}

    def open(self, channel_id: int, user_id: int, now: datetime) -> None:
        self._until[(channel_id, user_id)] = now + self.length

    def close(self, channel_id: int, user_id: int) -> None:
        self._until.pop((channel_id, user_id), None)

    def is_open(self, channel_id: int, user_id: int, now: datetime) -> bool:
        until = self._until.get((channel_id, user_id))
        if until is None:
            return False
        if until < now:
            del self._until[(channel_id, user_id)]
            return False
        return True


class ContextBuffer:
    def __init__(self, max_messages: int = 30, max_age_minutes: int = 15) -> None:
        self.max_messages = max_messages
        self.max_age = timedelta(minutes=max_age_minutes)
        self._channels: dict[int, deque[BufferedMessage]] = {}

    def add(self, channel_id: int, msg: BufferedMessage) -> None:
        buf = self._channels.setdefault(channel_id, deque(maxlen=self.max_messages))
        buf.append(msg)

    def recent(self, channel_id: int, now: datetime, *, before_id: int | None = None) -> list[BufferedMessage]:
        cutoff = now - self.max_age
        msgs = [m for m in self._channels.get(channel_id, ()) if m.created_at >= cutoff]
        if before_id is not None:
            msgs = [m for m in msgs if m.message_id < before_id]
        return msgs

    def forget_user(self, user_id: int) -> None:
        for channel_id, buf in self._channels.items():
            self._channels[channel_id] = deque((m for m in buf if m.author_id != user_id), maxlen=buf.maxlen)

    def clear(self, channel_id: int) -> None:
        self._channels.pop(channel_id, None)
