from datetime import datetime, timedelta, timezone

import pytest

from core.defaults import MODERATION
from core.heat import HeatMeter
from core.judge import Verdict, build_judge_contents
from core.context import BufferedMessage
from core.ladder import BAN, CASE_ONLY, DEESCALATE, NONE, TIMEOUT, WARN, decide
from core.risk import Risk
from core.router import (DELETE_AND_JUDGE, IGNORE, JUDGE, NEGATIVE, NEUTRAL, POSITIVE, WAIT, ChannelContext,
                         PairContext, classify_reaction, route)

NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
CFG = MODERATION


def risk(level="mid", category="harassment", hard=False, severity=2):
    score = {"low": 0.1, "mid": 0.5, "high": 0.8}[level]
    return Risk(1.0 if hard else score, "high" if hard else level, hard, True, [], category, severity)


FRIENDS = PairContext(affinity=5.0, conflict=0)
STRANGERS = PairContext(affinity=0.2, conflict=0)


# ------------------------------------------------------------------ router

def test_router_basics():
    ch = ChannelContext()
    assert route(risk("low"), has_target=True, pair=STRANGERS, channel=ch, cfg=CFG) == IGNORE
    assert route(risk(hard=True), has_target=True, pair=FRIENDS, channel=ch, cfg=CFG) == DELETE_AND_JUDGE
    assert route(risk("high"), has_target=True, pair=FRIENDS, channel=ch, cfg=CFG) == JUDGE


def test_friends_banter_is_left_alone_strangers_wait():
    ch = ChannelContext()
    assert route(risk("mid", "insult"), has_target=True, pair=FRIENDS, channel=ch, cfg=CFG) == IGNORE
    assert route(risk("mid", "insult"), has_target=True, pair=STRANGERS, channel=ch, cfg=CFG) == WAIT


def test_friendship_never_excuses_hard_categories():
    ch = ChannelContext()
    assert route(risk("mid", "threat"), has_target=True, pair=FRIENDS, channel=ch, cfg=CFG) == JUDGE


def test_conflict_and_opt_out_remove_friend_excuse():
    ch = ChannelContext()
    fighting = PairContext(affinity=5.0, conflict=3)
    assert route(risk("mid", "insult"), has_target=True, pair=fighting, channel=ch, cfg=CFG) == WAIT
    opted_out = PairContext(affinity=5.0, conflict=0, target_banter_opt_out=True)
    assert route(risk("mid", "insult"), has_target=True, pair=opted_out, channel=ch, cfg=CFG) == JUDGE


def test_channel_modes():
    assert route(risk(hard=True), has_target=True, pair=STRANGERS, channel=ChannelContext("off"), cfg=CFG) == IGNORE
    assert route(risk("high"), has_target=True, pair=STRANGERS,
                 channel=ChannelContext(takeover=True), cfg=CFG) == IGNORE
    assert route(risk("mid", "insult"), has_target=True, pair=STRANGERS,
                 channel=ChannelContext(strictness=3), cfg=CFG) == JUDGE
    # high banter tolerance: less friendship needed
    pals = PairContext(affinity=2.0, conflict=0)
    assert route(risk("mid", "insult"), has_target=True, pair=pals,
                 channel=ChannelContext(banter_tolerance=3), cfg=CFG) == IGNORE
    assert route(risk("mid", "insult"), has_target=True, pair=pals, channel=ChannelContext(), cfg=CFG) == WAIT


def test_undirected_mid_ignored():
    assert route(risk("mid", "insult"), has_target=False, pair=PairContext(), channel=ChannelContext(),
                 cfg=CFG) == IGNORE


@pytest.mark.parametrize("texts,expected", [
    (["lmao fair"], POSITIVE),
    (["ur trash too, skill issue"], POSITIVE),
    (["💀"], POSITIVE),
    (["dude stop"], NEGATIVE),
    (["lol", "ok seriously stop"], NEGATIVE),       # a laugh then 'stop' means stop
    (["why are you like this"], NEGATIVE),
    (["what time is the match"], NEUTRAL),
])
def test_reaction_classifier(texts, expected):
    assert classify_reaction(texts) == expected


# ------------------------------------------------------------------ ladder

def V(violation=True, cat="harassment", sev=2, banter=False, conf=0.9):
    return Verdict(violation, cat, sev, banter, True, conf, "r")


def plan(v, score=0.0, deleted=False, mode="auto", staff=False):
    return decide(v, active_score=score, hard_line_deleted=deleted, channel_mode=mode, staff=staff, cfg=CFG)


def test_no_violation_or_banter():
    assert plan(V(violation=False)).kind == NONE
    assert plan(V(banter=True, sev=1)).kind == NONE
    p = plan(V(violation=False), deleted=True)
    assert p.kind == NONE and p.review and p.content_tier == "false_positive"


