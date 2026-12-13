"""Case / offense / evidence storage."""
from __future__ import annotations

from datetime import datetime, timezone

from core import decay, retention
from core.crypto import Crypto

ORACLE_ACTOR = 0


async def active_score(pool, user_id: int, decay_cfg: dict, now: datetime | None = None) -> float:
    rows = await pool.fetch("SELECT severity, created_at FROM offenses WHERE user_id = $1", user_id)
    return decay.active_score([(r["severity"], r["created_at"]) for r in rows],
                              now or datetime.now(timezone.utc), decay_cfg)


async def recent_deescalations(pool, user_id: int, days: int = 7) -> int:
    return await pool.fetchval(
        "SELECT count(*) FROM cases WHERE author_id = $1 AND verdict->>'plan' = 'deescalate' "
        "AND created_at > now() - make_interval(days => $2)", user_id, days)


async def open_case(conn, *, source: str, channel_id: int, message_id: int | None, author_id: int,
                    victim_id: int | None = None, reporter_id: int | None = None, priority: int = 1,
                    verdict: dict | None = None, status: str = "open") -> int:
    return await conn.fetchval(
        """
        INSERT INTO cases (source, channel_id, message_id, author_id, victim_id, reporter_id, priority, verdict, status,
                           resolved_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, CASE WHEN $9 = 'resolved' THEN now() END)
        RETURNING case_id
        """,
        source, channel_id, message_id, author_id, victim_id, reporter_id, priority, verdict, status)


async def store_evidence(conn, crypto: Crypto, *, case_id: int, message_id: int | None, content: str,
                         rationale: str | None, tier: str, policy: dict) -> None:
    if tier == "no_store":
        return  # deliberately nothing: not the text, not the rationale
    now = datetime.now(timezone.utc)
    await conn.execute(
        "INSERT INTO flagged_content (case_id, message_id, content_enc, rationale_enc, outcome_tier, purge_after) "
        "VALUES ($1, $2, $3, $4, $5, $6)",
        case_id, message_id, crypto.encrypt(content), crypto.encrypt(rationale) if rationale else None,
        tier, retention.content_purge_after(tier, now, policy))


async def record_offense(conn, *, case_id: int, user_id: int, category: str, severity: int, hard_line: bool,
                         action: str) -> None:
    await conn.execute(
        "INSERT INTO offenses (case_id, user_id, category, severity, hard_line, action, ban_active) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7)",
        case_id, user_id, category, max(1, severity), hard_line, action, action == "ban")


async def event(conn, case_id: int, action: str, detail: dict | None = None, actor_id: int = ORACLE_ACTOR) -> None:
    await conn.execute(
        "INSERT INTO case_events (case_id, actor_id, action, detail) VALUES ($1, $2, $3, $4)",
        case_id, actor_id, action, detail or {})
