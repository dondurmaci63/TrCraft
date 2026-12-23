import sys

import pytest

from trcraft import shortcut


@pytest.mark.skipif(sys.platform != "win32", reason="Windows kısayolu")
def test_create(tmp_path):
    folder = tmp_path / "Ömer ğış"
    folder.mkdir()
    exe = folder / "TrCraft.exe"
    exe.write_bytes(b"")
    link = shortcut.create(exe, folder)
    data = link.read_bytes()
    assert data[:4] == b"\x4c\0\0\0" and "Ömer ğış\\TrCraft.exe".encode("utf-16le") in data
    assert shortcut.create(exe, folder) == link  # ikinci kez basmak yeniler
    assert shortcut.desktop().is_dir()


@pytest.mark.skipif(sys.platform == "win32", reason="yalnız öbür sistemler")
def test_absent_elsewhere():
    assert not shortcut.exists()