def test_first_minor_incident_talks():
    p = plan(V(cat="insult", sev=1))
    assert p.kind == DEESCALATE and not p.record_offense


def test_clean_record_gets_warning_before_timeout():
    p = plan(V(sev=2), score=0)
    assert p.kind == WARN and p.record_offense
    assert plan(V(sev=1), score=0.5).kind == DEESCALATE        # still within 'first minor' grace


def test_repeat_minor_incidents_escalate():
    again = decide(V(cat="insult", sev=1), active_score=0, hard_line_deleted=False, channel_mode="auto",
                   staff=False, cfg=CFG, recent_deescalations=1)
    assert again.kind == WARN and again.record_offense


def test_ladder_steps_with_history():
    # points: sev1 = 1, sev2 = 2; compared AFTER adding
    assert (plan(V(sev=1), score=1.2).kind, plan(V(sev=1), score=1.2).minutes) == (TIMEOUT, 10)  # 1.2 -> 2.2
    assert (plan(V(sev=2), score=0.6).kind, plan(V(sev=2), score=0.6).minutes) == (TIMEOUT, 10)  # -> 2.6
    assert plan(V(sev=2), score=2.5).minutes == 60                                  # -> 4.5
    p = plan(V(sev=2), score=5)                                                     # -> 7
    assert p.minutes == 1440 and p.review


def test_guards_route_to_humans():
    assert plan(V(conf=0.4)).kind == CASE_ONLY
    assert plan(V(), mode="suggest").kind == CASE_ONLY
    assert plan(V(), staff=True).kind == CASE_ONLY
    assert plan(None).kind == CASE_ONLY


def test_ban_only_for_certain_hard_lines():
    assert plan(V(cat="doxxing", sev=3, conf=0.97), deleted=True).kind == BAN   # judge + real address/phone found
    assert plan(V(cat="doxxing", sev=3, conf=0.97)).kind != BAN                # judge alone isn't enough
    assert plan(V(cat="doxxing", sev=3, conf=0.9), deleted=True).kind != BAN   # not certain enough
    assert plan(V(cat="scam_spam", sev=3, conf=0.97)).kind == BAN


def test_minor_content_is_hands_off_and_never_stored():
    p = plan(V(cat="csam", sev=3, conf=0.99))
    assert p.kind == CASE_ONLY and p.review and p.content_tier == "no_store" and not p.record_offense


def test_store_evidence_refuses_no_store_tier():
    import asyncio
    from core.cases import store_evidence

    class Conn:
        calls = 0

        async def execute(self, *a):
            Conn.calls += 1

    asyncio.run(store_evidence(Conn(), None, case_id=1, message_id=1, content="x", rationale="y",
                               tier="no_store", policy={}))
    assert Conn.calls == 0


def test_threats_never_auto_ban():
    p = plan(V(cat="threat", sev=3, conf=0.99))
    assert p.kind == TIMEOUT and p.minutes == 1440 and p.review         # 1-day timeout + urgent case for humans
    slur = plan(V(cat="identity_slur", sev=3, conf=0.99))                # slurs: ladder + humans, no auto-ban
    assert slur.kind == TIMEOUT and slur.review
    assert plan(V(cat="identity_slur", sev=3, conf=0.99), score=4).recommend_ban


# ------------------------------------------------------------------- heat

def test_heat_and_nudge_cooldown():
    h = HeatMeter(window_minutes=5, threshold=2.0, cooldown_minutes=10)
    h.add(1, 1.0, NOW)
    assert not h.should_nudge(1, NOW)
    h.add(1, 1.0, NOW + timedelta(minutes=1))
    assert h.should_nudge(1, NOW + timedelta(minutes=1))
    h.mark_nudged(1, NOW + timedelta(minutes=1))
    h.add(1, 3.0, NOW + timedelta(minutes=2))
    assert not h.should_nudge(1, NOW + timedelta(minutes=2))           # cooldown
    assert h.heat(1, NOW + timedelta(minutes=20)) == 0                  # window expired


# ------------------------------------------------------------------- judge

def test_verdict_parsing_is_defensive():
    v = Verdict.from_data({"violation": 1, "category": "weird", "severity": 9, "confidence": 3, "rationale": "x"})
    assert v.category == "other" and v.severity == 3 and v.confidence == 1.0
    assert "rationale" not in v.public()


def test_judge_contents_marks_flagged_message():
    m = lambda i, a, t: BufferedMessage(i, a, f"user{a}", t, NOW)
    text = build_judge_contents(before=[m(1, 10, "hey")], flagged=m(2, 11, "you suck"), after=[m(3, 10, "stop")],
                                target_name="user10", affinity=0.1, conflict=1, mutual_messages=3,
                                target_reaction="negative", channel_note="#general", local_signals=["x"])
    assert ">>> FLAGGED [user11" in text and "negative" in text and "affinity 0.1" in text
