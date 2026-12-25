"""Açıkta duran yazı tiplerine (TTF/OTF/TTC ve BMFont) eksik Türkçe harfleri ekler.

Harfler yazı tipinin kendi harflerinden kurulur (ı = noktasız i, ğ = g + kavis …). Eski harfler, ölçüler ve
öteki tablolar değişmez; yeni harfler sona eklenir. Emin olunamayan her durumda FormatError.
"""

from __future__ import annotations

import io
import math
import os
import re
import struct
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from fontTools.agl import UV2AGL
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from PIL import Image

from .model import FontFix, FormatError

REQUIRED = "ğĞıİşŞçÇöÖüÜ"
OPTIONAL = "âÂîÎûÛ"  # eklenebilirse eklenir, eklenemezse sorun değil
_MAX_SIZE = 40_000_000
_LATIN = "AEaeo"  # bunlar yoksa simge ya da başka alfabe yazı tipi: ilgisiz
_REWRITTEN = {"glyf", "loca", "head", "maxp", "hmtx", "hhea", "cmap", "post", "CFF ", "vmtx", "vhea", "LTSH", "hdmx", "DSIG"}

Shape = list  # konturlar; her kontur [(işlem, noktalar), ...]


# --- geometri ---------------------------------------------------------------


def _replay(contour: list, pen) -> None:
    for op, args in contour:
        getattr(pen, op)(*args)
    pen.closePath()


def _bounds(shape: Shape) -> tuple[float, float, float, float]:
    pen = BoundsPen(None)
    for contour in shape:
        _replay(contour, pen)
    if pen.bounds is None:
        raise FormatError("Yazı tipinde boş harf")
    return pen.bounds


def _area(contour: list) -> float:
    pen = AreaPen(None)
    _replay(contour, pen)
    return pen.value


def _map(shape: Shape, fx: Callable[[float, float], tuple[float, float]]) -> Shape:
    return [[(op, tuple(None if p is None else fx(*p) for p in args)) for op, args in c] for c in shape]


def _move(shape: Shape, dx: float, dy: float) -> Shape:
    return _map(shape, lambda x, y: (x + dx, y + dy))


def _fit(shape: Shape, width: float, height: float) -> Shape:
    """Şekli sol alt köşesi (0, 0) olan verilen boya getirir."""
    x0, y0, x1, y1 = _bounds(shape)
    return _map(shape, lambda x, y: ((x - x0) * width / max(x1 - x0, 1), (y - y0) * height / max(y1 - y0, 1)))


def _same(a: list, b: list) -> bool:
    if [op for op, _ in a] != [op for op, _ in b]:
        return False
    return all(
        (p is None and q is None) or (p is not None and q is not None and math.dist(p, q) <= 2)
        for (_, x), (_, y) in zip(a, b)
        for p, q in zip(x, y, strict=True)
    )


def _extra(whole: Shape, base: Shape) -> Shape | None:
    """`whole` = `base` + işaret ise işaretin konturları."""
    rest = list(whole)
    for contour in base:
        hit = next((i for i, c in enumerate(rest) if _same(c, contour)), None)
        if hit is None:
            return None
        del rest[hit]
    return rest or None


def _split_top(shape: Shape) -> tuple[Shape, Shape] | None:
    """(üstte ayrı duran parça, kalanı): i'nin noktası ve gövdesi."""
    spans = sorted(((_bounds([c]), c) for c in shape), key=lambda s: -s[0][3])
    top: Shape = []
    low = math.inf
    for i, (box, contour) in enumerate(spans):
        if top and box[3] < low - 1:
            rest = [c for _, c in spans[i:]]
            a, b = _bounds(top), _bounds(rest)
            return (top, rest) if a[3] - a[1] < b[3] - b[1] else None
        top.append(contour)
        low = min(low, box[1])
    return None


# --- piksel ızgarası --------------------------------------------------------


def _grid(shapes: list[Shape], upm: int) -> float:
    """Piksel yazı tipiyse bir pikselin boyu, değilse 0."""
    xs: list[float] = []
    ys: list[float] = []
    for shape in shapes:
        for contour in shape:
            if any(op not in ("moveTo", "lineTo") for op, _ in contour):
                return 0
            points = [args[0] for _, args in contour]
            if any(abs(a[0] - b[0]) > 1 and abs(a[1] - b[1]) > 1 for a, b in zip(points, points[1:] + points[:1])):
                return 0
            xs += [p[0] for p in points]
            ys += [p[1] for p in points]
    for n in range(5, 49):
        u = upm / n
        if all(abs((v - axis[0] + u / 2) % u - u / 2) <= 1.6 for axis in (xs, ys) if axis for v in axis):
            return u
    return 0


def _flat_lines(shape: Shape) -> list[float]:
    """Yatay kenarların yükseklikleri."""
    out = []
    for contour in shape:
        points = [args[0] for _, args in contour]
        out += [a[1] for a, b in zip(points, points[1:] + points[:1]) if abs(a[1] - b[1]) <= 1 and abs(a[0] - b[0]) > 1]
    return out


