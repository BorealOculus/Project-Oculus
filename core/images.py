"""Image library helpers: validation by content (not extension), names, storage paths."""
from __future__ import annotations

import re
from pathlib import Path

IMAGE_DIR = Path(__file__).resolve().parent.parent / "data" / "images"

# (content type, extension, check)
_SIGNATURES = [
    ("image/png", "png", lambda b: b.startswith(b"\x89PNG\r\n\x1a\n")),
    ("image/jpeg", "jpg", lambda b: b.startswith(b"\xff\xd8\xff")),
    ("image/gif", "gif", lambda b: b[:6] in (b"GIF87a", b"GIF89a")),
    ("image/webp", "webp", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"),
]
_NAME = re.compile(r"[^a-z0-9_-]+")


class ImageError(ValueError):
    pass


def sniff(data: bytes) -> tuple[str, str]:
    """(content_type, extension) from the file's bytes, or ImageError."""
    for content_type, ext, check in _SIGNATURES:
        if check(data[:16]):
            return content_type, ext
    raise ImageError("That isn't a PNG, JPEG, GIF or WebP image.")


def validate(data: bytes, max_bytes: int) -> tuple[str, str]:
    if not data:
        raise ImageError("The file is empty.")
    if len(data) > max_bytes:
        raise ImageError(f"Too big ({len(data) / 1_048_576:.1f} MB, max {max_bytes / 1_048_576:.0f} MB).")
    return sniff(data)


def clean_name(name: str) -> str:
    cleaned = _NAME.sub("-", name.strip().lower()).strip("-")[:40]
    if len(cleaned) < 2:
        raise ImageError("Names need at least 2 letters or digits (a-z, 0-9, - and _).")
    return cleaned


def clean_tags(tags: str | None) -> list[str]:
    if not tags:
        return []
    out = []
    for t in re.split(r"[,\s]+", tags.lower()):
        t = _NAME.sub("", t)[:20]
        if t and t not in out:
            out.append(t)
    return out[:8]


def path_for(image_id: int, ext: str, base: Path = IMAGE_DIR) -> Path:
    return base / f"{image_id}.{ext}"


def write_file(image_id: int, data: bytes, ext: str, base: Path = IMAGE_DIR) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    path = path_for(image_id, ext, base)
    path.write_bytes(data)
    return path
