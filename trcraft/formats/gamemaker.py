"""GameMaker oyunları: data.win içindeki, oyun kodunun ekrana yazdırdığı metinler.

Metinler STRG tablosundadır; kod onlara sıra numarasıyla başvurur. Yeni metinler bölümün sonuna
eklenir ve yalnızca tablodaki adres değişir. Böylece aynı yazıyı ad olarak kullanan nesneler
(eski adresi gösterirler) etkilenmez. Yazı tiplerinde olmayan Türkçe harfler gmfont'ta çizilir.
"""

from __future__ import annotations

import re
import struct
from collections import defaultdict

from ..model import FormatError, Unit
from . import gmfont
from .plain import looks_translatable

_PUSH = {0xC0, 0xC1, 0xC2, 0xC3, 0x84}
_PUSH_SIZE = {0: 8, 1: 4, 2: 4, 3: 8, 4: 4, 5: 4, 6: 4, 15: 0}
_CONV, _CMP, _POP, _CALL, _BREAK = 0x07, 0x15, 0x45, 0xD9, 0xFF
_ALIGN = 128

# Metni ekrana yazmayan, onu anahtar/dosya/kaynak adı olarak kullanan işlevler.
_KEY_CALLS = re.compile(
    r"(ini_|file_|buffer_|ds_|json_|asset_|steam_|psn_|xbox|np_|http_|url_|sha1_|md5_|base64_|variable_|struct_|environment_"
    r"|font_add|sprite_add|sprite_replace|background_|sound_|audio_|room_|object_|script_|shader_|layer_|keyboard_|gamepad_|gml_"
    r"|parameter_|directory_|working_|zip_|network_|event_|extension_|external_|achievement_|analytics_|texture|tag_|gxc_"
    r"|real$|string_pos|string_count|string_digits|string_letters|show_debug|debug_|trace|log$|@@)"
    r"|(?i:achievement|richpresence|savegame|loadgame|playsound|playmusic)"
)
_FOREIGN_LETTERS = re.compile(r"[\u0370-\u1fff\u2e80-\ud7ff¿¡ñßãõąćęłńśźżěščřžåæøœÿêèùûîïëâôäöüéíóúáàçÊÈÙÛÎÏËÂÔÄÖÜÉÍÓÚÁÀÇÑÃÕ]")
_FOREIGN_WORDS = re.compile(
    r"\b(der|das|und|ist|nicht|ein|eine|du|dich|dir|mein|wir|sie|mit|auf|für|aber|wie|ich|hast|bist|von"
    r"|le|les|des|est|pas|vous|tu|je|une|dans|pour|avec|mais|ce|ça|c'est|j'ai|qui|sont|mon|ton|du|et"
    r"|el|los|las|una|por|para|con|pero|esto|eres|estás|mi|yo|del|al|lo|te|es|muy|todos|han|como|qué"
    r"|os|um|uma|não|você|com|mas|isso|meu|sua|seu|eu|foi|são|mais"
    r"|nie|jest|się|na|jak|co|za|ale|mnie|tak|ty|ci|już|czy|dla|ze)\b",
    re.I,
)
_ENGLISH_WORDS = re.compile(
    r"\b(the|you|your|i|i'm|it|it's|is|are|was|to|of|and|a|an|in|on|for|this|that|my|with|not|no|have|be|do|don't"
    r"|what|we|he|she|they|at|all|can|if|so|but|just|get|got|there|here|me|will|like|how|from|up|out|now|let's)\b",
    re.I,
)
_NAME = re.compile(r"\w*[a-z][A-Z]\w*|\.\w+")  # HardMode, .sav
_LOWER_WORD = re.compile(r"[a-z0-9_]+")
# "#" yalnızca GameMaker 1'de satır başıdır; 2'de olduğu gibi görünür.
_LINE = {True: r"(?:\r?\n|(?<!\\)#)", False: r"(?:\r?\n)"}
_BREAKS = {hashes: re.compile(rf"[ \t]*{line}[ \t]*") for hashes, line in _LINE.items()}
_GAPS = {hashes: re.compile(rf"((?:[ \t]*{line}[ \t]*){{2,}})") for hashes, line in _LINE.items()}
_EDGES = {h: re.compile(rf"((?:{line}|[ \t])*)(.*?)((?:{line}|[ \t])*)$", re.S) for h, line in _LINE.items()}