# --- harf kurma -------------------------------------------------------------


class _Builder:
    """Bir yazı tipinin harflerinden yeni harflerin konturlarını kurar."""

    def __init__(self, font: TTFont):
        self.cmap = font.getBestCmap() or {}
        self.glyphs = font.getGlyphSet()
        self.upm = font["head"].unitsPerEm
        os2 = font["OS/2"] if "OS/2" in font else None
        self.ascent = max(font["hhea"].ascent, os2.usWinAscent if os2 else 0)
        angle = font["post"].italicAngle if "post" in font else 0
        self.slant = math.tan(math.radians(-angle))
        self.u = _grid([s for s in map(self.shape, "iIosgcu") if s], self.upm)
        upright = self.shape("I")
        if not upright:
            raise FormatError("Yazı tipinde I harfi yok")
        self.sign = math.copysign(1, max((_area(c) for c in upright), key=abs))
        self._i: tuple | None = None

    def shape(self, char: str) -> Shape | None:
        name = self.cmap.get(ord(char))
        if name is None or name == ".notdef":
            return None
        pen = DecomposingRecordingPen(self.glyphs)
        self.glyphs[name].draw(pen)
        contours: Shape = []
        current: list = []
        for op, args in pen.value:
            if op in ("closePath", "endPath"):
                if current:
                    contours.append(current)
                current = []
            else:
                current.append((op, args))
        return contours or None

    def need(self, char: str) -> Shape:
        shape = self.shape(char)
        if not shape:
            raise FormatError(f"Yazı tipinde {char} harfi yok")
        return shape

    def i(self) -> tuple[Shape, Shape, float]:
        """(nokta, noktasız gövde, aradaki boşluk)"""
        if self._i is None:
            small, big = self.need("i"), self.need("I")
            parts = _split_top(small)
            if not parts and len(small) == len(big) and all(map(_same, small, big)):
                return self._unicase(big)
            if not parts:
                raise FormatError("i harfinin noktası gövdesinden ayrılamıyor")
            dot, stem = parts
            like = next((s for s in map(self.shape, "xnuz") if s), None)
            if like and _bounds(stem)[3] > _bounds(like)[3] + 0.08 * self.upm:
                raise FormatError("i harfinin biçimi tanınmadı")
            self._i = (dot, stem, _bounds(dot)[1] - _bounds(stem)[3])
        return self._i

    def _unicase(self, stem: Shape) -> tuple[Shape, Shape, float]:
        """Küçük harfleri büyük olan yazı tipi: i noktasızdır (ı odur), İ'nin noktası gövde kalınlığında bir kare."""
        x0, _, x1, _ = _bounds(stem)
        side = self.u or min(x1 - x0, 0.1 * self.upm)
        dot = [self.polygon([(0, 0), (side, 0), (side, side), (0, side)])]
        self._i = (_move(dot, x0 + self.snap((x1 - x0 - side) / 2), 0), stem, self.u or 0.08 * self.upm)
        return self._i

    def snap(self, v: float) -> float:
        return round(v / self.u) * self.u if self.u else v

    def polygon(self, points: list) -> list:
        """Düz kenarlı kontur, yazı tipinin dolgu yönünde."""
        contour = [("moveTo", (points[0],))] + [("lineTo", (p,)) for p in points[1:]]
        if _area(contour) * self.sign < 0:
            return self.polygon(points[::-1])
        return contour

    def cells(self, cells: list[tuple[int, int]]) -> Shape:
        u = self.u
        return [self.polygon([(x * u, y * u), ((x + 1) * u, y * u), ((x + 1) * u, (y + 1) * u), (x * u, (y + 1) * u)])
                for x, y in cells]  # fmt: skip

    def _borrow(self, spacing: str, pairs: tuple[str, ...], width: float) -> Shape | None:
        """İşareti yazı tipinin kendisinden alır: tek başına harfi ya da işaretli harf eksi düz harf."""
        options = [self.shape(spacing)]
        for marked, plain in pairs:
            a, b = self.shape(marked), self.shape(plain)
            options.append(_extra(a, b) if a and b else None)
        for shape in options:
            if shape:
                box = _bounds(shape)
                if box[2] - box[0] <= 1.25 * width and box[3] - box[1] <= 0.3 * self.upm:
                    return shape
        return None

    def mark(self, kind: str, width: float) -> Shape:
        """Harfin üstüne konacak nokta, iki nokta, kavis ya da şapka."""
        dot = self.i()[0]
        x0, y0, x1, y1 = _bounds(dot)
        dw, dh, u = x1 - x0, y1 - y0, self.u
        if kind == ".":
            return dot
        if kind == ":":
            own = self._borrow("¨", (), width)
            if own:
                return own
            step = dw + max(u or 1, self.snap(dw * 0.7))
            return dot + _move(dot, step, 0)
        own = self._borrow("˘", ("ăa", "ŭu"), width) if kind == "u" else self._borrow("ˆ", ("êe", "ôo"), width)
        if own:
            return own
        if u:
            n = max(3, min(5, round(width / u)))
            if kind == "u":
                return self.cells([(0, 1), (n - 1, 1)] + [(x, 0) for x in range(1, n - 1)])
            n -= 1 - n % 2  # şapka tek sayıda piksel ister
            mid = n // 2
            return self.cells([(x, 1 - min(1, abs(x - mid))) for x in range(n)])
        w, h = 0.66 * width, max(1.2 * dh, 0.1 * self.upm)
        t = max(min(dw, dh) * 0.75, 0.04 * self.upm)
        if kind == "u":
            contour = [("moveTo", ((0, h),)), ("qCurveTo", ((0, 0), (w / 2, 0))), ("qCurveTo", ((w, 0), (w, h))),
                       ("lineTo", ((w - t, h),)), ("qCurveTo", ((w - t, t * 0.9), (w / 2, t * 0.9))),
                       ("qCurveTo", ((t, t * 0.9), (t, h)))]  # fmt: skip
            if _area(contour) * self.sign >= 0:
                return [contour]
            return [[("moveTo", ((w, h),)), ("qCurveTo", ((w, 0), (w / 2, 0))), ("qCurveTo", ((0, 0), (0, h))),
                     ("lineTo", ((t, h),)), ("qCurveTo", ((t, t * 0.9), (w / 2, t * 0.9))),
                     ("qCurveTo", ((w - t, t * 0.9), (w - t, h)))]]  # fmt: skip
        return [self.polygon([(0, 0), (w / 2 - t * 0.4, h), (w / 2 + t * 0.4, h), (w, 0), (w - t, 0), (w / 2, h - t), (t, 0)])]

    def above(self, base: Shape, mark: Shape) -> Shape:
        """İşareti harfin üstüne koyar; dikey ölçüye sığmazsa önce boşluğu, sonra gövdeyi kısaltır."""
        u = self.u
        least = u or 0.03 * self.upm
        gap = max(self.i()[2], least)
        _, my0, _, my1 = _bounds(mark)
        top = _bounds(base)[3]
        if top + gap + my1 - my0 > self.ascent + 2:
            gap = least
            base = self.shorten(base, top + gap + my1 - my0 - self.ascent)
        bx0, _, bx1, by1 = _bounds(base)
        mx0, my0, mx1, my1 = _bounds(mark)
        dy = by1 + gap - my0
        dx = (bx0 + bx1 - mx0 - mx1) / 2 + self.slant * (gap + (my1 - my0) / 2) * (1 if self.slant else 0)
        if u:  # ızgarayı bozmadan en yakın piksele
            dx = bx0 + self.snap(mx0 + dx - bx0) - mx0
        return base + _move(mark, dx, dy)

    def shorten(self, base: Shape, need: float) -> Shape:
        u = self.u
        if u:
            for _ in range(math.ceil(need / u - 0.1)):
                _, y0, _, y1 = _bounds(base)
                lines = _flat_lines(base)
                start = max(y0, 0)
                cuts = [start + k * u for k in range(1, round((y1 - start) / u))]
                cuts = [c for c in cuts if all(abs(c - y) > 2 for y in lines)]  # iki yanındaki satır aynı
                if not cuts:
                    break
                cut = cuts[len(cuts) // 2]
                base = _map(base, lambda x, y, cut=cut: (x, y - u if y > cut else y))
            return base
        top = _bounds(base)[3]
        factor = max(0.75, (top - need) / top) if top > 0 else 1
        return _map(base, lambda x, y: (x, y * factor if y > 0 else y))

    def cedilla(self, base: Shape, upper: bool) -> Shape:
        bx0, by0, bx1, by1 = _bounds(base)
        pairs = ("ÇC", "çc", "ŞS", "şs") if upper else ("çc", "ÇC", "şs", "ŞS")
        for marked, plain in pairs:
            a, b = self.shape(marked), self.shape(plain)
            tail = _extra(a, b) if a and b else None
            if tail:
                px0, py0, px1, _ = _bounds(b)
                if _bounds(tail)[3] <= py0 + 0.12 * self.upm:
                    dx = (bx0 + bx1 - px0 - px1) / 2
                    if self.u:
                        dx = self.snap(dx)
                    return base + _move(tail, dx, by0 - py0)
        mid = (bx0 + bx1) / 2
        if self.u:
            u = self.u
            x = bx0 + self.snap(mid - u / 2 - bx0)
            return base + _move(self.cells([(0, -1), (-1, -2)]), x, by0)
        height = 0.2 * self.upm
        tail = self.shape("¸")
        if tail:
            x0, y0, x1, y1 = _bounds(tail)
            return base + _move(tail, mid - (x0 + x1) / 2, by0 - y1 + 0.015 * self.upm)
        comma = self.shape(",")
        if comma:
            x0, y0, x1, y1 = _bounds(comma)
            h = min(height, y1 - y0)
            w = (x1 - x0) * h / max(y1 - y0, 1)
            tail = _fit(comma, w, h)
        else:
            w, h = 0.1 * self.upm, height
            tail = [self.polygon([(w * 0.3, h), (w, h * 0.7), (w * 0.3, 0), (0, h * 0.15), (w * 0.4, h * 0.6)])]
        return base + _move(tail, mid - w / 2, by0 - h - 0.02 * self.upm)

    def build(self, char: str) -> tuple[str, Shape]:
        """(genişliği alınacak harf, konturlar)"""
        if char == "ı":
            return "i", self.i()[1]
        if char == "î":
            stem = self.i()[1]
            box = _bounds(stem)
            return "i", self.above(stem, self.mark("^", max(box[2] - box[0], 0.35 * self.upm)))
        plain = unicodedata.normalize("NFD", char)[0]
        base = self.need(plain)
        if char in "şŞçÇ":
            return plain, self.cedilla(base, char.isupper())
        box = _bounds(base)
        kind = "." if char == "İ" else ":" if char in "öÖüÜ" else "u" if char in "ğĞ" else "^"
        width = box[2] - box[0]
        if kind == "^":
            width = max(width, 0.35 * self.upm)
        return plain, self.above(base, self.mark(kind, width))


# --- TTF/OTF ----------------------------------------------------------------


def _missing(font: TTFont, letters: str) -> str:
    cmap = font.getBestCmap() or {}
    if not all(ord(c) in cmap for c in _LATIN):
        return ""
    return "".join(c for c in letters if cmap.get(ord(c)) in (None, ".notdef"))


def _fonts(data: bytes) -> tuple[list[TTFont], TTCollection | None]:
    if data[:4] == b"ttcf":
        collection = TTCollection(io.BytesIO(data), lazy=True, recalcBBoxes=False, recalcTimestamp=False)
        return list(collection.fonts), collection
    return [TTFont(io.BytesIO(data), lazy=True, recalcBBoxes=False, recalcTimestamp=False)], None


def lacks(data: bytes) -> str:
    """Latin yazı tipinde bulunmayan gerekli Türkçe harfler. İlgisiz ya da okunamayan yazı tipinde boş."""
    try:
        found = {c for font in _fonts(data)[0] for c in _missing(font, REQUIRED)}
    except Exception:  # fontTools bozuk veride her türden hata verebilir
        return ""
    return "".join(c for c in REQUIRED if c in found)


def extend(data: bytes) -> bytes:
    """Eksik Türkçe harfleri eklenmiş yazı tipi; eksik yoksa `data` aynen. Güvenle olmuyorsa FormatError."""
    try:
        fonts, collection = _fonts(data)
        sources = _fonts(data)[0]  # harfler ikinci kopyadan okunur; yazılacak eski harfler hiç açılmaz
        if not any([_extend(font, source) for font, source in zip(fonts, sources, strict=True)]):
            if not any(_missing(f, REQUIRED) for f in sources) and all(_missing_latin(f) for f in sources):
                raise FormatError("Latin yazı tipi değil")
            return data
        out = io.BytesIO()
        (collection or fonts[0]).save(out, **({} if collection else {"reorderTables": False}))
        patched = out.getvalue()
        _verify(data, patched)
    except FormatError:
        raise
    except Exception as e:  # fontTools bozuk ya da alışılmadık veride her türden hata verebilir
        raise FormatError(f"Yazı tipi genişletilemedi ({type(e).__name__})") from e
    return patched


def _missing_latin(font: TTFont) -> bool:
    cmap = font.getBestCmap() or {}
    return not all(ord(c) in cmap for c in _LATIN)


def _extend(font: TTFont, source: TTFont) -> bool:
    """`font`a eksik harfleri ekler; ekleyecek bir şey yoksa False."""
    wanted = _missing(source, REQUIRED + OPTIONAL)
    if not any(c in REQUIRED for c in wanted):
        return False
    if font.flavor or "fvar" in font or "gvar" in font or "CFF2" in font:
        raise FormatError("Değişken ya da sıkıştırılmış yazı tipi desteklenmiyor")
    truetype = "glyf" in font
    if not truetype and "CFF " not in font:
        raise FormatError("Yazı tipinde harf çizimi yok")

    builder = _Builder(source)
    cmap = source.getBestCmap()
    order = list(font.getGlyphOrder())
    hmtx = font["hmtx"]
    hmtx.metrics  # noqa: B018  eski harf sırasıyla açılsın
    vmtx = font["vmtx"] if "vmtx" in font else None
    if truetype:
        glyf = font["glyf"]
    else:
        top = font["CFF "].cff.topDictIndex[0]
        strings = top.CharStrings
        cid = hasattr(top, "ROS")
    post = font["post"] if "post" in font else None
    ltsh = font["LTSH"] if "LTSH" in font else None
    hdmx = font["hdmx"] if "hdmx" in font else None
    tables = font["cmap"].tables

    added: dict[int, str] = {}
    mapped: dict[int, str] = {}
    for char in wanted:
        code = ord(char)
        ready = next((n for n in (UV2AGL.get(code), f"uni{code:04X}") if n in order), None)
        if ready and _drawn(source, ready):  # harf var ama cmap'e bağlanmamış
            mapped[code] = ready
            continue
        try:
            like, shape = builder.build(char)
        except FormatError:
            if char in REQUIRED:
                raise
            continue
        base = cmap[ord(like)]
        advance = hmtx[base][0]
        if truetype:
            name = f"uni{code:04X}" if f"uni{code:04X}" not in order else f"trc{code:04X}"
            pen = TTGlyphPen(None)
            for contour in shape:
                _replay(contour, pen)
            glyph = pen.glyph()
            glyph.recalcBounds(glyf)
            order.append(name)
            glyf.glyphs[name] = glyph
            _grow(font, glyph)
        else:
            if cid:
                number = 1 + max(int(n[3:]) for n in order if n.startswith("cid"))
                name = f"cid{number:05d}"
                fd = top.FDSelect[source.getGlyphID(base)]
                private = top.FDArray[fd].Private
                top.FDSelect.gidArray.append(fd)
                top.CIDCount = max(top.CIDCount, number + 1)
            else:
                name = f"uni{code:04X}" if f"uni{code:04X}" not in order else f"trc{code:04X}"
                private = top.Private
            default = getattr(private, "defaultWidthX", 0)
            width = None if advance == default else advance - getattr(private, "nominalWidthX", 0)
            pen = T2CharStringPen(width, None)
            for contour in shape:
                _replay(contour, pen)
            charstring = pen.getCharString(private=private, globalSubrs=strings.globalSubrs)
            if cid:
                charstring.fdSelectIndex = fd
            strings.charStringsIndex.append(charstring)
            strings.charStrings[name] = len(strings.charStringsIndex) - 1
            if top.charset is not order:
                top.charset.append(name)
            order.append(name)
        hmtx.metrics[name] = (advance, int(math.floor(_bounds(shape)[0] + 0.5)))
        if vmtx is not None:
            vmtx.metrics[name] = vmtx.metrics[base]
        if ltsh is not None:
            ltsh.yPels[name] = 1
        if hdmx is not None:
            for widths in hdmx.hdmx.values():
                widths[name] = widths[base]
        added[code] = name

    if len(order) > 0xFFFF:
        raise FormatError("Yazı tipinde yeni harfe yer yok")
    font.setGlyphOrder(order)
    if truetype:
        glyf.glyphOrder = order
    else:
        top.charset = order
    font.getReverseGlyphMap(rebuild=True)
    font["maxp"].numGlyphs = len(order)
    if post is not None and post.formatType in (1.0, 2.0):
        post.formatType = 2.0
        post.extraNames, post.mapping = [], {}
    for table in tables:
        if table.isUnicode() and table.format != 14:
            table.cmap.update(added | mapped)
    if "DSIG" in font:  # imza artık tutmaz
        del font["DSIG"]
    return bool(added or mapped)


def _drawn(font: TTFont, name: str) -> bool:
    glyphs = font.getGlyphSet()
    pen = BoundsPen(glyphs)
    glyphs[name].draw(pen)
    return pen.bounds is not None


def _grow(font: TTFont, glyph) -> None:
    """Yeni harf sınırları aşıyorsa maxp ve head büyür; hiçbir değer küçülmez."""
    maxp, head = font["maxp"], font["head"]
    if not glyph.numberOfContours:
        return
    if maxp.tableVersion >= 0x00010000:
        maxp.maxPoints = max(maxp.maxPoints, len(glyph.coordinates))
        maxp.maxContours = max(maxp.maxContours, glyph.numberOfContours)
    head.xMin, head.yMin = min(head.xMin, glyph.xMin), min(head.yMin, glyph.yMin)
    head.xMax, head.yMax = max(head.xMax, glyph.xMax), max(head.yMax, glyph.yMax)


def _verify(data: bytes, patched: bytes) -> None:
    """Yeniden okur: eski harfler, eşlemeler, ölçüler ve dokunulmayan tablolar aynı mı?"""
    for old, new in zip(_fonts(data)[0], _fonts(patched)[0], strict=True):
        order = old.getGlyphOrder()
        same = len(new.getGlyphOrder()) >= len(order)
        for tag in old.reader.keys():
            if tag not in _REWRITTEN:
                same = same and tag in new.reader and new.reader[tag] == old.reader[tag]
        if "glyf" in old:
            a, b = old["glyf"].glyphs, new["glyf"].glyphs
            for i, name in enumerate(order):
                x, y = a[name], b[new.getGlyphOrder()[i]]
                same = same and getattr(x, "data", b"").rstrip(b"\0") == getattr(y, "data", b"").rstrip(b"\0")
        elif "CFF " in old:
            a, b = (f["CFF "].cff.topDictIndex[0].CharStrings for f in (old, new))
            for i, name in enumerate(order):
                x, y = a[name], b[new.getGlyphOrder()[i]]
                x.compile(), y.compile()
                same = same and x.bytecode == y.bytecode
        for i, name in enumerate(order):
            same = same and old["hmtx"][name] == new["hmtx"][new.getGlyphOrder()[i]]
        for x, y in zip(old["cmap"].tables, new["cmap"].tables, strict=True):
            if x.format != 14:
                same = same and all(
                    code in y.cmap and new.getGlyphID(y.cmap[code]) == old.getGlyphID(n) for code, n in x.cmap.items()
                )
        for tag, fields in (("hhea", ("ascent", "descent", "lineGap")), ("head", ("unitsPerEm",)),
                            ("OS/2", ("fsType", "sTypoAscender", "sTypoDescender", "usWinAscent", "usWinDescent"))):  # fmt: skip
            if tag in old:
                same = same and all(getattr(old[tag], f) == getattr(new[tag], f) for f in fields)
        if not same:
            raise FormatError("Genişletilen yazı tipi denetimi geçemedi")


# --- BMFont (.fnt + png) ----------------------------------------------------

_FIELDS = ("id", "x", "y", "width", "height", "xoffset", "yoffset", "xadvance", "page", "chnl")
_CHAR = struct.Struct("<IHHHHhhhBB")
_PAIR = re.compile(r'(\w+)=("[^"]*"|\S+)')


class _BMFont:
    """Metin, XML ya da ikili .fnt; yalnız yeni harfler eklenip scaleH değişir, gerisi aynen kalır."""

    def __init__(self, data: bytes):
        self.data = data
        self.kind = "binary" if data[:4] == b"BMF\x03" else "xml" if data.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] == b"<" else "text"
        if self.kind == "binary":
            self._binary()
            return
        text = data.decode("utf-8")
        tag = "<{}\\b([^>]*)>" if self.kind == "xml" else "(?m)^{}[ \\t]+([^\r\n]*)"

        def pairs(name: str) -> list[dict[str, str]]:
            return [{k: v.strip('"') for k, v in _PAIR.findall(m)} for m in re.findall(tag.format(name), text)]

        self.chars = {int(c["id"]): {k: int(c.get(k, 0)) for k in _FIELDS} for c in pairs("char")}
        common = pairs("common")[0]
        self.line, self.width, self.height = (int(common[k]) for k in ("lineHeight", "scaleW", "scaleH"))
        if int(common.get("packed", 0)):
            raise FormatError("Kanallara paketlenmiş yazı tipi")
        self.pages = [p["file"] for p in sorted(pairs("page"), key=lambda p: int(p["id"]))]

    def _binary(self) -> None:
        self.blocks: list[tuple[int, bytes]] = []
        at = 4
        while at < len(self.data):
            kind, size = struct.unpack_from("<BI", self.data, at)
            body = self.data[at + 5 : at + 5 + size]
            if len(body) != size:
                raise FormatError("Yazı tipi dosyası kısa")
            self.blocks.append((kind, body))
            at += 5 + size
        found = dict(self.blocks)
        self.line, _base, self.width, self.height, pages, flags = struct.unpack_from("<HHHHHB", found[2])
        if flags & 0x80:
            raise FormatError("Kanallara paketlenmiş yazı tipi")
        self.pages = [p.decode("utf-8") for p in found[3].split(b"\0") if p]
        records = (_CHAR.unpack_from(found[4], i) for i in range(0, len(found[4]), _CHAR.size))
        self.chars = {r[0]: dict(zip(_FIELDS, r)) for r in records}

    def write(self, new: list[dict[str, int]], height: int) -> bytes:
        if self.kind == "binary":
            out = bytearray(b"BMF\x03")
            for kind, body in self.blocks:
                if kind == 2:
                    body = body[:6] + struct.pack("<H", height) + body[8:]
                elif kind == 4:
                    records = [body[i : i + _CHAR.size] for i in range(0, len(body), _CHAR.size)]
                    records += [_CHAR.pack(*(c[k] for k in _FIELDS)) for c in new]
                    body = b"".join(sorted(records, key=lambda r: struct.unpack_from("<I", r)[0]))
                out += struct.pack("<BI", kind, len(body)) + body
            return bytes(out)
        text = self.data.decode("utf-8")
        eol = "\r\n" if "\r\n" in text else "\n"
        quote = '"' if self.kind == "xml" else ""
        text = re.sub(rf"\bscaleH={quote}\d+{quote}", f"scaleH={quote}{height}{quote}", text, count=1)
        count = f"count={quote}{len(self.chars) + len(new)}{quote}"
        opening = "<chars" if self.kind == "xml" else "chars"
        text, found = re.subn(rf"({opening}[ \t]+)count={quote}\d+{quote}", rf"\g<1>{count}", text, count=1)
        lines = [" ".join(f"{k}={quote}{c[k]}{quote}" for k in _FIELDS) for c in new]
        if self.kind == "xml":
            at = text.index("</chars>")
            added = "".join(f"  <char {line} />{eol}  " for line in lines)
        else:
            last = list(re.finditer(r"(?m)^char [^\r\n]*", text))[-1]
            at = last.end()
            added = "".join(f"{eol}char {line}" for line in lines)
        if not found:
            raise FormatError("Yazı tipi dosyasının düzeni tanınmadı")
        return (text[:at] + added + text[at:]).encode("utf-8")


