"""Bir oyunun metin dosyalarını bulur."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import formats, risk
from .backup import BackupError
from .formats import plain
from .model import FormatError
from .risk import Risk


@dataclass(frozen=True)
class TextFile:
    rel: str
    count: int  # çevrilecek metin sayısı
    sure: bool  # metin dosyası olduğundan emin miyiz? Değilse seçimsiz gösterilir


@dataclass
class ScanResult:
    files: list[TextFile]
    notes: list[str]
    risk: Risk = field(default_factory=Risk)


# --- metin dosyaları -------------------------------------------------------

_SKIP_DIRS = {
    "managed", "monobleedingedge", "mono", "il2cpp_data", "node_modules", "_commonredist", "redist", "__installer",
    "directx", "engine", "licenses", "license", "crashpad", "locales", "swiftshader", "plugins", "shaders", "lib",
    "logs", "saves", "save", "crashes", ".git", "__pycache__", "tl", "js", "fonts", "easyanticheat", "battleye",
}  # fmt: skip
_SKIP_FILES = re.compile(
    r"(package(-lock)?|manifest|catalog|settings|config|globalgamemanagers|steam_appid|installscript|runtimeconfig"
    r"|scriptingassemblies|runtimeinitializeonloads|boot|app\.info|readme.*|license.*|licence.*|changelog.*|credits.*"
    r"|eula.*|third.?party.*|requirements|engine|input|graphics|gameusersettings|unitycrash.*)(\.\w+)*$",
    re.I,
)
_PLACE = re.compile(r"local(?:e|i[sz])|lang|i18n|l10n|translat", re.I)  # çevirilerin durduğu yer
_HINT = re.compile(r"string|dialog|subtitle|text|english|quest|story|conversation", re.I)
_REFERENCE = re.compile(r"\$\w+")  # metnin kendisi değil, başka dosyadaki metnin adı
_BUNDLE_HINT = re.compile(r"local(?:e|i[sz])|lang|string|text|dialog|i2|data\.unity3d$", re.I)
_ALWAYS_SURE = {".rpy", ".rpyc", ".rpa", ".pak", ".po", ".srt", ".vtt", ".locres", ".resx", ".strings", ".lang"}
_MAX_TEXT = 64 * 1024 * 1024
_MAX_ENGINE = 2 * 1024 * 1024 * 1024


def _language(rel: Path) -> str | None:
    """Dosya yolundaki dil: 'lang/de.json' -> other, 'strings_english.txt' -> en."""
    labels = [rel.stem, *reversed(rel.parent.parts)]
    if rel.stem.count("."):
        labels.insert(0, rel.stem.rsplit(".", 1)[1])
    for label in labels:
        found = plain.language_of(label)
        if found:
            return found
    return None


def _walk(root: Path) -> list[Path]:
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP_DIRS)
        out += [Path(base) / f for f in sorted(files)]
    return out


def find_text_files(
    game_dir: Path,
    original: Callable[[str], Path] | None = None,
    progress: Callable[[float, str], None] = lambda f, s: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> ScanResult:
    """`original` yamalı oyunda bir dosyanın özgün halinin yolunu verir (Backup.original_path)."""
    original = original or (lambda rel: game_dir / rel)
    formats.forget()
    every = _walk(game_dir)
    result = ScanResult([], [])
    result.risk = risk.look(game_dir)
    todo = []
    for path in every:
        if not formats.module_for(path.name) or _SKIP_FILES.match(path.name):
            continue
        rel = path.relative_to(game_dir)
        if _language(rel) != "other":
            todo.append((path, rel))
    problems: dict[str, str] = {}
    placed = 0  # dil dosyalarındaki metin sayısı
    for i, (path, rel) in enumerate(todo):
        if cancelled():
            break
        name = rel.as_posix()
        progress(i / len(todo), name)
        ext = path.suffix.lower()
        is_gamemaker = formats.GAMEMAKER_FILE.match(path.name) is not None
        is_unity = formats.UNITY_FILE.match(path.name) is not None
        if is_unity and ext in {".bundle", ".ab", ".assetbundle"} and not _BUNDLE_HINT.search(name):
            continue
        try:
            limit = _MAX_ENGINE if is_unity or is_gamemaker else _MAX_TEXT
            if ext not in {".pak", ".rpa"} and not 0 < path.stat().st_size <= limit:
                continue
            found = formats.extract(name, path, original(name))
        except FormatError as e:
            if ext in {".pak", ".rpa"} or is_gamemaker:
                problems[str(e)] = path.name
            continue
        except (OSError, BackupError):
            continue
        units = [u for u in found if plain.looks_translatable(u.text)]
        rpgmaker = ext == ".json" and plain.RPGMAKER_FILE.match(path.name) and rel.parent.name == "data"
        special = is_unity or is_gamemaker or ext in _ALWAYS_SURE or bool(rpgmaker)
        if len(units) < (1 if special else 3):
            continue
        place = _language(rel) == "en" or bool(_PLACE.search(name))
        data = sum(bool(_REFERENCE.fullmatch(u.text)) for u in found) > len(units)
        sure = special or not data and (place or bool(_HINT.search(name)))
        if place and sure and not special:
            placed += len(units)
        result.files.append(TextFile(name, len(units), sure))
    # Metinleri ayrı dil dosyalarında duran GameMaker oyununun data.win dosyasında kodun kendi yazıları kalır.
    result.files = [
        replace(f, sure=False) if f.count <= placed and formats.GAMEMAKER_FILE.match(Path(f.rel).name) else f for f in result.files
    ]
    result.files.sort(key=lambda f: (not f.sure, -f.count))
    _add_notes(result, problems)
    return result


def _add_notes(result: ScanResult, problems: dict[str, str]) -> None:
    if not any(f.sure for f in result.files):
        result.notes += [f"{file}: {why}" for why, file in problems.items()][:3]
    if any(re.search(r"\.(bundle|ab)$", f.rel, re.I) for f in result.files):
        result.notes.append("Unity paketlerinin değişiklik denetimi yamalarken kapatılır. Oyun yine de açılmazsa orijinale döndür.")
