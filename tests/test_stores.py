"""Mağaza kayıtları taklit edilir; gerçek mağazalar kurulu olmadan da her biri denenir."""

import json
import os
import sqlite3
import struct
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from trcraft import stores

NODE = r"SOFTWARE\WOW6432Node"
UNINSTALL = r"Microsoft\Windows\CurrentVersion\Uninstall"


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """Sahte bilgisayar: `keys[(kök, anahtar)] = {değer adı: değer}`, tek disk = tmp_path/disk."""
    keys: dict[tuple[str, str], dict[str, str]] = {}

    def subkeys(root, key):
        return [k[len(key) + 1 :] for r, k in keys if r == root and k.startswith(key + "\\") and "\\" not in k[len(key) + 1 :]]

    monkeypatch.setattr(stores, "_registry", lambda root, key, value: keys.get((root, key), {}).get(value))
    monkeypatch.setattr(stores, "_subkeys", subkeys)
    disk = tmp_path / "disk"
    disk.mkdir()
    monkeypatch.setattr(stores, "_drives", lambda: [disk])
    monkeypatch.setenv("ProgramData", str(tmp_path / "pd"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "ld"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "ad"))
    return keys, disk


def folder(path: Path, *files: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for f in files:
        (path / f).parent.mkdir(parents=True, exist_ok=True)
        (path / f).write_text("<x/>", "utf-8")
    return path


def steam(keys, disk: Path, name: str, installdir: str) -> Path:
    lib = disk / "steam"
    game = folder(lib / "steamapps/common" / installdir)
    (lib / "steamapps/libraryfolders.vdf").write_text('"0" { "path" "%s" }' % str(lib).replace("\\", "\\\\"), "utf-8")
    (lib / f"steamapps/appmanifest_{installdir}.acf").write_text(f'"name" "{name}"\n"installdir" "{installdir}"', "utf-8")
    keys["HKEY_CURRENT_USER", r"Software\Valve\Steam"] = {"SteamPath": str(lib)}
    return game


def epic(tmp: Path, file: str, **body) -> None:
    folder(tmp / "pd/Epic/EpicGamesLauncher/Data/Manifests").joinpath(file).write_text(json.dumps(body), "utf-8")


def amazon(tmp: Path, *rows) -> Path:
    path = folder(tmp / "ld/Amazon Games/Data/Games/Sql") / "GameInstallInfo.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE DbSet (Id TEXT, ProductTitle TEXT, InstallDirectory TEXT, Installed INTEGER)")
        db.executemany("INSERT INTO DbSet VALUES ('x', ?, ?, ?)", rows)
    return path


def found() -> list[tuple[str, str]]:
    return [(g.name, g.store) for g in stores.installed_games()]


def test_every_store_is_found(pc, tmp_path):
    keys, disk = pc
    steam(keys, disk, "A Steam", "A")
    epic(tmp_path, "1.item", DisplayName="B Epic", InstallLocation=str(folder(disk / "B")), AppName="b", MainGameAppName="b")
    keys["HKEY_LOCAL_MACHINE", rf"{NODE}\GOG.com\Games\1"] = {"gameName": "C GOG", "path": str(folder(disk / "C"))}
    amazon(tmp_path, ("D Amazon", str(folder(disk / "D ğış")), 1), ("Silinmiş", str(folder(disk / "D2")), 0))
    keys["HKEY_LOCAL_MACHINE", rf"{NODE}\Ubisoft\Launcher\Installs\7"] = {"InstallDir": folder(disk / "E").as_posix() + "/"}
    keys["HKEY_LOCAL_MACHINE", rf"{NODE}\{UNINSTALL}\Uplay Install 7"] = {"DisplayName": "E Ubisoft"}
    ea = folder(disk / "F", "__Installer/installerdata.xml")
    keys["HKEY_LOCAL_MACHINE", rf"SOFTWARE\{UNINSTALL}\{{guid}}"] = {"DisplayName": "F EA", "InstallLocation": str(ea) + os.sep}
    keys["HKEY_LOCAL_MACHINE", rf"SOFTWARE\{UNINSTALL}\Tarayıcı"] = {"DisplayName": "Oyun değil", "InstallLocation": str(disk)}
    folder(disk / "XboxGames/G Xbox/Content", "MicrosoftGame.config")
    folder(disk / "XboxGames/GameSave")
    assert found() == [
        ("A Steam", "Steam"), ("B Epic", "Epic"), ("C GOG", "GOG"), ("D Amazon", "Amazon"),
        ("E Ubisoft", "Ubisoft"), ("F EA", "EA"), ("G Xbox", "Xbox"),
    ]  # fmt: skip


