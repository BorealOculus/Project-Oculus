import asyncio

import discord
import pytest
from discord.ext import commands

from core.images import ImageError, clean_name, clean_tags, path_for, sniff, validate, write_file
from core.permissions import PermissionCache

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
GIF = b"GIF89a" + b"\x00" * 20
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 20
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 10


@pytest.mark.parametrize("data,ctype", [(PNG, "image/png"), (GIF, "image/gif"), (JPG, "image/jpeg"),
                                        (WEBP, "image/webp")])
def test_sniff_by_content(data, ctype):
    assert sniff(data)[0] == ctype


@pytest.mark.parametrize("data", [b"MZ\x90\x00 an exe", b"<html>", b"%PDF-1.7", b""])
def test_rejects_non_images(data):
    with pytest.raises(ImageError):
        validate(data, 1000)


def test_size_limit():
    with pytest.raises(ImageError):
        validate(PNG + b"\x00" * 2000, 1000)


def test_names_and_tags():
    assert clean_name("  Rules Banner!! ") == "rules-banner"
    with pytest.raises(ImageError):
        clean_name("!")
    assert clean_tags("laugh, GG  gg lol!") == ["laugh", "gg", "lol"]
    assert clean_tags(None) == []


def test_files_stay_in_their_folder(tmp_path):
    p = write_file(7, PNG, "png", base=tmp_path)
    assert p == path_for(7, "png", tmp_path) and p.read_bytes() == PNG


def test_img_commands_register():
    class FakeDB:
        async def get_setting(self, key, default=None):
            return default

        class pool:
            @staticmethod
            async def fetch(*a):
                return []

    async def run():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        bot.db = FakeDB()
        bot.perms = PermissionCache(db=None, developer_ids=frozenset())
        await bot.load_extension("cogs.images")
        names = {c.qualified_name for c in bot.tree.walk_commands()}
        for c in bot.tree.get_commands():
            c.to_dict(bot.tree)
        await bot.close()
        return names

    names = asyncio.run(run())
    assert {"img add", "img ref", "img store", "img unstore", "img show", "img list", "img remove"} <= names
