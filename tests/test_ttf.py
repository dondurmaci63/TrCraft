"""Yazı tipine harf ekleme. Deneme yazı tipleri burada kodla çizilir."""

import io
import struct

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from PIL import Image

from trcraft import ttf
from trcraft.model import FormatError

# Harf başına dikdörtgenler (x0, y0, x1, y1); 100 birimlik piksel ızgarası, em 1000.
RECTS = {
    "i": [(100, 0, 200, 500), (100, 600, 200, 700)],
    "I": [(100, 0, 200, 700)],
    ".": [(100, 0, 200, 100)],
    " ": [],
    **{c: [(0, 0, 400, 500)] for c in "aeoucgs"},
    **{c: [(0, 0, 400, 700)] for c in "AEOUCGS"},
}


def make_font(cff: bool = False, rects: dict | None = None, ascent: int = 900) -> bytes:
    rects = rects or RECTS
    names = {c: f"g{ord(c)}" for c in rects}
    order = [".notdef", *names.values()]
    builder = FontBuilder(1000, isTTF=not cff)
    builder.setupGlyphOrder(order)
    builder.setupCharacterMap({ord(c): n for c, n in names.items()})
    glyphs = {}
    for name, boxes in [(".notdef", []), *((names[c], r) for c, r in rects.items())]:
        pen = T2CharStringPen(500, None) if cff else TTGlyphPen(None)
        for x0, y0, x1, y1 in boxes:
            pen.moveTo((x0, y0))
            for point in ((x0, y1), (x1, y1), (x1, y0)):
                pen.lineTo(point)
            pen.closePath()
        glyphs[name] = pen.getCharString() if cff else pen.glyph()
    if cff:
        builder.setupCFF("Deneme", {}, glyphs, {})
    else:
        builder.setupGlyf(glyphs)
    left = {names[c]: min((b[0] for b in r), default=0) for c, r in rects.items()}
    builder.setupHorizontalMetrics({n: (500, left.get(n, 0)) for n in order})
    builder.setupHorizontalHeader(ascent=ascent, descent=-300)
    builder.setupNameTable({"familyName": "Deneme", "styleName": "Regular"})
    builder.setupOS2(sTypoAscender=ascent, usWinAscent=ascent, usWinDescent=300, fsType=4)
    builder.setupPost()
    out = io.BytesIO()
    builder.save(out)
    return out.getvalue()


def box(font: TTFont, char: str) -> tuple:
    from fontTools.pens.boundsPen import BoundsPen

    glyphs = font.getGlyphSet()
    pen = BoundsPen(glyphs)
    glyphs[font.getBestCmap()[ord(char)]].draw(pen)
    return pen.bounds


@pytest.mark.parametrize("cff", [False, True])
def test_letters_are_built_from_the_font(cff):
    data = make_font(cff)
    assert ttf.lacks(data) == ttf.REQUIRED
    patched = ttf.extend(data)
    old, new = (TTFont(io.BytesIO(b)) for b in (data, patched))
    assert not ttf.lacks(patched) and ttf.extend(patched) == patched
    assert new.getGlyphOrder()[: len(old.getGlyphOrder())] == old.getGlyphOrder()
    assert box(new, "ı") == (100, 0, 200, 500)
    assert box(new, "İ")[3] <= 900 and box(new, "İ")[1] == 0  # dikey ölçüye sığar: I bir piksel kısalır
    assert box(new, "ğ")[3] > 500 and box(new, "ş")[1] < 0
    assert new["OS/2"].fsType == 4 and new["hhea"].ascent == 900


def test_tight_ascent_shortens_the_capital():
    new = TTFont(io.BytesIO(ttf.extend(make_font(ascent=800))))
    assert box(new, "İ")[3] == 800


def test_collection():
    fonts = TTCollection()
    fonts.fonts = [TTFont(io.BytesIO(make_font())), TTFont(io.BytesIO(make_font(ascent=950)))]
    out = io.BytesIO()
    fonts.save(out)
    assert ttf.lacks(out.getvalue()) and not ttf.lacks(ttf.extend(out.getvalue()))


def test_unsure_cases_are_refused():
    joined = dict(RECTS, i=[(100, 0, 200, 600)], I=[(100, 0, 200, 700)])
    with pytest.raises(FormatError):
        ttf.extend(make_font(rects=joined))
    with pytest.raises(FormatError):
        ttf.extend(b"not a font")
    symbols = make_font(rects={"*": [(0, 0, 100, 100)]})
    assert not ttf.lacks(symbols) and not ttf.lacks(b"not a font")
    with pytest.raises(FormatError):
        ttf.extend(symbols)


