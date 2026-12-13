from datetime import datetime, timedelta, timezone

from core.defaults import FLOOD
from core.flood import BURST, CROSS_CHANNEL, DUPLICATE, MENTIONS, FloodDetector

T0 = datetime(2026, 11, 23, tzinfo=timezone.utc)


def send(d, text, *, user=1, channel=10, mid=0, at=0.0, mentions=0):
    return d.observe(user_id=user, channel_id=channel, message_id=mid, text=text, mentions=mentions,
                     now=T0 + timedelta(seconds=at))


def test_normal_chat_is_fine():
    d = FloodDetector(dict(FLOOD))
    for i, t in enumerate(["hey", "anyone on?", "gg", "lol", "ok"]):
        assert send(d, t, mid=i, at=i * 3) is None


def test_burst():
    d = FloodDetector(dict(FLOOD))
    signals = [send(d, f"msg {i}", mid=i, at=i) for i in range(6)]  # 6 distinct messages in 6s
    assert signals[-1] == signals[-1] and signals[-1].kind == BURST
    assert all(s is None for s in signals[:-1])


def test_burst_spread_out_is_fine():
    d = FloodDetector(dict(FLOOD))
    assert all(send(d, f"msg {i}", mid=i, at=i * 2) is None for i in range(6))  # 6 in 10s


def test_duplicates_and_evasion():
    d = FloodDetector(dict(FLOOD))
    assert send(d, "buy my stuff", mid=1, at=0) is None
    assert send(d, "BUY  my stuff!!", mid=2, at=10) is None      # normalised: same text
    s = send(d, "buy my stuff", mid=3, at=20)
    assert s.kind == DUPLICATE and {m for _, m in s.copies} == {2, 3}   # keeps the first, cleans up repeats


def test_cross_channel_spam_bot():
    d = FloodDetector(dict(FLOOD))
    send(d, "free nitro here", channel=10, mid=1, at=0)
    send(d, "free nitro here", channel=11, mid=2, at=1)
    s = send(d, "free nitro here", channel=12, mid=3, at=2)
    assert s.kind == CROSS_CHANNEL and len(s.copies) == 3


def test_mention_spam():
    d = FloodDetector(dict(FLOOD))
    assert send(d, "hi all", mentions=6).kind == MENTIONS
    assert send(d, "hi you two", mentions=2, mid=5) is None


def test_strikes_window_and_reset():
    d = FloodDetector(dict(FLOOD))
    assert d.strike(1, T0) == 1
    assert d.strike(1, T0 + timedelta(minutes=5)) == 2
    assert d.strike(1, T0 + timedelta(minutes=30)) == 1     # old strikes expire
    for i in range(5):
        send(d, f"m{i}", mid=i, at=i)
    d.reset_user(1)
    assert send(d, "m5", mid=5, at=5) is None               # history cleared after acting


def test_channel_surge_needs_several_people():
    d = FloodDetector(dict(FLOOD))
    one_person = [d.channel_burst(10, 1, T0 + timedelta(seconds=i * 0.3)) for i in range(25)]
    assert not any(one_person)                               # that's a personal burst, not a surge
    d2 = FloodDetector(dict(FLOOD))
    many = [d2.channel_burst(10, i % 4, T0 + timedelta(seconds=i * 0.3)) for i in range(25)]
    assert many[-1]
