"""Bilgisayarda kurulu oyunları bulur. Yalnızca okur; mağazaların hiçbir dosyasına ve kaydına yazmaz."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Game:
    name: str
    path: Path
    store: str


_LM, _CU = "HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER"
_UNINSTALL = r"Microsoft\Windows\CurrentVersion\Uninstall"
_PACKAGES = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"


def _registry(root: str, key: str, value: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(getattr(winreg, root), key) as k:
            return str(winreg.QueryValueEx(k, value)[0])
    except OSError:
        return None


def _subkeys(root: str, key: str) -> list[str]:
    if sys.platform != "win32":
        return []
    import winreg

    try:
        with winreg.OpenKey(getattr(winreg, root), key) as k:
            return [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except OSError:
        return []


def _drives() -> list[Path]:
    """Sabit diskler; USB bellek, DVD ve ağ sürücüleri bekletmesin diye atlanır."""
    if sys.platform != "win32":
        return []
    import ctypes

    return [Path(d) for d in os.listdrives() if ctypes.windll.kernel32.GetDriveTypeW(d) == 3]


def _folders(parent: Path) -> list[Path]:
    try:
        return sorted(p for p in parent.iterdir() if os.path.isdir(p))
    except OSError:
        return []


def _bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _xml(path: Path) -> ET.Element | None:
    try:
        return ET.fromstring(_bytes(path))
    except (ET.ParseError, ValueError, LookupError):
        return None


# --- mağazalar ---


def steam_games(steam: Path) -> list[Game]:
    try:
        vdf = (steam / "steamapps" / "libraryfolders.vdf").read_text("utf-8", "replace")
    except OSError:
        return []
    libraries = [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf)] or [steam]
    games = []
    for lib in libraries:
        try:
            manifests = list((lib / "steamapps").glob("appmanifest_*.acf"))
        except OSError:  # okunamayan disk diğer kitaplıkları gizlemesin
            continue
        for acf in manifests:
            try:
                body = acf.read_text("utf-8", "replace")
            except OSError:
                continue
            name = re.search(r'"name"\s+"([^"]+)"', body)
            folder = re.search(r'"installdir"\s+"([^"]+)"', body)
            if name and folder and name.group(1) != "Steamworks Common Redistributables":
                games.append(Game(name.group(1), lib / "steamapps" / "common" / folder.group(1), "Steam"))
    return games


def epic_games(manifests: Path) -> list[Game]:
    games, extras = [], []
    for item in sorted(manifests.glob("*.item")):
        try:
            d = json.loads(item.read_text("utf-8"))
            if d.get("bIsApplication", True):
                # Ek paket (DLC) oyunla aynı klasörü gösterir; sona kalsın ki listede oyunun adı görünsün.
                extra = d.get("MainGameAppName") not in (None, "", d.get("AppName"))
                (extras if extra else games).append(Game(str(d["DisplayName"]), Path(d["InstallLocation"]), "Epic"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return games + extras


def gog_games() -> list[Game]:
    base, games = r"SOFTWARE\WOW6432Node\GOG.com\Games", []
    for i in _subkeys(_LM, base):
        name, path = (_registry(_LM, rf"{base}\{i}", value) for value in ("gameName", "path"))
        if name and path and not _registry(_LM, rf"{base}\{i}", "dependsOn"):  # dolu ise ek paket
            games.append(Game(name, Path(path), "GOG"))
    return games


def amazon_games(database: Path) -> list[Game]:
    if not database.is_file():
        return []
    query = "SELECT ProductTitle, InstallDirectory FROM DbSet WHERE Installed = 1"
    rows: list[tuple[str | None, str | None]] = []
    for mode in ("mode=ro", "immutable=1"):  # ikincisi: Amazon açıkken dosya kilitliyse
        try:
            with closing(sqlite3.connect(f"{database.as_uri()}?{mode}", uri=True, timeout=0.5)) as db:
                rows = db.execute(query).fetchall()
            break
        except sqlite3.Error:
            continue
    return [Game(name or Path(path).name, Path(path), "Amazon") for name, path in rows if path]


def ubisoft_games() -> list[Game]:
    base, games = r"SOFTWARE\WOW6432Node\Ubisoft\Launcher\Installs", []
    for i in _subkeys(_LM, base):
        path = _registry(_LM, rf"{base}\{i}", "InstallDir")
        if path:
            name = _registry(_LM, rf"SOFTWARE\WOW6432Node\{_UNINSTALL}\Uplay Install {i}", "DisplayName")
            games.append(Game(name or Path(path).name, Path(path), "Ubisoft"))
    return games


def ea_games(drives: list[Path]) -> list[Game]:
    """EA kurduğu her oyuna __Installer/installerdata.xml koyar; oyunu ondan tanırız."""
    places: list[tuple[Path, str | None]] = []
    for software in ("SOFTWARE", r"SOFTWARE\WOW6432Node"):
        for i in _subkeys(_LM, rf"{software}\{_UNINSTALL}"):
            path = _registry(_LM, rf"{software}\{_UNINSTALL}\{i}", "InstallLocation")
            if path:
                places.append((Path(path.strip('"')), _registry(_LM, rf"{software}\{_UNINSTALL}\{i}", "DisplayName")))
    for drive in drives:
        for base in (drive, drive / "Program Files", drive / "Program Files (x86)"):
            places += [(p, None) for library in ("EA Games", "Origin Games") for p in _folders(base / library)]
    games = []
    for path, shown in places:
        info = path / "__Installer" / "installerdata.xml"
        if os.path.isfile(info):
            root = _xml(info)
            titles = {t.get("locale"): (t.text or "").strip() for t in root.iter("gameTitle")} if root is not None else {}
            games.append(Game(titles.get("en_US") or shown or path.name, path, "EA"))
    return games


def _gaming_roots(drive: Path) -> list[Path]:
    """Xbox uygulamasının bu diskteki oyun klasörleri: .GamingRoot = "RGBX", sayı, sonra sıfırla biten UTF-16 adlar."""
    names = ["XboxGames"]
    try:
        data = (drive / ".GamingRoot").read_bytes()
        if data[:4] == b"RGBX":
            (count,) = struct.unpack_from("<I", data, 4)
            names += [n for n in data[8:].decode("utf-16-le", "ignore").split("\0")[:count] if n]
    except (OSError, struct.error):
        pass
    return [drive / n.lstrip("\\/") for n in dict.fromkeys(names)]


def xbox_games(drives: list[Path]) -> list[Game]:
    games, seen = [], set()
    for drive in drives:
        for root in _gaming_roots(drive):
            for folder in _folders(root):
                content = folder / "Content"
                if any(os.path.isfile(content / f) for f in ("MicrosoftGame.config", "appxmanifest.xml")):
                    games.append(Game(folder.name, content, "Xbox"))
                    seen.add(_bytes(content / "MicrosoftGame.config"))
    # Kilitli WindowsApps klasöründekiler: yamalanamaz ama listede görünsün, nedeni söylensin.
    for i in _subkeys(_CU, _PACKAGES):
        path = _registry(_CU, rf"{_PACKAGES}\{i}", "PackageRootFolder")
        config = _bytes(Path(path) / "MicrosoftGame.config") if path else b""
        if path and config and config not in seen:  # aynısı XboxGames'te varsa oyun zaten listede
            root = _xml(Path(path) / "MicrosoftGame.config")
            visuals = root.find("ShellVisuals") if root is not None else None
            name = visuals.get("DefaultDisplayName", "") if visuals is not None else ""
            if not name or name.startswith("ms-resource"):
                name = i.split("_")[0].rsplit(".", 1)[-1]
            games.append(Game(name, Path(path), "Xbox"))
    return games


# --- mağazasız kurulan oyunlar ---

_LIBRARIES = ("Games", "Oyunlar", "Oyun", "Game")  # elle kurulan oyunların diskte durduğu klasörler
_NOT_GAMES = re.compile(r"\b(launcher|editor|sdk|redistributable)\b", re.I)
_SIGNS = {
    "unityplayer.dll", "data.win", "steam_api.dll", "steam_api64.dll", "rpg_rt.ldb", "game.rgssad", "game.rgss2a", "game.rgss3a",
}  # fmt: skip


def _is_game(folder: Path) -> bool:
    """Bilinen bir oyun motorunun izi var mı? Yalnız dosya adlarına bakar, hiçbir dosyayı açmaz."""
    try:
        real = os.listdir(folder)
    except OSError:
        return False
    names = {n.lower() for n in real}
    if names & _SIGNS or {"renpy", "game"} <= names or any(n.endswith(".pck") for n in names):
        return True
    if any(os.path.isfile(folder / d / "System.json") for d in ("data", "www/data")):  # RPG Maker
        return True
    if any(n.endswith("_Data") and _unity_data(folder / n) for n in real):
        return True
    return "engine" in names and any(os.path.isdir(p / "Content" / "Paks") for p in _folders(folder))  # Unreal


def _unity_data(folder: Path) -> bool:
    return any(os.path.isfile(folder / f) for f in ("globalgamemanagers", "data.unity3d", "mainData"))


def _inside(path: Path) -> list[Path]:
    """Klasörün kendisi oyunsa o; değilse bir alt klasördeki oyunlar."""
    return [path] if _is_game(path) else [p for p in _folders(path)[:80] if _is_game(p)]


def _programs() -> list[tuple[str, Path]]:
    """Windows'un "Yüklü uygulamalar" listesi: ad ve klasör."""
    programs = []
    for root, software in ((_LM, "SOFTWARE"), (_LM, r"SOFTWARE\WOW6432Node"), (_CU, "Software")):
        for i in _subkeys(root, rf"{software}\{_UNINSTALL}"):
            key = rf"{software}\{_UNINSTALL}\{i}"
            name = (_registry(root, key, "DisplayName") or "").strip()
            place = (_registry(root, key, "InstallLocation") or "").strip().strip('"')
            if not place:  # klasörünü yazmayan kurulum: simgesi oyunun exe'sidir
                icon = re.match(r'"?([^"]+\.exe)', _registry(root, key, "DisplayIcon") or "", re.I)
                place = str(Path(icon.group(1)).parent) if icon else ""
            if name and place and not _NOT_GAMES.search(name):
                programs.append((name, Path(place)))
    return programs


