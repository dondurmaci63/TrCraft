"""Çeviri ne getirirse getirsin oyunun okuyabileceği dosya çıkmalı."""

import base64
import csv
import io
import json
import re
import struct
import textwrap
import time
import types
import xml.etree.ElementTree as ET

import pytest
from test_core import CASES
from test_renpy import make_sidecar
from test_unity import bundle, serialized, text_asset

from trcraft import engine, formats, protect
from trcraft.backup import Backup
from trcraft.corrections import Corrections
from trcraft.formats import addressables, plain, unity
from trcraft.model import FormatError


def put(name, src, new):
    """Dosyadaki her metnin yerine `new` yazar; metin ya da {özgün: yeni}."""
    data = src if isinstance(src, bytes) else src.encode()
    pick = (lambda t: new.get(t)) if isinstance(new, dict) else (lambda t: new)
    tr = {u.id: pick(u.text) for u in plain.extract(data, name) if pick(u.text) is not None}
    assert tr
    return plain.apply(data, name, tr)


def one(source, reply):
    return protect.translate_texts([source], lambda b: [reply] * len(b))[0]


# --- çevirmenin eklediği karakterler ---
@pytest.mark.parametrize("source,reply,want", [
    ("Open the Shop now", 'Şimdi "Dükkan"ı aç', "Şimdi 'Dükkan'ı aç"),  # APICO'yu kapatan hata
    ("Open “Shop” now", 'Şimdi "Dükkan" aç', "Şimdi “Dükkan” aç"),
    ('Say "yes" now', "Şimdi “evet” de", 'Şimdi "evet" de'),
    ("Beekeeper", "arı\u200bcı", "Arıcı"),
    ("Info", "i\u0307pucu", "İpucu"),
    ("info", "i\u0307pucu", "ipucu"),
    ("Wait here", "Bekle… – burada\u00a0kal; dur", "Bekle... - burada kal, dur"),
    ("Don’t go", "Don’t gitme", "Don’t gitme"),
])  # fmt: skip
def test_added_marks_become_harmless(source, reply, want):
    assert one(source, reply) == want


@pytest.mark.parametrize("reply", ["Dükkan {aç}", "Dükkan [aç]", "<b>Dükkan", "Dük|kan", "Dük\\kan", "Dükkan @ev", "#Dükkan", "a=b"])
def test_added_code_marks_are_refused(reply):
    assert not protect.is_safe("Open shop", reply)
    assert one("Open shop", reply) is None


@pytest.mark.parametrize("text", [
    "{count, plural, one {# apple} other {# apples}} left", "You have {n}|plural(one=coin,other=coins) now",
])  # fmt: skip
def test_plural_rules_are_one_mark(text):
    out = protect.translate_texts([text], lambda b: ["ğ " + t for t in b])[0]
    assert out is not None and protect.tokens(out) == protect.tokens(text) and len(protect.tokens(text)) < 3


def test_multiline_plural_stays_original():
    text = "{count, plural,\n one {# apple}\n other {# apples}\n}"
    assert protect.translate_texts([text], lambda b: ["ğ " + t for t in b])[0] in (None, text)


def test_manual_correction_is_cleaned(tmp_path):
    store = Corrections(tmp_path / "d.db", "Oyun")
    store.save("Open shop", 'Dükkanı "aç"')
    assert store.manual() == {"Open shop": "Dükkanı 'aç'"}
    with pytest.raises(ValueError, match="tutmayan karakter"):
        store.save("Open shop", "Dükkanı [aç")


# --- düz dosyalar ---
def test_csv_without_quotes_keeps_columns_for_simple_splitters():
    out = put("t.csv", "key,English\nk1,Hello there\nk2,Leave now\n", {"Hello there": "Selam, dost", "Leave now": "1,5 git"}).decode()
    assert [len(line.split(",")) for line in out.splitlines()] == [2, 2, 2]
    assert "Selam dost" in out and "1.5 git" in out


def test_csv_with_quotes_still_quotes():
    out = put("t.csv", 'key,English\nk1,"Hi, you"\nk2,Leave now\n', "Selam, dost").decode()
    assert [r[1] for r in csv.reader(io.StringIO(out))][1:] == ["Selam, dost"] * 2


