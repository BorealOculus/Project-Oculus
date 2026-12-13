"""Loads the cogs into a bot (no network) and checks the slash-command tree builds."""
import asyncio

import discord
from discord.ext import commands

from core.permissions import PermissionCache


class FakeDB:
    async def get_setting(self, key, default=None):
        return default


def test_command_tree_builds():
    async def run():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        bot.db = FakeDB()
        bot.perms = PermissionCache(db=None, developer_ids=frozenset())
        bot.special_users = {}
        for ext in ("cogs.admin", "cogs.dev", "cogs.chat"):  # moderation/knowledge need a DB; covered elsewhere
            await bot.load_extension(ext)
        names = {c.qualified_name for c in bot.tree.walk_commands()}
        payloads = [c.to_dict(bot.tree) for c in bot.tree.get_commands()]  # validates option schemas
        await bot.close()
        return names, payloads

    names, payloads = asyncio.run(run())
    for expected in ["config role", "config channel set", "config steward add", "config review-channel",
                     "config special set", "config special list",
                     "dev status", "dev sql", "dev retention run", "dev user purge", "dev hold",
                     "dev rapport set", "dev scan", "dev setting show", "dev setting set", "oracle roast", "oracle banter", "oracle forget", "oracle me"]:
        assert expected in names, expected
    assert len(payloads) == 3
