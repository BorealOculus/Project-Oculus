import asyncio
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from cogs.casework import BUTTONS, CaseButton, _tier
from core.permissions import PermissionCache
from core.reports import ReportLimiter, low_trust

NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
CFG = {"per_hour": 5, "low_trust_after_rejected": 5, "low_trust_ratio": 0.3}


def test_low_trust_needs_a_track_record():
    assert not low_trust(0, 4, CFG)          # too few rejections to judge
    assert low_trust(0, 6, CFG)              # 1/8 upheld
    assert not low_trust(5, 6, CFG)          # half upheld: fine


def test_report_rate_limit():
    lim = ReportLimiter(per_hour=2)
    assert lim.allow(1, NOW) and lim.allow(1, NOW + timedelta(minutes=1))
    assert not lim.allow(1, NOW + timedelta(minutes=2))
    assert lim.allow(2, NOW)                                     # per person
    assert lim.allow(1, NOW + timedelta(minutes=61, seconds=1))  # window slides


def test_case_button_ids_roundtrip():
    for action in BUTTONS:
        b = CaseButton(action, 42)
        assert b.item.custom_id == f"case:{action}:42"
        m = CaseButton.__discord_ui_compiled_template__.fullmatch(b.item.custom_id)
        assert m and m["action"] == action and int(m["cid"]) == 42
        assert len(b.item.custom_id) <= 100


def test_tier_helper():
    assert _tier({}, 1) == "minor"
    assert _tier({"severity": 3}, 1) == "severe"
    assert _tier({"severity": 1}, 2) == "moderate"


def test_commands_and_context_menu_register():
    class FakeDB:
        async def get_setting(self, key, default=None):
            return default

    async def run():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        bot.db = FakeDB()
        bot.perms = PermissionCache(db=None, developer_ids=frozenset())
        await bot.load_extension("cogs.casework")
        names = {c.qualified_name for c in bot.tree.walk_commands()}
        menus = [c.name for c in bot.tree.get_commands(type=discord.AppCommandType.message)]
        for c in bot.tree.get_commands():
            c.to_dict(bot.tree)
        for t in [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]:
            t.cancel()
        await bot.close()
        return names, menus

    names, menus = asyncio.run(run())
    assert {"mod takeover", "mod release", "mod case", "report"} <= names
    assert menus == ["Report to mods"]
