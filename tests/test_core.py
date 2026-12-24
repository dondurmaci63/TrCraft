import json
import re
from pathlib import Path

import pytest

from trcraft import engine, formats, protect, scan, translate
from trcraft.backup import Backup
from trcraft.formats import plain
from trcraft.model import FormatError, Unit

TR = "Çağrı ğüşiöç İIı"


def fake_batch(texts):
    return [f"{TR} {t}" for t in texts]


def translate_all(data: bytes, name: str) -> tuple[bytes, list[str]]:
    units = [u for u in plain.extract(data, name) if plain.looks_translatable(u.text)]
    return plain.apply(data, name, {u.id: "Ğ" + u.text for u in units}), [u.text for u in units]


CASES = {
    "en.json": ('{"id": "x_1", "a": {"text": "Hello \\"you\\"", "n": 3}, "list": ["Go now", "img/a.png"]}', ['Hello "you"', "Go now"]),
    "multi.json": ('{"play": {"en": "Play", "de": "Spielen"}, "q": {"en": "Quit", "de": "Ende"}}', ["Play", "Quit"]),
    "t.csv": ('key,English,German\r\nk1,"Hi, you",Hallo\r\nk2,Leave,Weg\r\n', ["Hi, you", "Leave"]),
    "t.tsv": ("k1\tNew Game\nk2\tLoad Game\n", ["New Game", "Load Game"]),
    "g.po": ('msgid ""\nmsgstr "Lang: en\\n"\n\nmsgid "Open"\nmsgstr ""\n\nmsgid "Shut"\nmsgstr ""\n"Close "\n"it"\n', ["Open", "Close it"]),
    "s.srt": ("1\n00:00:01,000 --> 00:00:02,000\nHello there\nfriend\n\n2\n00:00:03,000 --> 00:00:04,000\nBye now\n", ["Hello there\nfriend", "Bye now"]),
    "l.lang": ("# note\nitem.stone=Stone\nitem.dirt = Dirt block\n", ["Stone", "Dirt block"]),
    "a.strings": ('/* c */\n"k" = "Play now";\n', ["Play now"]),
    "x.xml": ('<?xml version="1.0"?><r><!-- no --><s name="a">Fish &amp; chips</s><s label="Big one"/></r>', ["Fish & chips", "Big one"]),
    "p_l_english.yml": ('l_english:\n greet:0 "Hello $NAME$ §Yyou§!"\n k2: "Good day"\n', ["Hello $NAME$ §Yyou§!", "Good day"]),
    "y.yaml": ("a: Hello friend\nb: 'It''s me'\nn: 12\nid: Some thing\n", ["Hello friend", "It's me"]),
    "valve_english.txt": ('"lang"\n{\n"Tokens"\n{\n"K_A"  "Play game"\n"K_B"\t"Quit \\"it\\""\n}\n}\n', ["Play game", 'Quit \\"it\\"']),
}


@pytest.mark.parametrize("name", CASES)
def test_plain_formats(name):
    src, expected = CASES[name]
    data = src.encode()
    assert plain.apply(data, name, {}) == data
    out, texts = translate_all(data, name)
    assert texts == expected
    again = [u.text for u in plain.extract(out, name) if plain.looks_translatable(u.text)]
    assert again == ["Ğ" + t for t in texts]


def test_json_output_is_valid_and_quotes_survive():
    data = b'{"a": "Say it now"}'
    uid = plain.extract(data, "a.json")[0].id
    out = plain.apply(data, "a.json", {uid: 'O "dedi"\nve \\ gitti'})
    assert json.loads(out)["a"] == 'O "dedi"\nve \\ gitti'


@pytest.mark.parametrize("name,src", [("a.lang", 'k="Say it"\n'), ("b.yml", 'k: "Say it"\n')])
def test_new_quotes_are_escaped(name, src):
    data = src.encode()
    uid = plain.extract(data, name)[0].id
    out = plain.apply(data, name, {uid: 'O "dedi" ki'}).decode()
    assert '\\"dedi\\"' in out
    assert len(plain.extract(out.encode(), name)) == 1


def test_encodings():
    for enc, bom in (("utf-16-le", b"\xff\xfe"), ("utf-8", b"\xef\xbb\xbf")):
        data = bom + "k=Hello you\r\n".encode(enc)
        out, _ = translate_all(data, "a.ini")
        assert out == bom + "k=ĞHello you\r\n".encode(enc)
    legacy = b"k=Caf\xe9 is open\n\x81"
    out, _ = translate_all(legacy, "a.ini")
    assert out == b"k=\xd0Caf\xe9 is open\n\x81"


