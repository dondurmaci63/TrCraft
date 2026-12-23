import struct

import pytest

from trcraft.formats import locres
from trcraft.model import FormatError

TR = "Çığ İnişi: öşü {0} %s"


def s(text, wide=False):
    if not text:
        return struct.pack("<i", 0)
    text += "\0"
    if wide:
        return struct.pack("<i", -len(text)) + text.encode("utf-16-le")
    return struct.pack("<i", len(text)) + text.encode("latin-1")


def build(version, entries, namespace="Game"):
    """entries: [(anahtar, metin)]; aynı metin tabloda paylaşılır."""
    table = list(dict.fromkeys(text for _, text in entries))
    body = struct.pack("<I", len(entries)) if version >= 2 else b""
    body += struct.pack("<I", 1)
    if version >= 2:
        body += struct.pack("<I", 0xAABBCCDD)
    body += s(namespace) + struct.pack("<I", len(entries))
    for number, (key, text) in enumerate(entries):
        if version >= 2:
            body += struct.pack("<I", 1000 + number)
        body += s(key) + struct.pack("<I", 2000 + number)
        body += s(text) if version == 0 else struct.pack("<i", table.index(text))
    if version == 0:
        return body
    head = locres.MAGIC + bytes([version])
    out = head + struct.pack("<q", len(head) + 8 + len(body)) + body + struct.pack("<i", len(table))
    for text in table:
        out += s(text, wide=not text.isascii())
        if version >= 2:
            out += struct.pack("<i", sum(t == text for _, t in entries))
    return out


ENTRIES = [("a", "Start"), ("b", "Start"), ("c", "Quit"), ("d", "Ünlü"), ("e", "")]


def texts(data):
    return {u.id: u.text for u in locres.extract(data, "Game.locres")}


@pytest.mark.parametrize("version", [0, 1, 2, 3])
def test_read_and_unchanged_is_identical(version):
    data = build(version, ENTRIES)
    assert texts(data) == {"Game/a": "Start", "Game/b": "Start", "Game/c": "Quit", "Game/d": "Ünlü"}
    assert locres.apply(data, "x", {}) == data
    assert locres.apply(data, "x", texts(data)) == data
    assert locres.apply(data, "x", {"yok/yok": "z", "Game/e": "z"}) == data


@pytest.mark.parametrize("version", [0, 1, 2, 3])
def test_translate_and_shared_string_split(version):
    data = build(version, ENTRIES)
    out = locres.apply(data, "x", {"Game/a": TR, "Game/c": "Cik"})
    assert texts(out) == {"Game/a": TR, "Game/b": "Start", "Game/c": "Cik", "Game/d": "Ünlü"}
    assert TR.encode("utf-16-le") in out
    if version:
        table = locres._parse(out)[2]
        assert [t[1] for t in table] == ["Start", "Cik", "Ünlü", "", TR]
        if version >= 2:
            assert [t[2] for t in table] == [1, 1, 1, 1, 1]
    # geri çevirince metinler aynı
    assert texts(locres.apply(out, "x", texts(data))) == texts(data)


def test_shared_all_changed():
    data = build(3, ENTRIES)
    same = locres._parse(locres.apply(data, "x", {"Game/a": "Ş", "Game/b": "Ş"}))[2]
    assert len(same) == 4 and same[0][1:] == ["Ş", 2]
    differ = locres._parse(locres.apply(data, "x", {"Game/a": "Bir", "Game/b": "İki"}))[2]
    assert differ[0][1:] == ["Bir", 1] and differ[-1][1:] == ["İki", 1]


def test_hashes_kept_and_ids_unambiguous():
    data = build(3, ENTRIES, namespace="a/b")
    out = locres.apply(data, "x", {"a\\/b/c": "Çık"})
    for value in (0xAABBCCDD, 1002, 2002):
        assert struct.pack("<I", value) in out


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"hello world, not locres",
        build(3, ENTRIES)[:-3],
        locres.MAGIC + b"\x09" + b"\0" * 20,
        build(0, ENTRIES) + b"x",
    ],
)
def test_bad_input(bad):
    with pytest.raises(FormatError):
        locres.extract(bad, "x")


def test_nul_rejected():
    with pytest.raises(FormatError):
        locres.apply(build(2, ENTRIES), "x", {"Game/c": "a\0b"})