class _File:
    def __init__(self, data: bytes):
        self.data = data
        if data[:4] != b"FORM" or len(data) < 16 or self.u32(4) + 8 != len(data):
            raise FormatError("GameMaker dosyası okunamadı")
        self.chunks: dict[str, tuple[int, int]] = {}
        at = 8
        while at < len(data):
            name, size = data[at : at + 4].decode("latin-1"), self.u32(at + 4)
            if at + 8 + size > len(data):
                raise FormatError("GameMaker dosyası bozuk")
            self.chunks[name] = (at + 8, size)
            at += 8 + size
        if not {"GEN8", "STRG"} <= self.chunks.keys():
            raise FormatError("GameMaker dosyası eksik")
        if self.chunks.get("CODE", (0, 0))[1] < 8:
            raise FormatError("Bu GameMaker oyununun metinleri .exe içinde (YYC), çevrilemiyor")
        if data[self.chunks["GEN8"][0] + 1] < 15:
            raise FormatError("Bu GameMaker sürümü çok eski, desteklenmiyor")
        self.hashes = self.u32(self.chunks["GEN8"][0] + 44) < 2  # ana sürüm
        base = self.chunks["STRG"][0]
        self.table = base + 4
        self.pointers = self.u32s(self.table, self.u32(base))

    def u32(self, at: int) -> int:
        return struct.unpack_from("<I", self.data, at)[0]

    def u32s(self, at: int, count: int) -> tuple[int, ...]:
        return struct.unpack_from(f"<{count}I", self.data, at)

    def raw(self, content: int) -> bytes:
        """`content` metnin ilk baytı; uzunluğu ondan önceki 4 baytta."""
        return self.data[content : content + self.u32(content - 4)]


def _parse(data: bytes) -> _File:
    try:
        return _File(data)
    except struct.error as e:
        raise FormatError("GameMaker dosyası bozuk") from e


def _call_names(f: _File) -> dict[int, str]:
    """Çağrı komutunun adresi -> işlev adı."""
    if "FUNC" not in f.chunks:
        return {}
    base, size = f.chunks["FUNC"]
    code, code_size = f.chunks["CODE"]
    names: dict[int, str] = {}
    count = f.u32(base)
    if 4 + 12 * count > size:
        return {}
    for i in range(count):
        name_at, uses, at = f.u32s(base + 4 + 12 * i, 3)
        name = f.raw(name_at).decode("utf-8", "replace")
        for _ in range(uses):
            if not code <= at < code + code_size - 8:
                break
            if f.data[at + 3] != _CALL and f.data[at - 1] == _CALL:
                at -= 4  # yeni sürümler komutun kendisini değil işlenenini gösterir
            if f.data[at + 3] != _CALL:
                break
            names[at] = name
            at += f.u32(at + 4) & 0x7FFFFFF
    return names


def _uses(f: _File) -> dict[int, set]:
    """Metin sırası -> nasıl kullanıldığı: 'cmp', ('isim', argüman) ya da 'other'."""
    names = _call_names(f)
    uses: dict[int, set] = defaultdict(set)
    base = f.chunks["CODE"][0]
    data, unpack = f.data, struct.unpack_from
    for entry in f.u32s(base + 4, f.u32(base)):
        length, _, _, rel, inner = unpack("<IHHiI", data, entry + 4)
        if inner:  # başka bir girdinin içindeki işlev; onunla birlikte okunur
            continue
        at = entry + 12 + rel
        end = at + length
        ops: list[tuple[int, int, int]] = []  # komut, tür (çağrıda argüman sayısı), adres
        while at < end:
            word = unpack("<I", data, at)[0]
            op, kind = word >> 24, word >> 16 & 15
            ops.append((op, word & 0xFFFF if op == _CALL else kind, at))
            if op in _PUSH:
                at += 4 + _PUSH_SIZE.get(kind, 0)
            elif op == _CALL or (op == _POP and kind != 15) or (op == _BREAK and kind == 2):
                at += 8
            else:
                at += 4
        if at != end:
            raise FormatError("Bu GameMaker sürümünün kodu okunamadı")
        for i, (op, extra, at) in enumerate(ops):
            if op == 0xC0 and extra == 6:
                following = next((o for o, _, _ in ops[i + 1 : i + 4] if o != _CONV), 0)
                uses[f.u32(at + 4)].add("cmp" if following == _CMP else "other")
            elif op == _CALL:
                back, arg = i - 1, 0  # ilk argüman çağrıdan hemen önce itilir
                while back >= 0 and arg < extra:
                    before, kind, where = ops[back]
                    if before != _CONV:
                        if before not in _PUSH:
                            break
                        if before == 0xC0 and kind == 6:
                            uses[f.u32(where + 4)].add((names.get(at, "?"), arg))
                        arg += 1
                    back -= 1
    return uses


