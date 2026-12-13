"""Group-chat follow-ups and behaviour under Google overload (the 2026-11-23 14:10 burst)."""
import asyncio
import json
from datetime import datetime, timezone

from cogs.chat import Chat
from core.context import BufferedMessage, is_follow_up, likely_english
from core.llm import Overloaded, Router
from core.prompt import CHAT_SCHEMA
from core.ratelimit import QuotaGuard

NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
GOOD = json.dumps({"reply": "hi", "user_mood": "fine", "rapport_delta": 0, "remember": "", "faq_worthy": False})
ME, ELDY, ORACLE = 1, 2, 99


def m(i, author, text, oracle=False):
    return BufferedMessage(i, author, "x", text, NOW, is_oracle=oracle)


# ----------------------------------------------------------- follow-ups

def test_follow_up_needs_oracle_to_be_the_last_other_speaker():
    open_window = dict(window_open=True, replies_to_oracle=False, replies_to_other=False, mentions_others=False)
    assert is_follow_up(**open_window, oracle_spoke_last=True)
    assert not is_follow_up(**open_window, oracle_spoke_last=False)          # someone else spoke in between
    assert not is_follow_up(**open_window, english=False)                   # Turkish chat between people
    assert is_follow_up(**{**open_window, "replies_to_oracle": True}, oracle_spoke_last=False, english=False)


def test_oracle_spoke_last_from_history():
    # Oracle answered me, then Eldy said something: my next message is for Eldy.
    h = [m(1, ME, "@Oracle hi"), m(2, ORACLE, "yo", oracle=True), m(3, ELDY, "XD")]
    assert not Chat._oracle_spoke_last(h, ME)
    # Oracle answered me and nobody else spoke: my "right" is a follow-up.
    h = [m(1, ME, "@Oracle you up?"), m(2, ORACLE, "always", oracle=True), m(3, ME, "nice")]
    assert Chat._oracle_spoke_last(h, ME)
    assert Chat._oracle_spoke_last([], ME)


def test_likely_english():
    for t in ["right", "you need help with that?", "lmao", "my code broke again lol"]:
        assert likely_english(t), t
    for t in ["ve evet 90 saniye boyunca aynı diyaloğu takip ediyor", "süper olmuş abi, kumara bağlasana",
              "ama biraz geç dönüyor sanki", "ona bakmam lazım"]:
        assert not likely_english(t), t


def test_addresses_by_name():
    from core.context import addresses_by_name as a
    for t in ["oracle, what's the rule on memes?", "hey oracle you up", "Oracle wake up", "what do you think, oracle?",
              "right oracle", "so oracle, any tips?", "ok, oracle, settle this", "oracle?", "oracle ne düşünüyorsun"]:
        assert a(t, ["oracle"]), t
    for t in ["oracle is broken again lol", "the oracle database crashed", "my Oracle Cloud VM died",
              "learning Oracle SQL", "oracle said no", "ask the oracle", "i love how oracle works", "oracles are cool"]:
        assert not a(t, ["oracle"]), t
    assert a("gremlin, you there?", ["oracle", "gremlin"])        # nicknames from settings


def test_other_bots_commands_are_never_for_oracle():
    from core.context import is_bot_command
    for t in ["!forage", "?rank", "$balance", ".play lofi", "-skip", "!!daily", ">>help"]:
        assert is_bot_command(t), t
    for t in ["right", "lol", "...", "?", "!!", "what's up?", "oracle?", ":)"]:
        assert not is_bot_command(t), t


def test_interjection_gate_any_topic_with_cooldown():
    from datetime import timedelta
    from core.defaults import INTERJECT
    from core.interject import InterjectGate
    gate = InterjectGate(dict(INTERJECT), rng=lambda: 0.0)
    assert gate.should_try(1, "my cat knocked my coffee over", NOW)               # off-topic is fine now
    gate.mark(1, NOW)
    assert not gate.should_try(1, "anyway", NOW + timedelta(minutes=30))         # 45-min cooldown
    assert gate.should_try(1, "anyway", NOW + timedelta(minutes=46))
    strict = InterjectGate({**INTERJECT, "topic_filter": True}, rng=lambda: 0.0)
    assert not strict.should_try(2, "my cat knocked my coffee over", NOW)


# -------------------------------------------------------------- router

class Backend:
    def __init__(self, responses, delay=0.0):
        self.responses, self.calls, self.delay = list(responses), [], delay
        self.active = self.peak = 0

    async def generate(self, *, model, **_):
        self.calls.append(model)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            r = self.responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        finally:
            self.active -= 1


LIMITS = {"models": {"a": {"rpm": 99, "rpd": 999}, "b": {"rpm": 99, "rpd": 999}}, "reserve": 0}


def router(backend, **kw):
    return Router(backend, QuotaGuard(LIMITS, day=lambda: "d"), {"fast": ["a", "b"], "strong": []},
                  overload_retry_delay=0, **kw)


