"""Oyunun kendi yazı tiplerinde Türkçe harfler var mı?"""

from __future__ import annotations

import os
from pathlib import Path

from PIL import ImageFont

TURKISH = "ğĞıİşŞ"
_MAX_SIZE = 40_000_000
_NO_CHAR = "\uffff"  # hiçbir yazı tipinde bulunmaz; yerine "harf yok" kutusu çizilir
# Tarayıcıyla çalışan oyunlar (RPG Maker MV/MZ gibi) eksik harfi Windows'un yazı tipinden alır.
_BROWSER = {"nw.dll", "nw_elf.dll", "chrome_100_percent.pak"}


def missing(game: Path) -> bool:
    """Oyunun açıkta duran yazı tiplerinden birinde Türkçe harf eksikse True. Yazı tipi bulunamazsa False."""
    fonts: list[Path] = []
    for folder, _dirs, files in os.walk(game):
        if _BROWSER & {f.lower() for f in files}:
            return False
        fonts += [Path(folder, f) for f in files if f.lower().endswith((".ttf", ".otf"))]
    return any(_lacks(f) for f in fonts)


def _lacks(path: Path) -> bool:
    try:
        if path.stat().st_size > _MAX_SIZE:
            return False
        font = ImageFont.truetype(str(path), 32, layout_engine=ImageFont.Layout.BASIC)

        def look(char: str) -> tuple[tuple[int, int], bytes]:
            mask = font.getmask(char)
            return mask.size, bytes(mask)

        empty = {look(_NO_CHAR), look(" ")}
        if any(look(c) in empty for c in "AEaeo"):  # simge ya da başka alfabe yazı tipi
            return False
        return any(look(c) in empty for c in TURKISH)
    except (OSError, ValueError):
        return False
