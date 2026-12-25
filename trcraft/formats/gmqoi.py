"""GameMaker 2'nin doku biçimleri: "fioq" (QOI'nin GameMaker türü) ve "2zoq" (bz2'li fioq).

Pikseller dosyadaki kanal sırasıyla 4 bayt olarak tutulur; dördüncüsü saydamlıktır.
Tanınmayan ya da bozuk veride FormatError.
"""

from __future__ import annotations

import bz2
import struct
from array import array

from ..model import FormatError

MAGICS = (b"2zoq", b"fioq")
_MAX_PIXELS = 8192 * 8192
_MAX_RUN = 0x2020  # 13 bitlik sayaç + 33
_BROKEN = "GameMaker doku resmi okunamadı"


def decode(blob: bytes) -> tuple[int, int, bytearray]:
    """(en, boy, pikseller). Sondaki fazla baytlar yok sayılır."""
    return _open(blob)[:3]


def length(blob: bytes) -> int:
    """Dokunun dosyada kapladığı bayt sayısı."""
    if blob[:4] == b"fioq":
        if len(blob) < 12:
            raise FormatError(_BROKEN)
        return 12 + struct.unpack_from("<I", blob, 8)[0]
    return _open(blob)[3]


def encode(width: int, height: int, pixels: bytes, like: bytes) -> bytes:
    """`like` dokusunun biçimiyle (bz2'li mi, açık boy alanı var mı) yazar."""
    stream = _compress(width, height, pixels)
    if like[:4] == b"fioq":
        return stream
    head = like.find(b"BZh", 8, 16)
    if head not in (8, 12):
        raise FormatError(_BROKEN)
    extra = struct.pack("<I", len(stream)) if head == 12 else b""
    return b"2zoq" + struct.pack("<HH", width, height) + extra + bz2.compress(stream, int(like[head + 3 : head + 4]))


def _open(blob: bytes) -> tuple[int, int, bytearray, int]:
    try:
        if blob[:4] == b"fioq":
            used = length(blob)
            return (*_expand(blob[:used]), used)
        if blob[:4] != b"2zoq":
            raise FormatError(_BROKEN)
        head = blob.find(b"BZh", 8, 16)
        if head not in (8, 12):
            raise FormatError(_BROKEN)
        unpacker = bz2.BZ2Decompressor()
        view = memoryview(blob)
        parts, at = [], head
        while not unpacker.eof and at < len(view):
            parts.append(unpacker.decompress(view[at : at + 65536]))
            at = min(at + 65536, len(view))
        if not unpacker.eof:
            raise FormatError(_BROKEN)
        return (*_expand(b"".join(parts)), at - len(unpacker.unused_data))
    except (OSError, ValueError, IndexError, struct.error) as e:
        raise FormatError(_BROKEN) from e


def _expand(data: bytes) -> tuple[int, int, bytearray]:
    if data[:4] != b"fioq":
        raise FormatError(_BROKEN)
    width, height, size = struct.unpack_from("<HHI", data, 4)
    total = width * height * 4
    if not total or width * height > _MAX_PIXELS or 12 + size != len(data):
        raise FormatError(_BROKEN)
    out = bytearray()
    seen = [b"\0\0\0\0"] * 64
    r = g = b = 0
    a = 255
    pixel = b"\0\0\0\xff"
    at = 12
    while len(out) < total:
        op = data[at]
        at += 1
        if op < 0x40:  # daha önce görülen renk
            pixel = seen[op]
            r, g, b, a = pixel
            out += pixel
            continue
        if op < 0x80:  # tekrar
            if op < 0x60:
                run = (op & 0x1F) + 1
            else:
                run = ((op & 0x1F) << 8 | data[at]) + 33
                at += 1
            out += pixel * run
            continue
        if op < 0xC0:
            r = (r + ((op >> 4 & 3 ^ 2) - 2)) & 255
            g = (g + ((op >> 2 & 3 ^ 2) - 2)) & 255
            b = (b + ((op & 3 ^ 2) - 2)) & 255
        elif op < 0xE0:
            two = data[at]
            at += 1
            r = (r + ((op & 0x1F ^ 16) - 16)) & 255
            g = (g + ((two >> 4 ^ 8) - 8)) & 255
            b = (b + ((two & 15 ^ 8) - 8)) & 255
        elif op < 0xF0:
            bits = (op & 15) << 16 | data[at] << 8 | data[at + 1]
            at += 2
            r = (r + ((bits >> 15 & 31 ^ 16) - 16)) & 255
            g = (g + ((bits >> 10 & 31 ^ 16) - 16)) & 255
            b = (b + ((bits >> 5 & 31 ^ 16) - 16)) & 255
            a = (a + ((bits & 31 ^ 16) - 16)) & 255
        else:
            if op & 8:
                r = data[at]
                at += 1
            if op & 4:
                g = data[at]
                at += 1
            if op & 2:
                b = data[at]
                at += 1
            if op & 1:
                a = data[at]
                at += 1
        pixel = bytes((r, g, b, a))
        seen[(r ^ g ^ b ^ a) & 63] = pixel
        out += pixel
    if len(out) != total:
        raise FormatError(_BROKEN)
    return width, height, out


def _compress(width: int, height: int, pixels: bytes) -> bytes:
    if len(pixels) != width * height * 4:
        raise FormatError(_BROKEN)
    words = array("I", bytes(pixels))  # pikselleri hızlı karşılaştırmak için
    out = bytearray(b"fioq" + struct.pack("<HHI", width, height, 0))
    put = out.append
    seen: list[bytes] = [b"\0\0\0\0"] * 64
    previous = array("I", b"\0\0\0\xff")[0]
    r = g = b = 0
    a = 255
    run = 0

    def flush(n: int) -> None:
        if n <= 32:
            put(0x40 | (n - 1))
        else:
            put(0x60 | (n - 33) >> 8)
            put((n - 33) & 255)

    for i, word in enumerate(words):
        if word == previous:
            run += 1
            if run == _MAX_RUN:
                flush(run)
                run = 0
            continue
        if run:
            flush(run)
            run = 0
        previous = word
        pixel = pixels[4 * i : 4 * i + 4]
        nr, ng, nb, na = pixel
        place = (nr ^ ng ^ nb ^ na) & 63
        if seen[place] == pixel:
            put(place)
        else:
            seen[place] = bytes(pixel)
            dr, dg, db, da = nr - r, ng - g, nb - b, na - a
            if -16 <= dr <= 15 and -16 <= dg <= 15 and -16 <= db <= 15 and -16 <= da <= 15:
                if not da and -2 <= dr <= 1 and -2 <= dg <= 1 and -2 <= db <= 1:
                    put(0x80 | (dr & 3) << 4 | (dg & 3) << 2 | (db & 3))
                elif not da and -8 <= dg <= 7 and -8 <= db <= 7:
                    put(0xC0 | (dr & 31))
                    put((dg & 15) << 4 | (db & 15))
                else:
                    bits = 0xE00000 | (dr & 31) << 15 | (dg & 31) << 10 | (db & 31) << 5 | (da & 31)
                    out += bits.to_bytes(3, "big")
            else:
                put(0xF0 | (8 if dr else 0) | (4 if dg else 0) | (2 if db else 0) | (1 if da else 0))
                out += bytes(v for v, d in zip(pixel, (dr, dg, db, da)) if d)
        r, g, b, a = nr, ng, nb, na
    if run:
        flush(run)
    struct.pack_into("<I", out, 8, len(out) - 12)
    return bytes(out)
