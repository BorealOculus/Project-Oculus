import asyncio
import types
from datetime import datetime, timedelta, timezone

from cogs.chat import Chat
from core.context import ConversationWindows, is_follow_up

NOW = datetime(2026, 11, 22, 23, tzinfo=timezone.utc)


def test_follow_up_rules():
    base = dict(window_open=True, replies_to_oracle=False, replies_to_other=False, mentions_others=False)
    assert is_follow_up(**base)                                         # "bruh" right after Oracle spoke
    assert not is_follow_up(**{**base, "window_open": False})           # nobody was talking to Oracle
    assert not is_follow_up(**{**base, "replies_to_other": True})       # turned to someone else
    assert not is_follow_up(**{**base, "mentions_others": True})
    assert is_follow_up(**{**base, "window_open": False, "replies_to_oracle": True})  # explicit reply


def test_window_expires_and_closes():
    w = ConversationWindows(90)
    w.open(1, 7, NOW)
    assert w.is_open(1, 7, NOW + timedelta(seconds=89))
    assert not w.is_open(1, 8, NOW)                 # only the person Oracle talked to
    assert not w.is_open(2, 7, NOW)                 # only in that channel
    assert not w.is_open(1, 7, NOW + timedelta(seconds=91))
    w.open(1, 7, NOW); w.close(1, 7)
    assert not w.is_open(1, 7, NOW)


def test_debounce_replies_once_to_latest_message():
    async def run():
        bot = types.SimpleNamespace(db=None, perms=None, special_users={})
        chat = Chat(bot)
        chat.cfg_convo = {"follow_up_seconds": 90, "debounce_seconds": 0.05}
        replied = []

        async def fake_reply(message, bm, history):
            replied.append(message.id)

        chat._reply = fake_reply
        chat._buffered = lambda m: None
        chat.buffer.recent = lambda *a, **k: []
        channel = types.SimpleNamespace(id=1)
        author = types.SimpleNamespace(id=7)
        for mid in (101, 102, 103):  # three quick messages
            chat._schedule_reply(types.SimpleNamespace(id=mid, channel=channel, author=author))
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.15)
        other = types.SimpleNamespace(id=201, channel=channel, author=types.SimpleNamespace(id=8))
        chat._schedule_reply(other)  # a different person isn't merged
        await asyncio.sleep(0.15)
        return replied

    assert asyncio.run(run()) == [103, 201]
