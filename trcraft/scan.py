"""Bilgisayardaki oyunları ve bir oyunun metin dosyalarını bulur."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import formats
from .backup import BackupError
from .formats import plain
from .model import FormatError


@dataclass(frozen=True)
class Game:
    name: str
    path: Path
    store: str


@dataclass(frozen=True)
class TextFile:
    rel: str
    count: int  # çevrilecek metin sayısı
    sure: bool  # metin dosyası olduğundan emin miyiz? Değilse seçimsiz gösterilir


@dataclass
class ScanResult:
    files: list[TextFile]
    notes: list[str]
    anticheat: bool = False


# --- oyunlar ---------------------------------------------------------------


def _registry(root: str, key: str, value: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(getattr(winreg, root), key) as k:
            return str(winreg.QueryValueEx(k, value)[0])
    except OSError:
        return None


def steam_games(steam: Path) -> list[Game]:
    try:
        vdf = (steam / "steamapps" / "libraryfolders.vdf").read_text("utf-8", "replace")
    except OSError:
        return []
    libraries = [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf)] or [steam]
    games = []
    for lib in libraries:
        for acf in (lib / "steamapps").glob("appmanifest_*.acf"):
            try:
                body = acf.read_text("utf-8", "replace")
            except OSError:
                continue
            name = re.search(r'"name"\s+"([^"]+)"', body)
            folder = re.search(r'"installdir"\s+"([^"]+)"', body)
            if name and folder and name.group(1) != "Steamworks Common Redistributables":
                path = lib / "steamapps" / "common" / folder.group(1)
                if path.is_dir():
                    games.append(Game(name.group(1), path, "Steam"))
    return games


def epic_games(manifests: Path) -> list[Game]:
    games = []
    for item in manifests.glob("*.item") if manifests.is_dir() else []:
        try:
            d = json.loads(item.read_text("utf-8"))
            path = Path(d["InstallLocation"])
            if path.is_dir() and d.get("bIsApplication", True):
                games.append(Game(d["DisplayName"], path, "Epic"))
        except (OSError, ValueError, KeyError):
            continue
    return games


def _gog_games() -> list[Game]:
    if sys.platform != "win32":
        return []
    import winreg

    base, games = r"SOFTWARE\WOW6432Node\GOG.com\Games", []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            ids = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except OSError:
        return []
    for i in ids:
        name = _registry("HKEY_LOCAL_MACHINE", rf"{base}\{i}", "gameName")
        path = _registry("HKEY_LOCAL_MACHINE", rf"{base}\{i}", "path")
        if name and path and Path(path).is_dir():
            games.append(Game(name, Path(path), "GOG"))
    return games


def installed_games() -> list[Game]:
    steam = _registry("HKEY_CURRENT_USER", r"Software\Valve\Steam", "SteamPath")
    games = steam_games(Path(steam)) if steam else []
    program_data = os.environ.get("ProgramData")
    if program_data:
        games += epic_games(Path(program_data) / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests")
    games += _gog_games()
    unique = {str(g.path).lower(): g for g in games}
    return sorted(unique.values(), key=lambda g: g.name.lower())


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
_HINT = re.compile(r"locali[sz]|lang|i18n|l10n|translat|string|dialog|subtitle|text|english|quest|story|conversation", re.I)
_BUNDLE_HINT = re.compile(r"locali[sz]|lang|string|text|dialog|i2|data\.unity3d$", re.I)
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
    result.anticheat = any(re.match(r"(easyanticheat|battleye|eac_)", p, re.I) for p in _top_names(game_dir))
    todo = []
    for path in every:
        if not formats.module_for(path.name) or _SKIP_FILES.match(path.name):
            continue
        rel = path.relative_to(game_dir)
        if _language(rel) != "other":
            todo.append((path, rel))
    problems: dict[str, str] = {}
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
        sure = special or _language(rel) == "en" or bool(_HINT.search(name))
        result.files.append(TextFile(name, len(units), sure))
    result.files.sort(key=lambda f: (not f.sure, -f.count))
    _add_notes(result, problems)
    return result


def _top_names(game_dir: Path) -> list[str]:
    names = []
    for base, dirs, files in os.walk(game_dir):
        names += dirs + files
        if len(Path(base).relative_to(game_dir).parts) >= 2:
            dirs.clear()
    return names


def _add_notes(result: ScanResult, problems: dict[str, str]) -> None:
    if not any(f.sure for f in result.files):
        result.notes += [f"{file}: {why}" for why, file in problems.items()][:3]
    if any(re.search(r"\.(bundle|ab)$", f.rel, re.I) for f in result.files):
        result.notes.append("Bazı oyunlar değişen .bundle dosyasını reddeder. Oyun açılmazsa orijinale döndür.")
