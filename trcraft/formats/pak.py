"""Unreal Engine `.pak` (sürüm 3-11) içindeki İngilizce `.locres` metinleri.

Özgün pakete dokunulmaz: çeviriler aynı klasöre eklenen öncelikli yama paketine
(`<ad>-TrCraft_9_P.pak`, sıkıştırmasız) yazılır. Paketin yalnız indeksi ve locres kayıtları okunur.
Biçim kaynağı: https://github.com/trumank/repak (repak/src/{footer,entry,pak,data}.rs).
"""

from __future__ import annotations

import hashlib
import io
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from ..model import FormatError, Unit
from . import locres

_MAGIC = struct.pack("<I", 0x5A6F12E1)
_OWN = re.compile(r"-TrCraft_\d+_P$")
_MAX_FILE = 256 * 1024 * 1024  # tek locres için
_MAX_INDEX = 512 * 1024 * 1024
_ENGLISH = re.compile(r"(?:^|/)localization/[^/]+/en(?:g|glish|[-_][^/]+)?/[^/]+\.locres$", re.I)
_LOCMETA = re.compile(r"((?:^|.*/)localization/[^/]+/)[^/]+\.locmeta$", re.I)
_DAMAGED = "Pak dosyası bozuk ya da desteklenmeyen bir biçimde."


@dataclass(frozen=True)
class _Version:
    major: int
    slots: int  # alt bilgideki sıkıştırma adı sayısı (v8A: 4, sonrası: 5)

    @property
    def footer_size(self) -> int:
        size = 44 + (16 if self.major >= 7 else 0) + (1 if self.major >= 4 else 0)
        return size + (1 if self.major == 9 else 0) + 32 * self.slots

    @property
    def method_size(self) -> int:  # kayıttaki sıkıştırma numarasının boyu
        return 1 if (self.major, self.slots) == (8, 4) else 4


_VERSIONS = [_Version(m, 5) for m in (11, 10, 9, 8)] + [_Version(8, 4)] + [_Version(m, 0) for m in (7, 6, 5, 4, 3)]


@dataclass
class _Entry:
    offset: int
    size: int  # diskteki (sıkıştırılmış) boy
    full_size: int
    method: int  # 0 = sıkıştırma yok
    blocks: list[tuple[int, int]] = field(default_factory=list)
    block_size: int = 0
    encrypted: bool = False


@dataclass
class _Pak:
    version: _Version
    mount: str
    seed: int
    methods: list[str]
    entries: dict[str, _Entry]


class _Cursor:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, size: int) -> bytes:
        if size < 0 or self.pos + size > len(self.data):
            raise FormatError(_DAMAGED)
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def num(self, fmt: str) -> int:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def u32(self) -> int:
        return self.num("<I")

    def u64(self) -> int:
        return self.num("<Q")

    def string(self) -> str:
        length = self.num("<i")
        if length < 0:
            text = self.take(-length * 2).decode("utf-16-le", "surrogatepass")
        else:
            text = self.take(length).decode("utf-8", "replace")
        return text.split("\0", 1)[0]


def _header_size(version: _Version, method: int, blocks: int) -> int:
    """Kaydın başlığının (indekste ve veri öncesinde) bayt boyu."""
    return 8 * 3 + version.method_size + 20 + (4 + 16 * blocks if method else 0) + 1 + 4


def _read_entry(cur: _Cursor, version: _Version) -> _Entry:
    offset, size, full_size = cur.u64(), cur.u64(), cur.u64()
    method = cur.num("<B") if version.method_size == 1 else cur.u32()
    cur.take(20)
    blocks = []
    if method:
        for _ in range(cur.u32()):
            blocks.append((cur.u64(), cur.u64()))
    flags = cur.num("<B")
    return _Entry(offset, size, full_size, method, blocks, cur.u32(), bool(flags & 1))


def _read_encoded(cur: _Cursor, version: _Version) -> _Entry:
    """Sürüm 10+ indeksindeki bit paketli kayıt."""
    bits = cur.u32()
    method = (bits >> 23) & 0x3F
    encrypted = bool(bits & (1 << 22))
    count = (bits >> 6) & 0xFFFF
    block_size = bits & 0x3F
    block_size = cur.u32() if block_size == 0x3F else block_size << 11

    def number(bit: int) -> int:
        return cur.u32() if bits & (1 << bit) else cur.u64()

    offset = number(31)
    full_size = number(30)
    size = number(29) if method else full_size
    start = _header_size(version, method, count)
    blocks = []
    if count == 1 and not encrypted:
        blocks = [(start, start + size)]
    else:
        for _ in range(count):
            length = cur.u32()
            blocks.append((start, start + length))
            start += (length + 15) & ~15 if encrypted else length
    return _Entry(offset, size, full_size, method, blocks, block_size, encrypted)


