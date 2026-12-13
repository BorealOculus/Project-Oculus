"""Moderation, Stage 3c: the human side.

- Case cards in the review channel with buttons that survive restarts
- Reporting: right-click a message > Apps > "Report to mods", and /report
- /mod takeover / release / case

Reports never store the reported message (it can be anything); the card links to it.
Content Oracle treats as out of scope (minors) is never stored and gets a hands-off card.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from core import cases, defaults, prompt, retention
from core.ladder import NO_STORE
from core.patterns import load_seeds
from core.permissions import Level, require_level
from core.reports import ReportLimiter, low_trust

log = logging.getLogger(__name__)

NO_PINGS = discord.AllowedMentions.none()
PATTERN_CATEGORIES = {s["category"] for s in load_seeds()}

# action -> (label, style, row, emoji)
BUTTONS = {
    "claim": ("Claim", discord.ButtonStyle.secondary, 0, "✋"),
    "dismiss": ("Dismiss", discord.ButtonStyle.secondary, 0, None),
    "banter": ("Mark as banter", discord.ButtonStyle.secondary, 0, "😂"),
    "escalate": ("Escalate", discord.ButtonStyle.secondary, 0, "📣"),
    "warn": ("Warn", discord.ButtonStyle.primary, 1, None),
    "t10": ("Timeout 10m", discord.ButtonStyle.primary, 1, None),
    "t60": ("Timeout 1h", discord.ButtonStyle.primary, 1, None),
    "t1440": ("Timeout 1d", discord.ButtonStyle.primary, 1, None),
    "delete": ("Delete message", discord.ButtonStyle.secondary, 1, "🗑️"),
    "example": ("Add as example", discord.ButtonStyle.secondary, 2, "🧠"),
    "ban": ("Ban", discord.ButtonStyle.danger, 2, "🔨"),
    "reopen": ("Reopen", discord.ButtonStyle.secondary, 0, "↩️"),
}
TIMEOUTS = {"t10": 10, "t60": 60, "t1440": 1440}
NEEDS_MODERATOR = {"ban"}


class CaseButton(discord.ui.DynamicItem[discord.ui.Button], template=r"case:(?P<action>[a-z0-9]+):(?P<cid>\d+)"):
    def __init__(self, action: str, case_id: int) -> None:
        label, style, row, emoji = BUTTONS[action]
        super().__init__(discord.ui.Button(label=label, style=style, row=row, emoji=emoji,
                                           custom_id=f"case:{action}:{case_id}"))
        self.action, self.case_id = action, case_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Casework")
        if cog is None:
            await interaction.response.send_message("Casework isn't loaded.", ephemeral=True)
            return
        await cog.handle(interaction, self.action, self.case_id)


def _ago(ts: datetime) -> str:
    return f"<t:{int(ts.timestamp())}:R>"


class Casework(commands.Cog):
    mod = app_commands.Group(name="mod", description="Moderator tools")

    def __init__(self, bot) -> None:
        self.bot = bot
        self.cfg_reports = defaults.REPORTS
        self.limiter = ReportLimiter(defaults.REPORTS["per_hour"])
        self.report_menu = app_commands.ContextMenu(name="Report to mods", callback=self.report_message_menu)
        self._task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        self.cfg_reports = defaults.merged(defaults.REPORTS, await self.bot.db.get_setting("reports"))
        self.limiter = ReportLimiter(self.cfg_reports["per_hour"])
        self.bot.add_dynamic_items(CaseButton)
        self.bot.tree.add_command(self.report_menu)
        self._task = asyncio.create_task(self._takeover_expiry_loop())

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(CaseButton)
        self.bot.tree.remove_command(self.report_menu.name, type=self.report_menu.type)
        if self._task:
            self._task.cancel()

    # ================================================================ cards

    async def _case(self, case_id: int):
        return await self.bot.db.pool.fetchrow("SELECT * FROM cases WHERE case_id = $1", case_id)

    async def _evidence(self, case_id: int):
        return await self.bot.db.pool.fetchrow(
            "SELECT content_enc, rationale_enc, outcome_tier FROM flagged_content WHERE case_id = $1 "
            "ORDER BY content_id LIMIT 1", case_id)

    async def _events(self, case_id: int):
        return await self.bot.db.pool.fetch(
            "SELECT actor_id, action, detail, created_at FROM case_events WHERE case_id = $1 ORDER BY event_id",
            case_id)

    @staticmethod
    def hands_off(case) -> bool:
        v = case["verdict"] or {}
        return v.get("category") == "csam" or v.get("plan_tier") == NO_STORE

    async def render(self, case_id: int) -> tuple[discord.Embed, discord.ui.View]:
        case = await self._case(case_id)
        evidence = await self._evidence(case_id)
        events = await self._events(case_id)
        v = case["verdict"] or {}
        guild = self.bot.get_guild(self.bot.cfg.guild_id)
        hands_off = self.hands_off(case)
        reports = [e for e in events if e["action"] == "reported"]

        category = v.get("category") or ("report" if case["source"] == "report" else "unknown")
        if hands_off:
            title = f"Case #{case_id}: needs a human"
        elif case["source"] == "report":
            title = f"Case #{case_id}: reported by {len(reports)} {'person' if len(reports) == 1 else 'people'}"
        else:
            title = f"Case #{case_id}: {category.replace('_', ' ')}"
        resolved = case["status"] == "resolved"
        color = (discord.Color.dark_grey() if resolved else discord.Color.red() if case["priority"] >= 3
                 else discord.Color.orange() if case["priority"] == 2 else discord.Color.gold())
        embed = discord.Embed(title=title, color=color, timestamp=case["created_at"])

        embed.add_field(name="User", value=f"<@{case['author_id']}> ({case['author_id']})")
        channel_text = f"<#{case['channel_id']}>"
        if case["message_id"] and guild:
            channel_text += f"\n[jump to message](https://discord.com/channels/{guild.id}/{case['channel_id']}/{case['message_id']})"
        embed.add_field(name="Where", value=channel_text)
        if case["victim_id"]:
            embed.add_field(name="Aimed at", value=f"<@{case['victim_id']}>")

        if hands_off:
            embed.add_field(name="What to do", value=(
                "Oracle doesn't handle this kind of content and stored nothing about it. Review it yourself and "
                "report it with Discord's **Report** option on the message (right-click > Report)."), inline=False)
        else:
            if v.get("severity") is not None and case["source"] == "auto":
                embed.add_field(name="Verdict", value=(
                    f"severity {v.get('severity')} · confidence {float(v.get('confidence', 0)):.2f}"
                    f"{' · banter' if v.get('is_banter') else ''}"), inline=False)
            knowledge = self.bot.get_cog("Knowledge") if hasattr(self.bot, "get_cog") else None
            rule = knowledge.rule(int(v["rule_no"])) if (knowledge and v.get("rule_no")) else None
            if rule:
                embed.add_field(name=f"Rule {rule['rule_no']}", value=rule["body"][:300], inline=False)
            if evidence and evidence["rationale_enc"]:
                embed.add_field(name="Why", value=(self.bot.crypto.decrypt(evidence["rationale_enc"]) or "-")[:1000],
                                inline=False)
            if evidence and evidence["content_enc"]:
                text = self.bot.crypto.decrypt(evidence["content_enc"]) or ""
                embed.add_field(name="Message", value=f">>> {text[:900]}", inline=False)
            for e in reports[-3:]:
                reason = e["detail"].get("reason_enc")
                reason = self.bot.crypto.decrypt(reason.encode()) if reason else "(no reason given)"
                flag = " · ⚠️ low-trust reporter" if e["detail"].get("low_trust") else ""
                embed.add_field(name=f"Report by {e['actor_id']}{flag}", value=reason[:300] or "-", inline=False)

        done = [e for e in events if e["action"].startswith("action_") or e["action"] in ("mod_action", "auto_intervened")]
        if done:
            lines = []
            for e in done[-5:]:
                who = "Oracle" if e["actor_id"] == cases.ORACLE_ACTOR else f"<@{e['actor_id']}>"
                what = e["detail"].get("what") or e["action"].replace("action_", "")
                if e["detail"].get("error"):
                    what += f" ⚠️ failed: {e['detail']['error']}"
                lines.append(f"{who}: {what} {_ago(e['created_at'])}")
            embed.add_field(name="Actions", value="\n".join(lines), inline=False)
        if v.get("plan") and v.get("recommend_ban"):
            embed.add_field(name="Recommendation", value="Consider a ban.", inline=False)

        if resolved:
            embed.add_field(name="Status", value=f"✅ resolved: {case['outcome'] or '-'}", inline=False)
        elif case["claimed_by"]:
            embed.add_field(name="Status", value=f"✋ claimed by <@{case['claimed_by']}>", inline=False)
        else:
            embed.add_field(name="Status", value="🟠 open", inline=False)
        if case["legal_hold"]:
            embed.set_footer(text="legal hold: never purged")

        view = discord.ui.View(timeout=None)
        if resolved:
            actions = ["reopen"]
        elif hands_off:
            actions = ["claim", "dismiss", "t1440", "ban"]
        else:
            actions = ["claim", "dismiss", "escalate", "warn", "t10", "t60", "t1440", "ban"]
            if evidence and evidence["content_enc"]:
                actions.insert(2, "banter")
                actions.append("example")
            if case["message_id"]:
                actions.append("delete")
            if case["claimed_by"]:
                actions.remove("claim")
        for a in actions:
            view.add_item(CaseButton(a, case_id))
        return embed, view

    async def review_channel_for(self, channel_id: int):
        row = await self.bot.db.pool.fetchrow(
            "SELECT report_channel_id, report_role_id FROM channel_profiles WHERE channel_id = $1", channel_id)
        review_id = (row and row["report_channel_id"]) or await self.bot.db.get_setting("review_channel_id")
        guild = self.bot.get_guild(self.bot.cfg.guild_id)
        channel = guild.get_channel(int(review_id)) if (guild and review_id) else None
        return channel, (row["report_role_id"] if row else None)

    async def post_card(self, case_id: int) -> None:
        case = await self._case(case_id)
        review, role_id = await self.review_channel_for(case["channel_id"])
        if review is None:
            log.warning("case %s needs review but no review channel is set (/config review-channel)", case_id)
            return
        embed, view = await self.render(case_id)
        ping_once = defaults.merged(defaults.CASES, await self.bot.db.get_setting("cases"))["ping_once"]
        content = f"<@&{role_id}>" if (role_id and ping_once) else None
        # Only the configured role can be pinged; nothing else in the card ever pings.
        msg = await review.send(content=content, embed=embed, view=view, allowed_mentions=discord.AllowedMentions(
            everyone=False, users=False, roles=[discord.Object(id=role_id)] if content else False))
        async with self.bot.db.pool.acquire() as conn:
            await cases.event(conn, case_id, "card_posted", {"channel_id": review.id, "message_id": msg.id})

    async def refresh_card(self, case_id: int) -> None:
        row = await self.bot.db.pool.fetchrow(
            "SELECT detail FROM case_events WHERE case_id = $1 AND action = 'card_posted' "
            "ORDER BY event_id DESC LIMIT 1", case_id)
        if row is None:
            await self.post_card(case_id)
            return
        channel = self.bot.get_channel(row["detail"]["channel_id"])
        if channel is None:
            return
        try:
            msg = await channel.fetch_message(row["detail"]["message_id"])
            embed, view = await self.render(case_id)
            await msg.edit(embed=embed, view=view)
        except discord.HTTPException:
            await self.post_card(case_id)

    # ============================================================ buttons

    async def handle(self, interaction: discord.Interaction, action: str, case_id: int) -> None:
        case = await self._case(case_id)
        if case is None:
            await interaction.response.send_message(f"Case #{case_id} no longer exists (purged).", ephemeral=True)
            return
        needed = Level.MODERATOR if action in NEEDS_MODERATOR else Level.STEWARD
        if self.bot.perms.level_of(interaction.user, case["channel_id"]) < needed:
            await interaction.response.send_message(f"This needs {needed.name.lower()} access.", ephemeral=True)
            return
        if action == "ban":
            await interaction.response.send_message(
                f"Ban <@{case['author_id']}>? Case #{case_id}.", view=ConfirmBan(self, case_id), ephemeral=True,
                allowed_mentions=NO_PINGS)
            return

        await interaction.response.defer()
        try:
            note = await self.do_action(action, case, interaction.user)
        except Exception:
            log.exception("case %s action %s failed", case_id, action)
            note = "Something went wrong; it's in the logs."
        embed, view = await self.render(case_id)
        await interaction.edit_original_response(embed=embed, view=view)
        if note:
            await interaction.followup.send(note, ephemeral=True, allowed_mentions=NO_PINGS)

    async def do_action(self, action: str, case, actor: discord.abc.User) -> str | None:
        """Returns an optional private note for the moderator."""
        case_id = case["case_id"]
        v = case["verdict"] or {}
        category = v.get("category") or "reported behaviour"
        guild = self.bot.get_guild(self.bot.cfg.guild_id)

        if action == "claim":
            await self.bot.db.pool.execute(
                "UPDATE cases SET status = 'claimed', claimed_by = $2 WHERE case_id = $1 AND status = 'open'",
                case_id, actor.id)
            await self._event(case_id, "claimed", {}, actor.id)
            return None
        if action == "reopen":
            await self.bot.db.pool.execute(
                "UPDATE cases SET status = 'open', claimed_by = NULL, outcome = NULL, resolved_at = NULL "
                "WHERE case_id = $1", case_id)
            await self._event(case_id, "reopened", {}, actor.id)
            return None
        if action == "dismiss":
            await self._resolve(case, actor, "dismissed", tier="false_positive", trust="rejected")
            return None
        if action == "banter":
            await self._add_pattern(case, "allow", 1, actor)
            await self._resolve(case, actor, "banter", tier="false_positive", trust="rejected")
            return "Marked as banter. Similar messages will score lower from now on."
        if action == "example":
            pattern_cat = category if category in PATTERN_CATEGORIES else "harassment"
            await self._add_pattern(case, pattern_cat, max(1, int(v.get("severity") or 2)), actor)
            return f"Added as a '{pattern_cat}' example. Similar messages will be caught more easily."
        if action == "escalate":
            review, _ = await self.review_channel_for(case["channel_id"])
            admin_roles = [rid for rid, lvl in self.bot.perms.role_levels.items() if lvl >= Level.ADMIN]
            if review:
                pings = " ".join(f"<@&{r}>" for r in admin_roles) or "(no admin role configured)"
                await review.send(f"📣 Case #{case_id} escalated by {actor.mention}: {pings}",
                                  allowed_mentions=discord.AllowedMentions(
                                      everyone=False, users=False, roles=[discord.Object(id=r) for r in admin_roles]))
            await self._event(case_id, "escalated", {}, actor.id)
            return None
        if action == "delete":
            channel = guild.get_channel(case["channel_id"]) if guild else None
            try:
                msg = await channel.fetch_message(case["message_id"])
                await msg.delete()
                await self._event(case_id, "mod_action", {"what": "deleted message"}, actor.id)
                return None
            except (discord.HTTPException, AttributeError):
                return "Couldn't delete it (already gone, or missing permission)."

        member = guild.get_member(case["author_id"]) if guild else None
        name = prompt.clean_name(member.display_name) if member else "that user"
        channel = guild.get_channel(case["channel_id"]) if guild else None
        if action == "warn":
            if channel:
                await channel.send(f"⚠️ {name}, a moderator flagged your message ({category.replace('_', ' ')}). "
                                   f"keep it civil.", allowed_mentions=NO_PINGS)
            if member:
                await _dm(member, f"A moderator in **{guild.name}** warned you ({category.replace('_', ' ')}). "
                                  f"Case #{case_id}.")
            await self._offense(case, category, max(1, int(v.get("severity") or 1)), "warn")
            await self._resolve(case, actor, "warned", tier=_tier(v, 1), trust="upheld", what="warned")
            return None
        if action in TIMEOUTS:
            minutes = TIMEOUTS[action]
            if member is None:
                return "They're not in the server anymore."
            try:
                await member.timeout(timedelta(minutes=minutes), reason=f"Case #{case_id} by {actor}")
            except discord.HTTPException:
                await self._event(case_id, "mod_action", {"what": f"timeout {minutes}m",
                                                          "error": "missing permission"}, actor.id)
                return "Discord refused the timeout. Is Oracle's role above theirs?"
            await _dm(member, f"You've been timed out in **{guild.name}** for {minutes} minutes. "
                              f"Reason: {category.replace('_', ' ')}. Case #{case_id}.")
            await self._offense(case, category, max(2, int(v.get("severity") or 2)), "timeout")
            await self._resolve(case, actor, f"timeout {minutes}m", tier=_tier(v, 2), trust="upheld",
                                what=f"timeout {minutes}m")
            return None
        return None

    async def ban(self, case_id: int, actor: discord.abc.User) -> str:
        case = await self._case(case_id)
        guild = self.bot.get_guild(self.bot.cfg.guild_id)
        user = guild.get_member(case["author_id"]) or discord.Object(id=case["author_id"])
        if isinstance(user, discord.Member):
            await _dm(user, f"You've been banned from **{guild.name}**. Case #{case_id}.")
        try:
            await guild.ban(user, reason=f"Case #{case_id} by {actor}", delete_message_seconds=3600)
        except discord.HTTPException:
            return "Discord refused the ban. Is Oracle's role above theirs?"
        v = case["verdict"] or {}
        await self._offense(case, v.get("category") or "reported behaviour", 3, "ban")
        await self._resolve(case, actor, "banned", tier="ban", trust="upheld", what="banned")
        await self.refresh_card(case_id)
        return "Banned."

    # ------------------------------------------------------------ helpers

    async def _event(self, case_id: int, action: str, detail: dict, actor_id: int) -> None:
        async with self.bot.db.pool.acquire() as conn:
            await cases.event(conn, case_id, action, detail, actor_id)

    async def _offense(self, case, category: str, severity: int, action: str) -> None:
        if self.hands_off(case) and action != "ban":
            return  # nothing recorded about out-of-scope content beyond the action itself
        async with self.bot.db.pool.acquire() as conn:
            await cases.record_offense(conn, case_id=case["case_id"], user_id=case["author_id"], category=category,
                                       severity=severity, hard_line=False, action=action)

    async def _resolve(self, case, actor, outcome: str, *, tier: str | None, trust: str | None,
                       what: str | None = None) -> None:
        case_id = case["case_id"]
        pool = self.bot.db.pool
        policy = retention.merge_policy(await self.bot.db.get_setting("retention"))
        now = datetime.now(timezone.utc)
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE cases SET status = 'resolved', resolved_at = now(), outcome = $2, "
                                   "claimed_by = coalesce(claimed_by, $3) WHERE case_id = $1",
                                   case_id, outcome, actor.id)
                if tier:
                    await conn.execute("UPDATE flagged_content SET outcome_tier = $2, purge_after = $3 "
                                       "WHERE case_id = $1", case_id, tier,
                                       retention.content_purge_after(tier, now, policy))
                await cases.event(conn, case_id, "mod_action" if what else "resolved",
                                  {"what": what or outcome}, actor.id)
                already = await conn.fetchval("SELECT EXISTS (SELECT 1 FROM case_events WHERE case_id = $1 "
                                              "AND action = 'trust_counted')", case_id)
                if trust and case["source"] == "report" and not already:
                    statement = ("UPDATE reporter_trust SET reports_upheld = reports_upheld + 1 WHERE user_id = $1"
                                 if trust == "upheld" else
                                 "UPDATE reporter_trust SET reports_rejected = reports_rejected + 1 WHERE user_id = $1")
                    reporters = [r["actor_id"] for r in await conn.fetch(
                        "SELECT DISTINCT actor_id FROM case_events WHERE case_id = $1 AND action = 'reported'",
                        case_id)]
                    for rid in reporters:
                        await conn.execute(statement, rid)
                    await cases.event(conn, case_id, "trust_counted", {"result": trust}, actor.id)

    async def _add_pattern(self, case, category: str, severity: int, actor) -> None:
        evidence = await self._evidence(case["case_id"])
        if not evidence or not evidence["content_enc"]:
            return
        text = self.bot.crypto.decrypt(evidence["content_enc"])[:500]
        vector = await self.bot.embedder.embed_one(text)
        await self.bot.db.pool.execute(
            "INSERT INTO flag_patterns (category, severity, hard_line, example, embedding, created_by) "
            "VALUES ($1, $2, false, $3, $4, $5)", category, severity, text, vector, actor.id)
        await self._event(case["case_id"], "pattern_added", {"category": category}, actor.id)
        mod = self.bot.get_cog("Moderation")
        if mod:
            await mod.load_patterns()

    # ============================================================ reports

    async def report_message_menu(self, interaction: discord.Interaction, message: discord.Message) -> None:
        await interaction.response.send_modal(ReportModal(self, message.author, message))

    @app_commands.command(name="report", description="Privately report someone to the moderators")
    @app_commands.describe(user="Who you're reporting", reason="What happened")
    async def report_user(self, interaction: discord.Interaction, user: discord.Member,
                          reason: app_commands.Range[str, 1, 300]) -> None:
        await self.file_report(interaction, user, None, reason)

    async def file_report(self, interaction: discord.Interaction, target: discord.abc.User,
                          message: discord.Message | None, reason: str) -> None:
        reporter = interaction.user
        if target.bot:
            await interaction.response.send_message("Bots can't be reported this way.", ephemeral=True)
            return
        if target.id == reporter.id:
            await interaction.response.send_message("You can't report yourself.", ephemeral=True)
            return
        now = datetime.now(timezone.utc)
        if not self.limiter.allow(reporter.id, now):
            await interaction.response.send_message("You've sent a lot of reports recently. Try again later, or "
                                                    "message a moderator directly.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        pool = self.bot.db.pool
        trust = await pool.fetchrow("SELECT reports_upheld, reports_rejected FROM reporter_trust WHERE user_id = $1",
                                    reporter.id)
        is_low = bool(trust) and low_trust(trust["reports_upheld"], trust["reports_rejected"], self.cfg_reports)
        detail = {"low_trust": is_low}
        if reason.strip():
            detail["reason_enc"] = self.bot.crypto.encrypt(reason.strip()[:300]).decode()
        channel_id = message.channel.id if message else interaction.channel_id

        async with pool.acquire() as conn:
            async with conn.transaction():
                existing = None
                if message:
                    existing = await conn.fetchval(
                        "SELECT case_id FROM cases WHERE message_id = $1 AND status <> 'resolved' "
                        "ORDER BY case_id DESC LIMIT 1", message.id)
                if existing:
                    case_id = existing
                    already = await conn.fetchval(
                        "SELECT EXISTS (SELECT 1 FROM case_events WHERE case_id = $1 AND action = 'reported' "
                        "AND actor_id = $2)", case_id, reporter.id)
                    if not already:
                        await conn.execute("UPDATE cases SET priority = least(priority + 1, 3) WHERE case_id = $1",
                                           case_id)
                else:
                    case_id = await cases.open_case(conn, source="report", channel_id=channel_id,
                                                    message_id=message.id if message else None,
                                                    author_id=target.id, reporter_id=reporter.id,
                                                    priority=0 if is_low else 1)
                await cases.event(conn, case_id, "reported", detail, reporter.id)
                await conn.execute(
                    "INSERT INTO reporter_trust (user_id, reports_filed, last_report_at) VALUES ($1, 1, now()) "
                    "ON CONFLICT (user_id) DO UPDATE SET reports_filed = reporter_trust.reports_filed + 1, "
                    "last_report_at = now()", reporter.id)
        log.info("report case=%s by=%s target=%s new=%s low_trust=%s", case_id, reporter.id, target.id,
                 not existing, is_low)
        if existing:
            await self.refresh_card(case_id)
        else:
            await self.post_card(case_id)
        await interaction.followup.send("Thanks. The moderators will take a look. Your report is private.",
                                        ephemeral=True)

    # ============================================================== /mod

    @mod.command(name="takeover", description="Oracle stands down in a channel while you handle it")
    @app_commands.describe(minutes="How long (auto-releases)", slowmode="Optional slowmode in seconds while active")
    @require_level(Level.MODERATOR)
    async def takeover(self, interaction: discord.Interaction, channel: discord.TextChannel,
                       minutes: app_commands.Range[int, 5, 1440] = 30,
                       slowmode: app_commands.Range[int, 0, 21600] = 0) -> None:
        until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        await self.bot.db.pool.execute(
            "INSERT INTO channel_profiles (channel_id, takeover_until) VALUES ($1, $2) "
            "ON CONFLICT (channel_id) DO UPDATE SET takeover_until = EXCLUDED.takeover_until", channel.id, until)
        note = ""
        if slowmode:
            if await self.bot.db.get_setting(f"takeover_slowmode:{channel.id}") is None:
                await self.bot.db.set_setting(f"takeover_slowmode:{channel.id}", channel.slowmode_delay)
            try:
                await channel.edit(slowmode_delay=slowmode, reason=f"Takeover by {interaction.user}")
                note = f" Slowmode {slowmode}s on."
            except discord.HTTPException:
                note = " (Couldn't set slowmode: Oracle needs Manage Channels.)"
        log.info("takeover ch=%s by=%s for %sm", channel.id, interaction.user.id, minutes)
        await interaction.response.send_message(
            f"Oracle is standing down in {channel.mention} until {_ago(until)}: no auto-moderation, no chatting."
            f"{note} Use `/mod release` to end it early.", ephemeral=True)

    @mod.command(name="release", description="End a takeover early")
    @require_level(Level.MODERATOR)
    async def release(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        await self._release(channel.id)
        await interaction.response.send_message(f"Oracle is back on duty in {channel.mention}.", ephemeral=True)

    async def _release(self, channel_id: int) -> None:
        await self.bot.db.pool.execute("UPDATE channel_profiles SET takeover_until = NULL WHERE channel_id = $1",
                                       channel_id)
        key = f"takeover_slowmode:{channel_id}"
        previous = await self.bot.db.get_setting(key)
        if previous is not None:
            channel = self.bot.get_channel(channel_id)
            if channel is not None:
                try:
                    await channel.edit(slowmode_delay=int(previous), reason="Takeover ended")
                except discord.HTTPException:
                    pass
            await self.bot.db.pool.execute("DELETE FROM settings WHERE key = $1", key)

    async def _takeover_expiry_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                rows = await self.bot.db.pool.fetch(
                    "SELECT channel_id FROM channel_profiles WHERE takeover_until IS NOT NULL AND takeover_until < now()")
                for r in rows:
                    await self._release(r["channel_id"])
                    log.info("takeover expired ch=%s", r["channel_id"])
            except Exception:
                log.exception("takeover expiry failed")

    @mod.command(name="case", description="Show a case card")
    @require_level(Level.STEWARD)
    async def show_case(self, interaction: discord.Interaction, case_id: int) -> None:
        case = await self._case(case_id)
        # Check access against the CASE's channel: a steward only sees cases from their own channel.
        if case is None or self.bot.perms.level_of(interaction.user, case["channel_id"]) < Level.STEWARD:
            await interaction.response.send_message(f"No case #{case_id} you can view.", ephemeral=True)
            return
        embed, view = await self.render(case_id)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


class ReportModal(discord.ui.Modal, title="Report to mods"):
    reason = discord.ui.TextInput(label="What's wrong? (optional)", style=discord.TextStyle.paragraph,
                                  required=False, max_length=300)

    def __init__(self, cog: Casework, target: discord.abc.User, message: discord.Message) -> None:
        super().__init__()
        self.cog, self.target, self.message = cog, target, message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.file_report(interaction, self.target, self.message, self.reason.value or "")


class ConfirmBan(discord.ui.View):
    def __init__(self, cog: Casework, case_id: int) -> None:
        super().__init__(timeout=60)
        self.cog, self.case_id = cog, case_id

    @discord.ui.button(label="Ban", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        if self.cog.bot.perms.level_of(interaction.user) < Level.MODERATOR:
            await interaction.response.send_message("Moderators only.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(content="Banning…", view=None)
        note = await self.cog.ban(self.case_id, interaction.user)
        await interaction.edit_original_response(content=note)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", view=None)


def _tier(verdict: dict, minimum: int) -> str:
    return {1: "minor", 2: "moderate", 3: "severe"}[max(minimum, min(3, int(verdict.get("severity") or minimum)))]


async def _dm(member, text: str) -> None:
    try:
        await member.send(text)
    except discord.HTTPException:
        pass


async def setup(bot) -> None:
    await bot.add_cog(Casework(bot))
