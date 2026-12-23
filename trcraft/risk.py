"""Yamadan önce riskleri bulur: hile koruması, çevrim içi oyun, açık oyun, yazılamayan dosya."""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Risk:
    anticheat: str = ""  # "Easy Anti-Cheat" gibi; boşsa bulunamadı
    online: bool = False  # hile koruması bulunamadı ama çok oyunculu ağ kütüphanesi var


# Desenler küçük harfli adın TAMAMIYLA eşleşir; klasör adlarının sonunda "/" vardır.
# Kaynak: SteamDB FileDetectionRuleSets (rules.ini) ve koruma üreticilerinin bilinen dosya adları.
_ANTICHEAT = {
    "Easy Anti-Cheat": r"easyanticheat(_eos)?/|easyanticheat(_eos)?_setup\.exe|easyanticheat(_eos|_x64|_x86)?\.(dll|exe)"
    r"|eac_server64\.dll|start_protected_game\.exe",
    "BattlEye": r"battleye/|beservice(_x64)?\.exe|.+_be\.exe|beclient(_x64|_x86)?\.dll",
    "EA AntiCheat": r"eaanticheat\..*(exe|dll)",
    "nProtect GameGuard": r"gameguard/|gameguard\.des|gamemon(64)?\.des",
    "XIGNCODE3": r"xigncode3?/|.+\.xem",
    "Riot Vanguard": r"riot vanguard/|vgk\.sys|vgc\.exe",
    "PunkBuster": r"punkbuster/|pnkbstr[ab]\.exe|pbsvc\.exe|pbsv\.dll",
    "FACEIT": r"faceit ac/|faceit\.sys|faceitservice\.exe",
    "EQU8": r"equ8/|equ8_conf\.json",
    "AntiCheat Expert (ACE)": r"anticheatexpert/|aceantibotclient/|ace-base\.sys|ace-setup64\.exe|sguard64\.exe",
    "HoYoverse koruması": r"mhyprot\w*\.(sys|dll)|hoyokprotect\.sys",
}
_PATTERNS = {name: re.compile(pattern) for name, pattern in _ANTICHEAT.items()}
_NETWORK = re.compile(
    r"(photon3unity3d|photon3dotnet|photonrealtime|photonunitynetworking|photonclient|fusion\.runtime"
    r"|mirror|unity\.netcode\.runtime|fishnet\.runtime)\.dll"
)
# Yalnız oyun klasörünün adından anlaşılanlar
_BY_FOLDER = {
    "valorant": "Riot Vanguard",
    "league of legends": "Riot Vanguard",
    "counter-strike global offensive": "VAC",
    "counter-strike source": "VAC",
    "team fortress 2": "VAC",
    "dota 2 beta": "VAC",
    "left 4 dead": "VAC",
    "left 4 dead 2": "VAC",
    "day of defeat source": "VAC",
    "half-life 2 deathmatch": "VAC",
    "garrysmod": "VAC",
}
# Klasör adı değişmiş olsa da VAC'li Valve oyununu ele veren dosyalar
_VAC_FILES = (
    "game/csgo/gameinfo.gi", "game/dota/gameinfo.gi", "tf/gameinfo.txt", "left4dead/gameinfo.txt",
    "left4dead2/gameinfo.txt", "garrysmod/gameinfo.txt", "cstrike/gameinfo.txt", "cstrike/liblist.gam",
    "czero/liblist.gam", "dod/gameinfo.txt", "dod/liblist.gam",
)  # fmt: skip


def _names(game_dir: Path) -> Iterator[str]:
    """En çok 3 düzeydeki adlar (küçük harf). Unreal'ın Binaries/Win64 klasörünün içine de bakılır."""
    root = os.fspath(game_dir)
    for base, dirs, files in os.walk(root):
        parts = Path(os.path.relpath(base, root)).parts
        yield from (d.lower() + "/" for d in dirs)
        yield from (f.lower() for f in files)
        if len(parts) >= 2:
            # Unreal: <Oyun>/Binaries/Win64 — korumanın dosyaları çoğunlukla burada
            dirs[:] = [d for d in dirs if len(parts) == 2 and parts[1].lower() == "binaries" and d.lower() == "win64"]


def look(game_dir: Path) -> Risk:
    """Yalnız dosya ve klasör adlarına bakar; hiçbir dosyayı açmaz."""
    names = set(_names(game_dir))
    for anticheat, pattern in _PATTERNS.items():
        if any(pattern.fullmatch(n) for n in names):
            return Risk(anticheat)
    folder = Path(os.path.abspath(game_dir))
    for name in (folder.name.lower(), folder.parent.name.lower()):  # VALORANT\live
        if name in _BY_FOLDER:
            return Risk(_BY_FOLDER[name])
    if any((folder / file).is_file() for file in _VAC_FILES):
        return Risk("VAC")
    return Risk(online=any(_NETWORK.fullmatch(n) for n in names))


def _normal(path: str | Path) -> str:
    """Karşılaştırma için yol: kısa (8.3) adlar açılır, Windows'ta harf büyüklüğü yok sayılır."""
    return os.path.normcase(os.path.realpath(path))


def _process_paths() -> Iterator[str]:
    """Windows'ta çalışan süreçlerin exe yolları (yalnız sınırlı sorgu izniyle)."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.K32EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    ids, used = (wintypes.DWORD * 16384)(), wintypes.DWORD()
    if not kernel.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(used)):
        return
    buffer = ctypes.create_unicode_buffer(32768)
    for pid in ids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            size = wintypes.DWORD(len(buffer))
            if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                yield buffer.value
        finally:
            kernel.CloseHandle(handle)


def running(game_dir: Path) -> str:
    """Oyun klasöründen çalışan bir exe'nin adı; yoksa (ya da Windows değilse) boş."""
    if sys.platform != "win32":
        return ""
    root = os.path.join(_normal(game_dir), "")
    for path in _process_paths():
        if _normal(path).startswith(root):
            return os.path.basename(path)
    return ""


def blocked(paths: list[Path]) -> Path | None:
    """Yazılamayan ilk dosya (salt okunur, izin yok, kilitli). İçeriğe ve tarihe dokunmaz."""
    for path in paths:
        try:
            if not os.stat(path).st_mode & stat.S_IWRITE:
                return path
            os.close(os.open(path, os.O_RDWR))
        except FileNotFoundError:
            continue
        except OSError:
            return path
    return None