def test_all_caps_font():
    caps = dict(RECTS, i=RECTS["I"])
    new = TTFont(io.BytesIO(ttf.extend(make_font(rects=caps))))
    assert box(new, "ı") == box(new, "I") and box(new, "İ") != box(new, "I")


# --- BMFont ------------------------------------------------------------------

_SHAPES = {"i": (2, 7, 3), "I": (2, 10, 0), "g": (6, 7, 3), "G": (6, 10, 0), ".": (2, 2, 8)}  # (en, boy, yoffset)


def make_bmfont(kind: str) -> tuple[bytes, bytes]:
    letters = "AaEeOoUuCcSsIiGg."
    image = Image.new("RGBA", (128, 32), (255, 255, 255, 0))
    chars = []
    for n, c in enumerate(letters):
        w, h, top = _SHAPES.get(c, (6, 7, 3) if c.islower() else (6, 10, 0))
        x, y = (n % 12) * 10, (n // 12) * 14
        image.paste((255, 255, 255, 255), (x, y, x + w, y + h))
        if c == "i":
            image.paste((255, 255, 255, 0), (x, y + 2, x + w, y + 3))  # nokta ile gövde arası
        chars.append(dict(zip(ttf._FIELDS, (ord(c), x, y, w, h, 0, top, w + 1, 0, 15), strict=True)))
    png = io.BytesIO()
    image.save(png, "PNG")
    if kind == "text":
        rows = [" ".join(f"{k}={v}" for k, v in c.items()) for c in chars]
        fnt = 'info face="D" size=12\ncommon lineHeight=14 base=10 scaleW=128 scaleH=32 pages=1 packed=0\n'
        fnt += f'page id=0 file="d.png"\nchars count={len(chars)}\n' + "".join(f"char {r}\n" for r in rows)
        return fnt.encode(), png.getvalue()
    if kind == "xml":
        rows = ["<char " + " ".join(f'{k}="{v}"' for k, v in c.items()) + "/>" for c in chars]
        fnt = '<?xml version="1.0"?>\n<font><common lineHeight="14" base="10" scaleW="128" scaleH="32" pages="1" packed="0"/>'
        fnt += f'<pages><page id="0" file="d.png"/></pages><chars count="{len(chars)}">\n' + "\n".join(rows) + "\n</chars></font>"
        return fnt.encode(), png.getvalue()
    blocks = [
        (1, b"\0" * 14 + b"D\0"),
        (2, struct.pack("<HHHHHBBBBB", 14, 10, 128, 32, 1, 0, 0, 0, 0, 0)),
        (3, b"d.png\0"),
        (4, b"".join(ttf._CHAR.pack(*c.values()) for c in sorted(chars, key=lambda c: c["id"]))),
    ]
    return b"BMF\x03" + b"".join(struct.pack("<BI", k, len(b)) + b for k, b in blocks), png.getvalue()


@pytest.mark.parametrize("kind", ["text", "xml", "binary"])
def test_bmfont(tmp_path, kind):
    fnt, png = make_bmfont(kind)
    (tmp_path / "d.fnt").write_bytes(fnt)
    (tmp_path / "d.png").write_bytes(png)
    found = list(ttf.fixes(tmp_path, lambda rel: (tmp_path / rel).read_bytes()))
    assert [f.rel for f in found] == ["d.png", "d.fnt"]
    new_png, new_fnt = (f.apply((tmp_path / f.rel).read_bytes()) for f in found)
    font = ttf._BMFont(new_fnt)
    assert all(ord(c) in font.chars for c in ttf.REQUIRED) and font.height == 64
    old, new = (Image.open(io.BytesIO(b)) for b in (png, new_png))
    assert new.size == (128, 64) and new.crop((0, 0, 128, 32)).tobytes() == old.tobytes()
    dotless, i = font.chars[ord("ı")], font.chars[ord("i")]
    assert dotless["height"] < i["height"] and dotless["yoffset"] > i["yoffset"]


def test_bmfont_without_page_is_reported(tmp_path):
    (tmp_path / "d.fnt").write_bytes(make_bmfont("text")[0])
    found = list(ttf.fixes(tmp_path, lambda rel: (tmp_path / rel).read_bytes() if (tmp_path / rel).is_file() else None))
    assert len(found) == 1 and found[0].lacks == ttf.REQUIRED
    with pytest.raises(FormatError):
        found[0].apply((tmp_path / "d.fnt").read_bytes())
