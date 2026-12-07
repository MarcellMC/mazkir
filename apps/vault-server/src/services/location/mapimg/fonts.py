"""Fonts for map images. A missing file falls back to Pillow's default font; nothing here raises."""

from __future__ import annotations

from functools import lru_cache

from PIL import ImageFont

REGULAR = "/usr/share/fonts/noto/NotoSans-Regular.ttf"
BOLD = "/usr/share/fonts/noto/NotoSans-Bold.ttf"
HEBREW_BOLD = "/usr/share/fonts/noto/NotoSansHebrew-Bold.ttf"


def has_hebrew(text: str) -> bool:
    return any("֐" <= ch <= "׿" for ch in text or "")


@lru_cache(maxsize=256)
def _load(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        try:
            return ImageFont.load_default(size)
        except Exception:
            return ImageFont.load_default()


def font(size: int, bold: bool = True, text: str = ""):
    """Bold (or regular) Noto Sans; Noto Sans Hebrew for text with Hebrew letters."""
    if has_hebrew(text):
        return _load(HEBREW_BOLD, int(size))
    return _load(BOLD if bold else REGULAR, int(size))
