"""Oracle's signature GIF: posted at random (2% of member messages) and echoed when someone posts it.

Posted as a link (Discord renders the GIF); nothing is downloaded or stored.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Callable

import discord
from discord.ext import commands

from core import defaults

log = logging.getLogger(__name__)


def contains_gif(message_text: str, embed_urls: list[str], match: str) -> bool:
    needle = match.lower()
    return needle in message_text.lower() or any(needle in (u or "").lower() for u in embed_urls)


def should_post(*, seen: bool, cfg: dict, roll: float, last: datetime | None, now: datetime) -> str | None:
    """'echo', 'random', or None."""
    if not cfg["enabled"]:
        return None
    if last and cfg["cooldown_seconds"] and now - last < timedelta(seconds=cfg["cooldown_seconds"]):
        return None
    if seen and cfg["echo"]:
        return "echo"
    if roll < cfg["random_chance"]:
        return "random"
    return None


class Fun(commands.Cog):
    def __init__(self, bot, rng: Callable[[], float] = random.random) -> None:
        self.bot = bot
        self.cfg = defaults.SIGNATURE_GIF
        self._rng = rng
        self._last: dict[int, datetime] = {}

    async def cog_load(self) -> None:
        self.cfg = defaults.merged(defaults.SIGNATURE_GIF, await self.bot.db.get_setting("signature_gif"))

    async def _chat_allowed(self, channel_id: int, now: datetime) -> bool:
        if self.bot.maintenance:
            return False
        row = await self.bot.db.pool.fetchrow(
            "SELECT oracle_chat, takeover_until FROM channel_profiles WHERE channel_id = $1", channel_id)
        if row is None:
            return True
        if row["takeover_until"] and row["takeover_until"] > now:
            return False
        return row["oracle_chat"]

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.guild.id != self.bot.cfg.guild_id or message.author.bot:
            return
        now = datetime.now(timezone.utc)
        seen = contains_gif(message.content, [e.url for e in message.embeds], self.cfg["match"])
        action = should_post(seen=seen, cfg=self.cfg, roll=self._rng(),
                             last=self._last.get(message.channel.id), now=now)
        if action is None or not await self._chat_allowed(message.channel.id, now):
            return
        self._last[message.channel.id] = now
        try:
            await message.channel.send(self.cfg["url"], allowed_mentions=discord.AllowedMentions.none())
            log.info("signature gif (%s) in %s", action, message.channel.id)
        except discord.HTTPException as exc:
            log.warning("signature gif failed: %s", exc.status)


async def setup(bot) -> None:
    await bot.add_cog(Fun(bot))
