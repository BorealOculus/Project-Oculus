"""Retention: how long data is KEPT (decay.py decides how long it COUNTS).

Each evidence row stores its own purge_after, written when the case outcome is
known and rewritten if it changes. The purge job then just deletes expired rows.
"""
from __future__ import annotations

import copy
import logging
from datetime import datetime, timedelta, timezone

import asyncpg

log = logging.getLogger(__name__)

DEFAULT_POLICY: dict = {
    "flagged_content_days": {"false_positive": 7, "minor": 30, "moderate": 90, "severe": 90},
    "ban_grace_days": 30,              # after a ban is lifted
    "offense_metadata_days": 365,      # then folded into lifetime totals
    "case_event_days": 365,
    "relationship_inactive_days": 180,
    "faq_unused_days": 60,
    "memory_unused_days": 180,
}

CONTENT_TIERS = ("false_positive", "minor", "moderate", "severe", "ban")


def merge_policy(stored: dict | None) -> dict:
    """Stored overrides on top of the defaults; unknown keys are dropped."""
    policy = copy.deepcopy(DEFAULT_POLICY)
    for key, value in (stored or {}).items():
        if key not in policy:
            continue
        if isinstance(policy[key], dict) and isinstance(value, dict):
            for sub, sub_value in value.items():
                if sub in policy[key]:
                    policy[key][sub] = int(sub_value)
        elif not isinstance(policy[key], dict):
            policy[key] = int(value)
    return policy


def policy_keys(policy: dict = DEFAULT_POLICY) -> list[str]:
    """Dotted keys accepted by /dev retention set."""
    keys = []
    for key, value in policy.items():
        if isinstance(value, dict):
            keys.extend(f"{key}.{sub}" for sub in value)
        else:
            keys.append(key)
    return keys


def set_policy_value(policy: dict, dotted_key: str, days: int) -> dict:
    if dotted_key not in policy_keys(DEFAULT_POLICY):
        raise KeyError(dotted_key)
    if days < 1:
        raise ValueError("retention must be at least 1 day")
    updated = copy.deepcopy(policy)
    if "." in dotted_key:
        key, sub = dotted_key.split(".", 1)
        updated[key][sub] = days
    else:
        updated[dotted_key] = days
    return updated


def content_purge_after(tier: str, now: datetime, policy: dict) -> datetime | None:
    """None means 'keep while the ban stands'."""
    if tier == "ban":
        return None
    try:
        days = policy["flagged_content_days"][tier]
    except KeyError:
        raise ValueError(f"unknown outcome tier {tier!r}") from None
    return now + timedelta(days=days)


def ban_lifted_purge_after(now: datetime, policy: dict) -> datetime:
    return now + timedelta(days=policy["ban_grace_days"])


async def run_purge(pool: asyncpg.Pool, policy: dict, *, now: datetime | None = None,
                    dry_run: bool = False) -> dict[str, int]:
    """Delete expired data in one transaction. dry_run runs the same statements and rolls back,
    so the counts it reports are exactly what a real run would delete."""
    now = now or datetime.now(timezone.utc)
    offense_cutoff = now - timedelta(days=policy["offense_metadata_days"])
    counts: dict[str, int] = {}

    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            rows = await conn.fetch(
                """
                DELETE FROM flagged_content fc
                WHERE fc.purge_after < $1
                  AND NOT EXISTS (SELECT 1 FROM cases c WHERE c.case_id = fc.case_id AND c.legal_hold)
                RETURNING 1
                """,
                now,
            )
            counts["flagged_content"] = len(rows)

            # Fold old offense metadata into lifetime totals, then delete it.
            # (Both statements use the same "expired" condition, written out in full in each.)
            await conn.execute(
                """
                INSERT INTO user_offense_totals (user_id, minor, moderate, severe)
                SELECT o.user_id,
                       count(*) FILTER (WHERE o.severity = 1),
                       count(*) FILTER (WHERE o.severity = 2),
                       count(*) FILTER (WHERE o.severity = 3)
                FROM offenses o
                WHERE o.created_at < $1 AND NOT o.ban_active
                  AND NOT EXISTS (SELECT 1 FROM cases c WHERE c.case_id = o.case_id AND c.legal_hold)
                GROUP BY o.user_id
                ON CONFLICT (user_id) DO UPDATE SET
                    minor    = user_offense_totals.minor    + EXCLUDED.minor,
                    moderate = user_offense_totals.moderate + EXCLUDED.moderate,
                    severe   = user_offense_totals.severe   + EXCLUDED.severe
                """,
                offense_cutoff,
            )
            rows = await conn.fetch(
                """
                DELETE FROM offenses o
                WHERE o.created_at < $1 AND NOT o.ban_active
                  AND NOT EXISTS (SELECT 1 FROM cases c WHERE c.case_id = o.case_id AND c.legal_hold)
                RETURNING 1
                """,
                offense_cutoff)
            counts["offenses_folded"] = len(rows)

            rows = await conn.fetch(
                """
                DELETE FROM case_events e
                WHERE e.created_at < $1
                  AND NOT EXISTS (SELECT 1 FROM cases c WHERE c.case_id = e.case_id AND c.legal_hold)
                RETURNING 1
                """,
                now - timedelta(days=policy["case_event_days"]),
            )
            counts["case_events"] = len(rows)

            # Resolved cases with nothing left attached.
            rows = await conn.fetch(
                """
                DELETE FROM cases c
                WHERE c.status = 'resolved' AND NOT c.legal_hold AND c.created_at < $1
                  AND NOT EXISTS (SELECT 1 FROM flagged_content fc WHERE fc.case_id = c.case_id)
                  AND NOT EXISTS (SELECT 1 FROM offenses o WHERE o.case_id = c.case_id)
                RETURNING 1
                """,
                offense_cutoff,
            )
            counts["cases"] = len(rows)

            rows = await conn.fetch(
                "DELETE FROM relationships WHERE last_seen < $1 RETURNING 1",
                now - timedelta(days=policy["relationship_inactive_days"]),
            )
            counts["relationships"] = len(rows)

            rows = await conn.fetch(
                "DELETE FROM faq WHERE coalesce(last_hit_at, created_at) < $1 RETURNING 1",
                now - timedelta(days=policy["faq_unused_days"]),
            )
            counts["faq"] = len(rows)

            rows = await conn.fetch(
                "DELETE FROM memories WHERE coalesce(last_used_at, created_at) < $1 RETURNING 1",
                now - timedelta(days=policy["memory_unused_days"]))
            counts["memories"] = len(rows)
        except Exception:
            await tx.rollback()
            raise
        if dry_run:
            await tx.rollback()
        else:
            await tx.commit()

    log.info("retention purge %s: %s", "dry-run" if dry_run else "done", counts)
    return counts
