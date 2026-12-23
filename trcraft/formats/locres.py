"""Unreal Engine `.locres` (sürüm 0-3) okuma ve yazma. Yalnız standart kütüphane.

Dosya baştan üretilmez: yalnız değişen string'ler ve indeksler yamalanır, ad alanı ve anahtar
hash'leri olduğu gibi kalır.
"""

from __future__ import annotations

import struct

from ..model import FormatError, Unit

MAGIC = bytes.fromhex("0e147475674a03fc4a15909dc3377f1b")


class _Reader:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def take(self, size: int) -> bytes:
        if size < 0 or self.pos + size > len(self.data):
            raise FormatError("locres dosyası eksik ya da bozuk.")
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def count(self) -> int:
        value = self.i32()
        # her eleman en az 4 bayt tutar
        if value < 0 or value > (len(self.data) - self.pos) // 4:
            raise FormatError("locres dosyasında geçersiz sayaç.")
        return value

    def fstring(self) -> str:
        length = self.i32()
        if length == 0:
            return ""
        wide = length < 0
        raw = self.take(-length * 2 if wide else length)
        try:
            text = raw.decode("utf-16-le", "surrogatepass") if wide else raw.decode("latin-1")
        except UnicodeDecodeError as exc:
            raise FormatError("locres dosyasında okunamayan metin.") from exc
        if not text.endswith("\0"):
            raise FormatError("locres metni sonlandırılmamış.")
        return text[:-1]


def _fstring(text: str) -> bytes:
    if "\0" in text:
        raise FormatError("Çeviri NUL karakteri içeremez.")
    if not text:
        return struct.pack("<i", 0)
    text += "\0"
    if text.isascii():
        return struct.pack("<i", len(text)) + text.encode("ascii")
    raw = text.encode("utf-16-le", "surrogatepass")
    return struct.pack("<i", -(len(raw) // 2)) + raw


def _parse(data: bytes):
    """(sürüm, anahtarlar, tablo, tablo_başı, tablo_sonu) döndürür.

    anahtar: (id, başlangıç, bitiş, indeks, metin). başlangıç:bitiş, sürüm 0'da string'in,
    diğerlerinde indeksin dosyadaki yeridir. tablo: [ham_string, metin, refcount].
    """
    reader = _Reader(data)
    version = 0
    offset = -1
    if data[:16] == MAGIC:
        reader.pos = 16
        version = reader.take(1)[0]
        if not 1 <= version <= 3:
            raise FormatError(f"Desteklenmeyen locres sürümü: {version}")
        offset = struct.unpack("<q", reader.take(8))[0]
    if version >= 2:
        reader.u32()  # toplam kayıt sayısı

    keys = []
    seen: set[str] = set()
    for _ in range(reader.count()):
        if version >= 2:
            reader.u32()
        namespace = reader.fstring().replace("\\", "\\\\").replace("/", "\\/")
        for _ in range(reader.count()):
            if version >= 2:
                reader.u32()
            key = reader.fstring()
            reader.u32()  # kaynak metin hash'i
            base = unit_id = f"{namespace}/{key}"
            number = 1
            while unit_id in seen:
                number += 1
                unit_id = f"{base}#{number}"
            seen.add(unit_id)
            start = reader.pos
            index, text = -1, None
            if version == 0:
                text = reader.fstring()
            else:
                index = reader.i32()
            keys.append((unit_id, start, reader.pos, index, text))
    keys_end = reader.pos

    table = []
    if version == 0:
        if keys_end != len(data):
            raise FormatError("locres dosyası değil.")
        return version, keys, table, len(data), len(data)

    if offset == -1:
        if keys:
            raise FormatError("locres string tablosu yok.")
        return version, keys, table, len(data), len(data)
    if not keys_end <= offset <= len(data):
        raise FormatError("locres string tablosunun yeri geçersiz.")
    reader.pos = offset
    for _ in range(reader.count()):
        start = reader.pos
        text = reader.fstring()
        raw = data[start : reader.pos]
        table.append([raw, text, reader.i32() if version >= 2 else None])

    resolved = []
    for unit_id, start, end, index, _ in keys:
        if not 0 <= index < len(table):
            raise FormatError("locres string indeksi tablo dışında.")
        resolved.append((unit_id, start, end, index, table[index][1]))
    return version, resolved, table, offset, reader.pos


def extract(data: bytes, name: str) -> list[Unit]:
    return [Unit(k[0], k[4]) for k in _parse(data)[1] if k[4]]


def apply(data: bytes, name: str, tr: dict[str, str]) -> bytes:
    version, keys, table, table_start, table_end = _parse(data)
    changed = {k[0]: tr[k[0]] for k in keys if k[4] and k[0] in tr and tr[k[0]] != k[4]}
    if not changed:
        return data

    patches = []  # (başlangıç, bitiş, yeni bayt)
    if version == 0:
        patches = [(k[1], k[2], _fstring(changed[k[0]])) for k in keys if k[0] in changed]
    else:
        users: dict[int, list] = {}
        for key in keys:
            users.setdefault(key[3], []).append(key)
        for index, group in users.items():
            wanted: dict[str, list] = {}
            for key in group:
                wanted.setdefault(changed.get(key[0], key[4]), []).append(key)
            original = table[index][1]
            # Eski kaydı özgün metni koruyanlar tutar; koruyan yoksa ilk çeviri devralır.
            stays = original if original in wanted else next(iter(wanted))
            if stays != original:
                table[index][0] = _fstring(stays)
            for text, moved in wanted.items():
                if text == stays:
                    continue
                if version >= 2 and table[index][2] != -1:
                    table[index][2] -= len(moved)
                patches += [(k[1], k[2], struct.pack("<i", len(table))) for k in moved]
                table.append([_fstring(text), text, len(moved) if version >= 2 else None])

        blob = [struct.pack("<i", len(table))]
        for raw, _, refs in table:
            blob.append(raw)
            if version >= 2:
                blob.append(struct.pack("<i", refs))
        patches.append((table_start, table_end, b"".join(blob)))

    out, last = [], 0
    for start, end, new in sorted(patches):
        out += [data[last:start], new]
        last = end
    out.append(data[last:])
    return b"".join(out)
