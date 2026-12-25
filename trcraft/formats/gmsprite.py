"""GameMaker sprite yazı tipleri (font_add_sprite_ext): harf dizisi bir sprite'ın kareleriyle eşleşir.

Kare eklenmez. Oyunun metinlerinde hiç geçmeyen harflerin kareleri Türkçe harflere çevrilir: çizim
oyunun kendi harfinden türetilir, doku sayfasının boş köşesine yazılır ve dizideki o harf değiştirilir.
Harf dizisi JSON dosyasında ya da data.win'in metin tablosundadır. İkisi birden değişmezse iş yapılmaz.
"""

from __future__ import annotations

import json
import os
import re
import string
import struct
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

from PIL import Image

from ..model import FormatError, FontFix
from . import GAMEMAKER_FILE, gmfont

_NEEDED = "ğĞıİşŞçÇöÖüÜ"
_KEPT = set(_NEEDED + "âÂîÎûÛ")  # kurban seçilmez
_VICTIMS = "�ẞÆæËëÏÌÒÕ"  # en az kullanılanlar önce
_SAMPLES = "iıIgGsScCoOuUçÇţŢ,ãnrxz"  # türetmede bakılan harfler
_TEXT_FILES = (".json", ".csv", ".tsv", ".txt", ".ini", ".xml", ".yaml", ".yml", ".po")
_MAX_TEXT = 50_000_000
_MIN_LETTERS = len(string.ascii_letters)
_LITERAL = re.compile(rb'"(?:[^"\\\x00-\x1f]|\\.)*"')
_TOKEN = re.compile(r"\\u[0-9a-fA-F]{4}|\\.|[^\\]")
_ESCAPED = re.compile(r"\\u([0-9a-fA-F]{4})")
_BROKEN = "Sprite yazı tipine harf eklenemedi"

Read = Callable[[str], "bytes | None"]


def _chunks(data: bytes) -> dict[str, tuple[int, int]]:
    if data[:4] != b"FORM" or len(data) < 16:
        raise FormatError("GameMaker dosyası okunamadı")
    chunks, at = {}, 8
    while at + 8 <= len(data):
        name, size = data[at : at + 4].decode("latin-1"), struct.unpack_from("<I", data, at + 4)[0]
        chunks[name] = (at + 8, size)
        at += 8 + size
    if at != len(data):
        raise FormatError("GameMaker dosyası bozuk")
    return chunks


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0]


def _strings(data: bytes, chunks: dict) -> Iterator[tuple[int, str]]:
    """(uzunluk alanının adresi, metin)."""
    base = chunks["STRG"][0]
    for at in struct.unpack_from(f"<{_u32(data, base)}I", data, base + 4):
        yield at, data[at + 4 : at + 4 + _u32(data, at)].decode("utf-8", "ignore")


def _sprites(data: bytes, chunks: dict) -> Iterator[tuple[int, list[int]]]:
    """(sprite sırası, karelerinin TPAG adresleri). Tanınmayan sprite atlanır."""
    base = chunks["SPRT"][0]
    tpag, size = chunks["TPAG"]
    for i, at in enumerate(struct.unpack_from(f"<{_u32(data, base)}I", data, base + 4)):
        if not at:
            continue
        count_at = at + 56
        if _u32(data, count_at) == 0xFFFFFFFF:  # GameMaker 2: sürüm, tür, hız ve sonrakiler
            version, kind = struct.unpack_from("<II", data, at + 60)
            if kind != 0 or not 1 <= version <= 3:
                continue
            count_at = at + 76 + 4 * (version >= 2) + 4 * (version >= 3)
        count = _u32(data, count_at)
        if not _MIN_LETTERS <= count <= 4000:
            continue
        frames = list(struct.unpack_from(f"<{count}I", data, count_at + 4))
        if all(tpag <= f <= tpag + size - 22 for f in frames):
            yield i, frames


def _sequence(text: str) -> bool:
    return len(text) >= _MIN_LETTERS and len(set(text)) == len(text) and set(string.ascii_letters) <= set(text)