def test_rpgmaker_only_visible_text():
    page = {"list": [
        {"code": 401, "parameters": ["Hello \\N[1]!"]},
        {"code": 355, "parameters": ["$gameVariables.setValue(1, 2)"]},
        {"code": 102, "parameters": [["Yes please", "No thanks"], 0]},
        {"code": 122, "parameters": ["Dont touch"]},
    ]}  # fmt: skip
    data = json.dumps({"tilesetId": 1, "displayName": "Old Town", "events": [None, {"name": "EV 1", "pages": [page]}]}).encode()
    assert [u.text for u in plain.extract(data, "data/Map001.json")] == ["Old Town", "Hello \\N[1]!", "Yes please", "No thanks"]


@pytest.mark.parametrize("text,ok", [
    ("Continue", True), ("New Game", True), ("yes", True), ("50% damage", True), ("こんにちは", True),
    ("ui/menu/start", False), ("btn_start", False), ("startButton", False), ("a.png", False), ("#ff00aa", False),
    ("123", False), ("{0}", False), ("true", False), ("https://x.com/a", False), ("%s", False), ("level2", False),
])  # fmt: skip
def test_looks_translatable(text, ok):
    assert plain.looks_translatable(text) is ok


PLACEHOLDERS = [
    "Hello %s, you have %d coins", "<b>Hi</b> {0}\\nNext line", "Deal 50% damage to [name]",
    "\\C[2]Sword\\C[0] costs \\V[1]", "§YGold§! $VAR$ now", "Line one\nLine two\r\n", "  spaced {player}  ",
    "%1$s hit %2$s for 100%%", "&nbsp;Press ${key} please", "{b}Bold{/b} text", "Go to\\! the \\{shop\\}",
]  # fmt: skip


@pytest.mark.parametrize("text", PLACEHOLDERS)
def test_placeholders_survive_any_translator(text):
    def drops(texts):
        return [re.sub(r"\{\d+\}", "", t) + " ğ" for t in texts]

    def reverses(texts):
        return [" ".join(reversed(t.split())) for t in texts]

    for batch in (fake_batch, drops, reverses):
        out = protect.translate_texts([text], batch)[0]
        assert out is not None and protect.is_safe(text, out), (batch.__name__, out)


def test_button_icons_survive_a_careless_translator():
    text = "Drag the ◍ with ◆ or use the ◀ or ▶ keys!"
    out = protect.translate_texts([text], lambda b: [re.sub(r"[^\w\s{}!]", "", t) for t in b])[0]
    assert re.findall(r"[◍◆◀▶]", out) == list("◍◆◀▶")


def test_percent_word_is_not_placeholder():
    assert protect.tokens("50% damage") == []
    assert protect.tokens("100%% sure %d") == ["%%", "%d"]


# --- uçtan uca ---


class FakeTranslator:
    def __init__(self, prefix="Ş"):
        self.prefix = prefix

    def translate(self, texts, progress=None, cancel=None):
        return protect.translate_texts(texts, lambda b: [self.prefix + t for t in b])


