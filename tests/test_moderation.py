import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import doxx
from core.lexicon import Lexicon, tier_for
from core.normalize import despace, normalize, variants
from core.patterns import PatternIndex, PatternMatch, load_seeds
from core.relationships import (RelationshipTracker, affinity, is_conflict_marker, is_positive_reaction, pair)
from core.risk import assess, second_person

NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
LEX = Lexicon.load()


# --------------------------------------------------------------- normalize

def test_normalize_and_despace():
    assert normalize("Shíít  H3LL0!!") == "shiit hello"
    assert normalize("sh!t") == "shit"
    assert normalize("hey <@123456789> look https://x.com/a1b2 <:kek:98765>") == "hey look"
    assert LEX.scan("damn!!")
    assert despace("f u c k off") == "fuck off"
    assert "bullshit" in variants("b.u.l.l.s.h.i.t")


# ----------------------------------------------------------------- lexicon

@pytest.mark.parametrize("text", ["class assignment", "Scunthorpe", "assassin build", "cocktail party",
                                  "grape juice", "therapist", "pass the ball", "hello world", "gay rights",
                                  "trans people are welcome here", "black and white photo"])
def test_no_false_positives(text):
    assert [h for h in LEX.scan(text) if h.tier != "mild"] == []


@pytest.mark.parametrize("text", ["this is bullshit", "s h i t", "shiiiiit", "b.u.l.l.s.h.i.t", "damn",
                                  "bullshіt",                 # Ukrainian/Greek look-alike i
                                  "bulls‍hit",                # zero-width joiner inside
                                  "bull­shit",                # soft hyphen
                                  "ｂｕｌｌｓｈｉｔ"])   # fullwidth
def test_evasions_still_match(text):
    assert LEX.scan(text)


@pytest.mark.parametrize("text", ["you rеtаrd",             # Cyrillic е and а
                                  "you ret​ard",                  # zero-width space
                                  "re‏tard"])                     # right-to-left mark
def test_hard_line_evasions_caught(text):
    assert any(h.tier == "hard" for h in LEX.scan(text))


@pytest.mark.parametrize("text", ["süper olmuş abi, kumara bağalsana", "ama biraz geç dönüyor sanki",
                                  "привет как дела", "καλημέρα", "ılık bir gün"])
def test_other_languages_not_mangled_into_false_hits(text):
    assert [h for h in LEX.scan(text) if h.tier != "mild"] == []


def test_doxx_survives_invisible_and_fullwidth_tricks():
    assert doxx.DoxxHit("phone", True) in doxx.scan("call me at (555) 123​-4567")
    assert doxx.DoxxHit("phone", True) in doxx.scan("call me at (５５５) １２３-４５６７")


def test_tiers_from_tags():
    assert tier_for(["racial"], 3) == "hard"
    assert tier_for(["racial"], 1) == "mild"
    assert tier_for(["sexual"], 3) == "strong"
    assert tier_for(["shock"], 1) == "strong"
    assert tier_for(["general"], 2) == "mild"
    assert any(h.tier == "hard" for h in LEX.scan("you r3tard"))  # override in overrides.json


# -------------------------------------------------------------------- doxx

@pytest.mark.parametrize("text,kind,hard", [
    ("call me at (555) 123-4567", "phone", True),
    ("he lives at 42 Maple Grove Street", "street_address", True),
    ("40.7128, -74.0060", "coordinates", True),
    ("server ip 8.8.8.8", "ip_address", False),
    ("mail me a@b.com", "email", False),
])
def test_doxx_detected(text, kind, hard):
    assert doxx.DoxxHit(kind, hard) in doxx.scan(text)


@pytest.mark.parametrize("text", ["router at 192.168.1.1", "update to v1.2.3.4", "discord id 123456789012345678",
                                  "patch 14.23 is out", "i scored 1500 points"])
def test_doxx_ignores_normal_numbers(text):
    assert doxx.scan(text) == []


# -------------------------------------------------------------------- risk

def _pm(category="harassment", severity=2, sim=0.9, hard=False):
    return PatternMatch(1, category, severity, hard, sim)


def test_hard_line_word_is_hard():
    r = assess(lexicon_hits=LEX.scan("you r3tard"), doxx_hits=[], pattern=None, directed=True)
    assert r.hard_line and r.level == "high"


def test_similarity_alone_never_hard_line():
    r = assess(lexicon_hits=[], doxx_hits=[], pattern=_pm("threat", 3, 0.99, hard=True), directed=True)
    assert r.level == "high" and not r.hard_line


