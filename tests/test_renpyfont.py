"""Ren'Py arşivindeki yazı tipleri."""

import pytest
from test_renpy import rpa
from test_unityfont import FULL, PLAIN, ttf_bytes

from trcraft.formats import renpyfont
from trcraft.model import FormatError


def fixes(root, files, name="archive.rpa"):
    (root / "game").mkdir(parents=True, exist_ok=True)
    (root / "game" / name).write_bytes(rpa(files))

    def read(rel):
        path = root / rel
        return path.read_bytes() if path.is_file() else None

    return list(renpyfont.fixes(root, read))


def test_archive_font_becomes_loose_file(tmp_path, monkeypatch):
    plain, full = ttf_bytes(PLAIN), ttf_bytes(FULL)
    monkeypatch.setattr(renpyfont, "extend", lambda data: full if data == plain else b"")
    files = {"gui/a.ttf": plain, "full.ttf": full, "icons.ttf": ttf_bytes("12"), "x.png": b"abc", "bad.otf": b"zzzz"}
    (fix,) = fixes(tmp_path, files)
    assert (fix.rel, fix.adds, set(fix.lacks)) == ("game/gui/a.ttf", True, set("ğĞıİşŞ"))
    assert fix.apply(b"") == full


def test_loose_file_wins_and_bad_names_are_ignored(tmp_path):
    plain = ttf_bytes(PLAIN)
    (tmp_path / "game").mkdir()
    (tmp_path / "game" / "a.ttf").write_bytes(plain)
    assert fixes(tmp_path, {"a.ttf": plain, "../b.ttf": plain, "/c.ttf": plain, "C:/d.ttf": plain}) == []


def test_later_archive_wins(tmp_path):
    fixes(tmp_path, {"a.ttf": ttf_bytes(PLAIN)}, "a.rpa")
    assert fixes(tmp_path, {"a.ttf": ttf_bytes(FULL)}, "b.rpa") == []


def test_unknown_archive(tmp_path):
    (tmp_path / "game").mkdir()
    (tmp_path / "game" / "x.rpa").write_bytes(b"ALT-1.0 zz\n")
    assert list(renpyfont.fixes(tmp_path, lambda rel: None)) == []


def test_extend_checks_result(monkeypatch):
    import trcraft

    plain = ttf_bytes(PLAIN)
    fake = type("ttf", (), {"extend": staticmethod(lambda data: data)})
    monkeypatch.setitem(__import__("sys").modules, "trcraft.ttf", fake)
    monkeypatch.setattr(trcraft, "ttf", fake, raising=False)
    with pytest.raises(FormatError):
        renpyfont.extend(plain)
