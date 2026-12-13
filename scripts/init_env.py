"""Create .env from .env.example with generated DB passwords and an encryption key.

Never overwrites an existing .env.
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    env = ROOT / ".env"
    if env.exists():
        print(".env already exists; leaving it untouched.")
        return 0

    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    text = text.replace("oracle:CHANGE_ME@", f"oracle:{secrets.token_urlsafe(24)}@", 1)
    text = text.replace("oracle_ro:CHANGE_ME@", f"oracle_ro:{secrets.token_urlsafe(24)}@", 1)
    text = text.replace("ENCRYPTION_KEY=\n", f"ENCRYPTION_KEY={Fernet.generate_key().decode()}\n", 1)
    env.write_text(text, encoding="utf-8")

    print("Created .env with generated database passwords and encryption key.")
    print("Back up ENCRYPTION_KEY somewhere safe. Fill in DISCORD_TOKEN, GUILD_ID, DEVELOPER_IDS.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
