import asyncio
import json
from datetime import datetime, timezone

from core.llm import RateLimited, Router, parse_rate_limit
from core.prompt import CHAT_SCHEMA
from core.ratelimit import PACIFIC, QuotaGuard, seconds_until_reset

GOOD = json.dumps({"reply": "hi", "user_mood": "fine", "rapport_delta": 0, "remember": "", "faq_worthy": False})
LIMITS = {"models": {"lite-a": {"rpm": 15, "rpd": 500}, "lite-b": {"rpm": 15, "rpd": 500},
                     "flash-a": {"rpm": 5, "rpd": 20}, "flash-b": {"rpm": 5, "rpd": 20}},
          "default": {"rpm": 5, "rpd": 20}, "reserve": 0.1, "strong_optional_headroom": 0.5}


class Backend:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    async def generate(self, *, model, **_):
        self.calls.append(model)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def make(responses, limits=LIMITS):
    clock = [1000.0]
    q = QuotaGuard(limits, clock=lambda: clock[0], day=lambda: "d")
    b = Backend(responses)
    r = Router(b, q, {"fast": ["lite-a", "lite-b"], "strong": ["flash-a", "flash-b"]}, overload_retry_delay=0)
    return r, b, q


def ask(r, **kw):
    return asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, **kw))


def test_pool_rotates_to_next_model_when_one_is_used_up():
    r, b, q = make([(GOOD, "STOP")])
    q._daily["lite-a"] = 500
    res = ask(r)
    assert res.model == "lite-b" and res.role == "fast" and b.calls == ["lite-b"]


def test_daily_429_benches_until_reset_and_moves_on():
    r, b, q = make([RateLimited(daily=True), (GOOD, "STOP")])
    res = ask(r, role="strong")
    assert res.model == "flash-b"
    assert not q.available("flash-a") and q._daily["flash-a"] == 20


def test_chat_cannot_drain_hydrogen_when_it_runs_low():
    r, b, q = make([])
    q._daily.update({"lite-a": 500, "lite-b": 500, "flash-a": 12, "flash-b": 12})   # strong headroom < 50%
    try:
        ask(r)
        assert False, "should not have reached hydrogen"
    except Exception as exc:
        assert b.calls == [] and exc.__class__.__name__ == "QuotaExhausted"
    # ...but a moderation verdict (priority) still gets it
    r2, b2, q2 = make([(GOOD, "STOP")])
    q2._daily.update({"flash-a": 12, "flash-b": 12})
    assert ask(r2, role="strong", priority=True).model == "flash-a"


def test_judge_falls_back_to_helix_when_hydrogen_is_gone():
    r, b, q = make([(GOOD, "STOP")])
    q._daily.update({"flash-a": 20, "flash-b": 20})
    assert ask(r, role="strong", priority=True).model == "lite-a"


def test_parse_google_429_details():
    daily = {"error": {"details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "41s"}]}}
    e = parse_rate_limit(daily)
    assert e.daily and e.retry_after == 41
    minute = {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                     "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}]}]}}
    assert not parse_rate_limit(minute).daily
    assert not parse_rate_limit(None).daily and parse_rate_limit("junk").retry_after is None


def test_reset_is_midnight_pacific():
    just_before = datetime(2026, 11, 23, 23, 59, 0, tzinfo=PACIFIC).astimezone(timezone.utc)
    assert 60 <= seconds_until_reset(just_before) <= 70
    just_after = datetime(2026, 11, 23, 0, 1, 0, tzinfo=PACIFIC).astimezone(timezone.utc)
    assert seconds_until_reset(just_after) > 23 * 3600


def test_headroom_and_usage_display():
    q = QuotaGuard(LIMITS, day=lambda: "d")
    assert q.headroom(["flash-a", "flash-b"]) == 1.0
    q._daily["flash-a"] = 18                                 # cap without reserve = 18
    assert q.headroom(["flash-a", "flash-b"]) == 0.5
    assert any("flash-a` 18/20" in line for line in q.usage(["flash-a"]))
