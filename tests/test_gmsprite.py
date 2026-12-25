"""Yapay bir data.win'de sprite yazı tipine harf eklemeyi dener. Hiçbir oyundan veri içermez."""

import json
import struct

import pytest
from PIL import Image, ImageDraw

from trcraft.formats import gmfont, gmqoi, gmsprite
from trcraft.model import FormatError

SEQ = " abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ,çÇöÖüÜÆæËëÏẞÕ"
W, H = 12, 16
COLOR = (233, 230, 226, 255)
ENTRY = struct.Struct("<11H")


def u32(*v):
    return struct.pack(f"<{len(v)}I", *v)


def frame(c: str) -> Image.Image:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if c == "i":
        draw.point((4, 4), COLOR)
        draw.line((4, 6, 4, 10), COLOR)
    elif c == ",":
        draw.line((4, 10, 4, 11), COLOR)
    elif c != " ":
        draw.rectangle((2, 6 if c.islower() else 4, 6, 10), outline=COLOR)
        if c in "çÇ":
            draw.line((3, 11, 5, 12), COLOR)
    return img


def build(seq: str = SEQ, in_strg: bool = False, crowded: bool = False) -> bytes:
    page = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    records = []
    for n, c in enumerate(seq):
        x, y = n % 16 * 16, n // 16 * 18
        cell = frame(c)
        box = cell.getbbox() or (0, 0, 1, 1)
        page.paste(cell.crop(box), (x, y))
        w, h = box[2] - box[0], box[3] - box[1]
        records.append(ENTRY.pack(x, y, w, h, box[0], box[1], w, h, W, H, 0))
    if crowded:
        records.append(ENTRY.pack(0, 0, 256, 256, 0, 0, 256, 256, 256, 256, 0))
    strings = ["fo_test", "default", *([seq] if in_strg else [])]
    out = bytearray(b"FORM\0\0\0\0")

    def chunk(name: str, body) -> int:
        out.extend(name.encode() + b"\0\0\0\0")
        base = len(out)
        out.extend(body(base))
        struct.pack_into("<I", out, base - 4, len(out) - base)
        return base

    places = []

    def tpag(b):
        first = b + 4 + 4 * len(records)
        places.extend(first + 24 * i for i in range(len(records)))
        return u32(len(records), *places) + b"".join(r + b"\0\0" for r in records)

    chunk("TPAG", tpag)
    names = []
    sprt = chunk(
        "SPRT",
        lambda b: u32(1, b + 8, 0, W, H, *[0] * 10, 0, 0xFFFFFFFF, 3, 0, 0, 0, 0, 0, len(seq), *places[: len(seq)]),
    )
    chunk("TGIN", lambda b: u32(1, 1, b + 12, 0, b + 20, 1, 0))

    def strg(b):
        body = bytearray(4 + 4 * len(strings))
        for s in strings:
            names.append(b + len(body))
            raw = s.encode()
            body.extend(u32(len(raw)) + raw + b"\0")
            body.extend(b"\0" * (-len(body) % 4))
        struct.pack_into(f"<{len(strings) + 1}I", body, 0, len(strings), *names)
        body.extend(b"\0" * (-(b + len(body) + 8) % 128))
        return body

    chunk("STRG", strg)
    struct.pack_into("<I", out, sprt + 8, names[0] + 4)

    def txtr(b):
        blob = gmqoi.encode(256, 256, page.tobytes(), b"2zoq\0\1\0\1\0\0\0\0BZh9")
        head = b + 36
        image = head + (-head % 128)
        return u32(1, b + 8, 1, 0, len(blob), 256, 256, 0, image) + b"\0" * (image - head) + blob + b"\0" * (-len(blob) % 128)

    chunk("TXTR", txtr)
    chunk("AUDO", lambda b: u32(1, b + 8, 5) + b"sound")
    struct.pack_into("<I", out, 4, len(out) - 8)
    return bytes(out)


