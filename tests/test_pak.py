"""Sentetik pak dosyalarıyla; gerçek oyun paketi kullanılmaz."""

import gzip
import hashlib
import io
import struct
import zlib

import pytest

from trcraft.formats import locres, pak
from trcraft.model import FormatError

TR = "Çığ İnişi: öşü {0} %s"
EN = "Game/Content/Localization/Game/en/Game.locres"
MOUNT = "../../../"
VERSIONS = [(3, 0), (4, 0), (5, 0), (6, 0), (7, 0), (8, 4), (8, 5), (9, 5), (10, 5), (11, 5)]


def s(text):
    if text.isascii():
        return struct.pack("<i", len(text) + 1) + text.encode() + b"\0"
    raw = (text + "\0").encode("utf-16-le")
    return struct.pack("<i", -(len(raw) // 2)) + raw


def make_locres(*entries):
    """Sürüm 0 locres."""
    body = struct.pack("<I", 1) + s("UI") + struct.pack("<I", len(entries))
    return body + b"".join(s(k) + struct.pack("<I", 1) + s(v) for k, v in entries)


LOCRES = make_locres(("play", "Start game"), ("quit", "Quit to desktop"))


def build(major, slots, files, mount=MOUNT, method="", encrypted_index=False, file_flags=0, encoded=True):
    """files: {yol: bayt}. method verilirse her dosya iki blok halinde sıkıştırılır."""
    u8 = (major, slots) == (8, 4)
    names = ["Zlib", "Gzip", "Zstd", "Oodle"]
    number = 0
    if method:
        number = names.index(method) + 1 if major >= 8 else {"Zlib": 1, "Gzip": 2, "Oodle": 4}[method]

    def pack_method():
        return struct.pack("<B" if u8 else "<I", number)

    def header_size(count):
        return 24 + (1 if u8 else 4) + 20 + (4 + 16 * count if number else 0) + 5

    body, records = bytearray(), {}
    for path, data in files.items():
        offset = len(body)
        half = len(data) // 2 + 1
        chunks = [data]
        if number:
            chunks = [data[:half], data[half:]]
            chunks = [gzip.compress(c) if method == "Gzip" else zlib.compress(c) for c in chunks]
        stored = b"".join(chunks)
        position = header_size(len(chunks)) + (offset if major < 5 else 0)
        blocks = struct.pack("<I", len(chunks)) if number else b""
        for chunk in chunks if number else []:
            blocks += struct.pack("<QQ", position, position + len(chunk))
            position += len(chunk)

        def record(at):
            head = struct.pack("<QQQ", at, len(stored), len(data)) + pack_method() + hashlib.sha1(stored).digest()
            return head + blocks + struct.pack("<BI", file_flags, half if number else 0)

        body += record(0) + stored
        records[path] = (offset, record(offset), [len(c) for c in chunks], len(stored), len(data), half)

    index_offset = len(body)
    index = s(mount) + struct.pack("<I", len(files))
    extra = b""
    if major < 10:
        index += b"".join(s(p) + r[1] for p, r in records.items())
    else:
        packed, plain, where = bytearray(), [], {}
        for path, (offset, raw, lengths, size, full, half) in records.items():
            if not encoded:
                plain.append(raw)
                where[path] = -len(plain)
                continue
            where[path] = len(packed)
            count = len(lengths) if number else 0
            bits = 0xE0000000 | (number << 23) | (count << 6) | (0x3F if number else 0) | (bool(file_flags) << 22)
            packed += struct.pack("<I", bits) + (struct.pack("<I", half) if number else b"")
            packed += struct.pack("<II", offset, full) + (struct.pack("<I", size) if number else b"")
            if count > 1 or file_flags:
                packed += b"".join(struct.pack("<I", n) for n in lengths if number)
        folders = {}
        for path in files:
            folder, _, name = path.rpartition("/")
            folders.setdefault(folder + "/", {})[name] = where[path]
        directory = struct.pack("<I", len(folders))
        for folder, names_ in folders.items():
            directory += s(folder) + struct.pack("<I", len(names_))
            directory += b"".join(s(n) + struct.pack("<i", w) for n, w in names_.items())
        head = len(index) + 8 + 4 + 4 + 36 + 4 + len(packed) + 4 + sum(map(len, plain))
        index += struct.pack("<QII", 7, 0, 1) + struct.pack("<QQ", index_offset + head, len(directory))
        index += hashlib.sha1(directory).digest() + struct.pack("<I", len(packed)) + packed
        index += struct.pack("<I", len(plain)) + b"".join(plain)
        extra = directory

    footer = bytes(16) if major >= 7 else b""
    footer += bytes([encrypted_index]) if major >= 4 else b""
    footer += struct.pack("<IIQQ", 0x5A6F12E1, major, index_offset, len(index)) + hashlib.sha1(index).digest()
    footer += b"\0" if major == 9 else b""
    footer += b"".join(n.encode().ljust(32, b"\0") for n in names[:slots]).ljust(32 * slots, b"\0")
    return bytes(body) + index + extra + footer


def write(tmp_path, data, name="pakchunk0-WindowsNoEditor.pak"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def texts(path):
    return {u.id: u.text for u in pak.extract_path(path)}


FILES = {
    EN: LOCRES,
    "Game/Content/Localization/Game/de/Game.locres": make_locres(("play", "Starten")),
    "Game/Content/Big.uasset": b"x" * 100,
}
EXPECTED = {f"{EN}|UI/play": "Start game", f"{EN}|UI/quit": "Quit to desktop"}


@pytest.mark.parametrize("method", ["", "Zlib", "Gzip"])
@pytest.mark.parametrize("major,slots", VERSIONS)
def test_extract_and_patch(tmp_path, major, slots, method):
    original = build(major, slots, FILES, method=method)
    path = write(tmp_path, original)
    assert texts(path) == EXPECTED

    patched = pak.apply_path(path, {f"{EN}|UI/play": TR})
    assert path.read_bytes() == original
    out = write(tmp_path, patched, "out.pak")
    assert texts(out) == {f"{EN}|UI/play": TR, f"{EN}|UI/quit": "Quit to desktop"}
    with out.open("rb") as f:
        again = pak._read_pak(f)
        assert (again.version.major, again.version.slots, again.mount) == (major, slots, MOUNT)
        assert list(again.entries) == [EN]
        assert again.entries[EN].method == 0
        assert pak._read_file(f, again, EN) == locres.apply(LOCRES, "x", {"UI/play": TR})


def test_output_index_hashes(tmp_path):
    path = write(tmp_path, build(11, 5, FILES))
    out = pak.apply_path(path, {f"{EN}|UI/play": TR})
    footer = out[-221:]
    offset, size = struct.unpack("<QQ", footer[25:41])
    index = out[offset : offset + size]
    assert hashlib.sha1(index).digest() == footer[41:61]
    cur = pak._Cursor(index)
    assert cur.string() == MOUNT and cur.u32() == 1 and cur.u64() == 7
    for _ in range(2):  # yol hash indeksi, ad dizini
        assert cur.u32() == 1
        start, length = cur.u64(), cur.u64()
        assert hashlib.sha1(out[start : start + length]).digest() == cur.take(20)


def test_path_hash():
    # FNV-1a 64, küçük harfli UTF-16LE yol
    assert pak._path_hash("", 0) == 0xCBF29CE484222325
    assert pak._path_hash("A", 0) == pak._path_hash("a", 0)
    value = 0xCBF29CE484222325
    for byte in b"a\0":
        value = (value ^ byte) * 0x100000001B3 % 2**64
    assert pak._path_hash("a", 0) == value


def test_non_encoded_entries_and_mount_with_folder(tmp_path):
    rel = "Localization/Game/en-US/Game.locres"
    path = write(tmp_path, build(11, 5, {rel: LOCRES}, mount="../../../Game/Content/", encoded=False, method="Zlib"))
    assert set(texts(path)) == {f"{rel}|UI/play", f"{rel}|UI/quit"}


def test_native_culture_fallback(tmp_path):
    locmeta = bytes(16) + b"\x01" + s("fr") + s("fr/Game.locres")
    files = {
        "Game/Content/Localization/Game/Game.locmeta": locmeta,
        "Game/Content/Localization/Game/fr/Game.locres": make_locres(("a", "Jouer")),
        "Game/Content/Localization/Game/de/Game.locres": make_locres(("a", "Spielen")),
    }
    assert list(texts(write(tmp_path, build(11, 5, files))).values()) == ["Jouer"]


def test_no_locres(tmp_path):
    path = write(tmp_path, build(11, 5, {"Game/a.uasset": b"abc"}))
    assert pak.extract_path(path) == []
    with pytest.raises(FormatError):
        pak.apply_path(path, {})


def test_sidecar():
    assert pak.sidecar("G/Content/Paks/pakchunk0-Win.pak") == "G/Content/Paks/pakchunk0-Win-TrCraft_9_P.pak"
    assert pak.sidecar("a.pak") == "a-TrCraft_9_P.pak"
    assert pak.sidecar("a_3_P.pak") == "a_3_P-TrCraft_13_P.pak"


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"encrypted_index": True}, "şifreli"),
        ({"file_flags": 1}, "şifreli"),
        ({"method": "Oodle"}, "Oodle"),
    ],
)
@pytest.mark.parametrize("major,slots", [(8, 5), (11, 5)])
def test_refused(tmp_path, major, slots, kwargs, message):
    path = write(tmp_path, build(major, slots, FILES, **kwargs))
    with pytest.raises(FormatError, match=message):
        pak.extract_path(path)


