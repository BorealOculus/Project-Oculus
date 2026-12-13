"""Image library: /img. Storage is manual: references until a moderator runs /img store."""
from __future__ import annotations

import io
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from core import defaults
from core.images import IMAGE_DIR, ImageError, clean_name, clean_tags, sniff, validate, write_file
from core.permissions import Level, require_level

log = logging.getLogger(__name__)
_LINK = re.compile(r"discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)")


class Images(commands.GroupCog, name="img", description="Image library"):
    def __init__(self, bot) -> None:
        self.bot = bot
        self.cfg = defaults.IMAGES
        self.catalog: list[tuple[str, list[str]]] = []
        self._cooldowns: dict[int, datetime] = {}
        super().__init__()

    async def cog_load(self) -> None:
        self.cfg = defaults.merged(defaults.IMAGES, await self.bot.db.get_setting("images"))
        await self.reload()

    async def reload(self) -> None:
        rows = await self.bot.db.pool.fetch(
            "SELECT name, tags FROM images WHERE NOT broken ORDER BY hits DESC, name LIMIT $1",
            self.cfg["chat_list_limit"])
        self.catalog = [(r["name"], list(r["tags"])) for r in rows]

    # ============================================================ helpers

    @property
    def max_bytes(self) -> int:
        return int(self.cfg["max_file_mb"] * 1_048_576)

    async def _message_image(self, channel_id: int, message_id: int) -> tuple[bytes, str, str]:
        """Download the first image attachment of a message: (data, content_type, ext)."""
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            raise ImageError("I can't see that channel.")
        try:
            msg = await channel.fetch_message(message_id)
        except discord.NotFound:
            raise ImageError("That message no longer exists.") from None
        for att in msg.attachments:
            if att.size > self.max_bytes:
                continue
            data = await att.read()
            try:
                content_type, ext = sniff(data)
            except ImageError:
                continue
            return data, content_type, ext
        raise ImageError("That message has no image attachment I can use.")

    async def get_file(self, name: str, *, count_use: bool = True) -> discord.File | None:
        """The image as an uploadable file, wherever it lives. None if missing/broken."""
        row = await self.bot.db.pool.fetchrow("SELECT * FROM images WHERE name = $1", name)
        if row is None or row["broken"]:
            return None
        data, ext = None, None
        if row["kind"] == "stored" and row["file_path"] and Path(row["file_path"]).exists():
            data = Path(row["file_path"]).read_bytes()
            ext = Path(row["file_path"]).suffix.lstrip(".")
        elif row["channel_id"] and row["message_id"]:
            try:
                data, _ctype, ext = await self._message_image(row["channel_id"], row["message_id"])
            except ImageError as exc:
                log.warning("image %s unavailable: %s", name, exc)
                if "no longer exists" in str(exc) or "no image" in str(exc):
                    await self.bot.db.pool.execute("UPDATE images SET broken = true WHERE image_id = $1",
                                                   row["image_id"])
                    await self.reload()
                return None
        if data is None:
            return None
        if count_use:
            await self.bot.db.pool.execute(
                "UPDATE images SET hits = hits + 1, last_used_at = now() WHERE image_id = $1", row["image_id"])
        return discord.File(io.BytesIO(data), filename=f"{name}.{ext}")

    def catalog_text(self) -> str:
        return "\n".join(f"- {n}" + (f" ({', '.join(t)})" if t else "") for n, t in self.catalog)

    async def _name_autocomplete(self, interaction: discord.Interaction, current: str):
        rows = await self.bot.db.pool.fetch(
            "SELECT name FROM images WHERE name ILIKE $1 ORDER BY hits DESC LIMIT 25", f"%{current}%")
        return [app_commands.Choice(name=r["name"], value=r["name"]) for r in rows]

    async def _stored_bytes(self) -> int:
        return int(await self.bot.db.pool.fetchval(
            "SELECT coalesce(sum(size_bytes), 0) FROM images WHERE kind = 'stored'"))

    # =========================================================== commands

    @app_commands.command(name="add", description="Upload an image and store it")
    @app_commands.describe(name="Short name, e.g. 'rules-banner'", image="The image file", tags="Words, e.g. 'laugh, gg'")
    @require_level(Level.MODERATOR)
    async def add(self, interaction: discord.Interaction, name: str, image: discord.Attachment,
                  tags: Optional[str] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            name = clean_name(name)
            if image.size > self.max_bytes:
                raise ImageError(f"Too big (max {self.cfg['max_file_mb']} MB).")
            data = await image.read()
            content_type, ext = validate(data, self.max_bytes)
            if await self._stored_bytes() + len(data) > self.cfg["storage_cap_mb"] * 1_048_576:
                raise ImageError(f"Storage is full ({self.cfg['storage_cap_mb']} MB). Unstore something first, "
                                 f"or add it as a reference with /img ref.")
        except ImageError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        pool = self.bot.db.pool
        if await pool.fetchval("SELECT EXISTS (SELECT 1 FROM images WHERE name = $1)", name):
            await interaction.followup.send(f"`{name}` already exists.", ephemeral=True)
            return
        async with pool.acquire() as conn:
            async with conn.transaction():
                image_id = await conn.fetchval(
                    "INSERT INTO images (name, tags, kind, file_path, size_bytes, content_type, created_by) "
                    "VALUES ($1, $2, 'stored', 'pending', $3, $4, $5) RETURNING image_id",
                    name, clean_tags(tags), len(data), content_type, interaction.user.id)
                path = write_file(image_id, data, ext)
                await conn.execute("UPDATE images SET file_path = $2 WHERE image_id = $1", image_id, str(path))
        await self.reload()
        await interaction.followup.send(f"Stored `{name}` ({len(data) / 1024:.0f} KB).", ephemeral=True)

    @app_commands.command(name="ref", description="Add an image by referencing a message (nothing downloaded)")
    @app_commands.describe(message_link="Right-click the message > Copy Message Link")
    @require_level(Level.MODERATOR)
    async def ref(self, interaction: discord.Interaction, name: str, message_link: str,
                  tags: Optional[str] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        m = _LINK.search(message_link)
        try:
            name = clean_name(name)
            if not m or int(m.group(1)) != self.bot.cfg.guild_id:
                raise ImageError("That isn't a message link from this server.")
            if not _can_read(interaction.user, self.bot.get_channel(int(m.group(2)))):
                raise ImageError("You can't see that channel yourself, so I won't take images from it.")
            _data, content_type, _ext = await self._message_image(int(m.group(2)), int(m.group(3)))
        except ImageError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        if await self.bot.db.pool.fetchval("SELECT EXISTS (SELECT 1 FROM images WHERE name = $1)", name):
            await interaction.followup.send(f"`{name}` already exists.", ephemeral=True)
            return
        await self.bot.db.pool.execute(
            "INSERT INTO images (name, tags, kind, channel_id, message_id, content_type, created_by) "
            "VALUES ($1, $2, 'reference', $3, $4, $5, $6)",
            name, clean_tags(tags), int(m.group(2)), int(m.group(3)), content_type, interaction.user.id)
        await self.reload()
        await interaction.followup.send(f"Added `{name}` as a reference. `/img store {name}` keeps a copy.",
                                        ephemeral=True)

    @app_commands.command(name="store", description="Download a referenced image and keep the file")
    @require_level(Level.MODERATOR)
    async def store(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer(ephemeral=True)
        row = await self.bot.db.pool.fetchrow("SELECT * FROM images WHERE name = $1", name)
        if row is None or row["kind"] != "reference":
            await interaction.followup.send("That's not a referenced image (maybe it's already stored).",
                                            ephemeral=True)
            return
        try:
            data, content_type, ext = await self._message_image(row["channel_id"], row["message_id"])
            if await self._stored_bytes() + len(data) > self.cfg["storage_cap_mb"] * 1_048_576:
                raise ImageError(f"Storage is full ({self.cfg['storage_cap_mb']} MB). Unstore something first.")
        except ImageError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        path = write_file(row["image_id"], data, ext)
        await self.bot.db.pool.execute(
            "UPDATE images SET kind = 'stored', file_path = $2, size_bytes = $3, content_type = $4, broken = false "
            "WHERE image_id = $1", row["image_id"], str(path), len(data), content_type)
        await interaction.followup.send(f"Stored `{name}` ({len(data) / 1024:.0f} KB).", ephemeral=True)

    @app_commands.command(name="unstore", description="Delete the stored file and go back to the original message")
    @require_level(Level.MODERATOR)
    async def unstore(self, interaction: discord.Interaction, name: str) -> None:
        row = await self.bot.db.pool.fetchrow("SELECT * FROM images WHERE name = $1", name)
        if row is None or row["kind"] != "stored":
            await interaction.response.send_message("That image isn't stored.", ephemeral=True)
            return
        if not (row["channel_id"] and row["message_id"]):
            await interaction.response.send_message(
                "It was uploaded directly, so there's no original message to fall back to. Use /img remove "
                "if you want it gone.", ephemeral=True)
            return
        _delete_file(row["file_path"])
        await self.bot.db.pool.execute(
            "UPDATE images SET kind = 'reference', file_path = NULL, size_bytes = NULL WHERE image_id = $1",
            row["image_id"])
        await interaction.response.send_message(f"`{name}` is a reference again; the file is deleted.", ephemeral=True)

    @app_commands.command(name="show", description="Post an image from the library")
    async def show(self, interaction: discord.Interaction, name: str) -> None:
        now = datetime.now(timezone.utc)
        is_staff = self.bot.perms.level_of(interaction.user, interaction.channel_id) >= Level.HELPER
        last = self._cooldowns.get(interaction.user.id)
        if not is_staff and last and now - last < timedelta(seconds=self.cfg["show_cooldown_seconds"]):
            wait = self.cfg["show_cooldown_seconds"] - int((now - last).total_seconds())
            await interaction.response.send_message(f"easy there. try again in {wait}s.", ephemeral=True)
            return
        await interaction.response.defer()
        file = await self.get_file(name)
        if file is None:
            await interaction.followup.send(f"`{name}` isn't available.", ephemeral=True)
            return
        self._cooldowns[interaction.user.id] = now
        await interaction.followup.send(file=file)

    @app_commands.command(name="list", description="Everything in the image library")
    async def list_images(self, interaction: discord.Interaction) -> None:
        rows = await self.bot.db.pool.fetch(
            "SELECT name, kind, tags, hits, broken, size_bytes FROM images ORDER BY kind DESC, name")
        if not rows:
            await interaction.response.send_message("The library is empty.", ephemeral=True)
            return
        lines = []
        for r in rows:
            icon = "⚠️" if r["broken"] else "💾" if r["kind"] == "stored" else "🔗"
            tags = f" · {', '.join(r['tags'])}" if r["tags"] else ""
            lines.append(f"{icon} `{r['name']}`{tags} ({r['hits']} uses)")
        used = await self._stored_bytes() / 1_048_576
        embed = discord.Embed(title="Image library", description="\n".join(lines)[:4000],
                              color=discord.Color.dark_purple())
        embed.set_footer(text=f"💾 stored ({used:.1f}/{self.cfg['storage_cap_mb']} MB) · 🔗 reference · "
                              f"⚠️ original message gone")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="remove", description="Remove an image from the library")
    @require_level(Level.MODERATOR)
    async def remove(self, interaction: discord.Interaction, name: str) -> None:
        row = await self.bot.db.pool.fetchrow("DELETE FROM images WHERE name = $1 RETURNING file_path", name)
        if row is None:
            await interaction.response.send_message(f"No image called `{name}`.", ephemeral=True)
            return
        _delete_file(row["file_path"])
        await self.reload()
        await interaction.response.send_message(f"Removed `{name}`.", ephemeral=True)

    @store.autocomplete("name")
    @unstore.autocomplete("name")
    @show.autocomplete("name")
    @remove.autocomplete("name")
    async def _names(self, interaction: discord.Interaction, current: str):
        return await self._name_autocomplete(interaction, current)


def _can_read(member, channel) -> bool:
    """The invoking member must be able to read the source channel (no laundering private channels)."""
    if channel is None or not hasattr(channel, "permissions_for"):
        return False
    perms = channel.permissions_for(member)
    return perms.view_channel and perms.read_message_history


def _delete_file(path: str | None) -> None:
    if not path or path == "pending":
        return
    p = Path(path)
    try:
        if p.resolve().parent == IMAGE_DIR.resolve() and p.exists():
            p.unlink()
    except OSError:
        log.warning("could not delete %s", path)


async def setup(bot) -> None:
    await bot.add_cog(Images(bot))
