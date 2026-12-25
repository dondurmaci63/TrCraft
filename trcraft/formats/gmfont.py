"""GameMaker yazı tiplerine eksik Türkçe harfleri ekler.

Oyunun kendi harflerinden türetilir (i -> ı, g + kavis -> ğ …), böylece yazı tipinin havası bozulmaz.
PNG dokulu eski oyunlarda harfleri eklenen yazı tipleri yeni bir doku sayfasına taşınır, eski dokulara dokunulmaz.
Doku gruplu (TGIN) ya da QOI dokulu oyunlarda yeni sayfa açılmaz: harfler hiçbir resmin kullanmadığı boş yere yazılır.
"""

from __future__ import annotations

import io
import struct
from collections.abc import Callable
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

from ..model import FormatError
from . import gmqoi

_PNG = b"\x89PNG\r\n\x1a\n"
_PAGE = 2048
_LETTERS = "ıİğĞşŞçÇöÖüÜâÂîÎûÛ"
# Yazı tipine eklenemezse yerine yazılacak harf
_PLAIN = dict(zip(_LETTERS + "“”’‘–—…", [*"iIgGsScCoOuUaAiIuU", '"', '"', "'", "'", "-", "-", "..."], strict=True))


@dataclass
class Extension:
    records: list[tuple[int, Callable[[int], bytes]]] = field(default_factory=list)  # (FONT tablosundaki yer, kayıt)
    edits: list[tuple[int, bytes]] = field(default_factory=list)
    pages: list[bytes] = field(default_factory=list)  # yeni doku sayfaları (PNG)
    replace: dict[str, str] = field(default_factory=dict)
    blobs: dict[int, bytes] = field(default_factory=dict)  # yeniden yazılan doku sayfaları


@dataclass
class _Glyph:
    char: int
    x: int
    y: int
    w: int
    h: int
    shift: int
    offset: int
    kerning: bytes  # sayısıyla birlikte

    def pack(self) -> bytes:
        return struct.pack("<HHHHHHh", self.char, self.x, self.y, self.w, self.h, self.shift, self.offset) + self.kerning


@dataclass
class _Font:
    slot: int  # FONT tablosunda adresinin durduğu yer
    head: bytes  # harf sayısına kadar olan alanlar
    tpag: int
    glyphs: dict[int, _Glyph]


def _u32s(data: bytes, at: int, count: int = 1) -> tuple[int, ...]:
    return struct.unpack_from(f"<{count}I", data, at)


def _fonts(data: bytes, base: int) -> list[_Font]:
    """Sürüme göre alan sayısı değişir; harf tablosunun yeri tutarlılıktan bulunur. Tanınmayan düzende ValueError."""
    fonts = []
    count = _u32s(data, base)[0]
    for i in range(count):
        slot = base + 4 + 4 * i
        at = _u32s(data, slot)[0]
        for head in range(40, 64, 4):
            n, first = _u32s(data, at + head, 2)
            if 0 < n < 70000 and first == at + head + 4 + 4 * n:
                break
        else:
            raise ValueError("harf tablosu")
        glyphs = {}
        pointers = _u32s(data, at + head + 4, n)
        for k, p in enumerate(pointers):
            *fields, kerns = struct.unpack_from("<HHHHHHhH", data, p)
            if k + 1 < n and pointers[k + 1] != p + 16 + 4 * kerns:
                raise ValueError("harf kaydı")
            glyphs[fields[0]] = _Glyph(*fields, data[p + 14 : p + 16 + 4 * kerns])
        fonts.append(_Font(slot, data[at : at + head], _u32s(data, at + 28)[0], glyphs))
    return fonts


def check(data: bytes, base: int, patched: bytes, new_base: int) -> None:
    """Eski yazı tiplerindeki her harf yenisinde aynı yerde duruyor mu? Durmuyorsa ValueError."""
    try:
        before = _fonts(data, base)
    except (ValueError, struct.error):
        return  # tanınmayan düzene zaten dokunulmadı
    for a, b in zip(before, _fonts(patched, new_base), strict=True):
        if any(b.glyphs.get(c) != g for c, g in a.glyphs.items()):
            raise ValueError("harf tablosu")