def _region(f: BinaryIO, file_size: int, offset: int, size: int) -> bytes:
    if offset < 0 or size < 0 or size > _MAX_INDEX or offset + size > file_size:
        raise FormatError(_DAMAGED)
    f.seek(offset)
    data = f.read(size)
    if len(data) != size:
        raise FormatError(_DAMAGED)
    return data


def _footer(f: BinaryIO, file_size: int):
    """(sürüm, indeks yeri, indeks boyu, sıkıştırma adları)"""
    for version in _VERSIONS:
        if file_size < version.footer_size:
            continue
        f.seek(file_size - version.footer_size)
        cur = _Cursor(f.read(version.footer_size))
        if version.major >= 7:
            cur.take(16)
        encrypted = version.major >= 4 and cur.take(1) != b"\0"
        if cur.take(4) != _MAGIC or cur.u32() != version.major:
            continue
        offset, size = cur.u64(), cur.u64()
        cur.take(20)
        if encrypted:
            raise FormatError("Paketin dizini şifreli; oyunun AES anahtarı olmadan açılamaz.")
        if version.major == 9 and cur.take(1) != b"\0":
            raise FormatError("Dondurulmuş (frozen) pak dizini desteklenmiyor.")
        methods = [cur.take(32).split(b"\0", 1)[0].decode("ascii", "replace").lower() for _ in range(version.slots)]
        return version, offset, size, methods
    raise FormatError("Unreal .pak dosyası değil ya da sürümü desteklenmiyor (3-11).")


def _read_pak(f: BinaryIO) -> _Pak:
    file_size = f.seek(0, io.SEEK_END)
    version, offset, size, methods = _footer(f, file_size)
    cur = _Cursor(_region(f, file_size, offset, size))
    mount = cur.string()
    count = cur.u32()
    entries: dict[str, _Entry] = {}
    seed = 0
    if version.major < 10:
        for _ in range(count):
            path = cur.string()
            entries[path] = _read_entry(cur, version)
        return _Pak(version, mount, seed, methods, entries)

    seed = cur.u64()
    if cur.u32():  # yol hash indeksi: gerekmiyor
        cur.take(8 + 8 + 20)
    if not cur.u32():
        raise FormatError("Pakette dosya adı dizini yok; içindeki dosyalar bulunamıyor.")
    dir_offset, dir_size = cur.u64(), cur.u64()
    cur.take(20)
    encoded = _Cursor(cur.take(cur.u32()))
    plain = [_read_entry(cur, version) for _ in range(cur.u32())]
    dirs = _Cursor(_region(f, file_size, dir_offset, dir_size))
    for _ in range(dirs.u32()):
        folder = dirs.string().removeprefix("/")
        for _ in range(dirs.u32()):
            path = folder + dirs.string()
            where = dirs.num("<i")
            if where == -(2**31):  # silinmiş kayıt
                continue
            # yalnız bize gereken dosyaların kaydı çözülür
            if not path.lower().endswith((".locres", ".locmeta")):
                continue
            if where >= 0:
                encoded.pos = where
                entries[path] = _read_encoded(encoded, version)
            elif -where <= len(plain):
                entries[path] = plain[-where - 1]
            else:
                raise FormatError(_DAMAGED)
    return _Pak(version, mount, seed, methods, entries)


def _zstd(data: bytes, limit: int) -> bytes:
    try:
        from compression import zstd  # Python 3.14+

        return zstd.ZstdDecompressor().decompress(data, limit)
    except ImportError:
        pass
    try:
        import zstandard
    except ImportError:
        raise FormatError("Paket zstd ile sıkıştırılmış; bu kurulumda zstd açıcı yok.") from None
    try:
        return zstandard.ZstdDecompressor().stream_reader(data).read(limit)
    except zstandard.ZstdError as exc:
        raise FormatError(_DAMAGED) from exc


def _method_name(pak: _Pak, method: int) -> str:
    if pak.version.major >= 8:
        return pak.methods[method - 1] if method <= len(pak.methods) else "?"
    # eski sürümlerde alan bit bayrağıdır: 1 zlib, 2 gzip, 4 özel (Oodle); 0x10/0x20 hız tercihi
    return {1: "zlib", 2: "gzip", 3: "oodle", 4: "oodle"}.get(method & 0x0F, "?")


