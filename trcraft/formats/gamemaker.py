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
    r"|(?i:.*(?:achievement|richpresence|savegame|loadgame|playsound|playmusic))"
)
# Yazıyı bir kaynağın ya da kaydın adı olarak kullanan işlevler. Oraya değişken üzerinden ya da
# parça parça ("spr_" + kostüm + "Standing") varan yazılar da addır.
_NAME_CALLS = [  # argüman sırasına göre; ini_write_string'in üçüncü argümanı ad değil, yazının kendisidir
    re.compile(
        r"(ini_|file_|buffer_(save|load)|asset_get|steam_|sprite_add|sprite_replace|background_add|audio_create|achievement_|variable_global)"
        r"|(?i:.*(?:achievement|richpresence))"
    ),
    re.compile(r"ini_|buffer_(save|load)|ds_map_(find_value|exists|delete|add|set|replace)|variable_instance|variable_struct|struct_"),
]
_USED_AS_NAME = ("ad", "")
_GIVES_NAME = re.compile(r"\w+_get_name$")
_SAME_TEXT = re.compile(r"string(_lower|_copy|_delete|_insert|_replace|_replace_all|_hash_to_newline)?$")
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
_LABEL = re.compile(r"[^.,!?…\n]{1,30}")  # tabela, düğme; cümle değil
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


def _variable_names(f: _File) -> dict[int, str]:
    """Değişken kullanan komutun adresi -> değişkenin adı."""
    names: dict[int, str] = {}
    if "VARI" not in f.chunks:
        return names
    base, size = f.chunks["VARI"]
    code, code_size = f.chunks["CODE"]
    for record in range(base + 12, base + size - 19, 20):
        name_at, _, _, count, at = struct.unpack_from("<IiiiI", f.data, record)
        if count <= 0:
            continue
        name = f.raw(name_at).decode("utf-8", "replace")
        if name.startswith("image_"):  # yalnızca sayı tutar
            name = "?"
        for _ in range(count):
            if not code <= at <= code + code_size - 8 or f.data[at + 3] not in (*_PUSH, _POP):
                break
            names[at] = name
            at += f.u32(at + 4) & 0x7FFFFFF
    return names


def _flows(f: _File) -> tuple[set[int], set[int]]:
    """Yazıları değişkenler ve işlevler boyunca izler: (ad olarak kullanılanlar, büyük harfe çevrilenler)."""
    calls, variables = _call_names(f), _variable_names(f)
    returned: dict[str, set[int]] = defaultdict(set)  # işlev -> olduğu gibi geri verdiği argümanlar
    for (kind, name, *_), values in _graph(f, calls, variables, returned).items():
        if kind == "r":
            returned[name] |= {n[2] for n in values if isinstance(n, tuple) and n[:2] == ("a", name)}
    sources = _graph(f, calls, variables, returned)

    def reaching(goal: tuple) -> set[int]:
        seen, todo = set(), [goal]
        while todo:
            for node in sources.get(todo.pop(), ()):
                if node not in seen:
                    seen.add(node)
                    todo.append(node)
        return {n for n in seen if isinstance(n, int)}

    # Büyük harf yalnızca kısa yoldan izlenir: uzun zincirler genel amaçlı değişkenlerden geçer
    # ve küçük harfle görünen konuşmaları da kapsar.
    upper, near = set(), {("a", "string_upper", 0)}
    for _ in range(3):
        near = {n for goal in near for n in sources.get(goal, ())}
        upper |= {n for n in near if isinstance(n, int)}
        near = {n for n in near if isinstance(n, tuple) and n[0] == "v"}
    return reaching(_USED_AS_NAME), upper


