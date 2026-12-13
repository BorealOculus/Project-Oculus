"""Moderation: watch every message, score it locally, route it, judge it, act on it.

3a  local risk scoring + relationship tracking (no API calls)
3b  router -> (wait for target's reaction) -> judge (hydrogen) -> intervention ladder -> actions
3c  case cards with buttons, reports, takeover (next)

Message content is never logged; evidence is stored encrypted with retention tiers.
"""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from core import cases, defaults, doxx, prompt, retention
from core.context import BufferedMessage, ContextBuffer
from core.decay import DEFAULT_DECAY
from core.flood import CROSS_CHANNEL, DUPLICATE, MENTIONS, FloodDetector, FloodSignal
from core.heat import HeatMeter
from core.judge import JUDGE_SCHEMA, JUDGE_SYSTEM, Verdict, build_judge_contents
from core.ladder import BAN, CASE_ONLY, DEESCALATE, NONE, TIMEOUT, WARN, ActionPlan, decide
from core.lexicon import Lexicon
from core.patterns import PatternIndex, load_seeds
from core.permissions import Level
from core.relationships import RelationshipTracker, is_conflict_marker, is_positive_reaction, pair
from core.risk import DEFAULT_RISK, Risk, assess, second_person
from core.router import (DELETE_AND_JUDGE, IGNORE, JUDGE, NEGATIVE, POSITIVE, WAIT, ChannelContext, PairContext,
                         classify_reaction, route)

log = logging.getLogger(__name__)

FLUSH_SECONDS = 60
SWEEP_SECONDS = 10
SUGGEST_SWEEP_SECONDS = 60
MIN_WORDS_FOR_SIMILARITY = 2
NO_PINGS = discord.AllowedMentions.none()

NUDGES = [
    "my sensors say this is getting spicy. keep it fun, gremlins.",
    "temperature check: the chat is overheating. everyone take a breath.",
    "i'm detecting elevated salt levels. let's dial it back a notch.",
    "easy there. this is a hangout, not a boss fight.",
]
DEESCALATIONS = [
    "hey, that one landed harder than you probably meant. let's keep it friendly.",
    "okay, cooling this down a bit. roast the gameplay, not the person.",
    "let's not. we're all here to have a good time.",
]
NUDGE_SCHEMA = {"type": "object", "properties": {"line": {"type": "string"}}, "required": ["line"]}
SLOW_DOWN = [  # canned on purpose: a flood must never burn API quota
    "{name}, my sensors are overheating. slow down a little.",
    "easy, {name}. the chat isn't going anywhere, one message at a time.",
    "{name}, that's a lot of messages very fast. take a breath (rule 8).",
]


@dataclass
class Watch:
    """A mid-risk message waiting to see how its target reacts."""
    message: discord.Message
    risk: Risk
    target_id: int
    deadline: datetime
    reactions: list[str] = field(default_factory=list)
    escalations: int = 0