def test_ascii_json_stays_ascii():
    out = put("en.json", r'{"a": "Caf\u00e9 is open", "b": "Go home"}', "Şığ 😀")
    assert out.isascii() and set(json.loads(out).values()) == {"Şığ 😀"}


def test_ink_only_story_lines():
    story = {"inkVersion": 20, "root": [["^Hello there.", "\n", "ev", "str", "^Go left", "/str", "/ev", {"*": "0.c-0", "flg": 4},
             "ev", {"VAR?": "mood"}, "str", "^happy one", "/str", "==", "/ev", "#", "^speaker: Bob", "/#", None], "done", None]}  # fmt: skip
    data = json.dumps(story).encode()
    assert [u.text for u in plain.extract(data, "story.json")] == ["Hello there.", "Go left"]
    assert json.loads(put("story.json", data, "Selam"))["root"][0][0] == "^Selam"


@pytest.mark.parametrize("name,src", [
    ("hero.json", '{"bones": [{"name": "Left Arm"}], "slots": [{"name": "Big Sword"}]}'),
    ("map.xml", '<map version="1"><layer name="Ground floor"/></map>'),
])  # fmt: skip
def test_game_data_is_not_text(name, src):
    with pytest.raises(FormatError):
        plain.extract(src.encode(), name)


def test_properties_for_java():
    out = put("a.properties", "a=Hello {0} there\nb=Go home\n", {"Hello {0} there": "Ali'ye {0} ğ", "Go home": "Eve'ye ğ"}).decode()
    assert out == "a=Ali''ye {0} \\u011f\nb=Eve'ye \\u011f\n"


def test_properties_continued_value_is_left_alone():
    data = b"a=Hello my \\\n  friend=yes\nb=Go home\n"
    assert [u.text for u in plain.extract(data, "a.properties")] == ["Go home"]


NASTY = "'\"\\ \n ,;=<>&{}% --> ]]> # : ğİ"


@pytest.mark.parametrize("src", [
    '<?xml version="1.0"?><r><s a="1">Go home</s><s label="Big one"/><t><![CDATA[Some words]]></t></r>',
    '<?xml version="1.0" encoding="ISO-8859-1"?><r><s label="Big one">Go home</s></r>',
])  # fmt: skip
def test_xml_stays_valid(src):
    out = put("x.xml", src, NASTY)
    root = ET.fromstring(out)
    assert any("ğİ" in (e.text or "") for e in root.iter())
    assert ("ISO" not in src) or out.isascii()


def test_xml_doctype_is_not_text():
    src = '<?xml version="1.0"?>\n<!DOCTYPE r [\n<!ENTITY game "My Game">\n]>\n<r><s>Welcome to &game; now</s></r>'
    assert [u.text for u in plain.extract(src.encode(), "x.xml")] == ["Welcome to &game; now"]
    out = put("x.xml", src, "&game; oyununa hoş geldin")
    assert ET.fromstring(out).find("s").text == "My Game oyununa hoş geldin"


def test_yaml_multiline_values_are_left_alone():
    src = 'a: |\n  Some long text\n  key: Not a key\nb: Hello friend\nc: Some words that\n  go on here\nd: "Quoted words\n  go on"\ne: Learn C# code\nf: Last words # note\n'
    assert [u.text for u in plain.extract(src.encode(), "y.yaml")] == ["Hello friend", "Learn C# code", "Last words"]
    out = put("y.yaml", src, "Yeni: 'söz' # \"x\"").decode()
    assert "  key: Not a key\n" in out and "  go on here\n" in out and "# note" in out


def test_legacy_encoding_never_writes_question_marks():
    out = put("a.ini", b"k=Caf\xe9 is open\n\x81", "Tokyō ğ")
    assert out == b"k=Tokyo \xf0\n\x81"


def test_japanese_file_keeps_its_encoding():
    src = "k=こんにちは、げんき\n".encode("cp932")
    assert put("a.ini", src, "Merhaba ş") == "k=Merhaba s\n".encode("cp932")


# --- motorlar ---
def test_unity_text_asset_with_many_texts(tmp_path):
    data = serialized([text_asset(1, "a=Hello there\nb=Start the game\nc=Quit the game\n")])
    path = tmp_path / "resources.assets"
    path.write_bytes(data)
    tr = {u.id: "Çok daha uzun " + u.text for u in unity.extract(data, "resources.assets")}
    out = formats.build("resources.assets", path, path, tr)
    assert [u.text for u in unity.extract(out, "resources.assets")] == list(tr.values())


