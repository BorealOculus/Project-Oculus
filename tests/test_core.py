from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from core import decay, retention
from core.crypto import Crypto
from core.permissions import Level, resolve_level

NOW = datetime(2026, 11, 22, tzinfo=timezone.utc)


# ------------------------------------------------------------------ decay

def test_weight_halves_after_one_half_life():
    assert decay.offense_weight(1, 0) == pytest.approx(1.0)
    assert decay.offense_weight(1, 30) == pytest.approx(0.5)
    assert decay.offense_weight(2, 90) == pytest.approx(1.0)
    assert decay.offense_weight(3, 360) == pytest.approx(0.75)


def test_future_dates_dont_inflate_weight():
    assert decay.offense_weight(1, -10) == pytest.approx(1.0)


def test_active_score_sums_repeat_offenses():
    offenses = [(1, NOW), (1, NOW - timedelta(days=30)), (2, NOW - timedelta(days=90))]
    assert decay.active_score(offenses, NOW) == pytest.approx(1 + 0.5 + 1)


# -------------------------------------------------------------- retention

def test_content_tiers():
    p = retention.DEFAULT_POLICY
    assert retention.content_purge_after("false_positive", NOW, p) == NOW + timedelta(days=7)
    assert retention.content_purge_after("minor", NOW, p) == NOW + timedelta(days=30)
    assert retention.content_purge_after("severe", NOW, p) == NOW + timedelta(days=90)
    assert retention.content_purge_after("ban", NOW, p) is None
    assert retention.ban_lifted_purge_after(NOW, p) == NOW + timedelta(days=30)
    with pytest.raises(ValueError):
        retention.content_purge_after("nonsense", NOW, p)


def test_merge_policy_overrides_and_drops_unknown():
    merged = retention.merge_policy({"flagged_content_days": {"minor": 14, "bogus": 1}, "faq_unused_days": 30,
                                     "unknown": 5})
    assert merged["flagged_content_days"]["minor"] == 14
    assert merged["flagged_content_days"]["moderate"] == 90
    assert "bogus" not in merged["flagged_content_days"]
    assert merged["faq_unused_days"] == 30
    assert "unknown" not in merged
    assert retention.DEFAULT_POLICY["flagged_content_days"]["minor"] == 30  # defaults untouched


def test_set_policy_value():
    p = retention.set_policy_value(retention.DEFAULT_POLICY, "flagged_content_days.minor", 10)
    assert p["flagged_content_days"]["minor"] == 10
    p = retention.set_policy_value(p, "ban_grace_days", 60)
    assert p["ban_grace_days"] == 60
    with pytest.raises(KeyError):
        retention.set_policy_value(p, "nope", 5)
    with pytest.raises(ValueError):
        retention.set_policy_value(p, "ban_grace_days", 0)


# ------------------------------------------------------------ permissions

def _level(user_id, roles, channel_id=None):
    return resolve_level(
        user_id, roles, owner_id=100, developer_ids=frozenset({1}),
        role_levels={10: Level.HELPER, 30: Level.MODERATOR, 40: Level.ADMIN},
        channel_role_levels={555: {20: Level.STEWARD}}, channel_id=channel_id,
    )


def test_developer_and_owner_override_roles():
    assert _level(1, []) == Level.DEVELOPER
    assert _level(100, []) == Level.OWNER


def test_highest_role_wins():
    assert _level(7, [10, 30]) == Level.MODERATOR
    assert _level(7, [40, 10]) == Level.ADMIN
    assert _level(7, [999]) == Level.MEMBER


def test_steward_only_in_its_channel():
    assert _level(7, [20], channel_id=555) == Level.STEWARD
    assert _level(7, [20], channel_id=666) == Level.MEMBER
    assert _level(7, [20]) == Level.MEMBER
    assert _level(7, [30, 20], channel_id=555) == Level.MODERATOR  # higher server role still wins


# ----------------------------------------------------------------- crypto

def test_crypto_roundtrip():
    c = Crypto(Fernet.generate_key().decode())
    token = c.encrypt("secret ğüş 🔒")
    assert b"secret" not in token
    assert c.decrypt(token) == "secret ğüş 🔒"
    assert c.decrypt(None) is None


def test_crypto_rejects_bad_key():
    with pytest.raises(ValueError):
        Crypto("not-a-key")