def dictionary(seq: str = SEQ) -> bytes:
    return ('{\r\n  "note": "x",\r\n  "font_map": ' + json.dumps(seq, ensure_ascii=False) + ',\r\n  "a": "\\u00e7"}').encode()


def game(tmp_path, data: bytes, **texts: bytes):
    files = {"data.win": data, **{f"json/{n}.json": raw for n, raw in texts.items()}}
    for rel, raw in files.items():
        path = tmp_path / rel
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
    return {f.rel: f for f in gmsprite.fixes(tmp_path, files.get)}, files


def shown(data: bytes, seq: str, c: str) -> Image.Image:
    chunks = gmsprite._chunks(data)
    frames = next(gmsprite._sprites(data, chunks))[1]
    return gmsprite._frame(gmfont.Atlas(data, chunks), frames[seq.index(c)])[0]


def ink(img: Image.Image) -> int:
    return sum(a > 0 for a in img.getchannel("A").tobytes())


@pytest.mark.parametrize("in_strg", [False, True])
def test_unused_frames_become_turkish_letters(tmp_path, in_strg):
    texts = {} if in_strg else {"dictionary": dictionary()}
    fixes, files = game(tmp_path, build(in_strg=in_strg), other=b'{"a": "hello \\u00cf"}', **texts)
    assert set(fixes) == {"data.win", *(["json/dictionary.json"] if texts else [])}
    assert {f.lacks for f in fixes.values()} == {"ğĞıİşŞ"}
    old = files["data.win"]
    new = fixes["data.win"].apply(old)
    if in_strg:
        seq = next(t for _, t in gmsprite._strings(new, gmsprite._chunks(new)) if len(t) == len(SEQ))
    else:
        raw = fixes["json/dictionary.json"].apply(files["json/dictionary.json"])
        seq = json.loads(raw)["font_map"]
        assert raw == dictionary(seq)  # öteki baytlar aynı
    changed = {a: b for a, b in zip(SEQ, seq, strict=True) if a != b}
    assert set(changed.values()) == set("ğĞıİşŞ") and "Ï" not in changed  # metinde geçen harfe dokunulmaz
    assert ink(shown(new, seq, "ı")) == ink(shown(new, seq, "i")) - 1
    for plain, turkish in zip("gGIsS", "ğĞİşŞ"):
        assert ink(shown(new, seq, turkish)) > ink(shown(new, seq, plain))
        assert {c for _, c in shown(new, seq, turkish).getcolors() if c[3]} == {COLOR}
    for c in SEQ:
        if c not in changed:
            assert shown(new, seq, c).tobytes() == shown(old, SEQ, c).tobytes()
    at = struct.unpack_from("<I", new, gmsprite._chunks(new)["AUDO"][0] + 4)[0]
    assert new[at : at + 9] == u32(5) + b"sound"
    assert gmfont.same_images(old, gmsprite._chunks(old), new, gmsprite._chunks(new))


@pytest.mark.parametrize("case", ["victims", "space", "two"])
def test_neither_file_changes_when_one_cannot(tmp_path, case):
    texts = {"dictionary": dictionary()}
    if case == "victims":
        texts["other"] = '{"a": "ÆæËëÏẞÕ"}'.encode()
    if case == "two":
        texts["more"] = dictionary(SEQ[1:] + " ")
    fixes, files = game(tmp_path, build(crowded=case == "space"), **texts)
    assert "data.win" in fixes and "json/dictionary.json" in fixes
    for rel, fix in fixes.items():
        assert set("ğĞıİşŞ") <= set(fix.lacks)
        with pytest.raises(FormatError):
            fix.apply(files[rel])


def test_nothing_to_do(tmp_path):
    turkish = SEQ.replace("ÆæËëÏẞ", "ğĞıİşŞ")
    assert not game(tmp_path, build(turkish), dictionary=dictionary(turkish))[0]
    assert not game(tmp_path, build(), dictionary=dictionary(SEQ[:-1]))[0]  # kare sayısı tutmuyor
    assert not game(tmp_path, b"broken")[0]
