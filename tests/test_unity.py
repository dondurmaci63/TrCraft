"""Sentetik SerializedFile / UnityFS dosyalarıyla, gerçek UnityPy üzerinden testler."""

import gc
import os
import struct

import lz4.block
import pytest
import UnityPy
from UnityPy.helpers.TypeTreeHelper import write_typetree
from UnityPy.helpers.TypeTreeNode import TypeTreeNode
from UnityPy.streams import EndianBinaryWriter

from trcraft import formats
from trcraft.formats import plain, unity
from trcraft.model import FormatError

TR = "Çığ İnişi öşü {0}"


# --- typetree tanımı: str, int, [eleman] ve {alan: tür} ---
def nodes(name, spec, level, out):
    if isinstance(spec, TypeTreeNode):  # UnityPy'nin kendi (gerçek) düzeni
        out += [(n.m_Level, n.m_Type, n.m_Name, n.m_MetaFlag or 0) for n in spec.traverse()]
        return out
    if spec is float:
        out.append((level, "float", name, 0))
    elif spec is bytes:
        out.append((level, "TypelessData", name, 0x4000))
        out += [(level + 1, "int", "size", 0), (level + 1, "UInt8", "data", 0)]
    elif spec is str:
        out.append((level, "string", name, 0))
        out.append((level + 1, "Array", "Array", 0x4000))
        out += [(level + 2, "int", "size", 0), (level + 2, "char", "data", 0)]
    elif spec is int:
        out.append((level, "int", name, 0))
    elif isinstance(spec, list):
        out.append((level, "vector", name, 0))
        out.append((level + 1, "Array", "Array", 0x4000))
        out.append((level + 2, "int", "size", 0))
        nodes("data", spec[0], level + 2, out)
    else:
        out.append((level, "Base" if not level else "Generic", name, 0))
        for key, child in spec.items():
            nodes(key, child, level + 1, out)
    return out


def encode(spec, value):
    def pad(raw):
        return raw + b"\0" * (-len(raw) % 4)

    if isinstance(spec, TypeTreeNode):
        writer = EndianBinaryWriter(endian="<")
        write_typetree(value, spec, writer)
        return writer.bytes
    if spec is float:
        return struct.pack("<f", value)
    if spec is bytes:
        return struct.pack("<i", len(value)) + pad(value)
    if spec is str:
        raw = value.encode("utf-8", "surrogateescape")
        return struct.pack("<i", len(raw)) + pad(raw)
    if spec is int:
        return struct.pack("<i", value)
    if isinstance(spec, list):
        return struct.pack("<i", len(value)) + pad(b"".join(encode(spec[0], v) for v in value))
    return b"".join(encode(child, value[key]) for key, child in spec.items())


def type_blob(spec):
    strings, table = bytearray(), {}

    def offset(text):
        if text not in table:
            table[text] = len(strings)
            strings.extend(text.encode() + b"\0")
        return table[text]

    flat = nodes("Base", spec, 0, [])
    blob = b"".join(
        struct.pack("<hBBIIiiI", 1, level, 0, offset(kind), offset(name), -1, i, flag)
        for i, (level, kind, name, flag) in enumerate(flat)
    )
    return struct.pack("<ii", len(flat), len(strings)) + blob + bytes(strings)


def serialized(objects, typetree=True, externals=()):
    """objects: [(path_id, class_id, spec, value)] — sürüm 17 SerializedFile."""
    meta = b"2019.4.0f1\0" + struct.pack("<i?i", 19, typetree, len(objects))
    for _, class_id, spec, _ in objects:
        meta += struct.pack("<i?h", class_id, False, -1)
        meta += b"\x01" * (32 if class_id == 114 else 16)
        if typetree:
            meta += type_blob(spec)
    meta += struct.pack("<i", len(objects))
    data = b""
    for index, (path_id, _, spec, value) in enumerate(objects):
        raw = encode(spec, value)
        meta += b"\0" * (-(20 + len(meta)) % 4)
        meta += struct.pack("<qIIi", path_id, len(data), len(raw), index)
        data += raw + b"\0" * (-len(raw) % 8)
    meta += struct.pack("<ii", 0, len(externals))
    for external in externals:
        meta += b"\0" + b"\0" * 16 + struct.pack("<i", 0) + external.encode() + b"\0"
    meta += b"\0"
    start = 20 + len(meta)
    start += -start % 16
    head = struct.pack(">IIII", len(meta), start + len(data), 17, start) + b"\0\0\0\0"
    return head + meta + b"\0" * (start - 20 - len(meta)) + data