def _literals(raw: bytes) -> Iterator[tuple[re.Match, str]]:
    for match in _LITERAL.finditer(raw):
        if len(match.group()) < _MIN_LETTERS:
            continue
        try:
            yield match, json.loads(match.group().decode("utf-8"))
        except ValueError:
            continue


def _text_files(game: Path, read: Read) -> Iterator[tuple[str, bytes]]:
    for folder, dirs, files in os.walk(game):
        dirs.sort()
        for name in sorted(files):
            if not name.lower().endswith(_TEXT_FILES):
                continue
            path = Path(folder, name)
            try:
                if path.stat().st_size > _MAX_TEXT:
                    continue
            except OSError:
                continue
            rel = path.relative_to(game).as_posix()
            raw = read(rel)
            if raw is not None:
                yield rel, raw


def _decoded(raw: bytes) -> str:
    """Harf sayımı için: kaçışlar çözülmüş metin. Kodlaması bilinmeyende fazla harf saymak zararsızdır."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "replace")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
    return _ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), text)


def fixes(game: Path, read: Callable[[str], bytes | None]) -> Iterator[FontFix]:
    names = [
        Path(folder, f).relative_to(game).as_posix()
        for folder, _dirs, files in os.walk(game)
        for f in files
        if GAMEMAKER_FILE.match(f)
    ]
    for rel in sorted(names):
        data = read(rel)
        if data is None:
            continue
        try:
            chunks = _chunks(data)
            if not {"SPRT", "TPAG", "TXTR", "STRG"} <= chunks.keys():
                continue
            yield from _fixes(game, read, rel, data, chunks)
        except (FormatError, struct.error, IndexError):
            continue  # okunamayan dosyada sprite yazı tipi aranamaz


def _fixes(game: Path, read: Read, rel: str, data: bytes, chunks: dict) -> Iterator[FontFix]:
    sprites: dict[int, list[tuple[int, list[int]]]] = {}
    for index, frames in _sprites(data, chunks):
        sprites.setdefault(len(frames), []).append((index, frames))
    if not sprites:
        return

    # 1. Harf dizisini bul
    strings = [text for _, text in _strings(data, chunks)]
    found: dict[str, list[str]] = {t: [] for t in strings if len(t) in sprites and _sequence(t)}  # dizi -> dosyalar
    files = list(_text_files(game, read))
    for name, raw in files:
        if name.lower().endswith(".json"):
            for _, text in _literals(raw):
                if len(text) in sprites and _sequence(text):
                    where = found.setdefault(text, [])
                    if name not in where:
                        where.append(name)
    missing = {seq: "".join(c for c in _NEEDED if c not in seq) for seq in found}
    found = {seq: where for seq, where in found.items() if missing[seq]}
    if not found:
        return
    seq = next(iter(found))
    lacks = "".join(dict.fromkeys("".join(missing[s] for s in found)))

    # 2. Kurban kareleri seç
    used = set("".join(t for t in strings if t not in found))
    for _name, raw in files:
        for match, text in reversed(list(_literals(raw))):
            if text in found:
                raw = raw[: match.start()] + raw[match.end() :]
        used.update(_decoded(raw))
    free = [c for c in seq if not c.isascii() and not c.isspace() and c not in used and c not in _KEPT]
    free.sort(key=lambda c: _VICTIMS.index(c) if c in _VICTIMS else len(_VICTIMS))
    mapping = dict(zip(free, missing[seq]))

    # 3. Önden dene: biri olmazsa hiçbiri olmasın
    apply_data = partial(_patch_data, seq=seq, mapping=mapping)
    jobs: dict[str, Callable[[bytes], bytes]] = {rel: apply_data}
    jobs.update({name: partial(_rename, seq=seq, mapping=mapping) for name in found[seq]})
    try:
        if len(found) > 1 or len(sprites[len(seq)]) > 1:
            raise FormatError("Sprite yazı tipinin harf dizisi kesin olarak bulunamadı")
        if len(mapping) < len(missing[seq]):
            raise FormatError("Sprite yazı tipinde Türkçe harflere yer yok")
        _draw(data, _chunks(data), seq, mapping)
        for name in found[seq]:
            jobs[name](read(name))
    except (FormatError, ValueError, struct.error, IndexError, OSError) as e:
        jobs = dict.fromkeys(jobs, partial(_fail, str(e) if isinstance(e, FormatError) else _BROKEN))
    for name, apply in jobs.items():
        yield FontFix(name, lacks, apply, group=rel)


def _fail(message: str, data: bytes) -> bytes:
    raise FormatError(message)


def _rename(data: bytes, seq: str, mapping: dict[str, str]) -> bytes:
    """JSON'daki harf dizisinde yalnız kurban harfleri değiştirir; öteki baytlar aynı kalır."""
    out, at, done = bytearray(), 0, False
    for match, text in _literals(data):
        if text != seq:
            continue
        tokens = _TOKEN.findall(match.group().decode("utf-8")[1:-1])
        new = "".join(mapping.get(json.loads(f'"{t}"') if t[0] == "\\" else t, t) for t in tokens)
        out += data[at : match.start()] + f'"{new}"'.encode()
        at, done = match.end(), True
    if not done:
        raise FormatError("Harf dizisi dosyada bulunamadı")
    return bytes(out + data[at:])