def _texture_entries(data: bytes, base: int) -> tuple[int, list[int]]:
    """(girdi boyu, PNG adresleri). Doku düzeni tanınmıyorsa ValueError."""
    count = _u32s(data, base)[0]
    entries = _u32s(data, base + 4, count)
    if count > 1:
        size = entries[1] - entries[0]
    else:
        size = next((n for n in (8, 12) if data[(p := _u32s(data, entries[0] + n - 4)[0]) : p + 8] == _PNG), 0)
    if size not in (8, 12):
        raise ValueError("doku kaydı")
    images = [_u32s(data, e + size - 4)[0] for e in entries]
    if any(data[p : p + 8] != _PNG for p in images):
        raise ValueError("doku biçimi")
    return size, images


# --- harf çizimi -----------------------------------------------------------


def _rows(img: Image.Image) -> list[bool]:
    """Hangi satırlarda mürekkep var?"""
    small = img.getchannel("A").point(lambda v: 255 if v > 40 else 0)
    return [small.crop((0, y, img.width, y + 1)).getbbox() is not None for y in range(img.height)]


def _ink(img: Image.Image) -> tuple[int, int, int, int]:
    return img.getchannel("A").getbbox() or (0, 0, img.width, img.height)


class _Maker:
    def __init__(self, font: _Font, image: Image.Image):
        self.font, self.image = font, image
        self.dot, self.dotless, self.gap = self._split_i()

    def cell(self, char: str) -> Image.Image | None:
        g = self.font.glyphs.get(ord(char))
        if g is None or not g.w or not g.h:
            return None
        return self.image.crop((g.x, g.y, g.x + g.w, g.y + g.h))

    def _split_i(self) -> tuple[Image.Image | None, Image.Image | None, int]:
        """i harfini noktası ve gövdesi olarak ayırır."""
        img = self.cell("i")
        if img is None:
            return None, None, 0
        rows = _rows(img)
        top = next((y for y, on in enumerate(rows) if on), 0)
        hole = next((y for y in range(top, len(rows)) if not rows[y]), len(rows))
        body = next((y for y in range(hole, len(rows)) if rows[y]), None)
        if body is None:  # nokta gövdeye değiyor; gövdenin nerede başladığını benzer harften öğren
            like = next((c for c in map(self.cell, "ınrxuz") if c), None)
            body = _rows(like).index(True) if like and any(_rows(like)) else 0
            hole = body - 1
            if hole <= top:
                return None, None, 0
        dotless = img.copy()
        dotless.paste((255, 255, 255, 0), (0, 0, img.width, body))
        dot = img.crop((0, top, img.width, hole))
        return dot.crop(_ink(dot)), dotless, body - hole

    def _mark(self, kind: str, width: int, height: int) -> Image.Image:
        """Nokta, iki nokta, kavis ya da şapka."""
        dot = self.dot or Image.new("RGBA", (max(1, height), max(1, height)), (255, 255, 255, 255))
        if kind == ".":
            return dot
        if kind == ":":
            gap = max(1, round(dot.width * 0.8))
            out = Image.new("RGBA", (2 * dot.width + gap, dot.height), (255, 255, 255, 0))
            out.paste(dot, (0, 0))
            out.paste(dot, (dot.width + gap, 0))
            return out
        w, h = max(3, round(width * 0.62)), max(2, round(dot.height * 1.15))
        if w <= 5 or h <= 2:  # piksel yazı tipi
            out = Image.new("RGBA", (3, 2), (255, 255, 255, 0))
            for x, y in ((0, 0), (1, 1), (2, 0)) if kind == "u" else ((0, 1), (1, 0), (2, 1)):
                out.putpixel((x, y), (255, 255, 255, 255))
            return out
        s = 8
        alpha = Image.new("L", (w * s, h * s), 0)
        draw = ImageDraw.Draw(alpha)
        thick = max(1.0, h * 0.5) * s
        if kind == "u":
            draw.ellipse((0, -h * s, w * s - 1, h * s - 1), fill=255)
            draw.ellipse((thick * 0.9, -h * s, w * s - 1 - thick * 0.9, h * s - 1 - thick), fill=0)
        else:
            mid = w * s / 2
            draw.polygon([(0, h * s), (mid - thick * 0.4, 0), (mid + thick * 0.4, 0), (w * s, h * s),
                          (w * s - thick, h * s), (mid, thick * 0.8), (thick, h * s)], fill=255)  # fmt: skip
        out = Image.new("RGBA", (w, h), (255, 255, 255, 0))
        out.putalpha(alpha.resize((w, h), Image.Resampling.BOX))
        return out

    def _above(self, base: Image.Image, mark: Image.Image) -> tuple[Image.Image, int]:
        """İşareti harfin üstüne koyar. (resim, sola taşma)"""
        x0, y0, x1, y1 = _ink(base)
        gap = max(1, min(self.gap or 1, round(mark.height * 0.6)))
        room = y0 - mark.height - gap
        if room < 0:  # üstte yer yok: gövdeyi biraz bas
            short = max(1, y1 - y0 + room)
            body = base.crop((0, y0, base.width, y1)).resize((base.width, short), Image.Resampling.LANCZOS)
            base = Image.new("RGBA", base.size, (255, 255, 255, 0))
            base.paste(body, (0, y1 - short))
            room = 0
        left = round((x0 + x1 - mark.width) / 2)
        pad = max(0, -left)
        out = Image.new("RGBA", (max(base.width + pad, left + pad + mark.width), base.height), (255, 255, 255, 0))
        out.paste(base, (pad, 0))
        out.paste(mark, (left + pad, room))
        return out, pad

    def _cedilla(self, base: Image.Image) -> Image.Image:
        """ç'nin kuyruğu varsa o, yoksa virgül."""
        x0, y0, x1, y1 = _ink(base)
        tail = None
        for with_tail, without in (("ç", "c"), ("Ç", "C"), ("ţ", "t"), ("Ţ", "T")):
            a, b = self.cell(with_tail), self.cell(without)
            if a and b and _ink(a)[3] > _ink(b)[3] + 1:
                tail = a.crop((0, _ink(b)[3], a.width, a.height))
                break
        if tail is None:
            tail = self.cell(",") or self._mark(".", 0, max(1, (y1 - y0) // 6))
            tail = tail.crop(_ink(tail))
            most = max(2, round((y1 - y0) * 0.3))
            if tail.height > most:
                tail = tail.resize((max(1, round(tail.width * most / tail.height)), most), Image.Resampling.LANCZOS)
            gap = 1 if y1 - y0 > 12 else 0
        else:
            tail = tail.crop((_ink(tail)[0], 0, _ink(tail)[2], _ink(tail)[3]))
            gap = 0
        out = Image.new("RGBA", (max(base.width, tail.width), y1 + gap + tail.height), (255, 255, 255, 0))
        out.paste(base, (0, 0))
        out.paste(tail, (max(0, round((x0 + x1 - tail.width) / 2)), y1 + gap))
        return out

    def make(self, char: str) -> tuple[Image.Image, _Glyph] | None:
        plain = _PLAIN[char]
        old = self.font.glyphs.get(ord(plain))
        base = self.dotless if char in "ıî" else self.cell(plain)
        if old is None:
            return None
        if base is None:  # çizilemedi: en azından benzer harf görünsün
            base = self.cell(plain)
            return (base, _Glyph(ord(char), 0, 0, base.width, base.height, old.shift, old.offset, b"\0\0")) if base else None
        pad = 0
        height = max(1, round((_ink(base)[3] - _ink(base)[1]) * 0.14))
        width = _ink(base)[2] - _ink(base)[0]
        if char in "şŞçÇ":
            img = self._cedilla(base)
        elif char == "ı":
            img = base
        elif char == "î":
            img, pad = self._above(base, self._mark("^", max(width, 6), height))
        else:
            kind = "." if char == "İ" else ":" if char in "öÖüÜ" else "u" if char in "ğĞ" else "^"
            img, pad = self._above(base, self._mark(kind, width, height))
        return img, _Glyph(ord(char), 0, 0, img.width, img.height, old.shift, old.offset - pad, b"\0\0")


# --- hepsi bir arada -------------------------------------------------------


def extend(data: bytes, chunks: dict[str, tuple[int, int]], used: set[str]) -> Extension:
    """`used` yeni metinlerde geçen karakterler. Harf eklenemeyen durumda `replace` benzer harfleri verir."""
    out = Extension()
    try:
        fonts = _fonts(data, chunks["FONT"][0]) if "FONT" in chunks else []
    except (ValueError, struct.error):
        fonts = None
    if fonts is None:
        # Harfleri okuyamıyoruz: kutu ya da boşluk çıkmasındansa benzer harf
        out.replace = {c: p for c, p in _PLAIN.items() if c in used}
        return out

    def lacking(font: _Font) -> list[str]:
        has = font.glyphs
        return [c for c, p in _PLAIN.items() if c in used and ord(c) not in has and ord(p[0]) in has]

    made: dict[int, dict[int, _Glyph]] = {}
    if any(c in _LETTERS for f in fonts for c in lacking(f)) and "TXTR" in chunks:

        def wanted(f: _Font) -> list[str]:
            return [c for c in lacking(f) if c in _LETTERS]

        try:
            if "TGIN" not in chunks and _png_pages(data, chunks["TXTR"][0]):
                made = _draw(data, chunks["TXTR"][0], fonts, wanted, out)
            else:
                made = _fill(data, chunks, fonts, wanted, out)
        except (FormatError, ValueError, struct.error, OSError, IndexError):
            out, made = Extension(), {}
    for i, f in enumerate(fonts):
        for c in lacking(f):
            if ord(c) not in made.get(i, {}):
                out.replace[c] = _PLAIN[c]
    return out


def _draw(
    data: bytes, txtr: int, fonts: list[_Font], lacking: Callable[[_Font], list[str]], out: Extension
) -> dict[int, dict[int, _Glyph]]:
    _, images = _texture_entries(data, txtr)
    opened: dict[int, Image.Image] = {}
    jobs = []
    made: dict[int, dict[int, _Glyph]] = {}
    for i, font in enumerate(fonts):
        chars = lacking(font)
        if not chars or sum(f.tpag == font.tpag for f in fonts) > 1:
            continue
        x, y, w, h, tx, ty, tw, th, _, _, page = struct.unpack_from("<11H", data, font.tpag)
        if (tx, ty, tw, th) != (0, 0, w, h) or page >= len(images):
            continue
        if page not in opened:
            if len(opened) > 3:
                opened.clear()
            opened[page] = Image.open(io.BytesIO(data[images[page] :])).convert("RGBA")
        image = opened[page].crop((x, y, x + w, y + h))
        maker = _Maker(font, image)
        pieces = [p for p in map(maker.make, chars) if p]
        sheet = _append(image, pieces)
        if sheet is None:
            continue
        made[i] = {g.char: g for _, g in pieces}
        jobs.append((i, sheet))

    # Yeni sayfalara yerleştir (raf raf)
    pages: list[Image.Image] = []
    shelf_x = shelf_y = shelf_h = _PAGE
    for i, sheet in sorted(jobs, key=lambda j: -j[1].height):
        if shelf_x + sheet.width > _PAGE:
            shelf_x, shelf_y, shelf_h = 0, shelf_y + shelf_h, sheet.height + 2
        if shelf_y + sheet.height > _PAGE:
            pages.append(Image.new("RGBA", (_PAGE, _PAGE), (255, 255, 255, 0)))
            shelf_x, shelf_y, shelf_h = 0, 0, sheet.height + 2
        pages[-1].paste(sheet, (shelf_x, shelf_y))
        w, h = sheet.size
        rect = struct.pack("<11H", shelf_x, shelf_y, w, h, 0, 0, w, h, w, h, len(images) + len(pages) - 1)
        out.edits.append((fonts[i].tpag, rect))
        out.records.append((fonts[i].slot, _record(fonts[i], made[i])))
        shelf_x += w + 2
    for page in pages:
        buffer = io.BytesIO()
        page.save(buffer, "PNG")
        out.pages.append(buffer.getvalue())
    return made


def _png_pages(data: bytes, base: int) -> bool:
    try:
        _texture_entries(data, base)
    except (ValueError, struct.error, IndexError):
        return False
    return True


def _fill(
    data: bytes, chunks: dict, fonts: list[_Font], lacking: Callable[[_Font], list[str]], out: Extension
) -> dict[int, dict[int, _Glyph]]:
    """Harfleri yazı tipinin kendi resmindeki boş satırlara, sığmazsa aynı doku grubundaki boş yere yazar."""
    atlas = Atlas(data, chunks)
    made: dict[int, dict[int, _Glyph]] = {}
    for i, font in enumerate(fonts):
        chars = lacking(font)
        if not chars or sum(f.tpag == font.tpag for f in fonts) > 1:
            continue
        x, y, w, h, tx, ty, tw, th, _, _, page = struct.unpack_from("<11H", data, font.tpag)
        if (tx, ty, tw, th) != (0, 0, w, h):
            continue
        image = atlas.image(page).crop((x, y, x + w, y + h))
        maker = _Maker(font, image)
        pieces = [p for p in map(maker.make, chars) if p]
        if not pieces:
            continue
        top = max((g.y + g.h for g in font.glyphs.values()), default=0) + 2
        spots = _shelve([img.size for img, _ in pieces], w, h - top)
        if spots and image.crop((0, top, w, h)).getchannel("A").getbbox() is None:
            for (img, g), (gx, gy) in zip(pieces, spots):
                g.x, g.y = gx, top + gy
                atlas.image(page).paste(img, (x + g.x, y + g.y))
            atlas.changed.add(page)
        else:
            sheet = _append(image, pieces)
            spot = sheet and atlas.place(atlas.group(page), *sheet.size)
            if not spot:
                continue
            target, sx, sy = spot
            atlas.image(target).paste(sheet, (sx, sy))
            sw, sh = sheet.size
            out.edits.append((font.tpag, struct.pack("<11H", sx, sy, sw, sh, 0, 0, sw, sh, sw, sh, target)))
        made[i] = {g.char: g for _, g in pieces}
        out.records.append((font.slot, _record(font, made[i])))
    out.blobs = atlas.blobs()
    return made


def _shelve(sizes: list[tuple[int, int]], width: int, height: int) -> list[tuple[int, int]] | None:
    """Parçaları 2 piksel arayla raf raf dizer; sığmazsa None."""
    x, y, row, out = 2, 0, 0, []
    for w, h in sizes:
        if x + w + 2 > width:
            x, y, row = 2, y + row + 2, 0
        if x + w + 2 > width or y + h > height:
            return None
        out.append((x, y))
        x, row = x + w + 2, max(row, h)
    return out


def _append(image: Image.Image, pieces: list[tuple[Image.Image, _Glyph]]) -> Image.Image | None:
    """Yeni harfleri yazı tipi resminin altına dizer, yerlerini kayıtlarına yazar."""
    if not pieces:
        return None
    x, y, row = 2, image.height + 2, 0
    for img, g in pieces:
        if x + img.width + 2 > image.width:
            x, y, row = 2, y + row + 2, 0
        if img.width + 4 > image.width:
            return None
        g.x, g.y = x, y
        x, row = x + img.width + 2, max(row, img.height)
    height = y + row + 2
    if height > _PAGE or image.width > _PAGE:
        return None
    sheet = Image.new("RGBA", (image.width, height), (255, 255, 255, 0))
    sheet.paste(image, (0, 0))
    for img, g in pieces:
        sheet.paste(img, (g.x, g.y))
    return sheet


def _record(font: _Font, new: dict[int, _Glyph]) -> Callable[[int], bytes]:
    glyphs = [g for _, g in sorted({**font.glyphs, **new}.items())]
    head = bytearray(font.head)
    struct.pack_into("<I", head, 24, max(_u32s(font.head, 24)[0], glyphs[-1].char))

    def at(address: int) -> bytes:
        packed = [g.pack() for g in glyphs]
        where, pointers = address + len(head) + 4 + 4 * len(packed), []
        for p in packed:
            pointers.append(where)
            where += len(p)
        return bytes(head) + struct.pack(f"<{len(packed) + 1}I", len(packed), *pointers) + b"".join(packed)

    return at


def textures(data: bytes, base: int, size: int, new: int, pages: list[bytes], blobs: dict[int, bytes] | None = None) -> bytes:
    """TXTR bölümünü `new` adresine göre yeniden kurar; `blobs` sayfalarını değiştirir ya da sonuna `pages` ekler."""
    if blobs:
        return _replaced(data, base, size, new, blobs)
    if not pages:
        return _moved(data, base, size, new)
    entry, images = _texture_entries(data, base)
    count = len(images)
    table = _u32s(data, base + 4, count)
    first = min(images)
    total = count + len(pages)
    entries_at = 4 + 4 * total
    blobs_at = entries_at + entry * total
    blobs_at += -(new + blobs_at) % 128
    body = bytearray(blobs_at)
    struct.pack_into(f"<{total + 1}I", body, 0, total, *(new + entries_at + entry * i for i in range(total)))
    move = new + blobs_at - first
    for i in range(total):
        at = entries_at + entry * i
        if i < count:
            body[at : at + entry] = data[table[i] : table[i] + entry]
            struct.pack_into("<I", body, at + entry - 4, images[i] + move)
    body += data[first : base + size]
    for i, png in enumerate(pages, count):
        body += b"\0" * (-(new + len(body)) % 128)
        struct.pack_into("<I", body, entries_at + entry * i + entry - 4, new + len(body))
        body += png
    body += b"\0" * (-(new + len(body)) % 128)
    return bytes(body)


def _image_slots(data: bytes, base: int, size: int) -> list[int | None]:
    """Her doku kaydında resim adresinin durduğu yer; resmi dosya dışında tutulan dokuda None."""
    count = _u32s(data, base)[0]
    entries = _u32s(data, base + 4, count)
    if not count:
        return []
    length = entries[1] - entries[0] if count > 1 else min(28, base + size - entries[0])
    slots: list[int | None] = []
    for e in entries:
        inside = [at for at in range(e, e + length - 3, 4) if base <= _u32s(data, at)[0] < base + size]
        images = [at for at in inside if data[(p := _u32s(data, at)[0]) : p + 8] == _PNG or data[p : p + 4] in (b"2zoq", b"fioq")]
        if inside and not images:
            raise FormatError("Bu GameMaker sürümünün doku düzeni desteklenmiyor")
        # Tek dokuda kaydın boyu bilinmez, ilk adres onundur; ötekilerde adres son alandır.
        slots.append((images[0] if count == 1 else images[-1]) if images else None)
    return slots


def same_images(data: bytes, chunks: dict, patched: bytes, new_chunks: dict) -> bool:
    """Eski dokuların hepsi yamalı dosyada aynı resmi mi gösteriyor?

    Yeniden yazılmış bir sayfada, eski dosyada bir resmin kullandığı her piksel aynı olmalı.
    """
    (base, size), (new_base, new_size) = chunks["TXTR"], new_chunks["TXTR"]
    old, new = _image_slots(data, base, size), _image_slots(patched, new_base, new_size)
    if len(new) < len(old):
        return False
    ends = _ends(data, base, size, old)
    for page, (a, b) in enumerate(zip(old, new)):
        if (a is None) != (b is None):
            return False
        if a is None:
            continue
        p, q = _u32s(data, a)[0], _u32s(patched, b)[0]
        if data[p : ends[page]] == patched[q : q + ends[page] - p]:
            continue
        before, after = _open_page(data[p : ends[page]]), _open_page(patched[q : new_base + new_size])
        if before.size != after.size:
            return False
        for x, y, w, h in _kept_rects(data, chunks).get(page, []):
            box = (x, y, x + w, y + h)
            if before.crop(box).tobytes() != after.crop(box).tobytes():
                return False
    return True


def _ends(data: bytes, base: int, size: int, slots: list[int | None]) -> dict[int, int]:
    """Sayfa -> resminin (dolgusuyla) bittiği adres."""
    starts = sorted((_u32s(data, at)[0], i) for i, at in enumerate(slots) if at is not None)
    following = [p for p, _ in starts[1:]] + [base + size]
    return {i: end for (_, i), end in zip(starts, following)}


def _open_page(blob: bytes) -> Image.Image:
    """Doku sayfası; kanallar dosyadaki sırasıyla (dördüncüsü saydamlık)."""
    if blob[:8] == _PNG:
        return Image.open(io.BytesIO(blob)).convert("RGBA")
    width, height, pixels = gmqoi.decode(blob)
    return Image.frombytes("RGBA", (width, height), bytes(pixels))


def _blob_length(blob: bytes) -> int:
    if blob[:8] != _PNG:
        return gmqoi.length(blob)
    at = 8
    while at + 12 <= len(blob):
        size, kind = struct.unpack_from(">I4s", blob, at)
        at += 12 + size
        if kind == b"IEND":
            return at
    raise FormatError("GameMaker doku resmi okunamadı")


def _page_rects(data: bytes, chunks: dict) -> dict[int, list[tuple[int, int, int, int]]]:
    """Sayfa -> üzerindeki resimlerin (x, y, en, boy) dikdörtgenleri (TPAG)."""
    base = chunks["TPAG"][0]
    rects: dict[int, list] = {}
    for at in _u32s(data, base + 4, _u32s(data, base)[0]):
        x, y, w, h, *_, page = struct.unpack_from("<11H", data, at)
        rects.setdefault(page, []).append((x, y, w, h))
    return rects


def _kept_rects(data: bytes, chunks: dict) -> dict[int, list[tuple[int, int, int, int]]]:
    """Aynen kalması gereken yerler. Yazı tipi resminde yalnız harfler: boş satırlarına yeni harf yazılır."""
    rects = _page_rects(data, chunks)
    try:
        fonts = _fonts(data, chunks["FONT"][0]) if "FONT" in chunks else []
    except (ValueError, struct.error):
        return rects
    for font in fonts:
        x, y, w, h, *_, page = struct.unpack_from("<11H", data, font.tpag)
        if (x, y, w, h) in rects.get(page, []):
            rects[page].remove((x, y, w, h))
            rects[page] += [(x + g.x, y + g.y, g.w, g.h) for g in font.glyphs.values()]
    return rects


class Atlas:
    """Doku sayfalarında boş yer bulup çizim yapar; değişen sayfaları aynı biçimle yeniden yazar."""

    def __init__(self, data: bytes, chunks: dict[str, tuple[int, int]]):
        if not {"TPAG", "TXTR"} <= chunks.keys():
            raise FormatError("GameMaker doku bölümleri yok")
        self.data, self.chunks = data, chunks
        self.slots = _image_slots(data, *chunks["TXTR"])
        self.ends = _ends(data, *chunks["TXTR"], self.slots)
        self.rects = _page_rects(data, chunks)
        self.opened: dict[int, Image.Image] = {}
        self.masks: dict[int, Image.Image] = {}
        self.changed: set[int] = set()

    def _blob(self, page: int) -> bytes:
        if page >= len(self.slots) or self.slots[page] is None:
            raise FormatError("GameMaker doku sayfası dosyada değil")
        return self.data[_u32s(self.data, self.slots[page])[0] : self.ends[page]]

    def image(self, page: int) -> Image.Image:
        if page not in self.opened:
            self.opened[page] = _open_page(self._blob(page))
        return self.opened[page]

    def group(self, page: int) -> list[int]:
        """Sayfayla aynı doku grubundaki sayfalar (kendisi önde)."""
        if "TGIN" not in self.chunks:
            return [page]
        base, size = self.chunks["TGIN"]
        count = _u32s(self.data, base + 4)[0]
        for entry in _u32s(self.data, base + 8, count):
            # ad ve (yeni sürümlerde) klasör alanlarından sonraki ilk bölüm içi adres sayfa listesidir
            at = next((p for p in _u32s(self.data, entry + 4, 5) if base <= p < base + size), None)
            if at is None:
                raise FormatError("GameMaker doku grupları okunamadı")
            pages = _u32s(self.data, at + 4, _u32s(self.data, at)[0])
            if page in pages:
                return [page, *(p for p in pages if p != page)]
        return [page]

    def place(self, pages: list[int], width: int, height: int) -> tuple[int, int, int] | None:
        """Hiçbir resmin kullanmadığı, saydam bir köşe ayırır: (sayfa, x, y). Alttan sağdan arar."""
        for page in pages:
            if page >= len(self.slots) or self.slots[page] is None:
                continue
            image = self.image(page)
            if page not in self.masks:
                mask = Image.new("L", image.size, 0)
                draw = ImageDraw.Draw(mask)
                for x, y, w, h in self.rects.get(page, []):
                    draw.rectangle((x - 2, y - 2, x + w + 1, y + h + 1), fill=255)
                self.masks[page] = mask
            mask = self.masks[page]
            for y in range(image.height - height - 2, 1, -4):
                for x in range(image.width - width - 2, 1, -4):
                    box = (x - 2, y - 2, x + width + 2, y + height + 2)
                    if mask.crop(box).getbbox() is None and image.crop(box).getchannel("A").getbbox() is None:
                        ImageDraw.Draw(mask).rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=255)
                        self.changed.add(page)
                        return page, x, y
        return None

    def blobs(self) -> dict[int, bytes]:
        out = {}
        base = self.chunks["TXTR"][0]
        entries = _u32s(self.data, base + 4, len(self.slots))
        long = bool(self.changed) and _entry_length(entries, self.slots) >= 16  # yeni sürümler resmin boyunu da tutar
        for page in sorted(self.changed):
            if long and _u32s(self.data, entries[page] + 8)[0] != _blob_length(self._blob(page)):
                raise FormatError("Bu GameMaker sürümünün doku düzeni desteklenmiyor")
            old, image = self._blob(page), self.opened[page]
            if old[:8] == _PNG:
                buffer = io.BytesIO()
                image.save(buffer, "PNG")
                new = buffer.getvalue()
            else:
                new = gmqoi.encode(*image.size, image.tobytes(), old)
            if _open_page(new).tobytes() != image.tobytes():
                raise FormatError("GameMaker doku resmi yazılamadı")
            out[page] = new
        return out


def _entry_length(entries: tuple[int, ...], slots: list[int | None]) -> int:
    return entries[1] - entries[0] if len(entries) > 1 else slots[0] - entries[0] + 4


def _replaced(data: bytes, base: int, size: int, new: int, blobs: dict[int, bytes]) -> bytes:
    """Verilen sayfaların resmini değiştirir, ötekileri aynen taşır."""
    slots = _image_slots(data, base, size)
    ends = _ends(data, base, size, slots)
    entries = _u32s(data, base + 4, len(slots))
    long = _entry_length(entries, slots) >= 16
    order = sorted(ends, key=lambda i: _u32s(data, slots[i])[0])
    body = bytearray(data[base : _u32s(data, slots[order[0]])[0]])
    struct.pack_into(f"<{len(slots)}I", body, 4, *(e + new - base for e in entries))
    for page in order:
        start = _u32s(data, slots[page])[0]
        body += b"\0" * (-(new + len(body)) % 128)
        struct.pack_into("<I", body, slots[page] - base, new + len(body))
        if page not in blobs:
            body += data[start : ends[page]]
            continue
        if long:
            struct.pack_into("<I", body, entries[page] + 8 - base, len(blobs[page]))
        body += blobs[page]
        body += b"\0" * (-(new + len(body)) % 128)
    body += b"\0" * (-(len(body) - size) % 128)  # sonraki bölümün hizası bozulmasın
    return bytes(body)


def swap(data: bytes, chunks: dict[str, tuple[int, int]], blobs: dict[int, bytes]) -> bytes:
    """Yalnız doku sayfalarını değiştirilmiş dosya; TXTR'den sonraki ses bölümü kaydırılır."""
    start, size = chunks["TXTR"]
    order = list(chunks)
    after = order[order.index("TXTR") + 1 :]
    if not set(after) <= {"AUDO"}:
        raise FormatError("Bu GameMaker sürümünün dosya düzeni desteklenmiyor")
    out = bytearray(data[:start])
    out += _replaced(data, start, size, start, blobs)
    struct.pack_into("<I", out, start - 4, len(out) - start)
    for name in after:
        at, length = chunks[name]
        out += name.encode() + data[at - 4 : at]
        new = len(out)
        body = bytearray(data[at : at + length])
        count = _u32s(data, at)[0]
        struct.pack_into(f"<{count}I", body, 4, *(p + new - at for p in _u32s(data, at + 4, count)))
        out += body
    struct.pack_into("<I", out, 4, len(out) - 8)
    return bytes(out)


def _moved(data: bytes, base: int, size: int, new: int) -> bytes:
    """İçeriği aynen taşır; yalnızca adresleri kaydırır."""
    delta = new - base
    body = bytearray(data[base : base + size])
    count = _u32s(data, base)[0]
    struct.pack_into(f"<{count}I", body, 4, *(e + delta for e in _u32s(data, base + 4, count)))
    for at in _image_slots(data, base, size):
        if at is not None:
            struct.pack_into("<I", body, at - base, _u32s(data, at)[0] + delta)
    return bytes(body)
