"""Yapay bir data.win kurup okuma, yazma ve harf eklemeyi dener. Hiçbir oyundan veri içermez."""

import io
import struct

import pytest
from PIL import Image, ImageDraw

from trcraft.formats import gamemaker as gm
from trcraft.formats import gmfont, gmqoi, module_for
from trcraft.model import FormatError

LETTERS = "".join(map(chr, range(33, 127)))
CELL = 16
# (işlev, ilk argüman olan metin)
CALLS = [
    ("draw_text", "Press any key to start"),
    ("draw_text", "First line#of the text"),
    ("ini_open", "Save file name"),
    ("draw_text", "HardMode"),
    ("draw_text", "Drücke eine Taste und warte"),
]
COMPARED = "Level Select"
JOINED = ("Hero", "Standing")  # asset_get_index("Hero" + "Standing")
LOUD = ["Engine room", "Natalie"]  # string_upper(...)


def u32(*v):
    return struct.pack(f"<{len(v)}I", *v)


def atlas() -> tuple[bytes, list[tuple]]:
    img = Image.new("RGBA", (256, 128), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    glyphs = [(32, 0, 0, 0, 0, 6, 0)]
    for n, c in enumerate(LETTERS):
        x, y = n % 16 * CELL, n // 16 * CELL
        if c == "i":
            draw.rectangle((x + 3, y + 1, x + 4, y + 2), fill="white")
            draw.rectangle((x + 3, y + 5, x + 4, y + 12), fill="white")
        elif c.islower():
            draw.rectangle((x + 1, y + 5, x + 7, y + 12), outline="white")
        else:
            draw.rectangle((x + 1, y + 2, x + 8, y + 12), outline="white")
        glyphs.append((ord(c), x, y, 10, 15, 10, 0))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue(), glyphs


def build(version: int = 15, code: bool = True, major: int = 1, fields: int = 1, names: bool = False, qoi: bool = False,
          tall: int = 128) -> bytes:
    png, glyphs = atlas()
    strings = [t for _, t in CALLS] + [COMPARED] + sorted({f for f, _ in CALLS}) + ["fnt"]
    if names:
        strings += [*JOINED, *LOUD, "asset_get_index", "string_upper"]
    out = bytearray(b"FORM\0\0\0\0")

    def chunk(name: str, body) -> int:
        out.extend(name.encode() + b"\0\0\0\0")
        base = len(out)
        out.extend(body(base))
        struct.pack_into("<I", out, base - 4, len(out) - base)
        return base

    chunk("GEN8", lambda b: bytes([0, version]) + bytes(42) + u32(major) + bytes(80))
    rect = struct.pack("<11H", 0, 0, 256, tall, 0, 0, 256, tall, 256, tall, 0)
    tpag = chunk("TPAG", lambda b: u32(1, b + 8) + rect + b"\0\0") + 8

    def font(b):
        head = u32(0, 0, 12, 0, 0, 32, 126, tpag, 0, 0)
        at = b + 8
        table = at + len(head) + 4
        packed = [struct.pack("<HHHHHHhH", *g, 0) for g in glyphs]
        first = table + 4 * len(packed)
        return u32(1, at) + head + u32(len(packed), *(first + 16 * i for i in range(len(packed)))) + b"".join(packed)

    chunk("FONT", font)
    sites: dict[str, list[int]] = {}

    def body(b):
        if not code:
            return b"\0\0\0\0"
        start, ops = b + 8 + 20, bytearray()
        for i, (func, _) in enumerate(CALLS):
            ops.extend(u32(0xC0060000, i, 0x07560000))
            sites.setdefault(func, []).append(start + len(ops))
            ops.extend(u32(0xD9020001, 0, 0x9E050000))
        ops.extend(u32(0xC0060000, len(CALLS), 0x15560300))
        if names:
            one, two, *loud = map(strings.index, (*JOINED, *LOUD))
            ops.extend(u32(0xC0060000, one, 0xC0060000, two, 0x0C660000))
            for func, push in [("asset_get_index", [])] + [("string_upper", [0xC0060000, i]) for i in loud]:
                ops.extend(u32(*push))
                sites.setdefault(func, []).append(start + len(ops))
                ops.extend(u32(0xD9020001, 0, 0x9E050000))
        return u32(1, b + 8) + struct.pack("<IIHHiI", 0, len(ops), 0, 0, 8, 0) + ops

    chunk("CODE", body)
    for places in sites.values():
        for a, b in zip(places, places[1:]):
            struct.pack_into("<I", out, a + 4, b - a)
    func = chunk("FUNC", lambda b: u32(len(sites), *[0] * (3 * len(sites))))
    pointers: list[int] = []

    def strg(b):
        body = bytearray(4 + 4 * len(strings))
        for s in strings:
            pointers.append(b + len(body))
            raw = s.encode()
            body.extend(u32(len(raw)) + raw + b"\0")
            body.extend(b"\0" * (-(b + len(body)) % 4))
        struct.pack_into(f"<{len(strings) + 1}I", body, 0, len(strings), *pointers)
        body.extend(b"\0" * (-(b + len(body) + 8) % 128))
        return body

    chunk("STRG", strg)
    for i, (name, places) in enumerate(sites.items()):
        struct.pack_into("<3I", out, func + 4 + 12 * i, pointers[strings.index(name)] + 4, len(places), places[0])

    def txtr(b):
        head = b + 12 + 4 * fields  # resim adresinden önceki alan sayısı sürüme göre değişir
        image = head + (-head % 128)
        blob = png
        if qoi:  # 2022.9+ kaydı: ölçek, mip, boy, en, boy, sıra, adres
            picture = Image.open(io.BytesIO(png)).convert("RGBA")
            wide = Image.new("RGBA", (512, 256), (255, 255, 255, 0))
            wide.paste(picture, (0, 0))
            blob = gmqoi.encode(512, 256, wide.tobytes(), b"2zoq\0\2\0\1\0\0\0\0BZh9")
            head = b + 36
            image = head + (-head % 128)
            return u32(1, b + 8, 1, 0, len(blob), 512, 256, 0, image) + b"\0" * (image - head) + blob + b"\0" * (-len(blob) % 128)
        return u32(1, b + 8, *[0] * fields, image) + b"\0" * (image - head) + blob + b"\0" * (-(image + len(blob)) % 128)

    chunk("TXTR", txtr)
    chunk("AUDO", lambda b: u32(1, b + 8, 5) + b"sound")
    struct.pack_into("<I", out, 4, len(out) - 8)
    return bytes(out)


def ids(data):
    return {u.text: u.id for u in gm.extract(data, "data.win")}


def test_picks_only_texts_shown_on_screen():
    assert module_for("x/data.win") is gm
    assert set(ids(build())) == {"Press any key to start", "First line of the text"}


def test_names_built_from_pieces_stay_and_upper_case_is_turkish():
    data = build(names=True)
    key = ids(data)
    assert not set(JOINED) & set(key)  # çevrilirse oyun resmi bulamaz
    new = gm.apply(data, "data.win", {key["Engine room"]: "Makine dairesi", key["Natalie"]: "Natalie"})
    f = gm._parse(new)
    texts = [f.raw(p + 4).decode() for p in f.pointers]
    assert "MAKİNE DAİRESİ" in texts and "Natalie" in texts


def test_round_trip_adds_letters_and_keeps_the_rest():
    data = build()
    key = ids(data)
    tr = {key["Press any key to start"]: "Başlamak için ığŞİĞ", key["First line of the text"]: "Yazının ilk satırı"}
    new = gm.apply(data, "data.win", tr)
    a, b = gm._parse(data), gm._parse(new)
    texts = [b.raw(p + 4).decode() for p in b.pointers]
    assert texts[int(key["Press any key to start"])] == "Başlamak için ığŞİĞ"
    assert texts[int(key["First line of the text"])].count("#") == 1
    assert [i for i, (p, q) in enumerate(zip(a.pointers, b.pointers)) if p != q] == sorted(map(int, tr))
    code, size = a.chunks["CODE"]
    assert b.chunks["CODE"] == (code, size) and data[code : code + size] == new[code : code + size]

    _, before = gmfont._texture_entries(data, a.chunks["TXTR"][0])
    _, images = gmfont._texture_entries(new, b.chunks["TXTR"][0])
    assert len(images) == 2 and all(p % 128 == 0 for p in images)
    png = atlas()[0]
    assert new[images[0] : images[0] + len(png)] == png == data[before[0] : before[0] + len(png)]
    audo = b.chunks["AUDO"][0]
    at = b.u32(audo + 4)
    assert new[at : at + 9] == u32(5) + b"sound"

    font = gmfont._fonts(new, b.chunks["FONT"][0])[0]
    assert {ord(c) for c in "ığŞİĞşç" if c in "".join(tr.values())} <= font.glyphs.keys()
    assert {ord(c) for c in LETTERS} <= font.glyphs.keys() and list(font.glyphs) == sorted(font.glyphs)
    x, y, w, h, *_, page = struct.unpack_from("<11H", new, font.tpag)
    sheet = Image.open(io.BytesIO(new[images[page] :])).convert("RGBA").crop((x, y, x + w, y + h))

    def rows(c):
        g = font.glyphs[ord(c)]
        assert g.x + g.w <= w and g.y + g.h <= h
        return sum(gmfont._rows(sheet.crop((g.x, g.y, g.x + g.w, g.y + g.h))))

    assert rows("ı") == rows("i") - 2  # noktası gitti
    assert rows("ğ") > rows("g") and rows("İ") > rows("I") and rows("Ş") > rows("S")


def test_plain_letters_when_font_cannot_be_drawn(monkeypatch):
    def broken(*a):
        raise ValueError

    monkeypatch.setattr(gmfont, "_texture_entries", broken)
    monkeypatch.setattr(gmfont, "Atlas", broken)
    data = build()
    i = ids(data)["Press any key to start"]
    f = gm._parse(gm.apply(data, "data.win", {i: "Işığı aç"}))
    assert f.raw(f.pointers[int(i)] + 4).decode() == "Isigi ac"


def test_unsupported_and_broken_files():
    for bad in (build(code=False), build(version=14), build()[:-4], b"FORM", b""):
        with pytest.raises(FormatError):
            gm.extract(bad, "data.win")


@pytest.mark.parametrize("fields", [1, 2, 3, 6])
@pytest.mark.parametrize("text", ["Basla", "Başla"])
def test_single_texture_keeps_its_image(fields, text):
    data = build(fields=fields)
    tr = {ids(data)["Press any key to start"]: text * 200}
    new = gm.apply(data, "data.win", tr)
    base, _ = gm._parse(new).chunks["TXTR"]
    entry = struct.unpack_from("<I", new, base + 4)[0]
    image = struct.unpack_from("<I", new, entry + 4 * fields)[0]
    assert new[image : image + len(atlas()[0])] == atlas()[0]
    assert gm.intact(data, new, tr)
    broken = bytearray(new)
    struct.pack_into("<I", broken, entry + 4 * fields, image - 128)
    assert not gm.intact(data, bytes(broken), tr)


def test_hash_is_ordinary_text_in_gamemaker_2():
    data = build(major=2)
    assert "First line#of the text" in ids(data)
    assert gm._wrap("Room #%d is locked", "Oda #%d kilitli", False) == "Oda #%d kilitli"
    assert gm._wrap("a\nb c", "bir #2 iki", False).count("\n") == 1


def test_wrap_keeps_line_count():
    assert gm._wrap("a b#c d", "uzun bir çeviri metni") == "uzun bir#çeviri metni"
    assert gm._wrap("a\r\n\r\nb", "bir\niki") == "bir\r\n\r\niki"


def test_build_accepts_turkish_and_refuses_damage(tmp_path):
    from trcraft import formats

    path = tmp_path / "data.win"
    path.write_bytes(build())
    tr = {i: "Şimdi başlamak için bir tuşa bas" for i in ids(build()).values()}
    new = formats.build("data.win", path, path, tr)
    assert gm.intact(build(), new, tr)
    f = gm._parse(new)
    at = f.pointers[int(ids(build())["Press any key to start"]) + 2] + 4  # çevrilmeyen bir metin
    assert not gm.intact(build(), new[:at] + b"?" + new[at + 1 :], tr)
    assert not gm.intact(build(), new[:-1], tr)


@pytest.mark.parametrize("tall", [128, 96])  # 128: resimde boş satır var; 96: aynı sayfada başka yere taşınır
def test_letters_go_into_free_space_of_qoi_texture(tall):
    data = build(qoi=True, tall=tall)
    tr = {ids(data)["Press any key to start"]: "ığŞİĞ şç"}
    new = gm.apply(data, "data.win", tr)
    assert gm.intact(data, new, tr)
    a, b = gm._parse(data), gm._parse(new)
    f = gm._parse(new)
    assert f.raw(f.pointers[int(next(iter(tr)))] + 4).decode() == "ığŞİĞ şç"
    font = gmfont._fonts(new, b.chunks["FONT"][0])[0]
    assert {ord(c) for c in "ığŞİĞşç"} <= font.glyphs.keys()
    x, y, w, h, *_ = struct.unpack_from("<11H", new, font.tpag)
    assert (h == tall and y == 0) if tall == 128 else (y >= tall or x >= 256)
    atlas = gmfont.Atlas(new, b.chunks)
    g = font.glyphs[ord("ğ")]
    assert atlas.image(0).crop((x + g.x, y + g.y, x + g.x + g.w, y + g.y + g.h)).getbbox()
    entry = struct.unpack_from("<I", new, b.chunks["TXTR"][0] + 4)[0]
    size, image = struct.unpack_from("<I", new, entry + 8)[0], struct.unpack_from("<I", new, entry + 24)[0]
    assert gmqoi.length(new[image:]) == size and image % 128 == 0
    at = b.u32(b.chunks["AUDO"][0] + 4)
    assert new[at : at + 9] == u32(5) + b"sound"
    broken = bytearray(new)  # eski harflerin bulunduğu resim bozulursa denetim yakalar
    picture = gmfont._open_page(new[image:])
    picture.putpixel((2, 5), (1, 2, 3, 4))
    blob = gmqoi.encode(512, 256, picture.tobytes(), new[image:])
    broken[image : image + len(blob)] = blob
    assert len(blob) > size + 127 or not gm.intact(data, bytes(broken[: len(new)]), tr)
    assert a.chunks["CODE"] == b.chunks["CODE"]


def test_qoi_round_trip():
    img = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for i in range(60):
        draw.line((i * 3, 0, 199 - i, 99), fill=(i * 4, 255 - i, i * 7 % 256, 255 - i * 3))
    wide = Image.new("RGBA", (200, 200), (0, 0, 0, 0))  # uzun tekrar: sayaç sınırını aşar
    wide.paste(img, (0, 0))
    for like in (b"fioq", b"2zoq\0\0\0\0BZh9", b"2zoq\0\0\0\0\0\0\0\0BZh9"):
        blob = gmqoi.encode(200, 200, wide.tobytes(), like)
        assert blob[:4] == like[:4] and gmqoi.length(blob + b"\0" * 50) == len(blob)
        assert gmqoi.decode(blob) == (200, 200, bytearray(wide.tobytes()))
        for bad in (blob[:-3], blob[:8], b"fioq" + blob[4:12]):
            with pytest.raises(FormatError):
                gmqoi.decode(bad)