def _read_file(f: BinaryIO, pak: _Pak, path: str) -> bytes:
    entry = pak.entries[path]
    if entry.encrypted:
        raise FormatError("Paketteki metin dosyası şifreli; AES anahtarı olmadan açılamaz.")
    if entry.full_size > _MAX_FILE or entry.size > _MAX_FILE:
        raise FormatError("Paketteki metin dosyası çok büyük.")
    file_size = f.seek(0, io.SEEK_END)
    if not entry.method:
        start = entry.offset + _header_size(pak.version, 0, 0)
        return _region(f, file_size, start, entry.full_size)

    name = _method_name(pak, entry.method)
    if name == "oodle":
        raise FormatError("Metinler Oodle ile sıkıştırılmış; Oodle desteklenmiyor.")
    if name not in ("zlib", "gzip", "zstd"):
        raise FormatError(f"Desteklenmeyen sıkıştırma: {name}")
    # sürüm 5+: blok yerleri kaydın başına göre; öncesi: dosyanın başına göre
    base = entry.offset if pak.version.major >= 5 else 0
    out = bytearray()
    for start, end in entry.blocks:
        raw = _region(f, file_size, base + start, end - start)
        limit = entry.full_size - len(out) + 1
        if name == "zstd":
            out += _zstd(raw, limit)
        else:
            out += zlib.decompressobj(31 if name == "gzip" else 15).decompress(raw, limit)
        if len(out) > entry.full_size:
            break
    if len(out) != entry.full_size:
        raise FormatError(_DAMAGED)
    return bytes(out)


def _native_locres(f: BinaryIO, pak: _Pak) -> list[str]:
    """İngilizce klasör yoksa `.locmeta` içindeki ana dilin locres'leri."""
    found = []
    for path in pak.entries:
        match = _LOCMETA.match(pak.mount + path)
        if not match:
            continue
        reader = locres._Reader(_read_file(f, pak, path), 17)  # 16 bayt sihir + sürüm
        culture = reader.fstring()
        if not culture or "/" in culture:
            continue
        prefix = f"{match[1]}{culture}/".lower()
        for other in pak.entries:
            full = (pak.mount + other).lower()
            if full.startswith(prefix) and full.endswith(".locres") and "/" not in full[len(prefix) :]:
                found.append(other)
    return found


def _open(path: Path) -> BinaryIO:
    if _OWN.search(path.stem):
        raise FormatError("Bu dosya TrCraft'ın kendi yama paketi.")
    if path.with_suffix(".sig").exists():
        raise FormatError("Paket imzalı (.sig); oyun eklenen imzasız paketi reddeder.")
    return path.open("rb")


def _guard(action):
    try:
        return action()
    except FormatError:
        raise
    except OSError as exc:
        raise FormatError("Pak dosyası okunamadı.") from exc
    except (struct.error, ValueError, OverflowError, IndexError, zlib.error) as exc:
        raise FormatError(_DAMAGED) from exc


def extract_path(path: Path) -> list[Unit]:
    def run() -> list[Unit]:
        with _open(Path(path)) as f:
            pak = _read_pak(f)
            chosen = [p for p in pak.entries if _ENGLISH.search(pak.mount + p)] or _native_locres(f, pak)
            units = []
            for name in sorted(chosen):
                data = _read_file(f, pak, name)
                units += [Unit(f"{name}|{u.id}", u.text) for u in locres.extract(data, name)]
            return units

    return _guard(run)


def sidecar(rel: str) -> str:
    source = PurePosixPath(rel)
    # Unreal'da büyük numaralı yama kazanır: oyunun kendi `_3_P` yamasının çevirisi, temel paketinkinin önüne geçmeli.
    own = re.search(r"_(\d+)_P$", source.stem, re.I)
    order = 10 + int(own.group(1)) if own else 9
    return source.with_name(f"{source.stem}-TrCraft_{order}_P.pak").as_posix()


