"""Kilitli, salt okunur ve yarım kalan yazmalar."""

import os
import stat

import pytest

from trcraft import backup as B


@pytest.fixture
def setup(tmp_path, monkeypatch):
    game = tmp_path / "oyun"
    game.mkdir()
    (game / "en.json").write_bytes(b"ozgun")
    monkeypatch.setattr(B, "_WAITS", (0, 0))
    return game, game / "en.json", tmp_path / "y"


def _refuse(monkeypatch, file, times):
    real, left = os.replace, [times]

    def replace(src, dst):
        if str(dst) == str(file.resolve()) and left[0]:
            left[0] -= 1
            raise PermissionError("kilitli")
        real(src, dst)

    monkeypatch.setattr(B.os, "replace", replace)
    return left


@pytest.mark.parametrize("times", [2, 99])
def test_locked_file_is_retried_then_written_in_place(setup, monkeypatch, times):
    game, file, root = setup
    _refuse(monkeypatch, file, times)
    b = B.Backup(root, game)
    b.write("en.json", b"ozgun", b"yeni")
    assert file.read_bytes() == b"yeni" and "yarim" not in b.files["en.json"]
    assert [p.name for p in game.iterdir()] == ["en.json"]
    assert b.restore().restored == ["en.json"] and file.read_bytes() == b"ozgun"


def test_interrupted_in_place_write_can_be_restored(setup, monkeypatch):
    game, file, root = setup
    _refuse(monkeypatch, file, 99)
    real = os.fsync

    def fsync(fd):
        if os.fstat(fd).st_ino == file.stat().st_ino:
            os.ftruncate(fd, 1)
            raise OSError("disk koptu")
        real(fd)

    monkeypatch.setattr(B.os, "fsync", fsync)
    with pytest.raises(OSError):
        B.Backup(root, game).write("en.json", b"ozgun", b"yeni")
    assert file.read_bytes() == b"y"
    monkeypatch.undo()
    b = B.Backup(root, game)
    assert b.original_path("en.json").read_bytes() == b"ozgun"
    assert b.restore().restored == ["en.json"] and file.read_bytes() == b"ozgun"
    # Aynı kesintiden sonra mağaza dosyayı güncellediyse güncelleme ezilmez.
    monkeypatch.setattr(B, "_WAITS", (0, 0))
    _refuse(monkeypatch, file, 99)
    monkeypatch.setattr(B.os, "fsync", fsync)
    with pytest.raises(OSError):
        b.write("en.json", b"ozgun", b"yeni")
    monkeypatch.undo()
    file.write_bytes(b"guncel")
    for later in (86400, -86400):  # mağaza indirme saatini de, dosyanın eski tarihini de yazabilir
        os.utime(file, (file.stat().st_atime, float(B.Backup(root, game).files["en.json"]["yarim"]) + later))
        assert B.Backup(root, game).original_path("en.json") == file.resolve()
    assert B.Backup(root, game).restore().updated == ["en.json"] and file.read_bytes() == b"guncel"


def test_read_only_file_keeps_its_attribute(setup):
    game, file, root = setup
    file.chmod(0o444)
    b = B.Backup(root, game)
    b.write("en.json", b"ozgun", b"yeni")
    assert file.read_bytes() == b"yeni" and stat.S_IMODE(file.stat().st_mode) == 0o444
    assert b.restore().restored == ["en.json"] and stat.S_IMODE(file.stat().st_mode) == 0o444
