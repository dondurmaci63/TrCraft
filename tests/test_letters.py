from pathlib import Path

import pytest

from trcraft import letters


class Font:
    """Yalnız verilen harfleri çizebilen yazı tipi."""

    def __init__(self, has):
        self.has = has

    def getmask(self, char):
        shown = b"" if char == " " else char.encode() if char in self.has else b"kutu"

        class Mask(bytes):
            size = (len(shown), 1)

        return Mask(shown)


@pytest.fixture
def fonts(monkeypatch):
    table = {}
    monkeypatch.setattr(letters.ImageFont, "truetype", lambda path, *a, **k: Font(table[Path(path).name]))
    return table


def test_missing_letters(tmp_path, fonts):
    assert not letters.missing(tmp_path)  # yazı tipi yok: Türkçe harfler kalır
    (tmp_path / "a").mkdir()
    fonts.update({"tam.ttf": "AEaeo" + letters.TURKISH, "simge.otf": "★", "eksik.TTF": "AEaeoŞş"})
    for name in ("tam.ttf", "simge.otf"):
        (tmp_path / "a" / name).write_bytes(b"x")
    assert not letters.missing(tmp_path)
    (tmp_path / "a" / "eksik.TTF").write_bytes(b"x")
    assert letters.missing(tmp_path)
    (tmp_path / "nw.dll").write_bytes(b"")  # tarayıcı eksik harfi Windows'tan alır
    assert not letters.missing(tmp_path)


def test_broken_font_is_ignored(tmp_path):
    (tmp_path / "bozuk.ttf").write_bytes(b"not a font")
    assert not letters.missing(tmp_path)


def test_real_font(tmp_path):
    source = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not source.exists():
        pytest.skip("yazı tipi yok")
    (tmp_path / "a.ttf").write_bytes(source.read_bytes())
    assert not letters.missing(tmp_path)
