import os
import sys
import time
from pathlib import Path

import pytest

from trcraft import risk, scan
from trcraft.risk import Risk


def make(root: Path, *files: str) -> Path:
    for file in files:
        path = root / file
        if file.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.mark.parametrize(
    "file, expected",
    [
        ("EasyAntiCheat/settings.json", "Easy Anti-Cheat"),
        ("EasyAntiCheat_EOS_Setup.exe", "Easy Anti-Cheat"),
        ("start_protected_game.exe", "Easy Anti-Cheat"),
        ("Game/Binaries/Win64/EasyAntiCheat/x.bin", "Easy Anti-Cheat"),
        ("BattlEye/a.cfg", "BattlEye"),
        ("BEService_x64.exe", "BattlEye"),
        ("Game_BE.exe", "BattlEye"),
        ("Game/Binaries/Win64/Game-Win64-Shipping_BE.exe", "BattlEye"),
        ("bin/BEClient_x64.dll", "BattlEye"),
        ("__Installer/EAAntiCheat.Installer.exe", "EA AntiCheat"),
        ("GameGuard/x.des", "nProtect GameGuard"),
        ("XIGNCODE/x3.xem", "XIGNCODE3"),
        ("vgk.sys", "Riot Vanguard"),
        ("pb/pbsv.dll", "PunkBuster"),
        ("FACEITService.exe", "FACEIT"),
        ("equ8_conf.json", "EQU8"),
        ("AntiCheatExpert/x.dat", "AntiCheat Expert (ACE)"),
        ("Game_Data/Plugins/mhyprot2.Sys", "HoYoverse koruması"),
        ("HoYoKProtect.sys", "HoYoverse koruması"),
        ("game/csgo/gameinfo.gi", "VAC"),
        ("tf/gameinfo.txt", "VAC"),
    ],
)
def test_anticheat(tmp_path, file, expected):
    assert risk.look(make(tmp_path / "Oyun", file)) == Risk(expected)


@pytest.mark.parametrize("folder, expected", [("Team Fortress 2", "VAC"), ("VALORANT/live", "Riot Vanguard")])
def test_by_folder(tmp_path, folder, expected):
    assert risk.look(make(tmp_path / folder)).anticheat == expected


def test_no_false_alarm(tmp_path):
    game = make(
        tmp_path / "Half-Life 2", "ace.txt", "eac_notes.txt", "EAC/readme", "battleye.txt", "maybe.exe", "beclient.txt",
        "docs/easyanticheat.md", "gameguard.png", "hl2/gameinfo.txt", "Game_Data/Managed/Steamworks.NET.dll",
        "Game_Data/Managed/MirrorMirror.dll", "a/b/c/d/BEService.exe",
    )  # fmt: skip
    assert risk.look(game) == Risk()


@pytest.mark.parametrize(
    "dll", ["Photon3Unity3D.dll", "PhotonRealtime.dll", "Mirror.dll", "Unity.Netcode.Runtime.dll", "FishNet.Runtime.dll"]
)
def test_online(tmp_path, dll):
    assert risk.look(make(tmp_path, f"Game_Data/Managed/{dll}")) == Risk(online=True)


def test_scan_result_has_risk(tmp_path):
    assert scan.find_text_files(make(tmp_path, "BattlEye/")).risk.anticheat == "BattlEye"


def test_big_folder_is_fast(tmp_path):
    make(tmp_path, *[f"data/{i % 50}/f{i}.bin" for i in range(5000)])
    make(tmp_path, *[f"data/0/deep/er/{i}.bin" for i in range(5000)])
    start = time.perf_counter()
    assert risk.look(tmp_path) == Risk()
    assert time.perf_counter() - start < 1


@pytest.mark.skipif(sys.platform == "win32", reason="yalnız Windows dışı")
def test_running_elsewhere():
    assert risk.running(Path(sys.executable).parent) == ""


def test_running_match(tmp_path, monkeypatch):
    game = make(tmp_path / "Oyun", "bin/oyun.exe")
    other = make(tmp_path / "Oyun 2", "baska.exe")
    monkeypatch.setattr(risk.sys, "platform", "win32")
    monkeypatch.setattr(risk, "_process_paths", lambda: iter([str(other / "baska.exe"), str(game / "bin" / "oyun.exe")]))
    assert risk.running(game) == "oyun.exe"
    assert risk.running(tmp_path / "Oy") == ""


@pytest.mark.skipif(sys.platform != "win32", reason="gerçek süreç listesi Windows'ta")
def test_running_real(tmp_path):
    folder = Path(sys.executable).parent
    assert risk.running(folder).lower().startswith("python")
    assert risk.running(Path(str(folder).upper())).lower().startswith("python")
    assert risk.running(tmp_path) == ""


def test_blocked(tmp_path):
    good, locked = tmp_path / "a", tmp_path / "b"
    good.write_bytes(b"a")
    locked.write_bytes(b"b")
    os.utime(good, (1000, 1000))
    locked.chmod(0o444)
    try:
        assert risk.blocked([good, tmp_path / "yok"]) is None
        assert risk.blocked([good, locked]) == locked
    finally:
        locked.chmod(0o644)
    assert (good.read_bytes(), good.stat().st_mtime) == (b"a", 1000)
