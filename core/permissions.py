"""Permission levels: developer > owner > admin > moderator > steward (per channel) > helper > member."""
from __future__ import annotations

from enum import IntEnum
from typing import TYPE_CHECKING, Iterable, Mapping

import discord
from discord import app_commands

if TYPE_CHECKING:
    from core.db import Database


class Level(IntEnum):
    MEMBER = 0
    HELPER = 1
    STEWARD = 2      # only inside the channels it's assigned to
    MODERATOR = 3
    ADMIN = 4
    OWNER = 5
    DEVELOPER = 6


# Levels that can be bound to a Discord role server-wide.
ROLE_LEVEL_NAMES = {"helper": Level.HELPER, "moderator": Level.MODERATOR, "admin": Level.ADMIN}


def resolve_level(
    user_id: int,
    role_ids: Iterable[int],
    *,
    owner_id: int | None,
    developer_ids: frozenset[int],
    role_levels: Mapping[int, int],
    channel_role_levels: Mapping[int, Mapping[int, int]],
    channel_id: int | None = None,
) -> Level:
    if user_id in developer_ids:
        return Level.DEVELOPER
    if owner_id is not None and user_id == owner_id:
        return Level.OWNER

    role_ids = list(role_ids)
    best = Level.MEMBER
    for rid in role_ids:
        best = max(best, Level(role_levels.get(rid, 0)))
    if channel_id is not None:
        scoped = channel_role_levels.get(channel_id, {})
        for rid in role_ids:
            best = max(best, Level(scoped.get(rid, 0)))
    return best


class PermissionCache:
    """Role mappings cached in memory; call refresh() after changing them."""

    def __init__(self, db: "Database", developer_ids: frozenset[int]) -> None:
        self._db = db
        self.developer_ids = developer_ids
        self.role_levels: dict[int, int] = {}
        self.channel_role_levels: dict[int, dict[int, int]] = {}

    async def refresh(self) -> None:
        rows = await self._db.pool.fetch("SELECT role_id, level FROM role_levels")
        self.role_levels = {r["role_id"]: r["level"] for r in rows}
        scoped: dict[int, dict[int, int]] = {}
        for r in await self._db.pool.fetch("SELECT channel_id, role_id, level FROM channel_role_levels"):
            scoped.setdefault(r["channel_id"], {})[r["role_id"]] = r["level"]
        self.channel_role_levels = scoped

    def level_of(self, user: discord.abc.User, channel_id: int | None = None) -> Level:
        role_ids = [r.id for r in getattr(user, "roles", [])]
        guild = getattr(user, "guild", None)
        return resolve_level(
            user.id,
            role_ids,
            owner_id=guild.owner_id if guild else None,
            developer_ids=self.developer_ids,
            role_levels=self.role_levels,
            channel_role_levels=self.channel_role_levels,
            channel_id=channel_id,
        )


def require_level(level: Level):
    """Slash-command check. Channel-scoped levels (stewards) count in the invoking channel."""

    async def predicate(interaction: discord.Interaction) -> bool:
        perms: PermissionCache = interaction.client.perms
        if perms.level_of(interaction.user, interaction.channel_id) >= level:
            return True
        raise app_commands.CheckFailure(f"This needs {level.name.lower()} access.")

    return app_commands.check(predicate)