def bundle(files, compression=0):
    body = b"".join(files.values())
    packed = lz4.block.compress(body, store_size=False) if compression else body
    info = b"\0" * 16 + struct.pack(">iIIHi", 1, len(body), len(packed), compression, len(files))
    offset = 0
    for name, raw in files.items():
        info += struct.pack(">qqI", offset, len(raw), 4) + name.encode() + b"\0"
        offset += len(raw)
    head = b"UnityFS\0" + struct.pack(">I", 6) + b"5.x.x\x002019.4.0f1\0"
    size = len(head) + 20 + len(info) + len(packed)
    return head + struct.pack(">qIII", size, len(info), len(info), 0x40) + info + packed


TEXT = {"m_Name": str, "m_Script": str}
HEAD = {"m_Name": str}
I2 = {**HEAD, "mSource": {
    "mTerms": [{"Term": str, "TermType": int, "Languages": [str]}],
    "mLanguages": [{"Name": str, "Code": str}],
}}
TABLE = {**HEAD, "m_LocaleId": {"m_Code": str}, "m_TableData": [{"m_Id": int, "m_Localized": str}]}


def text_asset(path_id, script, name="ui"):
    return (path_id, 49, TEXT, {"m_Name": name, "m_Script": script})


def i2(path_id):
    term = lambda key, kind: {"Term": key, "TermType": kind, "Languages": ["Jouer", "Play " + key]}
    languages = [{"Name": "French", "Code": "fr"}, {"Name": "English", "Code": "en"}]
    source = {"mTerms": [term("a", 0), term("font", 1)], "mLanguages": languages}
    return (path_id, 114, I2, {"m_Name": "I2", "mSource": source})


def table(path_id, code):
    value = {"m_Name": "t", "m_LocaleId": {"m_Code": code}, "m_TableData": [{"m_Id": 7, "m_Localized": "Exit"}]}
    return (path_id, 114, TABLE, value)


def sample():
    other = (6, 114, {**HEAD, "title": str}, {"m_Name": "x", "title": "Do not touch"})
    return serialized([
        text_asset(1, '{"hello": "Hello {0}"}'),
        text_asset(2, "\udc80\x00\x01binary"),
        i2(3), table(4, "en-US"), table(5, "fr"), other,
    ])


def tid(path_id, script, text):
    """TextAsset birim kimliği: nesne + plain'in verdiği kimlik."""
    return f"{path_id}/" + next(u.id for u in plain.extract(script.encode(), "a.json") if u.text == text)


HELLO = tid(1, '{"hello": "Hello {0}"}', "Hello {0}")
EXPECTED = {HELLO: "Hello {0}", "3/0": "Play a", "4/7": "Exit"}


def units(data):
    return {u.id: u.text for u in unity.extract(data, "resources.assets")}


def test_extract_only_known_structures():
    assert units(sample()) == EXPECTED


def test_text_asset_formats_with_real_plain():
    csv = "key,en,de\r\nhi,Hello {name},Hallo\r\n"
    data = serialized([
        text_asset(1, csv, "strings.txt"),
        text_asset(2, "\ufeffmenu.start=Start Game\n", "menu"),
        text_asset(3, "id,x,y\n1,2,3\n", "table.txt"),  # İngilizce sütunu yok: dokunulmaz
        text_asset(4, "<a><s>New Game</s></a>", "x"),
    ])
    found = units(data)
    assert sorted(found.values()) == ["Hello {name}", "New Game", "Start Game"]
    out = unity.apply(data, "x", {k: TR + " " + v for k, v in found.items()})
    scripts = {o.path_id: o.parse_as_dict()["m_Script"] for o in UnityPy.load(out).file.objects.values()}
    assert scripts[1] == csv.replace("Hello {name}", TR + " Hello {name}")
    assert scripts[2] == f"\ufeffmenu.start={TR} Start Game\n"
    assert scripts[3] == "id,x,y\n1,2,3\n"
    assert f"<s>{TR} New Game</s>" in scripts[4]


def test_unchanged_is_identical():
    data = sample()
    assert unity.apply(data, "x", {}) == data
    assert unity.apply(data, "x", EXPECTED) == data
    assert unity.apply(data, "x", {"6/title": "no", "5/7": "no"}) == data