def _graph(f: _File, calls: dict[int, str], variables: dict[int, str], returned: dict[str, set[int]]) -> dict[object, set]:
    """Düğüm -> ona akan düğümler.

    Düğümler: metin sırası, ("v", değişken), ("a", işlev, argüman), ("r", işlevin sonucu) ve _USED_AS_NAME.
    """
    sources: dict[object, set] = defaultdict(set)  # düğüm -> ona akan düğümler
    data, unpack, base = f.data, struct.unpack_from, f.chunks["CODE"][0]
    for entry in f.u32s(base + 4, f.u32(base)):
        name_at, length, _, _, rel, inner = unpack("<IIHHiI", data, entry)
        if inner:
            continue
        script = f.raw(name_at).decode("utf-8", "replace").removeprefix("gml_Script_").removeprefix("gml_GlobalScript_")
        at = entry + 12 + rel
        end = at + length
        stack: list[frozenset] = []

        def pop() -> frozenset:
            return stack.pop() if stack else frozenset()

        while at < end:
            word = unpack("<I", data, at)[0]
            op, kind = word >> 24, word >> 16 & 15
            here, at = at, at + 4
            if op in _PUSH:
                at += _PUSH_SIZE.get(kind, 0)
                node: object = None
                if kind == 6:
                    node = f.u32(here + 4)
                elif kind == 5:
                    name = variables.get(here, "?")
                    reference = data[here + 7] & 0xF8
                    for _ in range({0x00: 2, 0x80: 0, 0xA0: 0}.get(reference, 1)):  # dizi: sıra ve sahip
                        pop()
                    if re.fullmatch(r"argument\d+", name):
                        node = ("a", script, int(name[8:]))
                    elif name != "?":
                        node = ("v", name)
                stack.append(frozenset() if node is None else frozenset([node]))
            elif op == _POP:
                if kind == 15:
                    continue
                at += 4
                name = variables.get(here, "?")
                skip = {0x00: 2, 0x80: 0, 0xA0: 0}.get(data[here + 7] & 0xF8, 1)
                value = pop() if kind == 2 else frozenset()
                for _ in range(skip):
                    pop()
                if kind != 2:
                    value = pop()
                if name != "?":
                    sources["v", name] |= value
            elif op == _CALL:
                at += 4
                name = calls.get(here, "?").removeprefix("gml_Script_")
                result: frozenset = frozenset([("r", name)])
                for arg in range(word & 0xFFFF):
                    value = pop()
                    sources["a", name, arg] |= value
                    if arg < len(_NAME_CALLS) and _NAME_CALLS[arg].match(name):
                        sources[_USED_AS_NAME] |= value
                    if name == "string_upper":
                        sources["r", name] |= value
                    if _SAME_TEXT.match(name) or arg in returned[name]:
                        result |= value
                stack.append(result)
            elif op == _CMP:
                a, b = pop(), pop()
                if any(n[0] == "r" and _GIVES_NAME.match(n[1]) for n in a | b if isinstance(n, tuple)):
                    sources[_USED_AS_NAME] |= a | b
                stack.append(frozenset())
            elif 0x08 <= op <= 0x14 and op not in (0x11, 0x12):
                a, b = pop(), pop()
                stack.append(a | b if op == 0x0C else frozenset())
            elif op == 0x86:  # dup
                count = (word & 0xFF) + 1
                stack += stack[-count:]
            elif op == 0x9C:  # return
                sources["r", script] |= {n for n in pop() if not (isinstance(n, tuple) and n[:2] == ("a", script) and n[2] in returned[script])}
            elif op in (0x9E, 0xB7, 0xB8, 0xBA):
                pop()
            elif op == _BREAK and kind == 2:
                at += 4

    return sources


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
    names, _ = _flows(f)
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
            i in names
            or "cmp" in how  # kod bu yazıyla karşılaştırma yapıyor, değişirse oyun bozulur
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


def upper_labels(data: bytes, tr: dict[str, str]) -> dict[str, str]:
    try:
        return _upper_labels(_parse(data), tr)
    except (struct.error, IndexError) as e:
        raise FormatError("GameMaker dosyası bozuk") from e


def _upper_labels(f: _File, tr: dict[str, str]) -> dict[str, str]:
    """Oyun "lobi"yi "LOBI" yapar; onun büyüttüğü tabelalara Türkçe büyük harfi önceden yazar."""
    out = dict(tr)
    for i in _flows(f)[1]:
        source, text = f.raw(f.pointers[i] + 4).decode("utf-8", "replace"), tr.get(str(i))
        if text and text != _flat(source, f.hashes) and _LABEL.fullmatch(source):  # değişmeyen yazı özel addır: "Natalie"
            out[str(i)] = text.replace("i", "İ").upper()
    return out


def _apply(f: _File, tr: dict[str, str]) -> bytes:
    data = f.data
    order = list(f.chunks)
    start, size = f.chunks["STRG"]
    end = start + size
    after = order[order.index("STRG") + 1 :]
    if not set(after) <= {"TXTR", "AUDO"}:
        raise FormatError("Bu GameMaker sürümünün dosya düzeni desteklenmiyor")

    texts = {int(k): _wrap(f.raw(f.pointers[int(k)] + 4).decode("utf-8"), v, f.hashes) for k, v in _upper_labels(f, tr).items()}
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