def test_nothing_installed(pc):
    assert found() == []


def test_same_folder_is_listed_once_under_steam(pc):
    keys, disk = pc
    game = steam(keys, disk, "Titan", "Titan")
    folder(game, "__Installer/installerdata.xml")
    keys["HKEY_LOCAL_MACHINE", rf"{NODE}\{UNINSTALL}\t"] = {"DisplayName": "Titan EA", "InstallLocation": str(game) + os.sep}
    assert found() == [("Titan", "Steam")]


def test_add_ons_do_not_replace_the_game(pc, tmp_path):
    keys, disk = pc
    game = str(folder(disk / "B"))
    epic(tmp_path, "1.item", DisplayName="B Ek Paket", InstallLocation=game, AppName="dlc", MainGameAppName="b")
    epic(tmp_path, "2.item", DisplayName="B", InstallLocation=game, AppName="b", MainGameAppName="b")
    base = rf"{NODE}\GOG.com\Games"
    keys["HKEY_LOCAL_MACHINE", rf"{base}\1"] = {"gameName": "C Ek", "path": str(folder(disk / "C")), "dependsOn": "2"}
    keys["HKEY_LOCAL_MACHINE", rf"{base}\2"] = {"gameName": "C", "path": str(disk / "C"), "dependsOn": ""}
    assert found() == [("B", "Epic"), ("C", "GOG")]


def test_removed_games_and_broken_records_are_skipped(pc, tmp_path, monkeypatch):
    keys, disk = pc
    epic(tmp_path, "1.item", DisplayName="Yok", InstallLocation=str(disk / "yok"))
    epic(tmp_path, "2.item", DisplayName="Bozuk", InstallLocation=None)
    (tmp_path / "pd/Epic/EpicGamesLauncher/Data/Manifests/3.item").write_text("[1]", "utf-8")
    folder(tmp_path / "ld/Amazon Games/Data/Games/Sql", "GameInstallInfo.sqlite")  # veritabanı değil
    (disk / ".GamingRoot").write_bytes(b"RGBX\x01")
    folder(disk / "XboxGames/Sağlam/Content", "appxmanifest.xml")
    monkeypatch.setattr(stores, "ubisoft_games", lambda: 1 / 0)
    assert found() == [("Sağlam", "Xbox")]


def test_amazon_database_open_elsewhere(pc, tmp_path):
    _, disk = pc
    path = amazon(tmp_path, ("D", str(folder(disk / "D")), 1))
    before = path.read_bytes()
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN EXCLUSIVE")
        start = time.monotonic()
        assert found() == [("D", "Amazon")]
        assert time.monotonic() - start < 3
    assert path.read_bytes() == before


def test_ea_title_and_default_folder(pc):
    _, disk = pc
    game = folder(disk / "Program Files/EA Games/klasör", "__Installer/installerdata.xml")
    xml = '<?xml version="1.0" encoding="utf-16"?><D><gameTitles><gameTitle locale="de_DE">Nein</gameTitle>' \
        '<gameTitle locale="en_US">Sims™ 9</gameTitle></gameTitles></D>'  # fmt: skip
    (game / "__Installer/installerdata.xml").write_bytes(xml.encode("utf-16"))
    folder(disk / "EA Games/oyun değil")
    assert found() == [("Sims™ 9", "EA")]