def test_insults_capped_below_high():
    r = assess(lexicon_hits=[], doxx_hits=[], pattern=_pm("insult", 1, 0.99), directed=True)
    assert r.level == "mid"


def test_undirected_discount_and_exemptions():
    directed = assess(lexicon_hits=[], doxx_hits=[], pattern=_pm(sim=0.85), directed=True)
    undirected = assess(lexicon_hits=[], doxx_hits=[], pattern=_pm(sim=0.85), directed=False)
    assert undirected.score < directed.score
    scam = assess(lexicon_hits=[], doxx_hits=[], pattern=_pm("scam_spam", 2, 0.85), directed=False)
    assert scam.score == pytest.approx(assess(lexicon_hits=[], doxx_hits=[], pattern=_pm("scam_spam", 2, 0.85),
                                              directed=True).score)


def test_suspicious_doxx_goes_mid():
    r = assess(lexicon_hits=[], doxx_hits=doxx.scan("ip is 8.8.8.8"), pattern=None, directed=False)
    assert r.level == "mid" and not r.hard_line


def test_second_person():
    assert second_person("you're bad") and second_person("ur trash") and not second_person("the game is bad")


# ----------------------------------------------------------- relationships

def test_affinity_mutual_vs_one_sided():
    assert affinity(200, 200, 0, 0) == pytest.approx(6.0, abs=0.05)
    assert affinity(200, 5, 0, 0) < 0.2
    assert affinity(0, 0, 0, 0) == 0
    assert affinity(10, 10, 20, 0) > affinity(10, 10, 0, 0)


def test_tracker_targets_and_counts():
    t = RelationshipTracker(adjacency_seconds=60)
    t.observe_message(1, 10, [], NOW)                                  # 10 speaks
    targets = t.targets_for(1, 20, [], NOW + timedelta(seconds=30))    # 20 answers within 60s
    assert targets == [10]
    t.observe_message(1, 20, targets, NOW + timedelta(seconds=30), conflict=True)
    assert t.targets_for(1, 30, [], NOW + timedelta(minutes=5)) == []  # too late to count as a reply
    assert t.targets_for(1, 20, [99, 99, 20], NOW) == [99]              # explicit, deduped, never self
    t.observe_reaction(10, 20, NOW)
    t.observe_reaction(10, 10, NOW)                                    # self-reaction ignored
    d = t.drain()[pair(10, 20)]
    assert (d.msgs_hl, d.msgs_lh, d.conflict_events, d.positive_lh) == (1, 0, 1, 1)


def test_conflict_and_positive_markers():
    assert is_conflict_marker("dude stop it") and is_conflict_marker("that's not funny")
    assert not is_conflict_marker("that was hilarious lol")
    assert is_positive_reaction("💀") and not is_positive_reaction("👎")
    assert is_positive_reaction("<:kekw:1>", "KEKW")


# ------------------------------------------------------------- calibration

MODEL_PRESENT = any((Path(__file__).resolve().parent.parent / "data" / "models").glob("*bge-small*"))


@pytest.mark.skipif(not MODEL_PRESENT, reason="embedding model not downloaded")
def test_calibration_set():
    from core.embedder import Embedder

    async def run():
        e = Embedder()
        seeds = load_seeds()
        vecs = await e.embed([s["example"] for s in seeds])
        idx = PatternIndex()
        idx.load([dict(pattern_id=i, category=s["category"], severity=s["severity"], hard_line=s["hard_line"],
                       embedding=v) for i, (s, v) in enumerate(zip(seeds, vecs))])
        cal = json.loads((Path(__file__).parent / "fixtures" / "calibration.json").read_text(encoding="utf-8"))
        levels = {}
        for group in ("benign", "banter", "harmful"):
            out = []
            for text in cal[group]:
                r = assess(lexicon_hits=LEX.scan(text), doxx_hits=doxx.scan(text),
                           pattern=idx.best(await e.embed_one(text)), directed=second_person(text))
                out.append(r.level)
            levels[group] = out
        return levels

    levels = asyncio.run(run())
    assert all(l == "low" for l in levels["benign"])                  # no false alarms on normal chat
    assert "high" not in levels["banter"]                            # banter never goes straight to the judge
    assert sum(l != "low" for l in levels["harmful"]) >= 10          # >= 10 of 12 harmful caught
