"""/config: role levels, per-channel profiles, stewards, review channel."""
from __future__ import annotations

from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.permissions import ROLE_LEVEL_NAMES, Level, require_level

# Whitelisted channel_profiles columns settable via /config channel set.
CHANNEL_COLUMNS = ("auto_mode", "strictness", "banter_tolerance", "oracle_chat", "oracle_troll",
                   "report_channel_id", "report_role_id")
CHANNEL_UPDATES = {
    "auto_mode": "UPDATE channel_profiles SET auto_mode = $2 WHERE channel_id = $1",
    "strictness": "UPDATE channel_profiles SET strictness = $2 WHERE channel_id = $1",
    "banter_tolerance": "UPDATE channel_profiles SET banter_tolerance = $2 WHERE channel_id = $1",
    "oracle_chat": "UPDATE channel_profiles SET oracle_chat = $2 WHERE channel_id = $1",
    "oracle_troll": "UPDATE channel_profiles SET oracle_troll = $2 WHERE channel_id = $1",
    "report_channel_id": "UPDATE channel_profiles SET report_channel_id = $2 WHERE channel_id = $1",
    "report_role_id": "UPDATE channel_profiles SET report_role_id = $2 WHERE channel_id = $1",
}
CHANNEL_DEFAULTS = {"auto_mode": "auto", "strictness": 2, "banter_tolerance": 2,
                    "oracle_chat": True, "oracle_troll": True,
                    "report_channel_id": None, "report_role_id": None}


