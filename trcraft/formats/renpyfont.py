"""Ren'Py: .rpa içindeki yazı tiplerine eksik Türkçe harfler.

Arşive dokunulmaz: genişletilen yazı tipi game/ altına aynı yolla yeni dosya olarak konur
(Ren'Py açık dosyayı arşivden önce okur). Açıkta duran yazı tipleri burada işlenmez.
"""

from __future__ import annotations

import io
import os
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from ..model import FontFix, FormatError
from . import renpy

# harf -> türetildiği harf; taban harfi olmayan yazı tipinde o harf aranmaz
BASES = dict(zip("ğĞıİşŞçÇöÖüÜ", "gGiIsScCoOuU", strict=True))
_EXTENSIONS = (".ttf", ".otf", ".ttc", ".otc")


def missing(chars) -> str:
    """Kod noktaları kümesinde eksik Türkçe harfler. Simge ya da başka alfabe yazı tipinde boş."""
    if ord("A") not in chars or ord("E") not in chars:
        return ""
    return "".join(c for c, base in BASES.items() if ord(base) in chars and ord(c) not in chars)


def lacking(data: bytes) -> str:
    """TTF/OTF/TTC içeriğinde eksik Türkçe harfler. Okunamazsa FormatError."""
    from fontTools.ttLib import TTCollection, TTFont

    try:
        stream = io.BytesIO(data)
        fonts = TTCollection(stream).fonts if data[:4] == b"ttcf" else [TTFont(stream)]
        found = "".join(missing(font.getBestCmap() or {}) for font in fonts)
    except Exception as e:  # güvenilmez veri
        raise FormatError("Yazı tipi okunamadı") from e
    return "".join(c for c in BASES if c in found)


def extend(data: bytes) -> bytes:
    """ttf.extend + sonucun gerçekten harfli olduğunun denetimi."""
    from .. import ttf

    try:
        out = ttf.extend(data)
    except FormatError:
        raise
    except Exception as e:
        raise FormatError(f"Yazı tipine harf eklenemedi: {e}") from e
    if lacking(out):
        raise FormatError("Yazı tipine harf eklenemedi")
    return out


def _game_dir(archive: PurePosixPath) -> PurePosixPath:
    """Arşivdeki adların göreli olduğu game klasörü."""
    for folder in archive.parents:
        if folder.name.lower() == "game":
            return folder
    return archive.parent


def _safe(name: str) -> PurePosixPath | None:
    """Arşivden gelen ad güvenilmez: oyun klasörünün dışına çıkamaz."""
    name = name.replace("\\", "/")
    parts = name.split("/")
    bad = any(p in ("", ".", "..") or p != p.rstrip(". ") or set(p) & set(':*?"<>|\0') for p in parts)
    return None if bad else PurePosixPath(name)


def _archives(game: Path) -> list[Path]:
    found = []
    for folder, _dirs, files in os.walk(game):
        found += [Path(folder, f) for f in files if f.lower().endswith(".rpa")]
    # Ren'Py aynı adlı dosyada alfabede sonra gelen arşivi okur.
    return sorted(found, key=lambda p: p.name.lower(), reverse=True)


def fixes(game: Path, read: Callable[[str], bytes | None]) -> Iterator[FontFix]:
    game = Path(game)
    done: set[str] = set()
    for archive in _archives(game):
        try:
            with archive.open("rb") as f:
                index, key = renpy.rpa_index(f)
                base = _game_dir(PurePosixPath(archive.relative_to(game).as_posix()))
                for name, chunks in index.items():
                    inner = _safe(str(name))
                    if inner is None or inner.suffix.lower() not in _EXTENSIONS or "renpy" in inner.parts:
                        continue
                    rel = str(base / inner)
                    if rel.lower() in done:
                        continue
                    done.add(rel.lower())
                    if read(rel) is not None:  # açıkta aynı dosya var: onu ttf tarafı işler
                        continue
                    fix = _fix(rel, f, chunks, key)
                    if fix is not None:
                        yield fix
        except (OSError, FormatError):  # tanınmayan arşiv
            continue


def _fix(rel: str, f, chunks: list, key: int) -> FontFix | None:
    try:
        data = renpy.rpa_entry(f, chunks, key)
        lacks = lacking(data)
    except FormatError:
        return None
    if not lacks:
        return None
    return FontFix(rel, lacks, lambda _current: extend(data), adds=True)