def test_apply_changes_only_requested():
    data = sample()
    out = unity.apply(data, "x", {key: TR for key in EXPECTED})
    assert units(out) == {key: TR for key in EXPECTED}

    def raw(blob):
        return {o.path_id: bytes(o.get_raw_data()) for o in UnityPy.load(blob).file.objects.values()}

    before, after = raw(data), raw(out)
    assert [k for k in before if before[k] != after[k]] == [1, 3, 4]
    trees = {o.path_id: o.parse_as_dict() for o in UnityPy.load(out).file.objects.values()}
    assert trees[3]["mSource"]["mTerms"][0]["Languages"] == ["Jouer", TR]


@pytest.mark.parametrize("compression", [0, 2])
def test_bundle_keeps_compression_and_prefixes_file_name(compression):
    data = bundle({"CAB-a": sample(), "CAB-b": serialized([table(1, "en")])}, compression)
    found = units(data)
    assert found["CAB-b/1/7"] == "Exit" and found["CAB-a/" + HELLO] == "Hello {0}"
    assert unity.apply(data, "x", {}) == data
    out = unity.apply(data, "x", {"CAB-b/1/7": TR})
    assert units(out) == {**found, "CAB-b/1/7": TR}
    main = UnityPy.load(out).file
    assert int(main._block_info_flags) & 0x3F == compression


def test_missing_typetree_is_skipped():
    data = serialized([text_asset(1, '{"a": "Hi"}'), i2(2)], typetree=False)
    assert units(data) == {tid(1, '{"a": "Hi"}', "Hi"): "Hi"}


def test_disk_functions(tmp_path):
    path = tmp_path / "resources.assets"
    path.write_bytes(sample())
    assert {u.id: u.text for u in unity.extract_path(path)} == EXPECTED
    assert unity.apply_path(path, {}) == path.read_bytes()
    assert units(unity.apply_path(path, {"4/7": TR}))["4/7"] == TR
    with pytest.raises(FormatError):
        unity.extract_path(tmp_path / "yok.assets")


@pytest.mark.parametrize("bad", [b"", b"not a unity file at all", b"UnityFS\0garbage"])
def test_bad_input(bad):
    with pytest.raises(FormatError):
        unity.extract(bad, "x.assets")


# --- typetree'siz yayın derlemesi ---
def release_game(root, classes=("LanguageSourceAsset", "PlayerStats")):
    """*_Data klasörü: MonoScript'ler ayrı dosyada, resources.assets typetree'siz."""
    data = root / "Game_Data"
    (data / "Managed").mkdir(parents=True)
    (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"not a real dll")

    script = lambda name: {
        "m_Name": name, "m_ExecutionOrder": 0, "a": 0, "b": 0, "c": 0, "d": 0,
        "m_ClassName": name, "m_Namespace": "I2.Loc", "m_AssemblyName": "Assembly-CSharp",
    }
    spec = {**{k: str for k in script("")}, **{k: int for k in ("m_ExecutionOrder", "a", "b", "c", "d")}}
    scripts = [(10 + i, 115, spec, script(name)) for i, name in enumerate(classes)]
    (data / "globalgamemanagers.assets").write_bytes(serialized(scripts, typetree=False))

    pptr = {"file": int, "lo": int, "hi": int}
    head = {"m_GameObject": pptr, "m_Enabled": int, "m_Script": pptr, "m_Name": str}
    full = {**head, "mSource": I2["mSource"]}
    objects = []
    for i, _ in enumerate(classes):
        value = {**i2(1)[3], "m_GameObject": {"file": 0, "lo": 0, "hi": 0}, "m_Enabled": 1,
                 "m_Script": {"file": 1, "lo": 10 + i, "hi": 0}}  # fmt: skip
        objects.append((i + 1, 114, full, value))
    path = data / "resources.assets"
    path.write_bytes(serialized(objects, typetree=False, externals=["globalgamemanagers.assets"]))
    return path, full


class FakeGenerator:
    """Gerçek TypeTreeGeneratorAPI yerine: bilinen sınıf için düzeni verir."""

    def __init__(self, spec):
        self.spec, self.asked = spec, []

    def get_nodes_up(self, assembly, fullname):
        self.asked.append(fullname)
        flat = nodes("Base", self.spec, 0, [])
        return TypeTreeNode.from_list(
            [TypeTreeNode(level, kind, name, -1, 1, m_MetaFlag=flag) for level, kind, name, flag in flat]
        )