def test_xbox_custom_folder(pc):
    _, disk = pc
    names = "Oyunlarım\\Xbox\0".encode("utf-16-le")
    (disk / ".GamingRoot").write_bytes(b"RGBX" + struct.pack("<I", 1) + names)
    assert stores._gaming_roots(disk)[1:] == [disk / "Oyunlarım\\Xbox"]
    folder(disk / "Oyunlarım\\Xbox" / "Forza/Content", "MicrosoftGame.config")
    assert found() == [("Forza", "Xbox")]


def test_store_game_in_locked_folder_is_listed_and_marked(pc):
    keys, disk = pc
    game = folder(disk / "Program Files/WindowsApps/Firma.Oyun_1.0_x64__abc")
    (game / "MicrosoftGame.config").write_text('<Game><ShellVisuals DefaultDisplayName="Kilitli Oyun"/></Game>', "utf-8")
    keys["HKEY_CURRENT_USER", rf"{stores._PACKAGES}\Firma.Oyun_1.0_x64__abc"] = {"PackageRootFolder": str(game)}
    calc = folder(disk / "Program Files/WindowsApps/Hesap_1", "appxmanifest.xml")
    keys["HKEY_CURRENT_USER", rf"{stores._PACKAGES}\Hesap_1"] = {"PackageRootFolder": str(calc)}
    assert found() == [("Kilitli Oyun", "Xbox")]
    assert stores.locked(game)
    assert not stores.locked(disk / "XboxGames/Oyun/Content")


@pytest.mark.skipif(sys.platform != "win32", reason="yalnız Windows")
def test_real_windows_registry_and_drives():
    import winreg

    base = r"Software\TrCraftDeneme"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\ğ1") as k:
            winreg.SetValueEx(k, "yol", 0, winreg.REG_SZ, "C:\\Oyun")
        assert stores._subkeys("HKEY_CURRENT_USER", base) == ["ğ1"]
        assert stores._registry("HKEY_CURRENT_USER", rf"{base}\ğ1", "yol") == "C:\\Oyun"
        assert stores._registry("HKEY_CURRENT_USER", rf"{base}\yok", "yol") is None
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"{base}\ğ1")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base)
    assert stores._subkeys("HKEY_LOCAL_MACHINE", rf"SOFTWARE\{UNINSTALL}")
    assert Path("C:\\") in stores._drives()
    start = time.monotonic()
    stores.installed_games()
    assert time.monotonic() - start < 5


def test_empty_and_relative_folders_are_not_games(pc, tmp_path, monkeypatch):
    _, disk = pc
    folder(disk / "bağıl")
    monkeypatch.chdir(disk)
    epic(tmp_path, "1.item", DisplayName="Boş", InstallLocation="")
    epic(tmp_path, "2.item", DisplayName="Bağıl", InstallLocation="bağıl")
    assert found() == []


def test_xbox_game_also_registered_in_locked_folder_is_listed_once(pc):
    keys, disk = pc
    for path in ("XboxGames/Forza/Content", "WindowsApps/Forza_1"):
        (folder(disk / path) / "MicrosoftGame.config").write_text('<Game><Identity Name="Forza"/></Game>', "utf-8")
    keys["HKEY_CURRENT_USER", rf"{stores._PACKAGES}\Forza_1"] = {"PackageRootFolder": str(disk / "WindowsApps/Forza_1")}
    assert [g.path for g in stores.installed_games()] == [disk / "XboxGames/Forza/Content"]


def test_manually_added_games_keep_name_and_folder(tmp_path):
    """Yedekler klasöre, düzeltmeler ada bağlı; oyun artık mağazada da bulunuyor diye kaybolmasınlar."""
    heat, forza, own = (folder(tmp_path / n) for n in ("NFSHeat", "XboxGames/Forza", "Benim"))
    listed = [stores.Game("Need for Speed Heat", heat, "EA"), stores.Game("Forza", folder(forza / "Content"), "Xbox")]
    games = stores.with_manual(listed, [heat, forza, own])
    assert games == [stores.Game("NFSHeat", heat, "EA"), stores.Game("Forza", forza, "Xbox"), stores.Game("Benim", own, "Elle eklendi")]
    assert stores.owner(listed, forza) == listed[1]
    assert stores.owner(listed, heat.parent) is None