def apply_path(path: Path, tr: dict[str, str]) -> bytes:
    def run() -> bytes:
        wanted: dict[str, dict[str, str]] = {}
        for unit_id, text in tr.items():
            name, separator, inner = unit_id.partition("|")
            if separator:
                wanted.setdefault(name, {})[inner] = text
        files = {}
        with _open(Path(path)) as f:
            pak = _read_pak(f)
            for name in sorted(wanted):
                if name not in pak.entries or not name.lower().endswith(".locres"):
                    continue
                original = _read_file(f, pak, name)
                patched = locres.apply(original, name, wanted[name])
                if patched != original:
                    files[name] = patched
        if not files:
            raise FormatError("Pakete yazılacak çeviri yok.")
        result = _build(pak, files)
        check = io.BytesIO(result)
        again = _read_pak(check)
        if again.mount != pak.mount or set(again.entries) != set(files):
            raise FormatError("Yama paketi denetimi geçemedi.")
        for name, data in files.items():
            if _read_file(check, again, name) != data:
                raise FormatError("Yama paketi denetimi geçemedi.")
        return result

    return _guard(run)


# --- yazma -----------------------------------------------------------------


def _string(text: str) -> bytes:
    if text.isascii():
        return struct.pack("<i", len(text) + 1) + text.encode("ascii") + b"\0"
    raw = (text + "\0").encode("utf-16-le", "surrogatepass")
    return struct.pack("<i", -(len(raw) // 2)) + raw


def _record(version: _Version, offset: int, data: bytes) -> bytes:
    """Sıkıştırmasız, şifresiz kayıt başlığı."""
    method = bytes(version.method_size)
    head = struct.pack("<QQQ", offset, len(data), len(data)) + method
    return head + hashlib.sha1(data).digest() + struct.pack("<BI", 0, 0)


def _path_hash(path: str, seed: int) -> int:
    value = (0xCBF29CE484222325 + seed) & 0xFFFFFFFFFFFFFFFF
    for byte in path.lower().encode("utf-16-le", "surrogatepass"):
        value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return value


def _directory_index(paths: list[str], values: list[int]) -> bytes:
    dirs: dict[str, dict[str, int]] = {"/": {}}
    for path, value in zip(paths, values, strict=True):
        parts = path.split("/")
        for depth in range(1, len(parts)):
            dirs.setdefault("/".join(parts[:depth]) + "/", {})
        folder = "/".join(parts[:-1]) + "/" if len(parts) > 1 else "/"
        dirs[folder][parts[-1]] = value
    out = [struct.pack("<I", len(dirs))]
    for folder, files in sorted(dirs.items()):
        out += [_string(folder), struct.pack("<I", len(files))]
        out += [_string(name) + struct.pack("<I", value) for name, value in sorted(files.items())]
    return b"".join(out)


def _build(source: _Pak, files: dict[str, bytes]) -> bytes:
    version = source.version
    body = bytearray()
    offsets = {}
    for name, data in files.items():
        offsets[name] = len(body)
        body += _record(version, 0, data) + data

    index_offset = len(body)
    index = _string(source.mount) + struct.pack("<I", len(files))
    extra = b""
    if version.major < 10:
        index += b"".join(_string(n) + _record(version, offsets[n], d) for n, d in files.items())
    else:
        encoded = bytearray()
        positions = []
        for name, data in files.items():
            positions.append(len(encoded))
            # bit 31/30/29: konum ve boylar 32 bit
            encoded += struct.pack("<III", 0xE0000000, offsets[name], len(data))
        # Sürüm 10'da motorun yol hash'i farklı hesaplanıyor; o sürümde yalnız ad dizini yazılır.
        hashes = b""
        if version.major >= 11:
            pairs = zip(files, positions, strict=True)
            hashes = struct.pack("<I", len(files))
            hashes += b"".join(struct.pack("<QI", _path_hash(n, source.seed), p) for n, p in pairs)
            hashes += struct.pack("<I", 0)
        directory = _directory_index(list(files), positions)

        head_size = len(index) + 8 + 4 + (36 if hashes else 0) + 4 + 36 + 4 + len(encoded) + 4
        where = index_offset + head_size
        index += struct.pack("<Q", source.seed) + struct.pack("<I", bool(hashes))
        if hashes:
            index += struct.pack("<QQ", where, len(hashes)) + hashlib.sha1(hashes).digest()
        index += struct.pack("<IQQ", 1, where + len(hashes), len(directory)) + hashlib.sha1(directory).digest()
        index += struct.pack("<I", len(encoded)) + encoded + struct.pack("<I", 0)
        extra = hashes + directory

    footer = bytes(16) if version.major >= 7 else b""
    footer += b"\0" if version.major >= 4 else b""
    footer += _MAGIC + struct.pack("<IQQ", version.major, index_offset, len(index)) + hashlib.sha1(index).digest()
    footer += b"\0" if version.major == 9 else b""
    footer += bytes(32 * version.slots)
    return bytes(body) + index + extra + footer
