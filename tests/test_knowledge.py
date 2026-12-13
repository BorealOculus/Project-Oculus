import numpy as np

from core.judge import Verdict
from core.knowledge import KnowledgeIndex, is_question, parse_rules, question_norm
from core.prompt import build_chat_system

RULES_TEXT = """1. Basic Rule Book:

It'll be no need to use if everyone act humanely but here it is.

1) Don't be mean.

2) Use ⁠media for links.
continued on a second line

3)No spam.
2. Note: Use common sense. No loopholes.
"""


def test_parse_rules_restart_continuation_and_note():
    rules, notes = parse_rules(RULES_TEXT)
    assert [n for n, _ in rules] == [1, 2, 3]
    assert rules[0][1] == "Don't be mean."
    assert rules[1][1] == "Use media for links. continued on a second line"   # invisible char stripped, joined
    assert notes == "Note: Use common sense. No loopholes."


def test_parse_rules_empty():
    assert parse_rules("just some text") == ([], "")


def test_question_detection_and_normalisation():
    assert is_question("can i post memes in general") and is_question("rules?")
    assert not is_question("anyone up for ranked") and not is_question("gg")
    assert question_norm("<@123> hey @bob how do i get roles?") == "hey how do i get roles?"


def _unit(seed):
    v = np.random.default_rng(seed).normal(size=384).astype(np.float32)
    return v / np.linalg.norm(v)


def test_index_rules_and_faq_thresholds():
    a, b = _unit(1), _unit(2)
    idx = KnowledgeIndex()
    idx.load(
        [{"rule_no": 2, "title": "t", "body": "use media", "wording": {"title": "Media", "short": "links in media"},
          "embedding": a}],
        [{"faq_id": 7, "question_norm": "q", "answer": "plain", "answer_styled": "styled", "embedding": b}])
    hits = idx.relevant_rules(a, threshold=0.9, limit=2)
    assert hits and hits[0].rule_no == 2 and hits[0].title == "Media"
    assert idx.relevant_rules(b, threshold=0.9, limit=2) == []
    faq = idx.faq_match(b, threshold=0.9)
    assert faq.faq_id == 7 and faq.answer == "styled"
    assert idx.faq_match(a, threshold=0.9) is None
    assert "2. Media: links in media" in idx.rule_titles()


def test_rules_reach_chat_prompt():
    from core.knowledge import RuleHit
    s = build_chat_system("P", intensity=1, tier="regular", user_name="x", user_facts=[],
                          rules=[RuleHit(2, "Media", "links go in media", 0.7)], rules_note="No loopholes.")
    assert "Rule 2 (Media): links go in media" in s and "No loopholes." in s and "Don't invent rules" in s


def test_verdict_rule_no():
    v = Verdict.from_data({"violation": True, "category": "spam", "severity": 1, "confidence": 0.9,
                           "rationale": "x", "rule_no": "8"})
    assert v.rule_no == 8 and v.public()["rule_no"] == 8
    assert Verdict.from_data({"rule_no": "nonsense"}).rule_no == 0