# --- mağazasız oyunlar ---


def program(keys, i: str, name: str, root="HKEY_LOCAL_MACHINE", base=NODE, **values) -> None:
    keys[root, rf"{base}\{UNINSTALL}\{i}"] = {"DisplayName": name, **values}


@pytest.mark.parametrize(
    "sign",
    ["UnityPlayer.dll", "Oyun_Data/globalgamemanagers", "data.win", "www/data/System.json", "data/System.json",
     "Oyun.pck", "Game.rgss3a", "bin/steam_api64.dll"],
)  # fmt: skip
def test_installed_program_with_game_engine_is_listed(pc, sign):
    keys, disk = pc
    program(keys, "x", "Güzel Oyun", InstallLocation=f'"{folder(disk / "Program Files/x", sign)}"')
    assert found() == [("Güzel Oyun", "Diğer")]
    assert stores.installed_games(others=False) == []


def test_renpy_and_unreal_programs(pc):
    keys, disk = pc
    program(keys, "a", "A", InstallLocation=str(folder(disk / "a", "renpy/x", "game/x")))
    program(keys, "b", "B", "HKEY_CURRENT_USER", "Software", InstallLocation=str(folder(disk / "b", "Engine/x", "B/Content/Paks/x")))
    assert found() == [("A", "Diğer"), ("B", "Diğer")]


def test_program_without_folder_is_found_by_its_icon(pc):
    keys, disk = pc
    game = folder(disk / "x", "data.win", "oyun.exe")
    program(keys, "x", "Simge", DisplayIcon=f'"{game / "oyun.exe"}",0')
    assert [g.path for g in stores.installed_games()] == [game]


def test_ordinary_programs_and_broad_folders_are_not_games(pc):
    keys, disk = pc
    program(keys, "a", "Tarayıcı", InstallLocation=str(folder(disk / "Program Files/t", "t.exe", "resources.pak")))
    folder(disk / "Program Files/oyun", "UnityPlayer.dll")
    program(keys, "b", "Geniş", InstallLocation=str(disk / "Program Files"))
    program(keys, "c", "Epic Games Launcher", InstallLocation=str(folder(disk / "e", "Launcher/Engine/x", "Launcher/P/Content/Paks/x")))
    program(keys, "d", "Göreli", InstallLocation="oyun")
    program(keys, "e", "Bozuk", InstallLocation=str(disk / "yok"), DisplayIcon="")
    assert found() == []


def test_store_games_are_not_repeated_as_other(pc):
    keys, disk = pc
    game = folder(steam(keys, disk, "Titan", "Titan"), "UnityPlayer.dll", "alt/data.win")
    program(keys, "a", "Titan Kaydı", InstallLocation=str(game) + os.sep)
    program(keys, "b", "Alt", InstallLocation=str(game / "alt"))
    program(keys, "c", "Üst", InstallLocation=str(game.parent))
    assert found() == [("Titan", "Steam")]


def test_games_folder_and_itch(pc, tmp_path):
    keys, disk = pc
    folder(disk / "Oyunlar/Tek", "UnityPlayer.dll")
    folder(disk / "Oyunlar/Paket/İç", "data.win")
    folder(disk / "Oyunlar/Seri/Bir", "data.win")
    folder(disk / "Oyunlar/Seri/İki", "data.win")
    folder(disk / "Oyunlar/belgeler", "not.txt")
    folder(tmp_path / "ad/itch/apps/minik", "minik.pck")
    program(keys, "x", "Kayıtlı Ad", InstallLocation=str(folder(disk / "Games/k", "data.win")))
    program(keys, "y", "Kütüphane", InstallLocation=str(disk / "Oyunlar"))
    assert sorted(found()) == sorted((n, "Diğer") for n in ["Bir", "Kayıtlı Ad", "minik", "Paket", "Tek", "İki"])


def test_broken_program_list_keeps_store_games(pc, monkeypatch):
    keys, disk = pc
    steam(keys, disk, "Titan", "Titan")
    monkeypatch.setattr(stores, "_programs", lambda: 1 / 0)
    assert found() == [("Titan", "Steam")]