def _foreign(text: str) -> bool:
    if len(_ENGLISH_WORDS.findall(text)) > len(_FOREIGN_WORDS.findall(text)):
        return False
    return bool(_FOREIGN_LETTERS.search(text) or _FOREIGN_WORDS.search(text))


def _flat(text: str, hashes: bool = True) -> str:
    """Satır sonlarını kaldırır ki cümleler bölünmeden çevrilsin. Boş satır paragraf ayırır."""
    body = _EDGES[hashes].match(text).group(2)
    return "\n".join(_BREAKS[hashes].sub(" ", p) for p in _GAPS[hashes].split(body)[::2])


def _wrap(source: str, flat: str, hashes: bool = True) -> str:
    """Çeviriyi özgün metin kaç satırsa o kadar satıra, boyları dengeli olacak şekilde böler."""
    head, body, tail = _EDGES[hashes].match(source).groups()
    gaps = _GAPS[hashes].split(body)
    parts = flat.split("\n")
    if len(parts) != len(gaps[::2]):
        parts, gaps = [" ".join(parts)], [body]
    out = []
    for i, part in enumerate(parts):
        marks = _BREAKS[hashes].findall(gaps[2 * i])
        mark = max(set(marks), key=marks.count) if marks else ""
        if hashes:
            part = re.sub(r"(?<!\\)#", r"\\#", part)  # çeviride kalan # satır başı sanılmasın
        out.append(mark.strip(" \t").join(_balance(part.split(), len(marks) + 1)) if marks else part)
        if 2 * i + 1 < len(gaps):
            out.append(gaps[2 * i + 1])
    return head + "".join(out) + tail


def _balance(words: list[str], lines: int) -> list[str]:
    def fill(width: int) -> list[str]:
        rows: list[str] = []
        for w in words:
            if rows and len(rows[-1]) + 1 + len(w) <= width:
                rows[-1] += " " + w
            else:
                rows.append(w)
        return rows

    width = max(map(len, words), default=0)
    while len(rows := fill(width)) > lines:
        width += 1
    return rows


def _wanted(f: _File) -> dict[int, str]:
    uses = _uses(f)
    texts: dict[int, str] = {}
    for i in uses:
        if i >= len(f.pointers):
            raise FormatError("GameMaker metin tablosu tutarsız")
        try:
            texts[i] = f.raw(f.pointers[i] + 4).decode("utf-8")
        except UnicodeDecodeError:
            continue

    # Bir işlevin hep yabancı dilde metin alan argümanı ("Ekle(ingilizce, fransızca, almanca…)")
    votes: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
    for i, text in texts.items():
        for use in uses[i]:
            if isinstance(use, tuple) and len(text) > 8:
                votes[use][0] += bool(_foreign(text))
                votes[use][1] += not _foreign(text) and bool(_ENGLISH_WORDS.search(text))
    foreign_args = {use for use, (no, yes) in votes.items() if no >= 5 and no > 4 * yes}

    # Birden çok dili ya da metni birlikte alan işlevler gerçekten ekrana yazar
    positions: dict[str, set[int]] = defaultdict(set)
    for name, arg in votes:
        positions[name].add(arg)
    speakers = {name for name, args in positions.items() if len(args) > 2}

    wanted = {}
    for i in sorted(texts):
        text, how = texts[i], uses[i]
        calls = {u for u in how if isinstance(u, tuple)}
        flat = _flat(text, f.hashes)
        if (
            "cmp" in how  # kod bu yazıyla karşılaştırma yapıyor, değişirse oyun bozulur
            or any(_KEY_CALLS.match(name) for name, _ in calls)
            or (calls and calls <= foreign_args)
            or _foreign(flat)
            or not looks_translatable(flat)
            or (len(flat) > 20 and " " not in flat)  # harf dizisi
            or _NAME.fullmatch(flat)
            or (_LOWER_WORD.fullmatch(flat) and not any(name in speakers for name, _ in calls))
        ):
            continue
        wanted[i] = flat
    return wanted