def _frame(atlas: gmfont.Atlas, at: int) -> tuple[Image.Image, int]:
    """Karenin sprite boyundaki resmi ve sayfası."""
    x, y, w, h, tx, ty, tw, th, bw, bh, page = struct.unpack_from("<11H", atlas.data, at)
    if (tw, th) != (w, h) or tx + w > bw or ty + h > bh or not bw or not bh:
        raise FormatError(_BROKEN)
    cell = Image.new("RGBA", (bw, bh), (255, 255, 255, 0))
    if w and h:
        cell.paste(atlas.image(page).crop((x, y, x + w, y + h)), (tx, ty))
    return cell, page


def _letters(atlas: gmfont.Atlas, frames: list[int], seq: str, chars: str) -> tuple[list[tuple], int]:
    """Yeni harfler: [(kırpılmış resim, hedef x, hedef y)] ve örnek harfin sayfası."""
    cells = {c: _frame(atlas, frames[seq.index(c)]) for c in _SAMPLES if c in seq}
    width, height = cells["i"][0].size
    if any(cell.size != (width, height) for cell, _ in cells.values()):
        raise FormatError(_BROKEN)
    strip = Image.new("RGBA", (width * len(cells), height), (255, 255, 255, 0))
    glyphs = {}
    for k, (c, (cell, _)) in enumerate(cells.items()):
        strip.paste(cell, (k * width, 0))
        glyphs[ord(c)] = gmfont._Glyph(ord(c), k * width, 0, width, height, width, 0, b"\0\0")
    maker = gmfont._Maker(gmfont._Font(0, b"", 0, glyphs), strip)

    colors = strip.getcolors(strip.width * strip.height)
    ink = max((n, c) for n, c in colors if c[3] > 200)[1][:3]  # harflerin rengi; çizilen işaretler de o renk olsun
    pieces = []
    for c in chars:
        made = maker.make(c)
        if made is None or (c == "ı" and maker.dotless is None):
            raise FormatError(_BROKEN)
        image, glyph = made
        if ink != (255, 255, 255):
            pixels = image.load()
            for x in range(image.width):
                for y in range(image.height):
                    if pixels[x, y][:3] == (255, 255, 255) and pixels[x, y][3]:
                        pixels[x, y] = (*ink, pixels[x, y][3])
        box = image.getchannel("A").getbbox()
        pad = -glyph.offset  # işaret harften genişse resim sola büyür
        if box is None:
            raise FormatError(_BROKEN)
        piece = image.crop(box)
        tx, ty = max(0, box[0] - pad), box[1]
        if tx + piece.width > width or ty + piece.height > height:
            raise FormatError(_BROKEN)
        pieces.append((piece, tx, ty))
    return pieces, cells["i"][1]