class Moderation(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self.lexicon: Lexicon | None = None
        self.index = PatternIndex()
        self.tracker = RelationshipTracker()
        self.cfg_risk = DEFAULT_RISK
        self.cfg = defaults.MODERATION
        self.buffer = ContextBuffer(max_messages=40, max_age_minutes=20)
        self.heat = HeatMeter()
        self.watches: dict[int, Watch] = {}
        self.flood = FloodDetector(defaults.FLOOD)
        self._surges: dict[int, int] = {}  # channel_id -> slowmode to restore
        self._tasks: list[asyncio.Task] = []

    async def cog_load(self) -> None:
        self.lexicon = await asyncio.to_thread(Lexicon.load)
        self.cfg_risk = defaults.merged(DEFAULT_RISK, await self.bot.db.get_setting("risk"))
        self.cfg = defaults.merged(defaults.MODERATION, await self.bot.db.get_setting("moderation"))
        self.heat = HeatMeter(self.cfg["heat_window_minutes"], self.cfg["heat_threshold"],
                              self.cfg["nudge_cooldown_minutes"])
        self.flood = FloodDetector(defaults.merged(defaults.FLOOD, await self.bot.db.get_setting("flood")))
        await self.load_patterns()
        self._tasks = [asyncio.create_task(self._flush_loop()), asyncio.create_task(self._watch_loop()),
                       asyncio.create_task(self._suggest_loop())]
        log.info("moderation ready: %s lexicon patterns, %s example messages", len(self.lexicon), len(self.index))

    async def cog_unload(self) -> None:
        for task in self._tasks:
            task.cancel()
        await self.tracker.flush(self.bot.db.pool)

    # ----------------------------------------------------------- patterns

    async def load_patterns(self) -> None:
        pool = self.bot.db.pool
        if not await pool.fetchval("SELECT count(*) FROM flag_patterns"):
            seeds = load_seeds()
            vectors = await self.bot.embedder.embed([s["example"] for s in seeds])
            await pool.executemany(
                "INSERT INTO flag_patterns (category, severity, hard_line, example, embedding, created_by) "
                "VALUES ($1, $2, $3, $4, $5, 0)",
                [(s["category"], s["severity"], s["hard_line"], s["example"], v) for s, v in zip(seeds, vectors)])
            log.info("seeded %s example messages", len(seeds))
        self.index.load(await pool.fetch(
            "SELECT pattern_id, category, severity, hard_line, embedding FROM flag_patterns"))

    # ------------------------------------------------------------ scoring

    async def evaluate(self, text: str, *, directed: bool) -> Risk:
        lexicon_hits = self.lexicon.scan(text)
        doxx_hits = doxx.scan(text)
        pattern = None
        if len(text.split()) >= MIN_WORDS_FOR_SIMILARITY and len(self.index):
            pattern = self.index.best(await self.bot.embedder.embed_one(text[:500]))
            if pattern and pattern.category == "allow":
                pattern = None  # closest known example is one a moderator marked as fine/banter
        return assess(lexicon_hits=lexicon_hits, doxx_hits=doxx_hits, pattern=pattern,
                      directed=directed, cfg=self.cfg_risk)

    @staticmethod
    def explicit_targets(message: discord.Message) -> list[int]:
        targets = [u.id for u in message.mentions if not u.bot]
        ref = message.reference.resolved if message.reference else None
        if isinstance(ref, discord.Message) and not ref.author.bot:
            targets.insert(0, ref.author.id)
        return targets

    # ------------------------------------------------------------ context

    async def channel_context(self, channel_id: int, now: datetime) -> ChannelContext:
        row = await self.bot.db.pool.fetchrow(
            "SELECT auto_mode, strictness, banter_tolerance, takeover_until FROM channel_profiles WHERE channel_id = $1",
            channel_id)
        if row is None:
            return ChannelContext()
        return ChannelContext(row["auto_mode"], row["strictness"], row["banter_tolerance"],
                              takeover=bool(row["takeover_until"] and row["takeover_until"] > now))

    async def pair_context(self, author_id: int, target_id: int) -> tuple[PairContext, int]:
        low, high = pair(author_id, target_id)
        row = await self.bot.db.pool.fetchrow(
            "SELECT affinity, conflict, msgs_lh + msgs_hl AS total FROM relationships "
            "WHERE user_low = $1 AND user_high = $2", low, high)
        opt_out = await self.bot.db.pool.fetchval(
            "SELECT banter_opt_out FROM user_rapport WHERE user_id = $1", target_id)
        ctx = PairContext(row["affinity"] if row else 0.0, row["conflict"] if row else 0.0, bool(opt_out))
        return ctx, (row["total"] if row else 0)

    def is_staff(self, member: discord.abc.User) -> bool:
        return self.cfg["staff_exempt"] and self.bot.perms.level_of(member) >= Level.MODERATOR

    # ---------------------------------------------------------- listeners

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.guild.id != self.bot.cfg.guild_id or message.author.bot:
            return
        if self.lexicon is None:
            return
        now = datetime.now(timezone.utc)
        text = message.content
        self.buffer.add(message.channel.id, BufferedMessage(
            message.id, message.author.id, message.author.display_name, message.clean_content, message.created_at))
        explicit = self.explicit_targets(message)
        targets = self.tracker.targets_for(message.channel.id, message.author.id, explicit, now)
        self.tracker.observe_message(message.channel.id, message.author.id, targets, now,
                                     conflict=bool(targets) and is_conflict_marker(text))

        # Rule 8 first: cheap, and a flood skips the (heavier) risk scoring below.
        if self.flood.channel_burst(message.channel.id, message.author.id, now):
            self._spawn(self._surge_slowmode(message.channel, now))
        flood = self.flood.observe(user_id=message.author.id, channel_id=message.channel.id, message_id=message.id,
                                   text=text, mentions=len(message.mentions), now=now)
        if flood is not None:
            try:
                await self._handle_flood(message, flood, now)
            except Exception:
                log.exception("flood handling failed for message %s", message.id)
            return

        if not text.strip():
            return
        try:
            risk = await self.evaluate(text, directed=bool(explicit) or second_person(text))
        except Exception:
            log.exception("risk scoring failed for message %s", message.id)
            return

        self._update_watches(message, risk, targets)
        if risk.level == "low":
            return
        log.info("risk msg=%s ch=%s author=%s score=%.2f level=%s hard=%s reasons=%s",
                 message.id, message.channel.id, message.author.id, risk.score, risk.level,
                 risk.hard_line, risk.reasons)
        try:
            await self._route(message, risk, targets, now)
        except Exception:
            log.exception("routing failed for message %s", message.id)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id != self.bot.cfg.guild_id or payload.message_author_id is None:
            return
        if payload.member is not None and payload.member.bot:
            return
        custom = payload.emoji.name if payload.emoji.id else None
        if is_positive_reaction(str(payload.emoji), custom):
            self.tracker.observe_reaction(payload.user_id, payload.message_author_id, datetime.now(timezone.utc))

    # ------------------------------------------------------------- routing

    async def _route(self, message: discord.Message, risk: Risk, targets: list[int], now: datetime) -> None:
        channel = await self.channel_context(message.channel.id, now)
        target_id = targets[0] if targets else None
        pair_ctx = (await self.pair_context(message.author.id, target_id))[0] if target_id else PairContext()
        decision = route(risk, has_target=target_id is not None, pair=pair_ctx, channel=channel, cfg=self.cfg)
        log.info("route msg=%s -> %s", message.id, decision)
        if decision == IGNORE:
            return

        self.heat.add(message.channel.id, 1.5 if risk.level == "high" else 1.0, now)
        if decision == DELETE_AND_JUDGE:
            deleted = await self._delete(message)
            self._spawn(self.judge_and_act(message, risk, target_id, reaction="(message removed immediately)",
                                           hard_line_deleted=deleted))
        elif decision == JUDGE:
            self._spawn(self.judge_and_act(message, risk, target_id, reaction="not waited for"))
        elif decision == WAIT:
            deadline = now + timedelta(seconds=self.cfg["reaction_window_seconds"])
            self.watches[message.id] = Watch(message, risk, target_id, deadline)
            await self._maybe_nudge(message.channel, channel, now)

    def _update_watches(self, message: discord.Message, risk: Risk, targets: list[int]) -> None:
        for mid, watch in list(self.watches.items()):
            if watch.message.channel.id != message.channel.id:
                continue
            if message.author.id == watch.target_id:
                watch.reactions.append(message.content)
                reaction = classify_reaction(watch.reactions)
                if reaction == NEGATIVE:
                    del self.watches[mid]
                    self._spawn(self.judge_and_act(watch.message, watch.risk, watch.target_id,
                                                   reaction="negative: target asked to stop or seemed hurt"))
                elif reaction == POSITIVE:
                    del self.watches[mid]
                    log.info("watch msg=%s resolved as banter (target played along)", mid)
            elif message.author.id == watch.message.author.id and watch.target_id in targets \
                    and risk.level != "low":
                watch.escalations += 1
                if watch.escalations >= 2:
                    del self.watches[mid]
                    self._spawn(self.judge_and_act(watch.message, watch.risk, watch.target_id,
                                                   reaction="no reply from target while the author kept going"))

    async def _watch_loop(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            now = datetime.now(timezone.utc)
            for mid, watch in list(self.watches.items()):
                if watch.deadline > now:
                    continue
                del self.watches[mid]
                if watch.escalations:
                    self._spawn(self.judge_and_act(watch.message, watch.risk, watch.target_id,
                                                   reaction="no reply from target while the author kept going"))
                else:
                    log.info("watch msg=%s expired quietly, no action", mid)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        task.add_done_callback(lambda t: not t.cancelled() and t.exception()
                               and log.error("moderation task failed", exc_info=t.exception()))

    # -------------------------------------------------------------- judge

    async def judge(self, message: discord.Message, risk: Risk, target_id: int | None, reaction: str) -> Verdict | None:
        if self.bot.router is None:
            return None
        ch = message.channel.id
        n = self.cfg["context_messages"]
        before = self.buffer.recent(ch, datetime.now(timezone.utc), before_id=message.id)[-n:]
        after = [m for m in self.buffer.recent(ch, datetime.now(timezone.utc)) if m.message_id > message.id][:6]
        flagged = BufferedMessage(message.id, message.author.id, message.author.display_name,
                                  message.clean_content, message.created_at)
        target_name, aff, conf, total = None, 0.0, 0.0, 0
        if target_id:
            pctx, total = await self.pair_context(message.author.id, target_id)
            aff, conf = pctx.affinity, pctx.conflict
            member = message.guild.get_member(target_id)
            target_name = prompt.clean_name(member.display_name) if member else f"user#{target_id % 10000:04d}"
        channel_ctx = await self.channel_context(ch, datetime.now(timezone.utc))
        note = f"#{getattr(message.channel, 'name', 'channel')} (strictness {channel_ctx.strictness}/3, " \
               f"banter tolerance {channel_ctx.banter_tolerance}/3)"
        contents = build_judge_contents(before=before, flagged=flagged, after=after, target_name=target_name,
                                        affinity=aff, conflict=conf, mutual_messages=total,
                                        target_reaction=reaction, channel_note=note, local_signals=risk.reasons,
                                        rules=self._rules_text())
        try:
            result = await self.bot.router.ask(system=JUDGE_SYSTEM, contents=contents, schema=JUDGE_SCHEMA,
                                               role="strong", priority=True, temperature=0.2, max_tokens=2048,
                                               thinking_level="low")
        except Exception as exc:
            log.warning("judge unavailable for msg=%s: %s", message.id, exc.__class__.__name__)
            return None
        verdict = Verdict.from_data(result.data, result.model)
        log.info("verdict msg=%s violation=%s cat=%s sev=%s banter=%s conf=%.2f via %s", message.id,
                 verdict.violation, verdict.category, verdict.severity, verdict.is_banter, verdict.confidence,
                 result.role)
        return verdict

    async def judge_and_act(self, message: discord.Message, risk: Risk, target_id: int | None, *, reaction: str,
                            hard_line_deleted: bool = False) -> None:
        verdict = await self.judge(message, risk, target_id, reaction)
        now = datetime.now(timezone.utc)
        channel = await self.channel_context(message.channel.id, now)
        decay_cfg = await self.bot.db.get_setting("decay", DEFAULT_DECAY)
        score = await cases.active_score(self.bot.db.pool, message.author.id, decay_cfg, now)
        plan = decide(verdict, active_score=score, hard_line_deleted=hard_line_deleted,
                      channel_mode=channel.auto_mode, staff=self.is_staff(message.author), cfg=self.cfg,
                      decay_cfg=decay_cfg,
                      recent_deescalations=await cases.recent_deescalations(self.bot.db.pool, message.author.id))
        # Hard-line hits the judge can't confirm still keep their severity for the record.
        category = verdict.category if verdict else (risk.category or "unknown")
        severity = verdict.severity if verdict else risk.severity
        log.info("plan msg=%s -> %s %s (%s)", message.id, plan.kind, plan.minutes or "", plan.reason)

        policy = retention.merge_policy(await self.bot.db.get_setting("retention"))
        async with self.bot.db.pool.acquire() as conn:
            async with conn.transaction():
                status = "open" if plan.review or plan.kind == CASE_ONLY else "resolved"
                case_id = await cases.open_case(
                    conn, source="auto", channel_id=message.channel.id, message_id=message.id,
                    author_id=message.author.id, victim_id=target_id,
                    priority=3 if severity >= 3 else 2 if severity == 2 else 1,
                    verdict=(verdict.public() if verdict else {}) | {
                        "plan": plan.kind, "plan_tier": plan.content_tier, "recommend_ban": plan.recommend_ban,
                        "deleted": hard_line_deleted},
                    status=status)
                await cases.store_evidence(conn, self.bot.crypto, case_id=case_id, message_id=message.id,
                                           content=message.content, rationale=verdict.rationale if verdict else None,
                                           tier=plan.content_tier, policy=policy)
                if plan.record_offense:
                    await cases.record_offense(conn, case_id=case_id, user_id=message.author.id, category=category,
                                               severity=severity, hard_line=risk.hard_line, action=plan.kind)
                await cases.event(conn, case_id, "verdict", {"plan": plan.kind, "minutes": plan.minutes,
                                                             "reason": plan.reason, "reaction": reaction})
        await self.apply(plan, case_id=case_id, guild=message.guild, channel=message.channel,
                         member=message.author, message=None if hard_line_deleted else message,
                         verdict=verdict, category=category, severity=severity)

    # ------------------------------------------------------------- actions

    async def apply(self, plan: ActionPlan, *, case_id: int, guild: discord.Guild, channel, member,
                    message: discord.Message | None, verdict: Verdict | None, category: str, severity: int) -> None:
        name = prompt.clean_name(member.display_name)
        failed = None
        try:
            if plan.kind == DEESCALATE:
                await self._say(channel, message, await self._generated_line(
                    "Gently de-escalate: the flagged person was a bit harsh. One short in-character line, "
                    "addressed to the room or the person without naming them, no jokes at anyone's expense.",
                    DEESCALATIONS))
            elif plan.kind == WARN:
                await self._say(channel, message,
                                f"⚠️ {name}, that crossed a line ({self._rule_label(verdict, category)}). "
                                f"keep it up and it turns into a timeout.")
            elif plan.kind == TIMEOUT and not isinstance(member, discord.Member):
                failed = "user is no longer in the server"
            elif plan.kind == TIMEOUT:
                await member.timeout(timedelta(minutes=plan.minutes), reason=f"Oracle case #{case_id}: {category}")
                await self._say(channel, None, f"⏸️ {name} is taking a {_duration(plan.minutes)} break.")
                await self._dm(member, f"You've been timed out in **{guild.name}** for {_duration(plan.minutes)}. "
                                       f"Reason: {category.replace('_', ' ')}. Case #{case_id}.")
            elif plan.kind == BAN:
                await self._dm(member, f"You've been banned from **{guild.name}**. "
                                       f"Reason: {category.replace('_', ' ')}. Case #{case_id}.")
                await guild.ban(member, reason=f"Oracle case #{case_id}: {category}", delete_message_seconds=3600)
                await self._say(channel, None, f"🔨 {name} has been removed from the server.")
        except discord.Forbidden:
            failed = "missing permission (is Oracle's role above theirs?)"
        except discord.HTTPException as exc:
            failed = f"Discord error {exc.status}"
        if failed:
            log.warning("action %s failed for case %s: %s", plan.kind, case_id, failed)
        async with self.bot.db.pool.acquire() as conn:
            await cases.event(conn, case_id, "action_failed" if failed else f"action_{plan.kind}",
                              {"minutes": plan.minutes, "error": failed} if failed else {"minutes": plan.minutes})
        if plan.review or failed:
            await self._post_review(case_id, guild, channel, member, plan, verdict, category, severity, failed)

    def _rules_text(self) -> str:
        knowledge = self.bot.get_cog("Knowledge")
        return knowledge.index.rule_titles() if knowledge else ""

    def _rule_label(self, verdict: Verdict | None, category: str) -> str:
        """'rule 1: No discrimination' when the judge cited a rule, else the category."""
        knowledge = self.bot.get_cog("Knowledge")
        if verdict and verdict.rule_no and knowledge:
            rule = knowledge.rule(verdict.rule_no)
            if rule:
                return f"rule {verdict.rule_no}: {(rule['wording'] or {}).get('title') or rule['title']}"
        return category.replace("_", " ")

    async def _say(self, channel, message: discord.Message | None, text: str) -> None:
        if message is not None:
            try:
                await message.reply(text, mention_author=False, allowed_mentions=NO_PINGS)
                return
            except discord.HTTPException:
                pass
        await channel.send(text, allowed_mentions=NO_PINGS)

    async def _dm(self, member, text: str) -> None:
        try:
            await member.send(text)
        except discord.HTTPException:
            pass  # DMs closed; the channel notice is enough

    async def _delete(self, message: discord.Message) -> bool:
        try:
            await message.delete()
            return True
        except discord.HTTPException as exc:
            log.warning("could not delete msg=%s: %s", message.id, exc.status)
            return False

    async def _generated_line(self, instruction: str, fallback: list[str]) -> str:
        router = self.bot.router
        if router is not None and router.quota.available("fast"):
            try:
                result = await router.ask(
                    system=prompt.load_persona() + "\n\n## Task\n" + instruction + " Return JSON {\"line\": ...}.",
                    contents="(moderation moment)", schema=NUDGE_SCHEMA, fallback=False, temperature=1.0,
                    max_tokens=120)
                line = str(result.data.get("line", "")).strip()
                if line:
                    return line[:300]
            except Exception as exc:  # fall back to a canned line
                log.info("generated line skipped: %s", exc.__class__.__name__)
        return random.choice(fallback)  # nosec B311 - picks a canned line, not security

    async def _maybe_nudge(self, channel, ctx: ChannelContext, now: datetime) -> None:
        if ctx.auto_mode != "auto" or not self.heat.should_nudge(channel.id, now):
            return
        self.heat.mark_nudged(channel.id, now)
        line = await self._generated_line(
            "The channel is getting heated. Write one short in-character line to cool things down. "
            "Name no one, blame no one, intensity 1.", NUDGES)
        await channel.send(line, allowed_mentions=NO_PINGS)
        log.info("nudged channel %s", channel.id)

    async def _post_review(self, case_id: int, guild: discord.Guild, channel, member, plan: ActionPlan,
                           verdict: Verdict | None, category: str, severity: int, failed: str | None) -> None:
        """Post (or refresh) the interactive case card (cogs/casework.py)."""
        casework = self.bot.get_cog("Casework")
        if casework is None:
            log.warning("case %s needs review but casework isn't loaded", case_id)
            return
        await casework.refresh_card(case_id)

    # ------------------------------------------------------ rule 8: floods

    async def _handle_flood(self, message: discord.Message, sig: FloodSignal, now: datetime) -> None:
        ch = await self.channel_context(message.channel.id, now)
        if ch.auto_mode == "off" or ch.takeover:
            return
        author = message.author
        if self.is_staff(author):
            log.info("flood %s by staff %s ignored", sig.kind, author.id)
            return
        self.flood.reset_user(author.id)
        cfg = self.flood.cfg
        name = prompt.clean_name(author.display_name)
        log.info("flood %s msg=%s author=%s ch=%s", sig.kind, message.id, author.id, message.channel.id)

        if sig.kind == CROSS_CHANNEL:  # same text across channels: spam-bot pattern
            await self._delete_copies(message.guild, sig.copies)
            minutes = cfg["spam_bot_timeout_minutes"] if ch.auto_mode == "auto" else 0
            await self._flood_case(message, kind="timeout" if minutes else "case_only", minutes=minutes,
                                   severity=2, review=True, note="same message posted across channels")
            return

        if sig.kind in (DUPLICATE, MENTIONS):
            await self._delete_copies(message.guild, sig.copies)
        strikes = self.flood.strike(author.id, now)
        if strikes == 1 or ch.auto_mode != "auto":
            await message.channel.send(random.choice(SLOW_DOWN).format(name=name),  # nosec B311 - canned line
                                       allowed_mentions=NO_PINGS)
            return
        await self._flood_case(message, kind="timeout", minutes=cfg["timeout_minutes"], severity=1, review=False,
                               note=f"{sig.kind}, strike {strikes}")

    async def _flood_case(self, message: discord.Message, *, kind: str, minutes: int, severity: int, review: bool,
                          note: str) -> None:
        verdict = {"violation": True, "category": "spam", "severity": severity, "confidence": 1.0,
                   "rule_no": 8 if self._rules_text() else 0, "plan": kind, "plan_tier": "minor", "source": "flood"}
        async with self.bot.db.pool.acquire() as conn:
            async with conn.transaction():
                case_id = await cases.open_case(conn, source="auto", channel_id=message.channel.id,
                                                message_id=message.id, author_id=message.author.id,
                                                priority=severity, verdict=verdict,
                                                status="open" if review else "resolved")
                if kind == "timeout":
                    await cases.record_offense(conn, case_id=case_id, user_id=message.author.id, category="spam",
                                               severity=severity, hard_line=False, action="timeout")
                await cases.event(conn, case_id, "verdict", {"plan": kind, "minutes": minutes, "reason": note})
        plan = ActionPlan(TIMEOUT if kind == "timeout" else CASE_ONLY, minutes=minutes, record_offense=kind == "timeout",
                          review=review, content_tier="minor", reason=note)
        await self.apply(plan, case_id=case_id, guild=message.guild, channel=message.channel, member=message.author,
                         message=None, verdict=Verdict(True, "spam", severity, False, False, 1.0, note,
                                                       rule_no=verdict["rule_no"]),
                         category="spam", severity=severity)

    async def _delete_copies(self, guild: discord.Guild, copies) -> None:
        for channel_id, message_id in copies:
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            try:
                await channel.get_partial_message(message_id).delete()
            except discord.HTTPException:
                pass

    async def _surge_slowmode(self, channel, now: datetime) -> None:
        """Whole-channel surge: brief slowmode, then restore what was there."""
        if channel.id in self._surges or not hasattr(channel, "slowmode_delay"):
            return
        ch = await self.channel_context(channel.id, now)
        cfg = self.flood.cfg
        if ch.auto_mode != "auto" or ch.takeover or channel.slowmode_delay >= cfg["slowmode_seconds"]:
            return
        self._surges[channel.id] = channel.slowmode_delay
        try:
            await channel.edit(slowmode_delay=cfg["slowmode_seconds"], reason="Oracle: message surge")
            log.info("surge slowmode on ch=%s", channel.id)
            await asyncio.sleep(cfg["slowmode_duration_seconds"])
            await channel.edit(slowmode_delay=self._surges[channel.id], reason="Oracle: surge over")
        except discord.HTTPException as exc:
            log.warning("surge slowmode failed ch=%s: %s", channel.id, exc.status)
        finally:
            self._surges.pop(channel.id, None)

    # ------------------------------------------------- suggest-mode fallback

    async def _suggest_loop(self) -> None:
        """Suggest-mode channels: if nobody handled a clear case in time, Oracle steps in."""
        while True:
            await asyncio.sleep(SUGGEST_SWEEP_SECONDS)
            try:
                await self._suggest_sweep()
            except Exception:
                log.exception("suggest-mode sweep failed")

    async def _suggest_sweep(self) -> None:
        settings = defaults.merged(defaults.CASES, await self.bot.db.get_setting("cases"))
        rule = settings["oracle_auto_intervene"]
        if not rule["enabled"]:
            return
        rows = await self.bot.db.pool.fetch(
            """
            SELECT c.case_id, c.channel_id, c.author_id, c.verdict
            FROM cases c JOIN channel_profiles p ON p.channel_id = c.channel_id
            WHERE c.status = 'open' AND c.claimed_by IS NULL AND c.source = 'auto' AND p.auto_mode = 'suggest'
              AND (p.takeover_until IS NULL OR p.takeover_until < now())
              AND c.created_at < now() - make_interval(mins => $1)
              AND (c.verdict->>'violation')::boolean
              AND (c.verdict->>'confidence')::float >= $2 AND (c.verdict->>'severity')::int >= $3
              AND NOT EXISTS (SELECT 1 FROM case_events e WHERE e.case_id = c.case_id AND e.action = 'auto_intervened')
            """,
            int(rule["after_minutes"]), float(rule["min_confidence"]), int(rule["min_severity"]))
        guild = self.bot.get_guild(self.bot.cfg.guild_id)
        if guild is None:
            return
        decay_cfg = await self.bot.db.get_setting("decay", DEFAULT_DECAY)
        for row in rows:
            member = guild.get_member(row["author_id"])
            channel = guild.get_channel(row["channel_id"])
            if member is None or channel is None or self.is_staff(member):
                continue
            v = row["verdict"]
            verdict = Verdict(True, v["category"], v["severity"], v.get("is_banter", False),
                              v.get("target_harmed", False), v["confidence"], "", v.get("model", ""))
            score = await cases.active_score(self.bot.db.pool, member.id, decay_cfg)
            plan = decide(verdict, active_score=score, hard_line_deleted=False, channel_mode="auto", staff=False,
                          cfg=self.cfg, decay_cfg=decay_cfg)
            async with self.bot.db.pool.acquire() as conn:
                async with conn.transaction():
                    if plan.record_offense:
                        await cases.record_offense(conn, case_id=row["case_id"], user_id=member.id,
                                                   category=v["category"], severity=v["severity"], hard_line=False,
                                                   action=plan.kind)
                    await cases.event(conn, row["case_id"], "auto_intervened",
                                      {"plan": plan.kind, "after_minutes": rule["after_minutes"]})
                    await conn.execute("UPDATE cases SET status = 'resolved', resolved_at = now(), outcome = $2 "
                                       "WHERE case_id = $1", row["case_id"], f"oracle:{plan.kind}")
            log.info("suggest-mode case %s unclaimed for %sm; Oracle applied %s",
                     row["case_id"], rule["after_minutes"], plan.kind)
            await self.apply(plan, case_id=row["case_id"], guild=guild, channel=channel, member=member,
                             message=None, verdict=verdict, category=v["category"], severity=v["severity"])
            if not plan.review:  # apply() only refreshes cards that need review; this one changed state
                await self._post_review(row["case_id"], guild, channel, member, plan, verdict,
                                        v["category"], v["severity"], None)

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            try:
                await self.tracker.flush(self.bot.db.pool)
            except Exception:
                log.exception("relationship flush failed")


def _duration(minutes: int) -> str:
    if minutes >= 1440 and minutes % 1440 == 0:
        return f"{minutes // 1440}-day"
    if minutes >= 60 and minutes % 60 == 0:
        return f"{minutes // 60}-hour"
    return f"{minutes}-minute"


async def setup(bot) -> None:
    await bot.add_cog(Moderation(bot))