def test_release_build_uses_generator(tmp_path, monkeypatch):
    path, spec = release_game(tmp_path)
    fake = FakeGenerator(spec)
    monkeypatch.setattr(unity, "_generator", lambda *args: fake)
    original = path.read_bytes()
    assert {u.id: u.text for u in unity.extract_path(path)} == {"1/0": "Play a"}
    assert set(fake.asked) == {"I2.Loc.LanguageSourceAsset"}  # ilgisiz sınıf için düzen istenmez
    assert unity.apply_path(path, {}) == original

    out = unity.apply_path(path, {"1/0": TR})
    path.write_bytes(out)
    assert [u.text for u in unity.extract_path(path)] == [TR]
    assert [u.text for u in unity.extract_path(path, original)] == ["Play a"]
    # yedekten yeniden yamalama: diskteki yamalı dosya değil source kullanılır
    assert unity.apply_path(path, {}, original) == original
    assert unity.apply_path(path, {"1/0": TR}, original) == out
    path.unlink()
    assert [u.text for u in unity.extract_path(path, original)] == ["Play a"]
    assert unity.apply_path(path, {"1/0": TR}, original) == out


def test_game_files_are_closed_right_away(tmp_path, monkeypatch):
    """Windows açık dosyanın üstüne yazdırmaz; kapanış çöp toplayıcıya bırakılamaz."""
    path, spec = release_game(tmp_path)
    broken = path.with_name("broken.assets")
    broken.write_bytes(path.read_bytes()[:60])
    monkeypatch.setattr(unity, "_generator", lambda *args: FakeGenerator(spec))
    opened, real = [], unity._Disk.open
    monkeypatch.setattr(unity._Disk, "open", lambda *a, **k: opened.append(real(*a, **k)) or opened[-1])
    gc.disable()
    try:
        original = path.read_bytes()
        assert unity.extract_path(path)
        out = unity.apply_path(path, {"1/0": TR})
        assert out != original and unity.apply_path(path, {"1/0": TR}, original) == out
        with pytest.raises(FormatError):
            unity.extract_path(broken)
        assert {os.path.basename(f.name) for f in opened} == {
            "resources.assets", "globalgamemanagers.assets", "broken.assets"}  # fmt: skip
        assert all(f.closed for f in opened)
        for file in (path, path.with_name("globalgamemanagers.assets"), broken):
            os.replace(file, file.with_suffix(".new"))  # Windows'ta açık dosyada hata verir
    finally:
        gc.enable()


def test_release_build_without_usable_dll_is_skipped(tmp_path):
    path, _ = release_game(tmp_path)
    assert unity.extract_path(path) == []
    assert unity.apply_path(path, {"1/0": TR}) == path.read_bytes()


def test_release_build_with_broken_il2cpp_is_skipped(tmp_path):
    path, _ = release_game(tmp_path)
    (tmp_path / "GameAssembly.dll").write_bytes(b"MZ broken")
    meta = tmp_path / "Game_Data" / "il2cpp_data" / "Metadata"
    meta.mkdir(parents=True)
    (meta / "global-metadata.dat").write_bytes(b"broken")
    assert unity.extract_path(path) == []


def test_script_is_read_once_per_class(tmp_path, monkeypatch):
    path, spec = release_game(tmp_path, ("PlayerStats", "LanguageSourceAsset"))
    monkeypatch.setattr(unity, "_generator", lambda *args: FakeGenerator(spec))
    seen = {}
    with unity._opened(None, str(path)) as (_env, _main, files):
        objects = list(files[0].objects.values())
        assert [unity._script(o, seen) for o in objects * 2] == [(False, None), (True, None)] * 2
    assert len(seen) == 2


OWN = {**HEAD, "Items": [{"Id": str, "Texts": [str]}], "Languages": [int], "fallback": int}
ENGLISH, FRENCH, GERMAN, SPANISH, RUSSIAN = 10, 14, 15, 34, 30


def own(rows, languages=(ENGLISH, GERMAN, FRENCH, SPANISH, RUSSIAN)):
    items = [{"Id": f"t{i}", "Texts": list(row)} for i, row in enumerate(rows)]
    value = {"m_Name": "db", "Items": items, "Languages": list(languages), "fallback": 10}
    return serialized([(1, 114, OWN, value)])


def raw_objects(data):
    return {o.path_id: bytes(o.get_raw_data()) for o in UnityPy.load(data).objects}