@pytest.fixture
def game(tmp_path):
    root = tmp_path / "Oyun Ğ"
    files = {
        "lang/en.json": '{"a":"New Game","b":"Load {0} now","c":"Quit"}',
        "lang/de.json": '{"a":"Neues Spiel","b":"Lade {0}","c":"Ende"}',
        "config/settings.json": '{"a":"Some words here","b":"More words here","c":"And more"}',
        "misc.json": '{"a":"Some words here","b":"More words here","c":"And more"}',
        "data/text_english.txt": "a=Hello there\nb=Good bye\nc=Thank you\n",
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode())
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_scan_picks_locale_folder_not_game_data(tmp_path, monkeypatch):
    """APICO düzeni: metinler locale/ içinde, json/ onlara $ad ile bağlanan oyun verisi."""
    head = "KEY,NOTES,LINE_EN,LINE_XX,LINE_FR,LINE_IT,LINE_BP\n"
    rows = "".join(f"$k_{i},,Honey jar {w},XX,Pot {w},Vaso {w},Pote {w}\n" for i, w in enumerate(("one", "two", "three", "four")))
    quests = [{"id": n, "title": f"$q_{n}", "text": f"$t_{n}", "unlock": ["Next Steps"]} for n in "abcd"]
    files = {
        "locale/L_DICTIONARY.csv": head + rows,
        "locale/L_ERRORS.csv": ",,,,LINE_FR,LINE_IT,LINE_BP\n" + rows,
        "locale/L_ODD.csv": head.replace("LINE_EN", "LINE_EN - DONT CHANGE HERE") + rows,
        "json/quests.json": json.dumps(quests),
        "json/bees.json": '{"a":["forest","coral","murky"]}',
        "data.win": "",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text or "x")
    real = scan.formats.extract
    code = [Unit(str(i), f"Loading part {i}") for i in range(5)]
    monkeypatch.setattr(scan.formats, "extract", lambda name, *a: code if name == "data.win" else real(name, *a))
    found = {f.rel: (f.count, f.sure) for f in scan.find_text_files(tmp_path).files}
    assert found == {
        "locale/L_DICTIONARY.csv": (4, True),
        "locale/L_ERRORS.csv": (4, True),
        "locale/L_ODD.csv": (4, True),
        "json/quests.json": (4, False),
        "json/bees.json": (3, False),
        "data.win": (5, False),
    }
    for rel in files:  # ayrı dil dosyası yoksa metin data.win içindedir
        if rel.startswith("locale/"):
            (tmp_path / rel).unlink()
    assert {f.rel for f in scan.find_text_files(tmp_path).files if f.sure} == {"data.win"}


def test_csv_without_english_column_is_left_alone():
    for text in ("k,LINE_FR,LINE_IT\nNew Game,Jeu,Gioco\n", "k,note,LINE_FR,LINE_IT\na,Some hint,Jeu,Gioco\nb,,Va,Vai\nc,,Oui,Si\n"):
        with pytest.raises(FormatError):
            plain.extract(text.encode(), "t.csv")


def test_embedded_json_is_not_text():
    assert not plain.looks_translatable('{ "item": "sign", "recipe": [{ "item": "planks1", "amount": 2 }] }')
    assert plain.looks_translatable("{name} gave you [b]honey[/b]")


def test_scan_picks_english_only(game):
    found = {f.rel: f.sure for f in scan.find_text_files(game).files}
    assert found == {"lang/en.json": True, "data/text_english.txt": True, "misc.json": False}


def test_patch_and_restore_roundtrip(game, tmp_path):
    before = snapshot(game)
    b = Backup(tmp_path / "yedek", game)
    r = engine.patch(b, ["lang/en.json", "data/text_english.txt"], FakeTranslator())
    assert len(r.files) == 2 and r.texts == 6 and not r.skipped
    assert json.loads((game / "lang/en.json").read_text("utf-8"))["b"] == "ŞLoad {0} now"
    # Yeniden açılınca kayıt durur; ikinci yama özgün metinden yapılır, yamalıdan değil.
    b = Backup(tmp_path / "yedek", game)
    assert b.is_patched
    engine.patch(b, ["lang/en.json"], FakeTranslator("Ç"), simple_letters=True)
    assert json.loads((game / "lang/en.json").read_text("utf-8"))["a"] == "ÇNew Game"
    res = b.restore()
    assert not res.failed and not res.updated
    assert snapshot(game) == before and not b.is_patched


def test_updated_game_is_not_overwritten(game, tmp_path):
    b = Backup(tmp_path / "yedek", game)
    engine.patch(b, ["lang/en.json"], FakeTranslator())
    (game / "lang/en.json").write_text('{"a":"Brand New Game"}')
    assert b.restore().updated == ["lang/en.json"]
    assert "Brand" in (game / "lang/en.json").read_text()


@pytest.mark.parametrize("already", [False, True])
def test_failure_midway_rolls_back(game, tmp_path, monkeypatch, already):
    b = Backup(tmp_path / "yedek", game)
    if already:
        engine.patch(b, ["lang/en.json"], FakeTranslator("Ü"))
    before, files = snapshot(game), json.dumps(b.files)
    real = Backup.write

    def write(self, rel, *a):
        if rel.startswith("data"):
            raise PermissionError("kilitli")
        real(self, rel, *a)

    monkeypatch.setattr(Backup, "write", write)
    with pytest.raises(PermissionError):
        engine.patch(b, ["lang/en.json", "data/text_english.txt"], FakeTranslator("Ö"))
    assert snapshot(game) == before and json.dumps(b.files) == files


