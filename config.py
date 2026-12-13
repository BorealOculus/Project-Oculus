"""Loads and validates settings from .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    discord_token: str
    guild_id: int
    developer_ids: frozenset[int]
    database_url: str
    database_ro_url: str | None
    encryption_key: str
    gemini_api_key: str | None
    model_fast: str
    model_strong: str
    log_dir: Path
    fast_models: tuple[str, ...] = ()
    strong_models: tuple[str, ...] = ()


def _get(name: str) -> str:
    return os.getenv(name, "").strip()


def load_config(env_file: Path | None = None) -> Config:
    load_dotenv(env_file or ROOT / ".env", override=False)

    problems: list[str] = []
    required = ["DISCORD_TOKEN", "GUILD_ID", "DATABASE_URL", "ENCRYPTION_KEY"]
    for name in required:
        if not _get(name):
            problems.append(f"{name} is missing")

    guild_id = 0
    if _get("GUILD_ID"):
        try:
            guild_id = int(_get("GUILD_ID"))
        except ValueError:
            problems.append("GUILD_ID must be a number")

    developer_ids: set[int] = set()
    for part in _get("DEVELOPER_IDS").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            developer_ids.add(int(part))
        except ValueError:
            problems.append(f"DEVELOPER_IDS contains a non-number: {part!r}")

    if "CHANGE_ME" in _get("DATABASE_URL"):
        problems.append("DATABASE_URL still has the CHANGE_ME placeholder password")

    if problems:
        raise ConfigError("Invalid .env:\n  - " + "\n  - ".join(problems))

    def pool(name: str, default: str) -> tuple[str, ...]:
        # Comma-separated, in order of preference: MODEL_STRONG=gemini-3.5-flash,gemini-3.6-flash,...
        return tuple(m.strip() for m in (_get(name) or default).split(",") if m.strip())

    fast = pool("MODEL_FAST", "gemini-3.5-flash-lite")
    strong = pool("MODEL_STRONG", "gemini-3.5-flash")
    return Config(
        discord_token=_get("DISCORD_TOKEN"),
        guild_id=guild_id,
        developer_ids=frozenset(developer_ids),
        database_url=_get("DATABASE_URL"),
        database_ro_url=_get("DATABASE_RO_URL") or None,
        encryption_key=_get("ENCRYPTION_KEY"),
        gemini_api_key=_get("GEMINI_API_KEY") or None,
        model_fast=fast[0],
        model_strong=strong[0],
        log_dir=ROOT / "logs",
        fast_models=fast,
        strong_models=strong,
    )