def test_second_round_after_everything_was_overloaded():
    b = Backend([Overloaded("503"), Overloaded("503"), (GOOD, "STOP")])
    res = asyncio.run(router(b).ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=15))
    assert res.model == "a" and b.calls == ["a", "b", "a"]


def test_stuck_model_is_cut_off_and_the_healthy_one_gets_a_turn():
    """The 14:21 failure: a 15s 504 on one model ate the whole budget before the other could answer."""
    class Mixed(Backend):
        async def generate(self, *, model, **kw):
            if model == "b":
                self.calls.append(model)
                await asyncio.sleep(5)            # stuck
            return await super().generate(model=model, **kw)

    b = Mixed([Overloaded("503"), (GOOD, "STOP")])
    r = router(b, timeout_seconds=20)
    # budget 8: a later round needs >= 3s left, and cancelling the stuck call can take ~1s on Windows.
    res = asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=8,
                            call_timeout=0.3))
    assert res.model == "a" and b.calls == ["a", "b", "a"]   # a busy, b stuck (cut at 0.3s), a again: answers


def _two_pools(backend, **limits_over):
    limits = {"models": {"lite": {"rpm": 99, "rpd": 999}, "h1": {"rpm": 99, "rpd": 20}, "h2": {"rpm": 99, "rpd": 20}},
              "reserve": 0, "strong_optional_headroom": 0.5, **limits_over}
    q = QuotaGuard(limits, day=lambda: "d")
    return Router(backend, q, {"fast": ["lite"], "strong": ["h1", "h2"]}, overload_retry_delay=0), q


def test_overloaded_chat_borrows_hydrogen_once():
    """14:30: lite 503 three times in a row; with hydrogen healthy, borrow it instead of failing."""
    b = Backend([Overloaded("503"), (GOOD, "STOP")])
    r, q = _two_pools(b)
    res = asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=15,
                            max_rounds=8, overload_fallback=True))
    assert res.model == "h1" and b.calls == ["lite", "h1"]


def test_no_borrowing_when_hydrogen_is_low_or_when_out_of_quota():
    b = Backend([Overloaded("503")] * 3 + [(GOOD, "STOP")])
    r, q = _two_pools(b)
    q._daily.update({"h1": 15, "h2": 15})                       # hydrogen below half: protected
    res = asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=15,
                            max_rounds=8, overload_fallback=True))
    assert res.model == "lite" and "h1" not in b.calls          # kept retrying lite until it answered

    b2 = Backend([])
    r2, q2 = _two_pools(b2)
    q2._daily["lite"] = 999                                      # out of quota, not overloaded: no borrowing
    try:
        asyncio.run(r2.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=15,
                           overload_fallback=True))
        assert False
    except Exception:
        assert b2.calls == []


def test_request_during_another_requests_bench_still_retries():
    """14:35: Eldy's message failed in 0.16s because lite was benched by someone else's 503."""
    b = Backend([(GOOD, "STOP")])
    r, q = _two_pools(b)
    q.block("lite", 20)                                          # benched by a concurrent request
    q._daily.update({"h1": 20, "h2": 20})                       # and no hydrogen to borrow
    res = asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=15,
                            max_rounds=8, overload_fallback=True))
    assert res.model == "lite" and b.calls == ["lite"]


def test_turned_away_calls_dont_count_toward_today():
    b = Backend([Overloaded("503"), Overloaded("503"), (GOOD, "STOP")])
    r, q = _two_pools(b)
    q._daily.update({"h1": 20, "h2": 20})
    asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=15, max_rounds=8))
    assert q._daily["lite"] == 1                                 # only the answered call counts


def test_budget_stops_late_replies():
    b = Backend([(GOOD, "STOP")] * 5, delay=0.5)
    r = router(b, timeout_seconds=0.3)
    try:
        asyncio.run(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False, budget=0.8))
        assert False
    except Exception:
        pass
    assert len(b.calls) <= 2          # gave up instead of walking every model past the budget


def test_concurrent_calls_are_capped():
    b = Backend([(GOOD, "STOP")] * 6, delay=0.05)
    r = router(b, max_concurrent=2)

    async def burst():
        await asyncio.gather(*(r.ask(system="s", contents="c", schema=CHAT_SCHEMA, fallback=False)
                               for _ in range(6)))

    asyncio.run(burst())
    assert b.peak == 2


# ---------------------------------------------------------- error notices

def test_one_error_notice_per_channel_per_cooldown():
    import types
    chat = Chat(types.SimpleNamespace(db=None, perms=None, special_users={}))
    chat.cfg_convo = {**chat.cfg_convo, "error_notice_cooldown_seconds": 120}
    sent = []

    async def fake_send(message, text, file=None):
        sent.append(text)

    chat._send_reply = fake_send
    msg = types.SimpleNamespace(id=1, channel=types.SimpleNamespace(id=5))

    async def run():
        for _ in range(3):
            await chat._error_notice(msg, "overheating")

    asyncio.run(run())
    assert sent == ["overheating"]
