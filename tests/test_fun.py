import random
from datetime import datetime, timedelta, timezone

from cogs.fun import contains_gif, should_post
from core.defaults import SIGNATURE_GIF

NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
CFG = dict(SIGNATURE_GIF)


def test_detects_gif_in_text_or_embed():
    m = CFG["match"]
    assert contains_gif("lol https://klipy.com/gifs/futaba-persona-5-1", [], m)
    assert contains_gif("", ["https://KLIPY.com/gifs/futaba-persona-5-1?x=1"], m)
    assert not contains_gif("https://klipy.com/gifs/some-other-gif", [], m)


def test_echo_always_random_two_percent():
    assert should_post(seen=True, cfg=CFG, roll=0.99, last=None, now=NOW) == "echo"
    assert should_post(seen=False, cfg=CFG, roll=0.019, last=None, now=NOW) == "random"
    assert should_post(seen=False, cfg=CFG, roll=0.021, last=None, now=NOW) is None
    rng = random.Random(7)
    hits = sum(should_post(seen=False, cfg=CFG, roll=rng.random(), last=None, now=NOW) == "random"
               for _ in range(10000))
    assert 150 < hits < 250                     # ~2%


def test_disable_and_cooldown():
    assert should_post(seen=True, cfg={**CFG, "enabled": False}, roll=0, last=None, now=NOW) is None
    cooled = {**CFG, "cooldown_seconds": 60}
    assert should_post(seen=True, cfg=cooled, roll=0, last=NOW - timedelta(seconds=30), now=NOW) is None
    assert should_post(seen=True, cfg=cooled, roll=0, last=NOW - timedelta(seconds=90), now=NOW) == "echo"