def test_added_file_is_removed_on_restore(game, tmp_path):
    (game / "game").mkdir()
    before = snapshot(game)
    b = Backup(tmp_path / "yedek", game)
    b.add("game/zz_trcraft_x.rpy", b"1")
    (game / "game/zz_trcraft_x.rpyc").write_bytes(b"2")
    b.restore()
    assert snapshot(game) == before


def test_power_cut_while_repatching_is_still_restorable(game, tmp_path, monkeypatch):
    before = snapshot(game)
    b = Backup(tmp_path / "yedek", game)
    engine.patch(b, ["lang/en.json"], FakeTranslator("Ü"))
    old = (game / "lang/en.json").read_bytes()
    engine.patch(b, ["lang/en.json"], FakeTranslator("Ö"))
    (game / "lang/en.json").write_bytes(old)  # kayıt yazıldı, dosya yazılamadan elektrik gitti
    b = Backup(tmp_path / "yedek", game)
    assert b.original_path("lang/en.json").read_bytes() == before["lang/en.json"]
    b.restore()
    assert snapshot(game) == before


def test_path_outside_game_is_refused(game, tmp_path):
    with pytest.raises(Exception, match="dışında"):
        Backup(tmp_path / "y", game).target("../x")


def test_locked_game_twice_still_restores(tmp_path, monkeypatch):
    from trcraft import backup as B

    game = tmp_path / "oyun"
    game.mkdir()
    file = game / "en.json"
    file.write_bytes(b"ozgun")
    Backup(tmp_path / "y", game).write("en.json", b"ozgun", b"P1")
    real = B._write_atomic

    def locked(path, data):
        if path == file.resolve():
            raise PermissionError
        real(path, data)

    monkeypatch.setattr(B, "_write_atomic", locked)
    for _ in range(2):
        with pytest.raises(PermissionError):
            Backup(tmp_path / "y", game).write("en.json", b"ozgun", b"P2")
    monkeypatch.setattr(B, "_write_atomic", real)
    assert Backup(tmp_path / "y", game).restore().restored == ["en.json"] and file.read_bytes() == b"ozgun"


def test_cancel_does_not_wait_for_a_stuck_request(tmp_path, monkeypatch):
    import threading
    import time

    release, cancel = threading.Event(), threading.Event()
    monkeypatch.setattr(translate, "_google", lambda texts, s: (release.wait(20), texts)[1])
    threading.Timer(0.2, cancel.set).start()
    start = time.monotonic()
    with pytest.raises(translate.Cancelled):
        translate.Translator(tmp_path / "c.db").translate(["One day"], cancel=cancel)
    assert time.monotonic() - start < 5
    release.set()


# --- servisler ---


def test_google_batch_and_cache(tmp_path, monkeypatch):
    calls = []

    def post(url, data, headers, waits=()):
        from urllib.parse import parse_qs

        q = parse_qs(data.decode())["q"][0]
        calls.append(q)
        return json.dumps([[["T" + ln + ("\n" if i < q.count("\n") else ""), ln] for i, ln in enumerate(q.split("\n"))]]).encode()

    monkeypatch.setattr(translate, "_post", post)
    t = translate.Translator(tmp_path / "c.db")
    assert t.translate(["One day", "Two {0} days"]) == ["TOne day", "TTwo {0} days"]
    assert t.translate(["One day"]) == ["TOne day"] and len(calls) == 1


def _deepl(tmp_path, key="k:fx"):
    return translate.Translator(tmp_path / "c.db", "deepl", key=key, game="Oyun")


def test_deepl_request_and_markers(tmp_path, monkeypatch):
    def post(url, data, headers, waits=()):
        body = json.loads(data)
        assert url == "https://api-free.deepl.com/v2/translate" and headers["Authorization"] == "DeepL-Auth-Key k:fx"
        assert body["target_lang"] == "TR" and body["source_lang"] == "EN" and len(body["text"]) <= 50
        return json.dumps({"translations": [{"text": "Ş" + t} for t in body["text"]]}).encode()

    monkeypatch.setattr(translate, "_post", post)
    t = _deepl(tmp_path)
    many = [f"Text number {'a' * i}" for i in range(1, 121)]
    assert t.translate(many) == ["Ş" + m for m in many]
    assert t._deepl(["{0} & <b> &amp; {1}"]) == ["Ş{0} & <b> &amp; {1}"]
    assert translate._from_xml('<x id="0"></x> a') == "{0} a"


