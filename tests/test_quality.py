"""Çeviri doğruluğu: şüpheli ölçütü, ikinci tur, tür adları, terim tutarlılığı (servisler sahte)."""

import pytest

from trcraft import quality, translate


@pytest.mark.parametrize(
    "source, text, reason",
    [
        ("Waning Gibbous Night", "Zayıflayan Kambur Kambur", "yineleme"),
        ("Find the old hive", "Find the old hive", "aynen"),
        ("Talk to the keeper", "Bekçiyle konuş the", "ingilizce"),
        ("The bees are gone. Find them before the night falls.", "Arılar gitti.", "cümle"),
        ("A very long description of the old lighthouse by the sea", "Fener", "uzunluk"),
    ],
)
def test_suspicious(source, text, reason):
    assert reason in quality.problems(source, text)


@pytest.mark.parametrize(
    "source, text",
    [
        ("They will slowly grow", "Yavaş yavaş büyüyecekler"),
        ("Use ◀ or ▶", "veya ◀ veya ▶"),
        ("Apis caducus", "Apis caducus"),
        ("Clara Pharus", "Clara Pharus"),
        ("He/Him", "He/Him"),
        ("Go to work", "İş is bekliyor"),
        ("Ha ha!", "Hah hah!"),
        ("Honeycore", "Honeycore"),
    ],
)
def test_not_suspicious(source, text):
    assert not quality.problems(source, text)


def test_species_names():
    names = ["Apis caducus", "Halictus cadere", "Apis Alba", "Apis Paene", "Apis Lumen", "Apis Dulcis", "Apis Clarus", "Apis Silva"]
    others = ["Bonus stamina", "Campus map", "Tree acorn", "Small Rocks", "Virus detected", "Pizza delicious", "Retro genius"]
    assert quality.species(names + others) == set(names)


@pytest.mark.parametrize(
    "source, text, want",
    [
        ("OPEN THE DOOR", "Kapıyı aç", "KAPIYI AÇ"),
        ("Honey Idol", "Bal idolü", "Bal İdolü"),
        ("Where is it?", "Nerede ?", "Nerede?"),
        ("Gain 50% more", "Daha fazla 50 % kazan", "Daha fazla %50 kazan"),
        ("Open APICO Books", "APICO kitaplarını aç", "APICO Kitaplarını Aç"),
        ("LINE ONE\\nTWO", "Bir\\niki", "BİR\\nİKİ"),
        ("Hi {name}", "Selam {name}", "Selam {name}"),
    ],
)
def test_polish(source, text, want):
    assert quality.polish(source, text) == want


def test_terms_replace_english_left_in_sentences():
    terms = {"Dredger Bees": "Tarak Arıları"}
    done = {"a": "x", "Sent by Dredger Bees today": "Dredger Bees tarafından", "Dredger Bees' nest": "Dredger Bees'in yuvası"}
    out = quality.unify_terms(done, terms)
    assert out["Sent by Dredger Bees today"] == "Tarak Arıları tarafından"
    assert out["Dredger Bees' nest"] == "Dredger Bees'in yuvası"  # ek almışsa dokunulmaz


def _fake(monkeypatch, google, deepl=None):
    asked = []

    def fake(texts, source):
        asked.append(list(texts))
        return [google(t, len(texts)) for t in texts]

    monkeypatch.setattr(translate, "_google", fake)
    if deepl:
        monkeypatch.setattr(translate.Translator, "_deepl", lambda self, texts: [deepl(t) for t in texts])
    return asked


def test_menu_words_and_species_are_not_sent(tmp_path, monkeypatch):
    asked = _fake(monkeypatch, lambda t, n: "?")
    got = translate.Translator(tmp_path / "c.db").translate(["Move Up", "Forge", "Halictus cadere"])
    assert got == ["Yukarı Git", "Demirhane", "Halictus cadere"] and not any(asked)


def test_suspect_is_asked_again_alone_and_cached(tmp_path, monkeypatch):
    asked = _fake(monkeypatch, lambda t, n: t if n > 1 else "Eski kovanı bul")
    source = ["Find the old hive", "Beekeeper"]
    for _ in range(2):
        t = translate.Translator(tmp_path / "c.db")
        assert t.translate(source)[0] == "Eski kovanı bul"
    assert asked == [source, ["Find the old hive"]]


def test_shouted_text_is_retried_in_lower_case(tmp_path, monkeypatch):
    _fake(monkeypatch, lambda t, n: "Eski kovanı bul" if t == "Find the old hive" else t)
    assert translate.Translator(tmp_path / "c.db").translate(["FIND THE OLD HIVE"]) == ["ESKİ KOVANI BUL"]


def test_deepl_is_last_resort_and_has_a_budget(tmp_path, monkeypatch):
    sent = []
    _fake(monkeypatch, lambda t, n: t, lambda t: sent.append(t) or "Kovanı bul")
    monkeypatch.setattr(translate, "_SECOND_DEEPL", 20)
    t = translate.Translator(tmp_path / "c.db", key="k:fx", game="Oyun")
    assert t.translate(["Find the old hive"]) == ["Kovanı bul"]
    assert t.translate(["Find the new hive"]) == ["Find the new hive"] and sent == ["Find the old hive"]


def test_short_unchanged_name_is_not_forced(tmp_path, monkeypatch):
    sent = []
    _fake(monkeypatch, lambda t, n: "Çeviri" if t == "Scrooge mcbee" else t, lambda t: sent.append(t) or "Çeviri")
    assert translate.Translator(tmp_path / "c.db", key="k:fx").translate(["Scrooge McBee"]) == ["Scrooge McBee"] and not sent


def test_second_round_error_keeps_first_answer(tmp_path, monkeypatch):
    def google(t, n):
        if n == 1:
            raise translate._HTTPFailure(429)
        return t

    _fake(monkeypatch, google)
    source = ["Find the old hive", "Open the big door"]
    assert translate.Translator(tmp_path / "c.db").translate(source) == source
