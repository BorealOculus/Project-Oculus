"""Oracle entry point. Run via run.ps1 so /dev restart works."""
from __future__ import annotations

import asyncio
import logging
import math
import os
import sys
import tempfile
import time
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from config import Config, ConfigError, load_config
from core import defaults, retention
from core.crypto import Crypto
from core.db import Database
from core.embedder import Embedder
from core.llm import GeminiBackend, Router
from core.ratelimit import QuotaGuard
from core.logging_setup import setup_logging
from core.permissions import PermissionCache

log = logging.getLogger("oracle")

EXIT_RESTART = 3
EXTENSIONS = ("cogs.admin", "cogs.dev", "cogs.chat", "cogs.moderation", "cogs.casework", "cogs.knowledge",
              "cogs.images", "cogs.fun")
PURGE_INTERVAL_SECONDS = 24 * 3600
WATCHDOG_MINUTES = 10


class Oracle(commands.Bot):
    def __init__(self, cfg: Config) -> None:
        intents = discord.Intents.default()
        intents.members = True          # needs "Server Members Intent" in the Developer Portal
        intents.message_content = True  # needs "Message Content Intent"
        # Defense in depth: nothing Oracle sends can ping anyone unless that one call opts in explicitly
        # (only the case-card role ping does). A forgotten allowed_mentions can't become an @everyone.
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None,
                         allowed_mentions=discord.AllowedMentions.none())
        self.cfg = cfg
        self.db = Database(cfg.database_url, cfg.database_ro_url)
        self.crypto = Crypto(cfg.encryption_key)
        self.embedder = Embedder()
        self.perms = PermissionCache(self.db, cfg.developer_ids)
        self.home_guild = discord.Object(id=cfg.guild_id)
        self.started_at = time.time()
        self.maintenance = False
        self.router: Router | None = None
        self.special_users: dict[int, dict] = {}
        self.exit_code = 0
        self._purge_task: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        await self.db.connect()
        await self.db.apply_schema()
        await self.perms.refresh()
        self.maintenance = bool(await self.db.get_setting("maintenance", False))
        await self.refresh_special_users()
        await self._init_router()
        for ext in EXTENSIONS:
            await self.load_extension(ext)
        self.tree.on_error = self.on_tree_error
        try:
            log.info("synced %s slash commands", await self.sync_commands())
        except discord.Forbidden:
            log.error(
                "Can't register slash commands in guild %s (403 Missing Access). Either the bot isn't in "
                "that server, GUILD_ID is wrong, or it was invited without the 'applications.commands' "
                "scope. Re-invite it with both 'bot' and 'applications.commands', then /dev restart or "
                "restart run.ps1.", self.cfg.guild_id)
        self._purge_task = asyncio.create_task(self._purge_loop())
        self._watchdog_task = asyncio.create_task(self._watchdog())

    async def _init_router(self) -> None:
        if not self.cfg.gemini_api_key:
            log.warning("GEMINI_API_KEY not set: chat disabled until it's added")
            return
        quota = QuotaGuard(defaults.merged(defaults.QUOTA, await self.db.get_setting("quota")))
        quota.load(await self.db.get_setting("quota_usage"))
        self.router = Router(
            GeminiBackend(self.cfg.gemini_api_key, timeout_seconds=15), quota,
            {"fast": list(self.cfg.fast_models), "strong": list(self.cfg.strong_models)},
            persist=lambda snap: self.db.set_setting("quota_usage", snap),
            timeout_seconds=15,
        )

    async def refresh_special_users(self) -> None:
        rows = await self.db.pool.fetch("SELECT user_id, title, note FROM special_users")
        self.special_users = {r["user_id"]: {"title": r["title"], "note": r["note"]} for r in rows}

    async def sync_commands(self) -> int:
        # Single-server bot: register commands to the home guild only (instant updates).
        self.tree.copy_global_to(guild=self.home_guild)
        synced = await self.tree.sync(guild=self.home_guild)
        return len(synced)

    async def _purge_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                policy = retention.merge_policy(await self.db.get_setting("retention"))
                await retention.run_purge(self.db.pool, policy)
            except Exception:
                log.exception("retention purge failed")
            await asyncio.sleep(PURGE_INTERVAL_SECONDS)

    async def on_message(self, message: discord.Message) -> None:
        # Slash commands only: don't treat "@Oracle hi" as a text command. Cog listeners
        # (chat, moderation) still receive every message.
        return

    async def _watchdog(self) -> None:
        """Heartbeat for Docker's health check, and a way out of a stuck connection: if Discord has been
        unreachable for WATCHDOG_MINUTES, exit so the restart policy (Docker or run.ps1) starts us fresh."""
        path = Path(os.environ.get("HEARTBEAT_FILE", Path(tempfile.gettempdir()) / "oracle-heartbeat"))
        last_ok = time.monotonic()
        while not self.is_closed():
            await asyncio.sleep(30)
            connected = self.is_ready() and math.isfinite(self.latency)
            if connected:
                last_ok = time.monotonic()
                try:
                    path.touch()
                except OSError:
                    pass
            elif time.monotonic() - last_ok > WATCHDOG_MINUTES * 60:
                log.error("no Discord connection for %s minutes; exiting so I get restarted", WATCHDOG_MINUTES)
                self.exit_code = 1
                await self.close()
                return

    async def on_ready(self) -> None:
        guild = self.get_guild(self.cfg.guild_id)
        if guild is None:
            log.error("Not in the configured guild %s; check GUILD_ID / invite the bot", self.cfg.guild_id)
        log.info("Logged in as %s (maintenance=%s)", self.user, self.maintenance)

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CheckFailure):
            message = str(error) or "You can't use this command."
        else:
            log.exception("command %s failed", interaction.command and interaction.command.qualified_name,
                          exc_info=error)
            message = "Something broke on my end. It's been logged."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    async def close(self) -> None:
        for task in (self._purge_task, getattr(self, "_watchdog_task", None)):
            if task and task is not asyncio.current_task():
                task.cancel()
        await super().close()
        await self.db.close()


def main() -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    setup_logging(cfg.log_dir)
    bot = Oracle(cfg)
    try:
        bot.run(cfg.discord_token, log_handler=None)
    except discord.PrivilegedIntentsRequired:
        log.error("Turn on 'Server Members Intent' and 'Message Content Intent' in the Developer Portal "
                  "(your app > Bot > Privileged Gateway Intents), then start again.")
        return 2
    except discord.LoginFailure:
        log.error("Discord rejected DISCORD_TOKEN. Reset it in the Developer Portal (Bot > Reset Token) "
                  "and update .env.")
        return 2
    return bot.exit_code


if __name__ == "__main__":
    sys.exit(main())