def test_deepl_tries_other_host_then_reports_bad_key(tmp_path, monkeypatch):
    seen = []

    def post(url, data, headers, waits=()):
        seen.append(url)
        if "api-free" in url and len(seen) < 5:
            return json.dumps({"translations": [{"text": "Bir"} for _ in json.loads(data)["text"]]}).encode()
        raise translate._HTTPFailure(403)

    monkeypatch.setattr(translate, "_post", post)
    t = _deepl(tmp_path, "pro")
    assert t.translate(["One day"]) == ["Bir"] and t.translate(["Two days"]) == ["Bir"]
    assert [("free" in u) for u in seen] == [False, True, True]
    seen += ["", ""]
    with pytest.raises(translate.TranslateError, match="anahtar"):
        t.translate(["Three days"])


def test_deepl_quota_falls_back_to_google(tmp_path, monkeypatch):
    def post(url, data, headers, waits=()):
        raise translate._HTTPFailure(456)

    monkeypatch.setattr(translate, "_post", post)
    monkeypatch.setattr(translate, "_google", lambda texts, s: ["G" + t for t in texts])
    t = _deepl(tmp_path)
    assert t.translate(["One day"]) == ["GOne day"] and t.translate(["Two days"]) == ["GTwo days"]
    assert len(t.notes) == 1


def test_deepl_splits_too_large_request(tmp_path, monkeypatch):
    def post(url, data, headers, waits=()):
        texts = json.loads(data)["text"]
        if len(texts) > 1:
            raise translate._HTTPFailure(413)
        return json.dumps({"translations": [{"text": "T" + texts[0]}]}).encode()

    monkeypatch.setattr(translate, "_post", post)
    assert _deepl(tmp_path).translate(["One day", "Two days", "Six days"]) == ["TOne day", "TTwo days", "TSix days"]


def test_deepl_needs_usable_key(tmp_path):
    for key in ("", "şifre"):
        with pytest.raises(translate.TranslateError):
            _deepl(tmp_path, key)


def test_finished_chunks_are_kept_when_another_fails(tmp_path, monkeypatch):
    """DeepL karakteri harcanmış çeviri, başka parça hata verse de önbelleğe girer."""
    import time

    asked, broken = [], [True]

    def post(url, data, headers, waits=()):
        texts = json.loads(data)["text"]
        if broken[0] and "Line a" in texts:
            time.sleep(0.1)
            raise translate._HTTPFailure(500)
        time.sleep(0.3)  # hata geldiğinde bu istek hâlâ yolda
        asked.extend(texts)
        return json.dumps({"translations": [{"text": "T" + t} for t in texts]}).encode()

    monkeypatch.setattr(translate, "_post", post)
    many = [f"Line {'a' * i}" for i in range(1, 101)]
    first = _deepl(tmp_path)
    with pytest.raises(translate.TranslateError):
        first.translate(many)
    first.close()
    assert asked == many[50:]
    broken[0] = False
    assert _deepl(tmp_path).translate(many) == ["T" + m for m in many]
    assert sorted(asked) == sorted(many)  # hiçbiri iki kez istenmedi


def test_late_answer_after_close_is_ignored(tmp_path):
    t = translate.Translator(tmp_path / "c.db")
    t.close()
    t._remember("google", ["a"], ["b"])


def test_patch_reuses_scan_but_notices_changed_file(tmp_path, monkeypatch):
    from trcraft import formats

    file = tmp_path / "en.json"
    file.write_text('{"a": "One day"}')
    reads, real = [], formats._extract
    monkeypatch.setattr(formats, "_extract", lambda *a: reads.append(a) or real(*a))
    formats.forget()
    for _ in range(2):
        assert [u.text for u in formats.extract("en.json", file, file)] == ["One day"]
    assert len(reads) == 1
    file.write_text('{"a": "Two long days"}')
    assert [u.text for u in formats.extract("en.json", file, file)] == ["Two long days"]


def test_percent_may_move_before_the_number():
    assert protect.is_safe("90% of my hard drive", "Diskimin %90'ı")
    assert protect.is_safe("100% complete", "%100 tamamlandı")
    assert not protect.is_safe("90% of %1", "%90 dolu")
    assert not protect.is_safe("%1 is 5% off", "5% indirim")
    assert not protect.is_safe("5% off", "%50 indirim")


