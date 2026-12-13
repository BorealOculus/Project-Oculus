"""/dev: developer-only maintenance tools. Every reply is ephemeral (only you see it)."""
from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

import json

from core import decay, retention, settings_registry
from core.ratelimit import seconds_until_reset
from core.settings_registry import REGISTRY
from core.logging_setup import LOG_FILE_NAME
from core.permissions import Level, require_level

log = logging.getLogger(__name__)

MAX_REPLY = 1900


def _block(text: str) -> str:
    if len(text) > MAX_REPLY:
        text = text[: MAX_REPLY - 20] + "\n… (truncated)"
    return f"```\n{text}\n```"


def _get(d: dict, dotted: str):
    for part in dotted.split("."):
        d = d[part]
    return d


def _format_rows(rows) -> str:
    if not rows:
        return "(no rows)"
    cols = list(rows[0].keys())
    data = [[("NULL" if r[c] is None else str(r[c]))[:40] for c in cols] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in data)) for i, c in enumerate(cols)]
    lines = [" | ".join(c.ljust(w) for c, w in zip(cols, widths)),
             "-+-".join("-" * w for w in widths)]
    lines += [" | ".join(v.ljust(w) for v, w in zip(row, widths)) for row in data]
    return "\n".join(lines)


class Dev(commands.GroupCog, name="dev", description="Developer tools"):
    def __init__(self, bot) -> None:
        self.bot = bot
        super().__init__()

    retention_group = app_commands.Group(name="retention", description="Data retention policy")
    user_group = app_commands.Group(name="user", description="Inspect or purge a user's data")
    rapport_group = app_commands.Group(name="rapport", description="Oracle's relationship with a user")
    setting_group = app_commands.Group(name="setting", description="View or change tunable settings")

    @setting_group.command(name="show", description="Show a settings group (defaults + your changes)")
    async def setting_show(self, interaction: discord.Interaction, key: str) -> None:
        if key not in REGISTRY:
            await interaction.response.send_message(f"Unknown key. Options: {', '.join(REGISTRY)}", ephemeral=True)
            return
        stored = await self.bot.db.get_setting(key)
        current = settings_registry.effective(key, stored)
        _defaults, module, desc = REGISTRY[key]
        lines = [f"{'*' if _get(current, p) != _get(_defaults, p) else ' '} {p} = {json.dumps(_get(current, p))}"
                 for p in settings_registry.paths(current)]
        await interaction.response.send_message(
            f"**{key}**: {desc} (reload: `{module}`; * = changed from default)\n{_block(chr(10).join(lines))}",
            ephemeral=True)

    @setting_group.command(name="set", description="Change one value, e.g. path 'jab_chance.developer' value '0.4'")
    @app_commands.describe(path="Dotted path inside the group", value="JSON value: 0.4, true, 60, \"text\"")
    async def setting_set(self, interaction: discord.Interaction, key: str, path: str, value: str) -> None:
        if key not in REGISTRY:
            await interaction.response.send_message(f"Unknown key. Options: {', '.join(REGISTRY)}", ephemeral=True)
            return
        stored = await self.bot.db.get_setting(key) or {}
        try:
            current = settings_registry.effective(key, stored)
            updated = settings_registry.set_path(current, path, value)
        except KeyError:
            await interaction.response.send_message(f"No setting `{key}.{path}`. Use `/dev setting show {key}`.",
                                                    ephemeral=True)
            return
        except TypeError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.bot.db.set_setting(key, updated)
        module = REGISTRY[key][1]
        log.info("setting %s.%s changed by %s", key, path, interaction.user.id)
        hint = (f"Run `/dev reload module:{module}` to apply." if module.startswith("cogs.")
                else "Restart the bot to apply." if module == "restart" else "Applies automatically.")
        await interaction.response.send_message(f"`{key}.{path}` = `{value}`. {hint}", ephemeral=True)

    @setting_group.command(name="reset", description="Put a settings group back to defaults")
    async def setting_reset(self, interaction: discord.Interaction, key: str) -> None:
        if key not in REGISTRY:
            await interaction.response.send_message("Unknown key.", ephemeral=True)
            return
        await self.bot.db.pool.execute("DELETE FROM settings WHERE key = $1", key)
        await interaction.response.send_message(f"`{key}` reset to defaults. Reload `{REGISTRY[key][1]}`.",
                                                ephemeral=True)

    @setting_show.autocomplete("key")
    @setting_set.autocomplete("key")
    @setting_reset.autocomplete("key")
    async def _setting_keys(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=k, value=k) for k in REGISTRY if current.lower() in k][:25]

    @setting_set.autocomplete("path")
    async def _setting_paths(self, interaction: discord.Interaction, current: str):
        key = interaction.namespace.key
        if key not in REGISTRY:
            return []
        return [app_commands.Choice(name=p, value=p) for p in settings_registry.paths(REGISTRY[key][0])
                if current.lower() in p.lower()][:25]

    @rapport_group.command(name="set", description="Pin a user's tier ('auto' = back to computed)")
    async def rapport_set(self, interaction: discord.Interaction, user: discord.User,
                          tier: Literal["auto", "stranger", "acquaintance", "regular", "friend"]) -> None:
        override = None if tier == "auto" else tier
        await self.bot.db.pool.execute(
            "INSERT INTO user_rapport (user_id, tier_override) VALUES ($1, $2) "
            "ON CONFLICT (user_id) DO UPDATE SET tier_override = EXCLUDED.tier_override, updated_at = now()",
            user.id, override)
        await interaction.response.send_message(f"{user.mention} tier: **{tier}**.", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    @rapport_group.command(name="score", description="Set a user's rapport score directly")
    async def rapport_score(self, interaction: discord.Interaction, user: discord.User,
                            score: app_commands.Range[float, 0, 1000]) -> None:
        await self.bot.db.pool.execute(
            "INSERT INTO user_rapport (user_id, score, first_interaction, last_interaction) VALUES ($1, $2, now(), now()) "
            "ON CONFLICT (user_id) DO UPDATE SET score = EXCLUDED.score, updated_at = now()",
            user.id, score)
        await interaction.response.send_message(f"{user.mention} score: **{score}**.", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Applies to every /dev command, including subgroups.
        if self.bot.perms.level_of(interaction.user) >= Level.DEVELOPER:
            return True
        raise app_commands.CheckFailure("Developer only.")

    # ------------------------------------------------------------ status

    @app_commands.command(name="status", description="Health overview")
    async def status(self, interaction: discord.Interaction) -> None:
        uptime = int(time.time() - self.bot.started_at)
        try:
            db_ms = f"{await self.bot.db.ping_ms():.1f} ms"
            open_cases = await self.bot.db.pool.fetchval("SELECT count(*) FROM cases WHERE status <> 'resolved'")
        except Exception as exc:  # report, don't crash the status command
            db_ms, open_cases = f"ERROR: {exc.__class__.__name__}", "?"
        embed = discord.Embed(title="Oracle status", color=discord.Color.dark_purple())
        embed.add_field(name="Uptime", value=f"{uptime // 3600}h {uptime % 3600 // 60}m")
        embed.add_field(name="Gateway latency", value=f"{self.bot.latency * 1000:.0f} ms")
        embed.add_field(name="DB ping", value=db_ms)
        embed.add_field(name="Open cases", value=str(open_cases))
        embed.add_field(name="Maintenance", value="on" if self.bot.maintenance else "off")
        embed.add_field(name="Gemini key", value="set" if self.bot.cfg.gemini_api_key else "not set (chat disabled)")
        if self.bot.router:
            hours = seconds_until_reset() / 3600
            embed.add_field(name=f"Quota (resets in {hours:.1f}h, midnight Pacific)",
                            value="\n".join(self.bot.router.usage_lines())[:1024], inline=False)
        embed.add_field(name="Read-only SQL", value="ready" if self.bot.db.ro_pool else "not configured")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="maintenance", description="Pause Oracle's chatting (moderation keeps running)")
    async def maintenance(self, interaction: discord.Interaction, enabled: bool) -> None:
        self.bot.maintenance = enabled
        await self.bot.db.set_setting("maintenance", enabled)
        log.info("maintenance set to %s by %s", enabled, interaction.user.id)
        await interaction.response.send_message(f"Maintenance **{'on' if enabled else 'off'}**.", ephemeral=True)

    @app_commands.command(name="reload", description="Reload a module without restarting")
    async def reload(self, interaction: discord.Interaction,
                     module: Literal["cogs.admin", "cogs.dev", "cogs.chat", "cogs.moderation", "cogs.casework",
                                     "cogs.knowledge", "cogs.images", "cogs.fun"],
                     resync: bool = False) -> None:
        await interaction.response.defer(ephemeral=True)
        await self.bot.reload_extension(module)
        text = f"Reloaded `{module}`."
        if resync:
            text += f" Synced {await self.bot.sync_commands()} commands."
        log.info("reloaded %s", module)
        await interaction.followup.send(text, ephemeral=True)

    @app_commands.command(name="logs", description="Show the last log lines")
    async def logs(self, interaction: discord.Interaction, lines: app_commands.Range[int, 1, 60] = 20) -> None:
        path = self.bot.cfg.log_dir / LOG_FILE_NAME
        if not path.exists():
            await interaction.response.send_message("No log file yet.", ephemeral=True)
            return
        with path.open(encoding="utf-8", errors="replace") as fh:
            tail = "".join(deque(fh, maxlen=lines))
        await interaction.response.send_message(_block(tail[-MAX_REPLY:]), ephemeral=True)

    @app_commands.command(name="sql", description="Run a read-only SQL query")
    async def sql(self, interaction: discord.Interaction, query: str) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            rows = await self.bot.db.readonly_query(query)
        except Exception as exc:
            await interaction.followup.send(_block(f"{exc.__class__.__name__}: {exc}"), ephemeral=True)
            return
        shown = rows[:25]
        text = _format_rows(shown)
        if len(rows) > len(shown):
            text += f"\n… {len(rows) - len(shown)} more rows"
        await interaction.followup.send(_block(text), ephemeral=True)

    @app_commands.command(name="scan", description="Show how moderation would score a message (nothing is stored)")
    @app_commands.describe(text="The message to test", directed="Treat it as aimed at someone (reply/mention)")
    async def scan(self, interaction: discord.Interaction, text: str, directed: bool = True) -> None:
        mod = self.bot.get_cog("Moderation")
        if mod is None or mod.lexicon is None:
            await interaction.response.send_message("Moderation isn't loaded.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        risk = await mod.evaluate(text, directed=directed)
        words = mod.lexicon.scan(text)
        p = risk.pattern
        lines = [
            f"score     {risk.score:.2f}  ({risk.level}){'  HARD LINE' if risk.hard_line else ''}",
            f"category  {risk.category or '-'}  severity {risk.severity}",
            f"directed  {risk.directed}",
            f"words     " + (", ".join(f"{h.tier}" for h in words) or "-"),
            f"closest   " + (f"{p.category} sev{p.severity} sim {p.similarity:.3f}" if p else "-"),
            "reasons   " + ("; ".join(risk.reasons) or "-"),
        ]
        await interaction.followup.send(_block("\n".join(lines)), ephemeral=True)

    @app_commands.command(name="say", description="Speak as Oracle")
    async def say(self, interaction: discord.Interaction, channel: discord.TextChannel, text: str) -> None:
        await channel.send(text, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False))
        await interaction.response.send_message(f"Sent in {channel.mention}.", ephemeral=True)

    @app_commands.command(name="hold", description="Put a case on (or off) legal hold: never purged")
    async def hold(self, interaction: discord.Interaction, case_id: int, enabled: bool) -> None:
        status = await self.bot.db.pool.execute(
            "UPDATE cases SET legal_hold = $2 WHERE case_id = $1", case_id, enabled)
        if status.endswith(" 0"):
            await interaction.response.send_message(f"No case #{case_id}.", ephemeral=True)
            return
        await self.bot.db.pool.execute(
            "INSERT INTO case_events (case_id, actor_id, action, detail) VALUES ($1, $2, 'legal_hold', $3)",
            case_id, interaction.user.id, {"enabled": enabled})
        await interaction.response.send_message(
            f"Case #{case_id} legal hold **{'on' if enabled else 'off'}**.", ephemeral=True)

    @app_commands.command(name="restart", description="Restart the bot (needs run.ps1)")
    async def restart(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("Restarting…", ephemeral=True)
        log.info("restart requested by %s", interaction.user.id)
        self.bot.exit_code = 3
        await self.bot.close()

    @app_commands.command(name="shutdown", description="Stop the bot")
    async def shutdown(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("Shutting down.", ephemeral=True)
        log.info("shutdown requested by %s", interaction.user.id)
        self.bot.exit_code = 0
        await self.bot.close()

    # --------------------------------------------------------- retention

    async def _policy(self) -> dict:
        return retention.merge_policy(await self.bot.db.get_setting("retention"))

    @retention_group.command(name="show", description="Show the retention policy")
    async def retention_show(self, interaction: discord.Interaction) -> None:
        policy = await self._policy()
        lines = []
        for key in retention.policy_keys(policy):
            if "." in key:
                a, b = key.split(".", 1)
                lines.append(f"{key:<38} {policy[a][b]} days")
            else:
                lines.append(f"{key:<38} {policy[key]} days")
        lines.append("flagged_content (ban)                  until lifted + ban_grace_days")
        await interaction.response.send_message(_block("\n".join(lines)), ephemeral=True)

    @retention_group.command(name="set", description="Change one retention value (days)")
    async def retention_set(self, interaction: discord.Interaction, key: str,
                            days: app_commands.Range[int, 1, 3650]) -> None:
        try:
            policy = retention.set_policy_value(await self._policy(), key, days)
        except KeyError:
            await interaction.response.send_message(f"Unknown key `{key}`.", ephemeral=True)
            return
        await self.bot.db.set_setting("retention", policy)
        log.info("retention %s set to %s by %s", key, days, interaction.user.id)
        await interaction.response.send_message(
            f"`{key}` = {days} days. Applies to rows written from now on and to the next purge "
            f"(existing purge dates are not rewritten).", ephemeral=True)

    @retention_set.autocomplete("key")
    async def _retention_key_autocomplete(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=k, value=k)
                for k in retention.policy_keys() if current.lower() in k.lower()][:25]

    @retention_group.command(name="run", description="Run the purge now (dry run by default)")
    async def retention_run(self, interaction: discord.Interaction, dry_run: bool = True) -> None:
        await interaction.response.defer(ephemeral=True)
        counts = await retention.run_purge(self.bot.db.pool, await self._policy(), dry_run=dry_run)
        title = "Dry run: would delete" if dry_run else "Purged"
        body = "\n".join(f"{k:<18} {v}" for k, v in counts.items())
        await interaction.followup.send(f"**{title}**\n{_block(body)}", ephemeral=True)

    # -------------------------------------------------------------- users

    @user_group.command(name="inspect", description="Everything Oracle stores about a user")
    async def user_inspect(self, interaction: discord.Interaction, user: discord.User) -> None:
        pool = self.bot.db.pool
        uid = user.id
        profile = await pool.fetchrow("SELECT * FROM users WHERE user_id = $1", uid)
        rapport = await pool.fetchrow("SELECT * FROM user_rapport WHERE user_id = $1", uid)
        offenses = await pool.fetch(
            "SELECT severity, category, action, ban_active, created_at FROM offenses "
            "WHERE user_id = $1 ORDER BY created_at DESC", uid)
        totals = await pool.fetchrow("SELECT * FROM user_offense_totals WHERE user_id = $1", uid)
        rels = await pool.fetch(
            "SELECT CASE WHEN user_low = $1 THEN user_high ELSE user_low END AS other, affinity, conflict "
            "FROM relationships WHERE user_low = $1 OR user_high = $1 ORDER BY affinity DESC LIMIT 5", uid)
        trust = await pool.fetchrow("SELECT * FROM reporter_trust WHERE user_id = $1", uid)

        decay_cfg = await self.bot.db.get_setting("decay", decay.DEFAULT_DECAY)
        score = decay.active_score([(o["severity"], o["created_at"]) for o in offenses],
                                   datetime.now(timezone.utc), decay_cfg)

        embed = discord.Embed(title=f"{user} ({uid})", color=discord.Color.dark_purple())
        if profile:
            embed.add_field(name="Seen", value=f"first <t:{int(profile['first_seen'].timestamp())}:d>, "
                                               f"last <t:{int(profile['last_seen'].timestamp())}:R>", inline=False)
            notes = self.bot.crypto.decrypt(profile["notes_enc"])
            if notes:
                embed.add_field(name="Notes (decrypted)", value=notes[:1000], inline=False)
        else:
            embed.description = "No profile row."
        if rapport:
            embed.add_field(name="Rapport", value=f"{rapport['score']:.2f} · roast opt-out {rapport['roast_opt_out']} "
                                                  f"· banter opt-out {rapport['banter_opt_out']}", inline=False)
        embed.add_field(name="Active offense score", value=f"{score:.2f}")
        if totals:
            embed.add_field(name="Lifetime (folded)",
                            value=f"{totals['minor']} minor / {totals['moderate']} mod / {totals['severe']} severe")
        if offenses:
            lines = [f"<t:{int(o['created_at'].timestamp())}:d> sev{o['severity']} {o['category']} → {o['action']}"
                     + (" (ban active)" if o["ban_active"] else "") for o in offenses[:8]]
            embed.add_field(name=f"Offenses ({len(offenses)})", value="\n".join(lines), inline=False)
        if rels:
            embed.add_field(name="Top relationships",
                            value="\n".join(f"<@{r['other']}> aff {r['affinity']:.2f} / conf {r['conflict']:.2f}"
                                            for r in rels), inline=False)
        if trust:
            embed.add_field(name="Reports", value=f"filed {trust['reports_filed']}, upheld {trust['reports_upheld']}, "
                                                  f"rejected {trust['reports_rejected']}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @user_group.command(name="purge", description="Delete a user's data (keeps an active ban's record)")
    async def user_purge(self, interaction: discord.Interaction, user: discord.User) -> None:
        view = ConfirmPurge(self.bot, user.id, interaction.user.id)
        await interaction.response.send_message(
            f"Delete everything Oracle stores about **{user}**? This can't be undone. "
            f"An active ban's record and evidence are kept.", view=view, ephemeral=True)


class ConfirmPurge(discord.ui.View):
    def __init__(self, bot, target_id: int, requester_id: int) -> None:
        super().__init__(timeout=60)
        self.bot, self.target_id, self.requester_id = bot, target_id, requester_id

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Not your button.", ephemeral=True)
            return
        counts = await purge_user(self.bot.db.pool, self.target_id)
        log.info("user %s purged by %s: %s", self.target_id, interaction.user.id, counts)
        self.stop()
        body = "\n".join(f"{k:<18} {v}" for k, v in counts.items())
        await interaction.response.edit_message(content=f"Purged.\n{_block(body)}", view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", view=None)


async def purge_user(pool, uid: int) -> dict[str, int]:
    """Delete a user's data, except records tied to an active ban."""

    def n(status: str) -> int:
        return int(status.rsplit(" ", 1)[-1])

    counts: dict[str, int] = {}
    async with pool.acquire() as conn:
        async with conn.transaction():
            counts["rapport"] = n(await conn.execute("DELETE FROM user_rapport WHERE user_id = $1", uid))
            counts["relationships"] = n(await conn.execute(
                "DELETE FROM relationships WHERE user_low = $1 OR user_high = $1", uid))
            counts["reporter_trust"] = n(await conn.execute("DELETE FROM reporter_trust WHERE user_id = $1", uid))
            counts["special"] = n(await conn.execute("DELETE FROM special_users WHERE user_id = $1", uid))
            counts["memories"] = n(await conn.execute("DELETE FROM memories WHERE user_id = $1", uid))
            counts["flagged_content"] = n(await conn.execute(
                """
                DELETE FROM flagged_content fc USING cases c
                WHERE fc.case_id = c.case_id AND c.author_id = $1
                  AND NOT (fc.outcome_tier = 'ban' AND fc.purge_after IS NULL)
                """, uid))
            counts["offenses"] = n(await conn.execute(
                "DELETE FROM offenses WHERE user_id = $1 AND NOT ban_active", uid))
            counts["offense_totals"] = n(await conn.execute("DELETE FROM user_offense_totals WHERE user_id = $1", uid))
            await conn.execute("UPDATE cases SET reporter_id = NULL WHERE reporter_id = $1", uid)
            await conn.execute("UPDATE cases SET victim_id = NULL WHERE victim_id = $1", uid)
            ban_active = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM offenses WHERE user_id = $1 AND ban_active)", uid)
            if ban_active:
                await conn.execute("UPDATE users SET notes_enc = NULL WHERE user_id = $1", uid)
                counts["profile"] = 0
            else:
                counts["profile"] = n(await conn.execute("DELETE FROM users WHERE user_id = $1", uid))
    return counts


async def setup(bot) -> None:
    await bot.add_cog(Dev(bot))