def other_games(drives: list[Path], known: list[Game]) -> list[Game]:
    """Mağazasız kurulan oyunlar. Mağaza oyununun içindeki ya da onu kapsayan klasör yeni oyun sayılmaz."""
    keys = [_key(g.path) for g in known]
    libraries = [d / name for d in drives for name in _LIBRARIES]
    broad = {_key(p) for p in libraries + [Path.home()]}
    broad |= {_key(d / n) for d in drives for n in ("Program Files", "Program Files (x86)", "Users", "ProgramData")}
    windows = _key(Path(os.environ.get("SystemRoot") or r"C:\Windows"))

    def taken(path: Path) -> bool:
        key = _key(path)
        return key in broad or path.parent == path or any(
            (key + os.sep).startswith(k + os.sep) or k.startswith(key + os.sep) for k in keys
        ) or (key + os.sep).startswith(windows + os.sep) or locked(path)  # fmt: skip

    games = []

    def add(name: str, path: Path) -> None:
        if not taken(path):
            games.append(Game(name, path, "Diğer"))
            keys.append(_key(path))

    for name, path in _programs():
        if path.is_absolute() and os.path.isdir(path) and not taken(path) and len(_inside(path)) == 1:
            add(name, path)
    itch = os.environ.get("APPDATA")
    for library in libraries + ([Path(itch, "itch", "apps")] if itch else []):
        for path in _folders(library):
            if _key(path) in keys or _NOT_GAMES.search(path.name):
                continue
            found = _inside(path)
            for game in [path] if len(found) == 1 and not taken(path) else found:
                add(game.name, game)
    return games