def extract(data: bytes, rel: str) -> list[Unit]:
    try:
        return [Unit(str(i), text) for i, text in _wanted(_parse(data)).items()]
    except (struct.error, IndexError) as e:
        raise FormatError("GameMaker dosyası bozuk") from e


def apply(data: bytes, rel: str, tr: dict[str, str]) -> bytes:
    f = _parse(data)
    try:
        return _apply(f, tr)
    except (struct.error, IndexError) as e:
        raise FormatError("GameMaker dosyası bozuk") from e


def intact(data: bytes, patched: bytes, tr: dict[str, str]) -> bool:
    """Yamalı dosya baştan sona okunuyor mu, çevrilenler dışındaki her şey aynı mı?"""
    try:
        old, new = _parse(data), _parse(patched)
        if len(old.pointers) != len(new.pointers) or _uses(old) != _uses(new):
            return False
        for i, (a, b) in enumerate(zip(old.pointers, new.pointers)):
            if str(i) in tr:
                if not new.raw(b + 4).decode("utf-8").strip():
                    return False
            elif a != b or old.raw(a + 4) != new.raw(b + 4):
                return False
        if "TXTR" in new.chunks and not gmfont.same_images(data, old.chunks["TXTR"], patched, new.chunks["TXTR"]):
            return False
        if "FONT" in new.chunks:
            gmfont.check(data, old.chunks["FONT"][0], patched, new.chunks["FONT"][0])
    except (FormatError, ValueError, struct.error, IndexError):
        return False
    return True


def _apply(f: _File, tr: dict[str, str]) -> bytes:
    data = f.data
    order = list(f.chunks)
    start, size = f.chunks["STRG"]
    end = start + size
    after = order[order.index("STRG") + 1 :]
    if not set(after) <= {"TXTR", "AUDO"}:
        raise FormatError("Bu GameMaker sürümünün dosya düzeni desteklenmiyor")

    texts = {int(k): _wrap(f.raw(f.pointers[int(k)] + 4).decode("utf-8"), v, f.hashes) for k, v in tr.items()}
    fonts = gmfont.extend(data, f.chunks, set("".join(texts.values())))
    out = bytearray(data[:end])
    for i, text in texts.items():
        for a, b in fonts.replace.items():
            text = text.replace(a, b)
        raw = text.encode("utf-8")
        out += b"\0" * (-len(out) % 4)
        struct.pack_into("<I", out, f.table + 4 * i, len(out))
        out += struct.pack("<I", len(raw)) + raw + b"\0"
    for slot, record in fonts.records:  # büyüyen yazı tipi kayıtları; adresleri yazıldıkları yere göredir
        out += b"\0" * (-len(out) % 4)
        struct.pack_into("<I", out, slot, len(out))
        out += record(len(out))
    for at, raw in fonts.edits:
        out[at : at + len(raw)] = raw
    out += b"\0" * (-(len(out) - end) % _ALIGN)
    struct.pack_into("<I", out, start - 4, len(out) - start)

    for name in after:
        at, size = f.chunks[name]
        out += name.encode() + b"\0\0\0\0"
        new = len(out)
        if name == "TXTR":
            out += gmfont.textures(data, at, size, new, fonts.pages)
        else:
            body = bytearray(data[at : at + size])
            count = f.u32(at)
            struct.pack_into(f"<{count}I", body, 4, *(p + new - at for p in f.u32s(at + 4, count)))
            out += body
        struct.pack_into("<I", out, new - 4, len(out) - new)
    struct.pack_into("<I", out, 4, len(out) - 8)
    return bytes(out)
