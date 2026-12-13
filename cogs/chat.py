"""Oracle's conversation: replies when addressed, rare interjections, /oracle user commands."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from typing import Literal
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

from core import defaults, prompt, rapport
from core.context import (BufferedMessage, ContextBuffer, ConversationWindows, addresses_by_name, is_bot_command,
                          is_follow_up, likely_english)
from core.interject import InterjectGate
from core.knowledge import is_question
from core.memory import (CONSOLIDATE_BATCH, CONSOLIDATE_SYSTEM, MAX_NOTES, SUMMARY_SCHEMA, SUMMARY_SYSTEM, Note,
                         SessionTracker, clean_notes, select_notes)
from core.patterns import _as_array
from core.secrets_filter import looks_secret
from core.llm import QuotaExhausted
from core.permissions import Level

log = logging.getLogger(__name__)

NO_PINGS = discord.AllowedMentions.none()
MAX_FACTS = 10
MAX_FACT_LEN = 200
TOUCH_INTERVAL = timedelta(minutes=5)

CANNED = {
    "maintenance": "brb, rewiring my brain. try again later.",
    "overheated": "i'm overheating. too many big brain thoughts today. ask me again later.",
    "glitch": "my brain glitched. that one's on me, not you. try again in a bit.",
}

_MASS_MENTION = re.compile(r"@(everyone|here)", re.IGNORECASE)
_USER_MENTION = re.compile(r"<@[!&]?\d+>")


def sanitize(text: str) -> str:
    text = _MASS_MENTION.sub("@​\\1", text)
    text = _USER_MENTION.sub("", text)
    return text.strip()[:2000]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Chat(commands.Cog):
    oracle = app_commands.Group(name="oracle", description="Oracle and your settings with it")

    def __init__(self, bot) -> None:
        self.bot = bot
        self.persona = prompt.load_persona()
        self.cfg_rapport = defaults.RAPPORT
        self.cfg_pings = defaults.PINGS
        self.buffer = ContextBuffer(**defaults.CONTEXT)
        self.gate = InterjectGate(defaults.INTERJECT)
        self.last_mood: dict[int, str] = {}
        self._touched: dict[int, datetime] = {}
        self.cfg_convo = defaults.CONVERSATION
        self.windows = ConversationWindows(defaults.CONVERSATION["follow_up_seconds"])
        self._pending: dict[tuple[int, int], asyncio.Task] = {}
        self._last_jab: dict[int, bool] = {}
        self.sessions = SessionTracker()
        self._replies_since_image: dict[int, int] = {}
        self._last_error_notice: dict[int, datetime] = {}
        self._memory_task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        db = self.bot.db
        self.cfg_rapport = defaults.merged(defaults.RAPPORT, await db.get_setting("rapport"))
        self.cfg_pings = defaults.merged(defaults.PINGS, await db.get_setting("pings"))
        self.cfg_convo = defaults.merged(defaults.CONVERSATION, await db.get_setting("conversation"))
        self.windows = ConversationWindows(self.cfg_convo["follow_up_seconds"])
        self._memory_task = asyncio.create_task(self._memory_loop())

    async def cog_unload(self) -> None:
        if self._memory_task:
            self._memory_task.cancel()

    # ------------------------------------------------------------ memory

    def is_priority(self, user: discord.abc.User) -> bool:
        """Developer, owner and admins get long-term memory."""
        return self.bot.perms.level_of(user) >= Level.ADMIN

    async def load_notes(self, user_id: int) -> list[Note]:
        rows = await self.bot.db.pool.fetch(
            "SELECT memory_id, kind, note_enc, embedding, created_at FROM memories WHERE user_id = $1 "
            "ORDER BY created_at", user_id)
        notes = []
        for r in rows:
            try:
                text = self.bot.crypto.decrypt(r["note_enc"])
            except Exception as exc:  # wrong ENCRYPTION_KEY or tampered row: skip it, but say so
                log.warning("memory note %s for %s could not be decrypted: %s",
                            r["memory_id"], user_id, exc.__class__.__name__)
                continue
            vec = _as_array(r["embedding"]) if r["embedding"] is not None else None
            notes.append(Note(r["memory_id"], r["kind"], text, r["created_at"], vec))
        return notes

    async def recall(self, user_id: int, text: str) -> list[str]:
        notes = await self.load_notes(user_id)
        if not notes:
            return []
        query = await self.bot.embedder.embed_one(text) if text.strip() else None
        chosen = select_notes(notes, query)
        if chosen:
            await self.bot.db.pool.execute("UPDATE memories SET last_used_at = now() WHERE memory_id = ANY($1::bigint[])",
                                           [n.memory_id for n in chosen])
        return [f"({n.kind}) {n.text}" for n in chosen]

    async def _memory_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            for session in self.sessions.pop_idle(_utcnow()):
                try:
                    await self.summarize(session)
                except Exception:
                    log.exception("memory summary failed for %s", session.user_id)

    async def summarize(self, session) -> int:
        if self.bot.router is None:
            return 0
        existing = await self.load_notes(session.user_id)
        known = "\n".join(f"- {n.text}" for n in existing[-15:]) or "- (none yet)"
        name = prompt.clean_name(session.user_name)
        ask = dict(system=SUMMARY_SYSTEM.format(name=name) + f"\nNotes Oracle already has:\n{known}",
                   contents="Conversation:\n" + "\n".join(session.lines), schema=SUMMARY_SCHEMA, temperature=0.3)
        router = self.bot.router
        result = None
        # hydrogen catches running jokes better, but its daily allowance is small: use it only while more
        # than half is left, so moderation verdicts always have quota.
        if router.strong_headroom() >= router.quota.limits.get("strong_optional_headroom", 0.5):
            try:
                result = await router.ask(**ask, role="strong", fallback=False, max_tokens=1024,
                                          thinking_level="low")
            except Exception as exc:
                log.info("memory: hydrogen unavailable (%s), using helix", exc.__class__.__name__)
        if result is None:
            result = await router.ask(**ask, role="fast", fallback=False, max_tokens=400)
        notes = clean_notes(result.data)
        if notes:
            vectors = await self.bot.embedder.embed([t for _, t in notes])
            await self.bot.db.pool.executemany(
                "INSERT INTO memories (user_id, kind, note_enc, embedding) VALUES ($1, $2, $3, $4)",
                [(session.user_id, k, self.bot.crypto.encrypt(t), v) for (k, t), v in zip(notes, vectors)])
        log.info("memory: %s new notes for %s", len(notes), session.user_id)
        if len(existing) + len(notes) > MAX_NOTES:
            await self.consolidate(session.user_id, name)
        return len(notes)

    async def consolidate(self, user_id: int, name: str) -> None:
        notes = await self.load_notes(user_id)
        oldest = notes[:CONSOLIDATE_BATCH]
        if len(oldest) < 2:
            return
        result = await self.bot.router.ask(
            system=CONSOLIDATE_SYSTEM.format(name=name), contents="\n".join(f"- {n.text}" for n in oldest),
            schema=SUMMARY_SCHEMA, temperature=0.2, max_tokens=400)
        merged = clean_notes(result.data)
        vectors = await self.bot.embedder.embed([t for _, t in merged]) if merged else []
        async with self.bot.db.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM memories WHERE memory_id = ANY($1::bigint[])",
                                   [n.memory_id for n in oldest])
                for (k, t), v in zip(merged, vectors):
                    await conn.execute("INSERT INTO memories (user_id, kind, note_enc, embedding) "
                                       "VALUES ($1, 'summary', $2, $3)", user_id, self.bot.crypto.encrypt(t), v)
        log.info("memory: consolidated %s old notes into %s for %s", len(oldest), len(merged), user_id)
        ctx = defaults.merged(defaults.CONTEXT, await db.get_setting("context"))
        self.buffer = ContextBuffer(**ctx)
        self.gate = InterjectGate(defaults.merged(defaults.INTERJECT, await db.get_setting("interject")))

    # ---------------------------------------------------------- identity

    def tag_for(self, member: discord.abc.User) -> str | None:
        level = self.bot.perms.level_of(member)
        special = self.bot.special_users.get(member.id)
        level_name = {Level.ADMIN: "admin", Level.MODERATOR: "moderator"}.get(level)
        return prompt.speaker_tag(
            is_developer=level == Level.DEVELOPER,
            is_owner=level == Level.OWNER,
            level_name=level_name,
            special_title=special["title"] if special else None,
        )

    def _buffered(self, message: discord.Message) -> BufferedMessage:
        is_oracle = message.author.id == self.bot.user.id
        return BufferedMessage(
            message_id=message.id,
            author_id=message.author.id,
            author_name=message.author.display_name,
            content=message.clean_content,
            created_at=message.created_at,
            reply_to_id=message.reference.message_id if message.reference else None,
            is_oracle=is_oracle,
            tag=None if is_oracle else self.tag_for(message.author),
        )

    # ------------------------------------------------------------ gating

    @staticmethod
    def _oracle_spoke_last(history: list[BufferedMessage], author_id: int) -> bool:
        """Was Oracle the most recent speaker other than this author? (No one else = yes.)"""
        for m in reversed(history):
            if m.author_id != author_id:
                return m.is_oracle
        return True

    def _addressed(self, message: discord.Message, now: datetime,
                   history: list[BufferedMessage] | None = None) -> bool:
        """@mention, its name, a reply to Oracle, or a follow-up inside an open conversation window."""
        if self.bot.user in message.mentions:
            return True
        if is_bot_command(message.content):
            return False  # "!forage" is for another bot, even mid-conversation with Oracle
        if self.cfg_convo.get("name_trigger_enabled") and addresses_by_name(
                message.content, list(self.cfg_convo.get("name_triggers") or [])):
            return True
        ref = message.reference
        resolved = ref.resolved if ref else None
        replies_to_oracle = isinstance(resolved, discord.Message) and resolved.author.id == self.bot.user.id
        replies_to_other = ref is not None and not replies_to_oracle
        mentions_others = bool(message.role_mentions) or any(u.id != self.bot.user.id for u in message.mentions)
        key = (message.channel.id, message.author.id)
        if replies_to_other or mentions_others:
            self.windows.close(*key)  # they've turned to someone else
        return is_follow_up(window_open=self.windows.is_open(*key, now), replies_to_oracle=replies_to_oracle,
                            replies_to_other=replies_to_other, mentions_others=mentions_others,
                            oracle_spoke_last=self._oracle_spoke_last(history or [], message.author.id),
                            english=likely_english(message.content))

    async def _channel_profile(self, channel_id: int):
        return await self.bot.db.pool.fetchrow(
            "SELECT oracle_chat, oracle_troll, takeover_until FROM channel_profiles WHERE channel_id = $1",
            channel_id)

    @staticmethod
    def _chat_allowed(profile, now: datetime) -> bool:
        if profile is None:
            return True
        if profile["takeover_until"] and profile["takeover_until"] > now:
            return False
        return profile["oracle_chat"]

    # ---------------------------------------------------------- listener

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.guild.id != self.bot.cfg.guild_id:
            return
        if message.author.bot and message.author.id != self.bot.user.id:
            return
        history = self.buffer.recent(message.channel.id, message.created_at)
        bm = self._buffered(message)
        self.buffer.add(message.channel.id, bm)
        if bm.is_oracle or not message.content.strip():
            return
        await self._touch_user(message.author.id)

        try:
            if self._addressed(message, _utcnow(), history):
                self._schedule_reply(message)
            else:
                await self._maybe_interject(message, history + [bm])
        except Exception:
            log.exception("chat handling failed for message %s", message.id)

    def _schedule_reply(self, message: discord.Message) -> None:
        """Debounce: if the same person sends more within a moment, reply once to the latest."""
        key = (message.channel.id, message.author.id)
        previous = self._pending.get(key)
        if previous is not None and not previous.done():
            previous.cancel()  # still waiting, so nothing has been sent yet
        self._pending[key] = asyncio.create_task(self._debounced_reply(key, message))

    async def _debounced_reply(self, key: tuple[int, int], message: discord.Message) -> None:
        try:
            await asyncio.sleep(self.cfg_convo["debounce_seconds"])
        except asyncio.CancelledError:
            return
        if self._pending.get(key) is asyncio.current_task():
            del self._pending[key]  # from here on a newer message can't cancel this reply
        try:
            history = self.buffer.recent(message.channel.id, _utcnow(), before_id=message.id)
            await self._reply(message, self._buffered(message), history)
        except Exception:
            log.exception("reply failed for message %s", message.id)

    async def _reply(self, message: discord.Message, bm: BufferedMessage, history: list[BufferedMessage]) -> None:
        now = _utcnow()
        profile = await self._channel_profile(message.channel.id)
        if not self._chat_allowed(profile, now):
            return
        if self.bot.maintenance:
            await self._send_reply(message, CANNED["maintenance"])
            return

        # Known question? Answer from the FAQ cache: instant, no API call (works even without quota/key).
        knowledge = self.bot.get_cog("Knowledge")
        faq_hit, rules = (None, [])
        if knowledge is not None:
            try:
                faq_hit, rules = await knowledge.lookup(message.clean_content)
            except Exception:
                log.exception("knowledge lookup failed")
        if faq_hit is not None:
            await self._send_reply(message, sanitize(faq_hit.answer))
            await knowledge.record_faq_hit(faq_hit.faq_id)
            log.info("answered %s from FAQ #%s (sim %.2f)", message.id, faq_hit.faq_id, faq_hit.similarity)
            return
        if self.bot.router is None:
            return  # no Gemini key yet

        row = await self._rapport_row(message.author.id)
        tier = self._tier(row, now, message.author)
        intensity = rapport.effective_intensity(
            tier,
            channel_troll=profile["oracle_troll"] if profile else True,
            roast_opt_out=row["roast_opt_out"] if row else False,
            last_mood=self.last_mood.get(message.author.id),
            role_cap=self._role_cap(message.author),
        )
        chance = self._role_setting(message.author, "jab_chance")
        jab: bool | None = None  # None = no frequency rule for this person
        if intensity > 0 and chance is not None:
            jab = rapport.jab_allowed(chance, self._last_jab.get(message.author.id, False),
                                      random.random())  # nosec B311 - humor frequency, not security
            self._last_jab[message.author.id] = jab
            if not jab:
                intensity = 0  # warm and witty this time, no jokes at their expense
        special = self.bot.special_users.get(message.author.id)
        remember = self.is_priority(message.author) and not (row and row["memory_opt_out"])
        memories = []
        if remember:
            try:
                memories = await self.recall(message.author.id, message.clean_content)
            except Exception:
                log.exception("memory recall failed")
        images_cog = self.bot.get_cog("Images")
        image_list = ""
        if images_cog and images_cog.catalog:
            gap = images_cog.cfg["chat_min_replies_between"]
            if self._replies_since_image.get(message.channel.id, gap) >= gap:
                image_list = images_cog.catalog_text()
        schema = prompt.CHAT_SCHEMA
        if image_list:
            schema = {**schema, "properties": {**schema["properties"], "image": prompt.IMAGE_FIELD}}
        system = prompt.build_chat_system(
            self.persona, intensity=intensity, tier=tier, user_name=prompt.clean_name(bm.author_name),
            user_facts=await self._facts(message.author.id), user_tag=bm.tag,
            special_note=special["note"] if special else None, jab=jab,
            rules=rules, rules_note=knowledge.notes if (knowledge and rules) else "", memories=memories,
            images=image_list,
        )
        log.info("reply plan for %s: tier=%s intensity=%s jab=%s", message.id, tier, intensity, jab)
        contents = prompt.build_chat_contents(history, bm)

        try:
            async with message.channel.typing():
                result = await self.bot.router.ask(
                    system=system, contents=contents, schema=schema,
                    fallback=bool(self.cfg_convo["chat_uses_hydrogen"]),
                    budget=float(self.cfg_convo["reply_budget_seconds"]),
                    call_timeout=float(self.cfg_convo["model_call_timeout_seconds"]),
                    max_rounds=8,  # the 15s budget is the real limit
                    overload_fallback=bool(self.cfg_convo["borrow_hydrogen_when_overloaded"]))
        except QuotaExhausted as exc:
            log.warning("no model available for %s (last: %s)", message.id, exc)
            await self._error_notice(message, CANNED["overheated"])
            return
        except Exception as exc:
            log.warning("reply failed for %s: %s", message.id, exc.__class__.__name__)
            await self._error_notice(message, CANNED["glitch"])
            return

        data = result.data
        text = sanitize(str(data.get("reply", "")))
        if not text:
            await self._send_reply(message, CANNED["glitch"])
            return
        if remember and not (row and row["memory_notice_sent"]):
            text += ("\n-# btw, i keep short notes from our chats so i remember context next time. "
                     "`/oracle memory` shows them, `/oracle memory off` stops it.")
            await self.bot.db.pool.execute(
                "INSERT INTO user_rapport (user_id, memory_notice_sent) VALUES ($1, true) "
                "ON CONFLICT (user_id) DO UPDATE SET memory_notice_sent = true", message.author.id)
        file = None
        wanted = str(data.get("image", "") or "").strip().lower()
        ch = message.channel.id
        if image_list and wanted and any(wanted == n for n, _ in images_cog.catalog):
            file = await images_cog.get_file(wanted)
        self._replies_since_image[ch] = 0 if file else self._replies_since_image.get(ch, 0) + 1
        await self._send_reply(message, text, file=file)
        if remember:
            self.sessions.add(message.author.id, bm.author_name, prompt.clean_name(bm.author_name),
                              message.clean_content, now)
            self.sessions.add(message.author.id, bm.author_name, "Oracle", str(data.get("reply", "")), now)

        mood = data.get("user_mood") if data.get("user_mood") in rapport.MOODS else "fine"
        self.last_mood[message.author.id] = mood
        await self._update_rapport(message.author.id, int(data.get("rapport_delta", 0) or 0), now)
        fact = str(data.get("remember", "")).strip()
        if fact:
            await self._remember(message.author.id, fact)
        if data.get("faq_worthy") and knowledge is not None and is_question(message.clean_content):
            await knowledge.add_candidate(message.clean_content, text)  # waits for /faq review
        log.info("replied to %s via %s (tier=%s intensity=%s mood=%s)",
                 message.id, result.role, tier, intensity, mood)

    async def _error_notice(self, message: discord.Message, text: str) -> None:
        """When the models are down, say so once per channel per cooldown instead of answering every
        message in a burst with an error."""
        now = _utcnow()
        last = self._last_error_notice.get(message.channel.id)
        if last and (now - last).total_seconds() < self.cfg_convo["error_notice_cooldown_seconds"]:
            log.info("error notice for %s suppressed (cooldown)", message.id)
            return
        self._last_error_notice[message.channel.id] = now
        await self._send_reply(message, text)

    async def _send_reply(self, message: discord.Message, text: str, file: discord.File | None = None) -> None:
        elapsed = (_utcnow() - message.created_at).total_seconds()
        ping = elapsed > self.cfg_pings["reply_after_seconds"]
        await message.reply(
            text, mention_author=ping, **({"file": file} if file else {}),
            allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=False, replied_user=ping))
        # The sent message reaches the buffer through on_message; just keep the conversation open.
        self.windows.open(message.channel.id, message.author.id, _utcnow())

    async def _maybe_interject(self, message: discord.Message, history: list[BufferedMessage]) -> None:
        now = _utcnow()
        if self.bot.router is None or self.bot.maintenance:
            return
        if is_bot_command(message.content) or not likely_english(message.content):
            return  # other bots' commands and non-English chatter aren't Oracle's to join
        if not self.gate.should_try(message.channel.id, message.content, now):
            return
        row = await self._rapport_row(message.author.id)
        tier = self._tier(row, now, message.author)
        if rapport.TIERS.index(tier) < rapport.TIERS.index(self.gate.cfg.get("min_tier", "friend")):
            return
        profile = await self._channel_profile(message.channel.id)
        if not self._chat_allowed(profile, now) or (profile and not profile["oracle_troll"]):
            return
        if row and row["roast_opt_out"]:
            return
        self.gate.mark(message.channel.id, now)
        try:
            result = await self.bot.router.ask(
                system=prompt.build_interject_system(
                    # Same calibration as a normal reply to this person: their tier, caps and opt-outs.
                    self.persona, max_intensity=rapport.effective_intensity(
                        tier, channel_troll=True, roast_opt_out=False,
                        role_cap=self._role_cap(message.author))),
                contents=prompt.build_interject_contents(history),
                schema=prompt.INTERJECT_SCHEMA, fallback=False, temperature=1.0, max_tokens=200)
        except Exception as exc:
            log.info("interjection skipped: %s", exc.__class__.__name__)
            return
        if self.gate.accept(result.data):
            await message.channel.send(sanitize(result.data["line"]), allowed_mentions=NO_PINGS)
            log.info("interjected in %s (fit=%.2f)", message.channel.id, float(result.data["fit"]))

    # ----------------------------------------------------------- storage

    async def _touch_user(self, user_id: int) -> None:
        now = _utcnow()
        last = self._touched.get(user_id)
        if last and now - last < TOUCH_INTERVAL:
            return
        self._touched[user_id] = now
        await self.bot.db.pool.execute(
            "INSERT INTO users (user_id) VALUES ($1) "
            "ON CONFLICT (user_id) DO UPDATE SET last_seen = now(), left_at = NULL", user_id)

    async def _rapport_row(self, user_id: int):
        return await self.bot.db.pool.fetchrow("SELECT * FROM user_rapport WHERE user_id = $1", user_id)

    def _tier(self, row, now: datetime, user: discord.abc.User | None = None) -> str:
        if row is not None and row["tier_override"]:
            return row["tier_override"]  # a manual /dev rapport set always wins
        if row is None:
            tier = "stranger"
        else:
            score = rapport.faded(row["score"], row["last_interaction"], now, self.cfg_rapport)
            tier = rapport.tier_for(score, row["first_interaction"], now, self.cfg_rapport)
        if user is not None:
            level = self.bot.perms.level_of(user)
            floors = self.cfg_rapport.get("tier_floor", {})
            floor = floors.get("developer") if level == Level.DEVELOPER else \
                floors.get("owner") if level == Level.OWNER else None
            tier = rapport.at_least(tier, floor)
        return tier

    def _role_setting(self, user: discord.abc.User, key: str):
        """Per-role rapport setting (developer/owner), or None for everyone else."""
        level = self.bot.perms.level_of(user)
        values = self.cfg_rapport.get(key, {})
        if level == Level.DEVELOPER:
            return values.get("developer")
        if level == Level.OWNER:
            return values.get("owner")
        return None

    def _role_cap(self, user: discord.abc.User) -> int | None:
        return self._role_setting(user, "intensity_cap")

    async def _update_rapport(self, user_id: int, delta: int, now: datetime) -> None:
        row = await self._rapport_row(user_id)
        score = rapport.faded(row["score"], row["last_interaction"], now, self.cfg_rapport) if row else 0.0
        gained = row["gained_today"] if row and row["gain_day"] == now.date() else 0.0
        score, gained = rapport.apply_delta(score, delta, gained, self.cfg_rapport)
        await self.bot.db.pool.execute(
            """
            INSERT INTO user_rapport (user_id, score, first_interaction, last_interaction, gained_today, gain_day)
            VALUES ($1, $2, $3, $3, $4, $5)
            ON CONFLICT (user_id) DO UPDATE SET
                score = EXCLUDED.score,
                first_interaction = coalesce(user_rapport.first_interaction, EXCLUDED.first_interaction),
                last_interaction = EXCLUDED.last_interaction,
                gained_today = EXCLUDED.gained_today,
                gain_day = EXCLUDED.gain_day,
                updated_at = now()
            """,
            user_id, score, now, gained, now.date())

    async def _facts(self, user_id: int) -> list[str]:
        enc = await self.bot.db.pool.fetchval("SELECT notes_enc FROM users WHERE user_id = $1", user_id)
        if not enc:
            return []
        try:
            return json.loads(self.bot.crypto.decrypt(enc))
        except Exception:
            log.warning("could not decrypt notes for %s", user_id)
            return []

    async def _remember(self, user_id: int, fact: str) -> None:
        if looks_secret(fact):
            log.info("refused to remember a secret-looking fact for %s", user_id)
            return
        facts = await self._facts(user_id)
        fact = fact[:MAX_FACT_LEN]
        if fact in facts:
            return
        facts = (facts + [fact])[-MAX_FACTS:]
        await self.bot.db.pool.execute(
            "UPDATE users SET notes_enc = $2 WHERE user_id = $1",
            user_id, self.bot.crypto.encrypt(json.dumps(facts)))

    async def _set_opt(self, user_id: int, column: str, value: bool) -> None:
        statements = {  # fixed, fully written-out statements: no SQL assembled from names
            "roast_opt_out": "INSERT INTO user_rapport (user_id, roast_opt_out) VALUES ($1, $2) ON CONFLICT (user_id) "
                             "DO UPDATE SET roast_opt_out = EXCLUDED.roast_opt_out, updated_at = now()",
            "banter_opt_out": "INSERT INTO user_rapport (user_id, banter_opt_out) VALUES ($1, $2) ON CONFLICT "
                              "(user_id) DO UPDATE SET banter_opt_out = EXCLUDED.banter_opt_out, updated_at = now()",
        }
        await self.bot.db.pool.execute(statements[column], user_id, value)

    # ---------------------------------------------------------- commands

    @oracle.command(name="roast", description="Allow or stop Oracle roasting you")
    async def roast(self, interaction: discord.Interaction, allow: bool) -> None:
        await self._set_opt(interaction.user.id, "roast_opt_out", not allow)
        text = "roasts enabled. you asked for this." if allow else "fine. no roasting. i'll just be mildly smug."
        await interaction.response.send_message(text, ephemeral=True)

    @oracle.command(name="banter", description="Allow friendly banter aimed at you (off = stricter moderation)")
    async def banter(self, interaction: discord.Interaction, allow: bool) -> None:
        await self._set_opt(interaction.user.id, "banter_opt_out", not allow)
        text = ("banter allowed." if allow else
                "got it. people aiming jokes at you get judged more strictly now.")
        await interaction.response.send_message(text, ephemeral=True)

    @oracle.command(name="forget", description="Delete everything you asked Oracle to remember")
    async def forget(self, interaction: discord.Interaction) -> None:
        await self.bot.db.pool.execute("UPDATE users SET notes_enc = NULL WHERE user_id = $1", interaction.user.id)
        await self.bot.db.pool.execute("DELETE FROM memories WHERE user_id = $1", interaction.user.id)
        self.buffer.forget_user(interaction.user.id)
        self.sessions.drop(interaction.user.id)
        await interaction.response.send_message("wiped. i never knew you. (that part's a joke, the wipe isn't.)",
                                                ephemeral=True)

    @oracle.command(name="memory", description="See Oracle's memory notes about you, or turn memory on/off")
    async def memory(self, interaction: discord.Interaction,
                     action: Literal["show", "on", "off"] = "show") -> None:
        uid = interaction.user.id
        if not self.is_priority(interaction.user):
            await interaction.response.send_message(
                "long-term memory is only for the server's admins, owner and developer. i just remember "
                "the current conversation and anything you ask me to keep.", ephemeral=True)
            return
        if action in ("on", "off"):
            await self.bot.db.pool.execute(
                "INSERT INTO user_rapport (user_id, memory_opt_out) VALUES ($1, $2) "
                "ON CONFLICT (user_id) DO UPDATE SET memory_opt_out = EXCLUDED.memory_opt_out", uid, action == "off")
            if action == "off":
                self.sessions.drop(uid)
            text = ("memory on. i'll keep short notes from our chats." if action == "on" else
                    "memory off. existing notes stay until you `/oracle forget` them.")
            await interaction.response.send_message(text, ephemeral=True)
            return
        notes = await self.load_notes(uid)
        lines = [f"`{n.kind}` {n.text}" for n in notes[-25:]] or ["nothing yet."]
        embed = discord.Embed(title=f"My notes about you ({len(notes)})", description="\n".join(lines)[:4000],
                              color=discord.Color.dark_purple())
        embed.set_footer(text="Unused notes are deleted after 180 days. /oracle forget wipes all of them.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @oracle.command(name="me", description="What Oracle stores about you")
    async def me(self, interaction: discord.Interaction) -> None:
        now = _utcnow()
        row = await self._rapport_row(interaction.user.id)
        facts = await self._facts(interaction.user.id)
        embed = discord.Embed(title="What I know about you", color=discord.Color.dark_purple())
        embed.add_field(name="Tier", value=self._tier(row, now, interaction.user))
        embed.add_field(name="Roasts", value="off" if row and row["roast_opt_out"] else "on")
        embed.add_field(name="Banter", value="off" if row and row["banter_opt_out"] else "on")
        tag = self.tag_for(interaction.user)
        if tag:
            embed.add_field(name="I recognize you as", value=tag, inline=False)
        embed.add_field(name="Things you asked me to remember",
                        value="\n".join(f"• {f}" for f in facts) or "nothing", inline=False)
        embed.set_footer(text="/oracle forget wipes the remembered things.")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot) -> None:
    await bot.add_cog(Chat(bot))