def test_build_refuses_file_that_reads_back_wrong(tmp_path, monkeypatch):
    path = tmp_path / "en.json"
    path.write_text('{"a": "Go home", "b": "Stay here"}')
    monkeypatch.setattr(plain, "apply", lambda *_a: b'{"a": "Stay here", "b": "Eve git"}')
    uid = plain.extract(path.read_bytes(), "en.json")[0].id
    with pytest.raises(FormatError):
        formats.build("en.json", path, path, {uid: "Eve git"})


def test_renpy_sidecar_on_strict_config(tmp_path):
    """Ren'Py tanımadığı ayarı okutmaz da yazdırmaz da; eski sürümlerde replace_text yoktur."""

    class Config:
        def __init__(self):
            self.__dict__.update(basedir=str(tmp_path), say_menu_text_filter=None)

        def __setattr__(self, name, value):
            assert name in self.__dict__, name
            self.__dict__[name] = value

    config = Config()
    store = {"config": config, "renpy": types.SimpleNamespace(get_filename_line=lambda: ("x", 1))}
    for name, word, new in (("a.rpy", "Start", "Başla"), ("b.rpy", "Leave", "Çık")):
        content = make_sidecar(tmp_path, name, f'label {name[0]}:\n    "{word}"\n'.encode(), {word: new}).decode()
        exec(textwrap.dedent(content.split("init 999 python:\n")[1]), store)
    assert [config.say_menu_text_filter(t) for t in ("Start", "Leave", "Other")] == ["Başla", "Çık", "Other"]


# --- Unity Addressables ---
AA = "Game_Data/StreamingAssets/aa"
RELS = [f"{AA}/StandaloneWindows64/localization-{x}.bundle" for x in "ab"]


def json_catalog(crcs):
    raw = b""
    for crc in crcs:
        body = json.dumps({"m_Hash": "ab", "m_Crc": crc, "m_BundleSize": 9}, separators=(",", ":")).encode("utf-16-le")
        raw += b"\x07\x01A\x01B" + struct.pack("<i", len(body)) + body
    return json.dumps({"m_LocatorId": "x", "m_ExtraDataString": base64.b64encode(raw).decode()}).encode()


def bin_catalog(sizes):
    return bytes(64) + b"".join(struct.pack("<5I", 8, 0x40000010, 987654321, size, 20) for size in sizes) + bytes(16)


class Turkish:
    def translate(self, texts, progress=None, cancel=None):
        return ["Ğ" + t for t in texts]


def aa_game(tmp_path, catalog, name):
    root = tmp_path / "Game"
    (root / RELS[0]).parent.mkdir(parents=True)
    for i, rel in enumerate(RELS):
        body = "a=Hello there\nb=Start the game\n" + "c=Quit the game now\n" * i
        (root / rel).write_bytes(bundle({"CAB-1": serialized([text_asset(1, body)])}))
    sizes = [(root / rel).stat().st_size for rel in RELS]
    assert len(set(sizes)) == 2
    (root / AA / name).write_bytes(catalog(sizes))
    return root