def _alpha(image: Image.Image) -> Image.Image:
    """Harflerin şekli: saydamlık, ya da siyah zeminli gri resimde parlaklık."""
    if image.mode in ("RGBA", "LA") and image.getchannel("A").getextrema()[0] < 255:
        return image.getchannel("A")
    if image.mode in ("L", "RGB") and image.convert("L").getpixel((image.width - 1, image.height - 1)) < 16:
        return image.convert("L")
    raise FormatError("Yazı tipi resminin biçimi desteklenmiyor")


def _ink_color(image: Image.Image, mask: Image.Image) -> tuple[int, ...]:
    """Harfin tek rengi; çerçeveli ya da renk geçişli yazı tipinde güvenle türetilemez."""
    rgb = image.convert("RGB").tobytes()
    pixels = [tuple(rgb[3 * i : 3 * i + 3]) for i, a in enumerate(mask.tobytes()) if a > 200]
    if not pixels or any(max(c) - min(c) > 24 for c in zip(*pixels)):
        raise FormatError("Çerçeveli ya da renkli yazı tipi")
    return pixels[len(pixels) // 2]


def bmfont(fnt: bytes, images: list[bytes], letters: str) -> tuple[bytes, list[bytes]]:
    """(yeni .fnt, yeni sayfalar). Yeni harfler büyütülen ilk sayfanın alt kısmına yazılır."""
    from .formats import gmfont

    font = _BMFont(fnt)
    pages = [Image.open(io.BytesIO(b)) for b in images]
    for page in pages:
        page.load()
        if page.format != "PNG" or page.size != (font.width, font.height):
            raise FormatError("Yazı tipi resmi .fnt ile uyuşmuyor")
    masks = [_alpha(p) for p in pages]

    helpers = "iınrxuzcCtTçÇţŢ," + "".join(unicodedata.normalize("NFD", c)[0] for c in letters)
    sources = [c for c in dict.fromkeys(helpers) if ord(c) in font.chars and font.chars[ord(c)]["width"]]
    if "i" not in sources:
        raise FormatError("Yazı tipinde i harfi yok")
    lift = min(0, min(font.chars[ord(c)]["yoffset"] for c in sources))
    tall = max(font.line, max(font.chars[ord(c)]["yoffset"] + font.chars[ord(c)]["height"] for c in sources)) - lift
    sheet = Image.new("L", (sum(font.chars[ord(c)]["width"] + 2 for c in sources), tall), 0)
    cells: dict[int, gmfont._Glyph] = {}
    x = 0
    for c in sources:
        g = font.chars[ord(c)]
        box = (g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"])
        sheet.paste(masks[g["page"]].crop(box), (x, g["yoffset"] - lift))
        cells[ord(c)] = gmfont._Glyph(ord(c), x, 0, g["width"], tall, g["xadvance"], g["xoffset"], b"\0\0")
        x += g["width"] + 2
    white = Image.new("RGBA", sheet.size, (255, 255, 255, 0))
    white.putalpha(sheet)
    maker = gmfont._Maker(gmfont._Font(0, b"", 0, cells), white)
    if maker.dotless is None:
        raise FormatError("i harfinin noktası gövdesinden ayrılamıyor")
    ig = font.chars[ord("i")]
    color = _ink_color(pages[ig["page"]].crop((ig["x"], ig["y"], ig["x"] + ig["width"], ig["y"] + ig["height"])),
                       masks[ig["page"]].crop((ig["x"], ig["y"], ig["x"] + ig["width"], ig["y"] + ig["height"])))  # fmt: skip

    made: list[tuple[Image.Image, dict[str, int]]] = []
    for char in letters:
        result = maker.make(char)
        like = font.chars.get(ord(unicodedata.normalize("NFD", char)[0] if char != "ı" else "i"))
        if result is None or like is None:
            raise FormatError(f"Yazı tipine {char} harfi eklenemiyor")
        image, glyph = result
        alpha = image.getchannel("A")
        left, top, right, bottom = alpha.getbbox() or (0, 0, 1, 1)
        record = dict(like, id=ord(char), width=right - left, height=bottom - top, xoffset=glyph.offset + left,
                      yoffset=top + lift, page=0)  # fmt: skip
        made.append((alpha.crop((left, top, right, bottom)), record))

    pad, x, y, row = 2, 0, font.height + 2, 0
    for image, record in made:
        if x + image.width > font.width:
            x, y, row = 0, y + row + pad, 0
        if image.width > font.width:
            raise FormatError("Yazı tipi resmi çok dar")
        record["x"], record["y"] = x, y
        x, row = x + image.width + pad, max(row, image.height)
    height = y + row + pad
    if not font.height & (font.height - 1):  # ikinin kuvveti kalsın
        height = 1 << (height - 1).bit_length()
    if height > 16384:
        raise FormatError("Yazı tipi resmi büyütülemiyor")

    out = []
    for n, (page, mask) in enumerate(zip(pages, masks)):
        opaque = page.mode in ("L", "RGB")
        fill = 0 if opaque else (*page.convert("RGBA").getpixel((page.width - 1, page.height - 1))[:3], 0)
        if page.mode == "LA":
            fill = (fill[0], 0)
        big = Image.new(page.mode, (font.width, height), fill)
        big.paste(page, (0, 0))
        if n == 0:
            for image, record in made:
                ink = Image.new("RGB", image.size, color)
                if opaque:
                    tile = Image.composite(ink, Image.new("RGB", image.size), image).convert(page.mode)
                else:
                    tile = ink.convert("RGBA")
                    tile.putalpha(image)
                    tile = tile.convert(page.mode)
                big.paste(tile, (record["x"], record["y"]))
        buffer = io.BytesIO()
        big.save(buffer, "PNG")
        again = Image.open(io.BytesIO(buffer.getvalue()))
        if again.crop((0, 0, page.width, page.height)).tobytes() != page.tobytes():
            raise FormatError("Yazı tipi resmi denetimi geçemedi")
        out.append(buffer.getvalue())

    patched = font.write([r for _, r in made], height)
    check = _BMFont(patched)
    if any(check.chars.get(c) != g for c, g in font.chars.items()) or not all(ord(c) in check.chars for c in letters):
        raise FormatError("Yazı tipi denetimi geçemedi")
    return patched, out


def _same_input(original: bytes, patched: bytes) -> Callable[[bytes], bytes]:
    def apply(data: bytes) -> bytes:
        if data != original:
            raise FormatError("Yazı tipi dosyası beklenenden farklı")
        return patched

    return apply


def _fail(message: str) -> Callable[[bytes], bytes]:
    def apply(_data: bytes) -> bytes:
        raise FormatError(message)

    return apply


def _bmfont_fixes(rel: str, data: bytes, read: Callable[[str], bytes | None]) -> Iterator[FontFix]:
    try:
        font = _BMFont(data)
    except Exception:  # BMFont olmayan .fnt: ilgisiz
        return
    if not all(ord(c) in font.chars for c in _LATIN):
        return
    lacking = "".join(c for c in REQUIRED if ord(c) not in font.chars)
    if not lacking:
        return
    try:
        rels = [str(PurePosixPath(rel).parent / page.replace("\\", "/")) for page in font.pages]
        images = [read(r) for r in rels]
        if not images or None in images or any(".." in PurePosixPath(r).parts for r in rels):
            raise FormatError("Yazı tipi resmi bulunamadı")
        extra = "".join(c for c in OPTIONAL if ord(c) not in font.chars and ord(unicodedata.normalize("NFD", c)[0]) in font.chars)
        patched, pages = bmfont(data, images, lacking + extra)
    except Exception as e:  # bozuk .fnt ya da resim: harfler sadeleşsin
        yield FontFix(rel, lacking, _fail(str(e) if isinstance(e, FormatError) else "Yazı tipi genişletilemedi"))
        return
    for r, old, new in zip(rels, images, pages, strict=True):
        yield FontFix(r, lacking, _same_input(old, new), group=rel)
    yield FontFix(rel, lacking, _same_input(data, patched), group=rel)


def fixes(game: Path, read: Callable[[str], bytes | None]) -> Iterator[FontFix]:
    """Açıkta duran yazı tiplerinden Türkçe harfi eksik olanlar."""
    for folder, _dirs, files in os.walk(game):
        for name in sorted(files):
            path = Path(folder, name)
            suffix = path.suffix.lower()
            if suffix not in (".ttf", ".otf", ".ttc", ".fnt"):
                continue
            try:
                if path.stat().st_size > _MAX_SIZE:
                    continue
            except OSError:
                continue
            rel = path.relative_to(game).as_posix()
            data = read(rel)
            if data is None:
                continue
            if suffix == ".fnt":
                yield from _bmfont_fixes(rel, data, read)
            elif lacking := lacks(data):
                yield FontFix(rel, lacking, extend)