def _draw(data: bytes, chunks: dict, seq: str, mapping: dict[str, str]) -> tuple[gmfont.Atlas, list[tuple[int, bytes]]]:
    """Harfleri doku sayfasının boş yerine çizer: (sayfalar, [(TPAG adresi, yeni kayıt)])."""
    matches = [frames for _, frames in _sprites(data, chunks) if len(frames) == len(seq)]
    if len(matches) != 1 or not mapping:
        raise FormatError(_BROKEN)
    frames = matches[0]
    users = b"".join(data[at : at + size] for at, size in (chunks.get(n, (0, 0)) for n in ("SPRT", "BGND", "FONT")))
    targets = [frames[seq.index(old)] for old in mapping]
    if any(users.count(struct.pack("<I", at)) != 1 for at in targets):  # kayıt başka resimle ortak olmasın
        raise FormatError(_BROKEN)

    atlas = gmfont.Atlas(data, chunks)
    pieces, page = _letters(atlas, frames, seq, "".join(mapping.values()))
    width = sum(p.width + 2 for p, _, _ in pieces) - 2
    spot = atlas.place(atlas.group(page), width, max(p.height for p, _, _ in pieces))
    if not spot:
        raise FormatError("Dokuda yeni harflere yer yok")
    page, x, y = spot
    records = []
    bw, bh = struct.unpack_from("<HH", data, targets[0] + 16)
    for at, (piece, tx, ty) in zip(targets, pieces):
        atlas.image(page).paste(piece, (x, y))
        w, h = piece.size
        records.append((at, struct.pack("<11H", x, y, w, h, tx, ty, w, h, bw, bh, page)))
        x += w + 2
    return atlas, records


def _patch_data(data: bytes, seq: str, mapping: dict[str, str]) -> bytes:
    try:
        chunks = _chunks(data)
        atlas, records = _draw(data, chunks, seq, mapping)
        out = bytearray(data)
        for at, record in records:
            out[at : at + len(record)] = record
        renamed = seq.translate(str.maketrans(mapping))
        for at, text in _strings(data, chunks):
            if text == seq:  # Türkçe harfler 2 bayt, kurbanlar en az o kadar: yerine sığar
                old, raw = _u32(data, at), renamed.encode("utf-8")
                if len(raw) > old:
                    raise FormatError(_BROKEN)
                out[at : at + 4 + old] = struct.pack("<I", len(raw)) + raw.ljust(old, b"\0")
        patched = gmfont.swap(bytes(out), chunks, atlas.blobs())
        new = _chunks(patched)
        if list(new) != list(chunks) or not gmfont.same_images(data, chunks, patched, new):
            raise FormatError(_BROKEN)
        _check(data, chunks, patched, new, {at for at, _ in records}, seq, renamed)
    except (ValueError, struct.error, IndexError, KeyError, OSError) as e:
        raise FormatError(_BROKEN) from e
    return patched


def _check(data: bytes, chunks: dict, patched: bytes, new: dict, records: set[int], seq: str, renamed: str) -> None:
    """Değişen kare kayıtları, harf dizisi, doku sayfaları ve ses adresleri dışında her şey aynı mı?"""
    for name, (at, size) in chunks.items():
        if name in ("TXTR", "AUDO"):
            continue
        a, b = bytearray(data[at : at + size]), bytearray(patched[at : at + size])
        if name == "TPAG":
            for r in records:
                a[r - at : r - at + 22] = b[r - at : r - at + 22]
        if name == "STRG":
            for where, text in _strings(data, chunks):
                if text == seq:
                    end = where - at + 4 + _u32(data, where)
                    a[where - at : end] = b[where - at : end]
        if new[name] != (at, size) or a != b:
            raise FormatError(_BROKEN)
    if "AUDO" in chunks:
        (at, size), (to, grown) = chunks["AUDO"], new["AUDO"]
        head = 4 + 4 * _u32(data, at)
        if size != grown or data[at + head : at + size] != patched[to + head : to + size]:
            raise FormatError(_BROKEN)
    if renamed != seq and any(text == seq for _, text in _strings(patched, new)):
        raise FormatError(_BROKEN)