class Admin(commands.GroupCog, name="config", description="Configure Oracle"):
    def __init__(self, bot) -> None:
        self.bot = bot
        super().__init__()

    channel = app_commands.Group(name="channel", description="Per-channel behaviour")
    steward = app_commands.Group(name="steward", description="Channel-scoped moderator roles")
    special = app_commands.Group(name="special", description="People Oracle recognises specially")

    # ------------------------------------------------------- special users

    @special.command(name="set", description="Make Oracle recognise someone with a title (and how to treat them)")
    @app_commands.describe(title="Short label Oracle sees, e.g. 'art lead'",
                           note="Optional guidance, e.g. 'hype their art, roast their music taste'")
    @require_level(Level.OWNER)
    async def special_set(self, interaction: discord.Interaction, user: discord.Member,
                          title: app_commands.Range[str, 1, 40],
                          note: Optional[app_commands.Range[str, 1, 300]] = None) -> None:
        title = title.replace("(", "").replace(")", "").strip()
        await self.bot.db.pool.execute(
            """
            INSERT INTO special_users (user_id, title, note, set_by) VALUES ($1, $2, $3, $4)
            ON CONFLICT (user_id) DO UPDATE SET title = EXCLUDED.title, note = EXCLUDED.note,
                set_by = EXCLUDED.set_by, created_at = now()
            """,
            user.id, title, note, interaction.user.id)
        await self.bot.refresh_special_users()
        await interaction.response.send_message(f"Oracle now recognises {user.mention} as **{title}**.",
                                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @special.command(name="remove", description="Stop recognising someone specially")
    @require_level(Level.OWNER)
    async def special_remove(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self.bot.db.pool.execute("DELETE FROM special_users WHERE user_id = $1", user.id)
        await self.bot.refresh_special_users()
        await interaction.response.send_message(f"{user.mention} is no longer special. ouch.", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    @special.command(name="list", description="Everyone Oracle recognises")
    @require_level(Level.MODERATOR)
    async def special_list(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        lines = []
        if guild:
            lines.append(f"<@{guild.owner_id}>: server owner (automatic)")
        lines += [f"<@{uid}>: developer (automatic)" for uid in self.bot.cfg.developer_ids]
        lines += [f"<@{uid}>: **{s['title']}**" + (f" · _{s['note']}_" if s["note"] else "")
                  for uid, s in self.bot.special_users.items()]
        await interaction.response.send_message("\n".join(lines) or "nobody", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------- roles

    @app_commands.command(name="role", description="Bind a Discord role to an Oracle permission level")
    @app_commands.describe(role="The Discord role", level="Oracle level, or 'none' to remove")
    @require_level(Level.ADMIN)
    async def role(self, interaction: discord.Interaction, role: discord.Role,
                   level: Literal["helper", "moderator", "admin", "none"]) -> None:
        mine = self.bot.perms.level_of(interaction.user, interaction.channel_id)
        if level == "none":
            current = self.bot.perms.role_levels.get(role.id, 0)
            if current >= mine:
                await interaction.response.send_message("You can't change a role at or above your level.",
                                                        ephemeral=True)
                return
            await self.bot.db.pool.execute("DELETE FROM role_levels WHERE role_id = $1", role.id)
            text = f"{role.mention} no longer has an Oracle level."
        else:
            target = ROLE_LEVEL_NAMES[level]
            if target >= mine:
                await interaction.response.send_message("You can only assign levels below your own.",
                                                        ephemeral=True)
                return
            await self.bot.db.pool.execute(
                "INSERT INTO role_levels (role_id, level) VALUES ($1, $2) "
                "ON CONFLICT (role_id) DO UPDATE SET level = EXCLUDED.level",
                role.id, int(target),
            )
            text = f"{role.mention} is now **{level}**."
        await self.bot.perms.refresh()
        await interaction.response.send_message(text, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="review-channel", description="Default channel where cases are posted")
    @require_level(Level.ADMIN)
    async def review_channel(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        await self.bot.db.set_setting("review_channel_id", channel.id)
        await interaction.response.send_message(f"Cases will go to {channel.mention}.", ephemeral=True)

    @app_commands.command(name="show", description="Overview of Oracle's configuration")
    @require_level(Level.MODERATOR)
    async def show(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        names = {int(v): k for k, v in ROLE_LEVEL_NAMES.items()}
        role_lines = [f"{_role(guild, rid)} → {names.get(lvl, lvl)}"
                      for rid, lvl in sorted(self.bot.perms.role_levels.items(), key=lambda kv: -kv[1])]
        steward_lines = [f"<#{cid}>: " + ", ".join(_role(guild, rid) for rid in roles)
                         for cid, roles in self.bot.perms.channel_role_levels.items()]
        review = await self.bot.db.get_setting("review_channel_id")
        embed = discord.Embed(title="Oracle configuration", color=discord.Color.dark_purple())
        embed.add_field(name="Role levels", value="\n".join(role_lines) or "none", inline=False)
        embed.add_field(name="Stewards", value="\n".join(steward_lines) or "none", inline=False)
        embed.add_field(name="Review channel", value=f"<#{review}>" if review else "not set", inline=False)
        embed.add_field(name="Maintenance", value="on" if self.bot.maintenance else "off")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ---------------------------------------------------------- channels

    @channel.command(name="show", description="Show a channel's Oracle profile")
    @require_level(Level.MODERATOR)
    async def channel_show(self, interaction: discord.Interaction,
                           channel: Optional[discord.TextChannel] = None) -> None:
        channel = channel or interaction.channel
        row = await self.bot.db.pool.fetchrow("SELECT * FROM channel_profiles WHERE channel_id = $1", channel.id)
        profile = dict(CHANNEL_DEFAULTS) if row is None else {c: row[c] for c in CHANNEL_COLUMNS}
        lines = []
        for key, value in profile.items():
            if key == "report_channel_id":
                value = f"<#{value}>" if value else "default review channel"
            elif key == "report_role_id":
                value = f"<@&{value}>" if value else "none"
            lines.append(f"**{key}**: {value}")
        if row and row["takeover_until"]:
            lines.append(f"**takeover until**: <t:{int(row['takeover_until'].timestamp())}:R>")
        if row is None:
            lines.append("_(defaults; never configured)_")
        await interaction.response.send_message(f"{channel.mention}\n" + "\n".join(lines), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    @channel.command(name="set", description="Change a channel's Oracle profile (only given options change)")
    @app_commands.describe(
        auto_mode="auto: bot acts · suggest: bot flags only · off: no auto-moderation",
        strictness="1 lenient … 3 strict",
        banter_tolerance="1 low … 3 high",
        oracle_chat="Oracle chats here",
        oracle_troll="Oracle may troll here",
        report_channel="Where this channel's cases go",
        report_role="Role pinged once per new case",
    )
    @require_level(Level.ADMIN)
    async def channel_set(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        auto_mode: Optional[Literal["auto", "suggest", "off"]] = None,
        strictness: Optional[app_commands.Range[int, 1, 3]] = None,
        banter_tolerance: Optional[app_commands.Range[int, 1, 3]] = None,
        oracle_chat: Optional[bool] = None,
        oracle_troll: Optional[bool] = None,
        report_channel: Optional[discord.TextChannel] = None,
        report_role: Optional[discord.Role] = None,
    ) -> None:
        changes = {
            "auto_mode": auto_mode, "strictness": strictness, "banter_tolerance": banter_tolerance,
            "oracle_chat": oracle_chat, "oracle_troll": oracle_troll,
            "report_channel_id": report_channel.id if report_channel else None,
            "report_role_id": report_role.id if report_role else None,
        }
        changes = {k: v for k, v in changes.items() if v is not None}
        if not changes:
            await interaction.response.send_message("Nothing to change.", ephemeral=True)
            return
        async with self.bot.db.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("INSERT INTO channel_profiles (channel_id) VALUES ($1) "
                                   "ON CONFLICT (channel_id) DO NOTHING", channel.id)
                for column, value in changes.items():
                    # Fixed, fully written-out statements: no SQL is ever assembled from names.
                    await conn.execute(CHANNEL_UPDATES[column], channel.id, value)
        summary = ", ".join(f"{k}={v}" for k, v in changes.items())
        await interaction.response.send_message(f"{channel.mention} updated: {summary}", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    @channel.command(name="reset", description="Reset a channel to default behaviour")
    @require_level(Level.ADMIN)
    async def channel_reset(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        await self.bot.db.pool.execute("DELETE FROM channel_profiles WHERE channel_id = $1", channel.id)
        await interaction.response.send_message(f"{channel.mention} reset to defaults.", ephemeral=True)

    # ---------------------------------------------------------- stewards

    @steward.command(name="add", description="Give a role moderator powers in one channel")
    @require_level(Level.ADMIN)
    async def steward_add(self, interaction: discord.Interaction, channel: discord.TextChannel,
                          role: discord.Role) -> None:
        await self.bot.db.pool.execute(
            "INSERT INTO channel_role_levels (channel_id, role_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            channel.id, role.id,
        )
        await self.bot.perms.refresh()
        await interaction.response.send_message(f"{role.mention} is now a steward in {channel.mention}.",
                                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @steward.command(name="remove", description="Remove a channel steward role")
    @require_level(Level.ADMIN)
    async def steward_remove(self, interaction: discord.Interaction, channel: discord.TextChannel,
                             role: discord.Role) -> None:
        await self.bot.db.pool.execute(
            "DELETE FROM channel_role_levels WHERE channel_id = $1 AND role_id = $2", channel.id, role.id)
        await self.bot.perms.refresh()
        await interaction.response.send_message(f"{role.mention} is no longer a steward in {channel.mention}.",
                                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


def _role(guild: discord.Guild | None, role_id: int) -> str:
    role = guild.get_role(role_id) if guild else None
    return role.mention if role else f"(deleted role {role_id})"


async def setup(bot) -> None:
    await bot.add_cog(Admin(bot))
