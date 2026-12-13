from datetime import datetime, timedelta, timezone

import numpy as np

from core.memory import Note, SessionTracker, clean_notes, select_notes
from core.prompt import build_chat_system, load_persona

T0 = datetime(2026, 11, 23, tzinfo=timezone.utc)


def _unit(seed):
    v = np.random.default_rng(seed).normal(size=384).astype(np.float32)
    return v / np.linalg.norm(v)


def test_sessions_flush_only_when_idle_and_with_an_exchange():
    s = SessionTracker(idle_minutes=5)
    s.add(1, "dev", "dev", "hi", T0)
    s.add(1, "dev", "Oracle", "yo", T0)
    s.add(2, "owner", "owner", "hello?", T0)               # no reply yet: not worth summarising
    assert s.pop_idle(T0 + timedelta(minutes=4)) == []     # still active
    done = s.pop_idle(T0 + timedelta(minutes=6))
    assert [x.user_id for x in done] == [1] and len(done[0].lines) == 2
    assert s.pop_idle(T0 + timedelta(minutes=10)) == []    # popped sessions are gone


def test_select_relevant_plus_recent_without_duplicates():
    q = _unit(1)
    notes = [
        Note(1, "joke", "walls bit", T0, q),                                   # very relevant, old
        Note(2, "fact", "plays league", T0 + timedelta(days=1), _unit(2)),
        Note(3, "topic", "bot project", T0 + timedelta(days=5), _unit(3)),     # recent
        Note(4, "fact", "likes cats", T0 + timedelta(days=6), _unit(4)),       # most recent
    ]
    chosen = [n.memory_id for n in select_notes(notes, q, relevant=3, recent=2, min_similarity=0.5)]
    assert chosen == [1, 3, 4]                            # relevant one + 2 most recent, oldest first
    assert [n.memory_id for n in select_notes(notes, None, recent=2)] == [3, 4]


def test_clean_notes_is_defensive():
    data = {"notes": [{"kind": "joke", "text": "the walls bit"}, {"kind": "weird", "text": "plays support mains"},
                      {"kind": "fact", "text": "x"}, {"kind": "fact", "text": "a" * 500}, {"kind": "fact", "text": "4th"}]}
    out = clean_notes(data)
    assert out[0] == ("joke", "the walls bit") and out[1][0] == "fact"   # unknown kind -> fact
    assert len(out) <= 3 and all(len(t) >= 8 for _, t in out) and len(out[2][1]) == 200


def test_secrets_never_become_notes_or_facts():
    from core.secrets_filter import looks_secret
    for s in ["the admin password is hunter2", "my api key is sk-abcdefghijklmnop1234", "2fa code 123456",
              "MTIzNDU2Nzg5MDEyMzQ1Njc4OQ.GabcdE.abcdefghijklmnopqrstuvwxyz12"]:
        assert looks_secret(s), s
    for s in ["mains support in league", "working on the bot's moderation system", "hates mondays"]:
        assert not looks_secret(s), s
    assert clean_notes({"notes": [{"kind": "fact", "text": "their password is hunter2"},
                                  {"kind": "fact", "text": "plays a lot of league"}]}) == [("fact", "plays a lot of league")]


def test_memories_reach_prompt_and_persona_forbids_fake_memories():
    s = build_chat_system("P", intensity=1, tier="friend", user_name="dev", user_facts=[],
                          memories=["(joke) the walls bit"])
    assert "memory notes about dev" in s and "(joke) the walls bit" in s
    assert "Only say you \"remember\" something" in load_persona()
