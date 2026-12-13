"""Column-level encryption for sensitive data at rest (Fernet: AES-128-CBC + HMAC)."""
from __future__ import annotations

from cryptography.fernet import Fernet


class Crypto:
    def __init__(self, key: str) -> None:
        try:
            self._fernet = Fernet(key.encode())
        except ValueError as exc:
            raise ValueError("ENCRYPTION_KEY is not a valid Fernet key") from exc

    def encrypt(self, text: str) -> bytes:
        return self._fernet.encrypt(text.encode("utf-8"))

    def decrypt(self, token: bytes | None) -> str | None:
        if token is None:
            return None
        return self._fernet.decrypt(bytes(token)).decode("utf-8")