def test_signed_and_own_output_refused(tmp_path):
    path = write(tmp_path, build(11, 5, FILES))
    path.with_suffix(".sig").write_bytes(b"x")
    with pytest.raises(FormatError, match="sig"):
        pak.extract_path(path)
    with pytest.raises(FormatError):
        pak.extract_path(write(tmp_path, build(11, 5, FILES), "a-TrCraft_9_P.pak"))


def test_damaged(tmp_path):
    good = build(11, 5, FILES)
    for data in [b"", b"junk" * 100, good[:-1], good[50:], bytes(len(good) - 221) + good[-221:]]:
        with pytest.raises(FormatError):
            pak.extract_path(write(tmp_path, data))
    with pytest.raises(FormatError):
        pak.extract_path(tmp_path / "yok.pak")


def test_random_corruption_only_raises_format_error(tmp_path):
    for major, slots in [(8, 5), (11, 5)]:
        good = build(major, slots, FILES, method="Zlib")
        for at in range(0, len(good), 7):
            bad = bytearray(good)
            bad[at] ^= 0xFF
            try:
                pak.extract_path(write(tmp_path, bytes(bad)))
            except FormatError:
                pass


def test_large_pak_is_not_read_whole(tmp_path, monkeypatch):
    path = write(tmp_path, build(11, 5, {EN: LOCRES, "Game/big.bin": bytes(5_000_000)}))
    read = []

    class Spy(io.FileIO):
        def read(self, size=-1):
            read.append(size)
            return super().read(size)

    monkeypatch.setattr(pak, "_open", lambda p: Spy(p, "rb"))
    assert texts(path) == EXPECTED
    assert read and all(0 <= size < 10_000 for size in read)