ROWS = [
    ("Where is the money?", "Wo ist das Geld?", "Où est l'argent ?", "¿Dónde está el dinero?", "Где деньги?"),
    ("Buck", "Buck", "Buck", "Buck", "Бак"),
    ("", "", "", "", ""),
    ("You are fired", "Du bist gefeuert", "Tu es viré", "Estás despedido", "Ты уволен"),
]


def test_own_language_table_changes_only_english():
    data = own(ROWS)
    found = units(data)
    assert {k: v for k, v in found.items() if v} == {"1/0": "Where is the money?", "1/3": "You are fired"}
    assert unity.apply(data, "x", {}) == data
    out = unity.apply(data, "x", {"1/3": TR})
    assert raw_objects(out) == raw_objects(own([*ROWS[:3], (TR, *ROWS[3][1:])]))


def test_own_language_table_column_follows_language_list():
    data = own([row[1::-1] for row in ROWS], (GERMAN, ENGLISH))
    assert units(data)["1/0"] == "Where is the money?"


@pytest.mark.parametrize("languages", [
    (GERMAN, ENGLISH, FRENCH, SPANISH, RUSSIAN),  # numaralar oyuna özel: İngilizce denen sütun Almanca
    (0, 1, 2, 3, 4), (ENGLISH, ENGLISH, FRENCH, SPANISH, RUSSIAN), (ENGLISH, GERMAN, FRENCH, SPANISH, 99),
    (ENGLISH,), (),
])  # fmt: skip
def test_own_language_table_is_left_alone_when_unsure(languages):
    assert units(own(ROWS, languages)) == {}


def test_own_table_filled_with_english_is_still_translated():
    data = own([("Where is the money?",) * 5, ("You are fired",) * 5])
    assert list(units(data).values()) == ["Where is the money?", "You are fired"]


def test_table_with_language_named_columns():
    spec = {**HEAD, "rows": [{"key": str, "English": str, "German": str}]}
    value = {"m_Name": "db", "rows": [{"key": "a", "English": "Exit", "German": "Ende"}]}
    data = serialized([(1, 114, spec, value)])
    assert units(data) == {"1/0": "Exit"}
    value["rows"][0]["English"] = TR
    out = unity.apply(data, "x", {"1/0": TR})
    assert raw_objects(out) == raw_objects(serialized([(1, 114, spec, value)]))
    plain_list = {**HEAD, "rows": [{"key": str, "text": str}]}
    value = {"m_Name": "db", "rows": [{"key": "a", "text": "Exit"}]}
    assert units(serialized([(1, 114, plain_list, value)])) == {}


def test_generated_layout_is_repaired():
    make = lambda *n: TypeTreeNode.from_list([TypeTreeNode(lv, t, nm, 0, 0, m_MetaFlag=0) for lv, t, nm in n])
    array = lambda lv, t: [(lv, "Array", "Array"), (lv + 1, "int", "size"), (lv + 1, t, "data")]
    node = unity._repaired(make(
        (0, "Db", "Base"), (1, "UInt8", "m_Enabled"),
        (1, "string", "Name"), *array(2, "char"),
        (1, "string", "Texts"), *array(2, "string"), *array(4, "char"),
        (1, "Row", "row"), (2, "UInt8", "m_Enabled"),
    ))  # fmt: skip
    enabled, name, texts, row = node.m_Children
    assert enabled.m_MetaFlag == 0x4000 and row.m_Children[0].m_MetaFlag == 0
    assert (name.m_Type, texts.m_Type) == ("string", "vector")
    raw = struct.pack("<B3xi4sii4sB", 1, 2, b"ab", 1, 1, b"c", 7)
    from UnityPy.helpers.TypeTreeHelper import read_typetree
    from UnityPy.streams import EndianBinaryReader
    tree = read_typetree(node, EndianBinaryReader(raw, endian="<"), byte_size=len(raw))
    assert (tree["Name"], tree["Texts"], tree["row"]) == ("ab", ["c"], {"m_Enabled": 7})


def test_translated_own_table_passes_the_check(tmp_path):
    path = tmp_path / "resources.assets"
    path.write_bytes(own([*ROWS, ("A cab", "Taxi", "Taxi", "Taxi", "Такси")]))
    tr = {"1/0": "Para nerede?", "1/3": "Kovuldun", "1/4": "Taxi"}  # İngilizce kelime kalmadı, biri ötekilerle aynı
    out = formats.build("resources.assets", path, path, tr)
    assert {u.id: u.text for u in unity.reread(path, out, set(tr))} == tr
    assert path.read_bytes() != out