def snap(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name,make", [("catalog.json", lambda s: json_catalog([123456, 7])), ("catalog.bin", bin_catalog)])
def test_addressables_check_is_switched_off_and_restored(tmp_path, name, make):
    root = aa_game(tmp_path, make, name)
    before = snap(root)
    backup = Backup(tmp_path / "yedek", root)
    for rels in (RELS[:1], RELS):  # ikinci turda catalog zaten yamalı
        result = engine.patch(backup, rels, Turkish())
        assert result.files == rels and not result.skipped
        now = snap(root)[f"{AA}/{name}"]
        assert len(now) == len(before[f"{AA}/{name}"])
        if name.endswith("json"):
            raw = base64.b64decode(json.loads(now)["m_ExtraDataString"])
            found = re.findall(r'"m_Crc":(\d+) *,', raw.decode("utf-16-le", "ignore"))
            assert not found or set(found) == {"0"}
            assert b"1\x002\x003\x00" not in raw
        else:
            assert now.count(struct.pack("<I", 987654321)) == 2 - len(rels)
    assert not backup.restore().failed and snap(root) == before


def test_addressables_unknown_catalog_leaves_the_game_alone(tmp_path):
    root = aa_game(tmp_path, lambda s: b"\1" * 200, "catalog.bin")
    before = snap(root)
    result = engine.patch(Backup(tmp_path / "yedek", root), RELS, Turkish())
    assert set(result.skipped) == set(RELS) and "denetliyor" in result.skipped[RELS[0]] and snap(root) == before


def test_addressables_rolls_back_with_the_bundle(tmp_path, monkeypatch):
    root = aa_game(tmp_path, bin_catalog, "catalog.bin")
    backup = Backup(tmp_path / "yedek", root)
    engine.patch(backup, RELS[:1], Turkish())
    before, real = snap(root), Backup.write

    def write(self, rel, original, patched, font=""):
        if rel == RELS[1]:
            raise OSError("disk")
        real(self, rel, original, patched, font)

    monkeypatch.setattr(Backup, "write", write)
    with pytest.raises(OSError):
        engine.patch(backup, RELS[1:], Turkish())
    assert snap(root) == before


def test_bundles_outside_addressables_need_no_catalog(tmp_path):
    assert addressables.catalog_of("Game_Data/StreamingAssets/text.bundle", tmp_path) is None
    assert addressables.catalog_of("Game_Data/resources.assets", tmp_path) is None


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("extra", ['"', "'", "”", ";", ",", ", 'a", "\t", "\n", "\u2028", "…", "%", "&", "<", "]]>", "-->", "\\", ": ", " #", "=", "\0", "\ud83d\ude00".encode("utf-16", "surrogatepass").decode("utf-16")])
def test_any_reply_builds_a_readable_file(name, extra, tmp_path):
    """Bozuk çeviri ya düzeltilir ya özgün bırakılır; dosya hiçbir durumda atlanmaz."""
    path = tmp_path / name
    path.write_bytes(CASES[name][0].encode())
    texts = {u.id: u.text for u in plain.extract(path.read_bytes(), name) if plain.looks_translatable(u.text)}
    for reply in (lambda t: extra + "Ğ " + t, lambda t: t + " ığ" + extra, lambda t: t.replace(" ", f" {extra} ", 1)):
        done = protect.translate_texts(list(texts.values()), lambda b, reply=reply: [reply(t) for t in b])
        tr = {k: t for k, t in zip(texts, done) if t is not None}
        if tr:
            formats.build(name, path, path, tr)


@pytest.mark.parametrize("src,want", [
    ("---\nen:\n  a: Hello world\n  b: Other text\n", ["Hello world", "Other text"]),
    ("%YAML 1.1\n--- !u!114 &1\nBase:\n  text: Hello world\n", ["Hello world"]),
    ("en:\n  list:\n  - First item\n  - Second item\n  z: Last words\n", ["First item", "Second item", "Last words"]),
    ("en: &base\n  a: Hello world\n", ["Hello world"]),
])  # fmt: skip
def test_yaml_ordinary_values_are_all_found(src, want):
    assert [u.text for u in plain.extract(src.encode(), "en.yml")] == want


def test_menu_words_do_not_look_like_game_data():
    src = b'{"title": "Main menu", "slots": "Save slots", "bones": "Collect the bones"}'
    assert len(plain.extract(src, "en.json")) == 3


def test_percent_range():
    assert one("Deals 10-20% damage", "%10-20 hasar verir") == "%10-20 hasar verir"


def test_big_properties_file_is_quick():
    data = b"".join(b"key.%d=Some words here\n" % i for i in range(60_000))
    start = time.perf_counter()
    plain.extract(data, "a.properties")
    assert time.perf_counter() - start < 5


def test_shared_catalog_rolls_back_to_original_on_first_patch(tmp_path, monkeypatch):
    root = aa_game(tmp_path, bin_catalog, "catalog.bin")
    real = Backup.write
    before = snap(root)

    def write(self, rel, original, patched, font=""):
        if rel == RELS[1]:
            raise OSError("disk")
        real(self, rel, original, patched, font)

    monkeypatch.setattr(Backup, "write", write)
    backup = Backup(tmp_path / "yedek", root)
    with pytest.raises(OSError):
        engine.patch(backup, [RELS[0], RELS[1]], Turkish())
    assert snap(root) == before and not backup.files