# --- Google takılınca DeepL ---


def _blocked_google(monkeypatch, deepl, error=None):
    """Google ilk parçadan sonra takılır. deepl: metin listesi alır ya da hata kodu yükseltir."""
    sent = {"google": [], "deepl": []}

    def google(texts, source):
        sent["google"].append(texts)
        raise error or translate._HTTPFailure(429)

    def post(url, data, headers, waits=()):
        texts = json.loads(data)["text"]
        sent["deepl"].append(texts)
        return json.dumps({"translations": [{"text": t} for t in deepl(texts)]}).encode()

    monkeypatch.setattr(translate, "_google", google)
    monkeypatch.setattr(translate, "_post", post)
    return sent


def _raise(code):
    def fail(_texts):
        raise translate._HTTPFailure(code)

    return fail


def test_blocked_google_hands_the_rest_to_deepl(tmp_path, monkeypatch):
    many = [f"Text number {'a' * i}" for i in range(1, 91)]
    t = translate.Translator(tmp_path / "c.db", "google", key="k:fx", game="Oyun")
    t._remember("google", many[:10], ["G" + m for m in many[:10]])
    sent = _blocked_google(monkeypatch, lambda texts: ["D" + x for x in texts])
    want = ["G" + m for m in many[:10]] + ["D" + m for m in many[10:]]
    assert t.translate(many) == want
    assert t.notes == ["Google Çeviri takıldı, kalan metinleri DeepL çevirdi."]
    assert sorted(x for part in sent["deepl"] for x in part) == sorted(many[10:])  # hak yalnız kalanlara harcandı
    assert max(map(len, sent["deepl"])) <= 50
    count = len(sent["deepl"])
    again = translate.Translator(tmp_path / "c.db", "google", key="k:fx", game="Oyun")
    assert again.translate(many) == want and len(sent["deepl"]) == count  # yeniden harcanmadı


@pytest.mark.parametrize(
    "key, deepl, message",
    [
        ("", None, "Ayarlara DeepL anahtarını eklersen"),
        ("şifre", None, "anahtarın kabul edilmedi"),
        ("k:fx", _raise(403), "anahtarın kabul edilmedi"),
        ("k:fx", _raise(456), "hakkı da dolmuş"),
    ],
)
def test_blocked_google_without_working_deepl_says_what_to_do(tmp_path, monkeypatch, key, deepl, message):
    _blocked_google(monkeypatch, deepl)
    t = translate.Translator(tmp_path / "c.db", "google", key=key, game="Oyun")
    with pytest.raises(translate.TranslateError, match=message):
        t.translate(["One day"])
    assert not t.notes


def test_deepl_usage(monkeypatch):
    def post(url, data, headers, waits=()):
        assert data is None and headers["Authorization"] == "DeepL-Auth-Key pro"
        if "api-free" not in url:
            raise translate._HTTPFailure(403)
        assert url == "https://api-free.deepl.com/v2/usage"
        return b'{"character_count": 37936, "character_limit": 1000000}'

    monkeypatch.setattr(translate, "_post", post)
    assert translate.deepl_usage("pro") == (37936, 1000000)
    assert translate.deepl_usage("") is None
    monkeypatch.setattr(translate, "_post", lambda *a: (_ for _ in ()).throw(translate._Unreachable("yok")))
    assert translate.deepl_usage("pro") is None


def test_ship_signs_of_the_first_game(tmp_path, monkeypatch):
    monkeypatch.setattr(translate, "_google", lambda texts, s: ["G" + t for t in texts])
    t = translate.Translator(tmp_path / "c.db", game="10 Second Ninja X")
    assert t.translate(["engine room", "Legacy Levels", "One day"]) == ["makine dairesi", "Eski Seviyeler", "GOne day"]


def test_simple_letters_only_where_fonts_are_not_extended(game, tmp_path):
    b = Backup(tmp_path / "yedek", game)
    engine.patch(b, ["lang/en.json"], FakeTranslator("ŞğI"), simple_letters=True)
    assert json.loads((game / "lang/en.json").read_text("utf-8"))["a"] == "SgINew Game"
    assert formats.adds_letters("a/data.win") and not formats.adds_letters("lang/en.json")