def locked(path: Path) -> bool:
    """Windows'un korumalı mağaza klasörü mü? Oradaki dosyaları Windows kendisi korur; bu korumayı aşmayız."""
    return "windowsapps" in (part.lower() for part in Path(os.path.realpath(path)).parts)


def _key(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def owner(games: list[Game], path: Path) -> Game | None:
    """Klasörü bu olan oyun. Xbox oyununda Content'in bir üstü de aynı oyundur."""
    key = _key(path)
    return next((g for g in games if key == _key(g.path) or g.store == "Xbox" and key == _key(g.path.parent)), None)


def with_manual(games: list[Game], folders: list[Path]) -> list[Game]:
    """Elle eklenmiş oyunlar. Mağazada da bulunan, eski adı ve klasörüyle kalır: yedek ve düzeltmeler onlara bağlı."""
    games = list(games)
    for path in folders:
        match = owner(games, path)
        game = Game(path.name, path, match.store if match else "Elle eklendi")
        if match:
            games[games.index(match)] = game
        else:
            games.append(game)
    return games


def installed_games(others: bool = True) -> list[Game]:
    """`others`: mağazasız kurulanlar da aransın mı? Yüzlerce klasöre bakar, yavaş diskte pencereyi bekletebilir."""
    steam = _registry(_CU, r"Software\Valve\Steam", "SteamPath")
    program_data, local_data = os.environ.get("ProgramData"), os.environ.get("LOCALAPPDATA")
    try:
        drives = _drives()
    except OSError:
        drives = []
    # Aynı klasörü iki mağaza gösterirse (Steam'den alınmış EA oyunu gibi) öndeki kazanır.
    finders: list[Callable[[], list[Game]]] = [
        lambda: steam_games(Path(steam)) if steam else [],
        lambda: epic_games(Path(program_data, "Epic", "EpicGamesLauncher", "Data", "Manifests")) if program_data else [],
        gog_games,
        lambda: amazon_games(Path(local_data, "Amazon Games", "Data", "Games", "Sql", "GameInstallInfo.sqlite")) if local_data else [],
        ubisoft_games,
        lambda: ea_games(drives),
        lambda: xbox_games(drives),
    ]
    unique: dict[str, Game] = {}
    for find in finders:
        try:
            found = [(_key(g.path), g) for g in find() if g.path.is_absolute() and os.path.isdir(g.path)]
        except Exception:  # bir mağazanın bozuk kaydı diğerlerini gizlemesin
            continue
        for key, game in found:
            unique.setdefault(key, game)
    if others:
        try:
            unique |= {_key(g.path): g for g in other_games(drives, list(unique.values()))}
        except Exception:  # bozuk bir kayıt mağaza oyunlarını gizlemesin
            pass
    return sorted(unique.values(), key=lambda g: g.name.lower())
