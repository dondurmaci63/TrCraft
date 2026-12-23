"""Elle çeviri düzeltmeleri."""

import threading

import pytest

from trcraft import translate
from trcraft.corrections import Corrections, Row


@pytest.fixture
def store(tmp_path):
    c = Corrections(tmp_path / "ceviri.db", "Oyun")
    yield c
    c.close()


def test_record_save_reset(store, tmp_path):
    store.record({"Deck": "Deste", "Play": "Oyna"})
    store.save("Deck", "Güverte")
    store.record({"Deck": "Güverte elle", "Play": "Başla", "New": "Yeni"})
    assert store.rows() == [Row("Deck", "Güverte", True), Row("Play", "Başla", False), Row("New", "Yeni", False)]
    assert store.manual() == {"Deck": "Güverte"}
    other = Corrections(tmp_path / "ceviri.db", "Başka")
    assert other.rows() == [] and other.manual() == {}
    other.close()
    store.reset("Deck")
    assert store.rows()[0] == Row("Deck", "Deste", False)
    store.save("Unseen", "Görülmemiş")
    store.reset("Unseen")
    assert [r.source for r in store.rows()] == ["Deck", "Play", "New"]


@pytest.mark.parametrize(
    "source, text, message",
    [
        ("Take {0} now", "Şimdi al", "eksik işaret: {0}"),
        ("Hi", "Selam <b>", "fazla işaret: <b>"),
        ("<b>Hi</b>", "</b>Selam<b>", "sırası"),
        ("a\nb", "a b", "satır sonu"),
        ("Hi", "   ", "boş"),
    ],
)
def test_unsafe_text_is_refused(store, source, text, message):
    with pytest.raises(ValueError, match=message.replace("{", r"\{")):
        store.save(source, text)
    assert store.rows() == []


def test_windows_newlines_survive_text_box(store):
    store.save("One\r\nTwo", "Bir\nİki")
    assert store.manual() == {"One\r\nTwo": "Bir\r\nİki"}


def test_two_connections_write_at_once(tmp_path):
    def work(n):
        c = Corrections(tmp_path / "c.db", "Oyun")
        for i in range(30):
            c.record({f"{n}-{i}": "x"})
        c.close()

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    c = Corrections(tmp_path / "c.db", "Oyun")
    assert len(c.rows()) == 120
    c.close()


def test_translator_uses_and_records_corrections(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(translate, "_google", lambda texts, s: asked.extend(texts) or ["T" + t for t in texts])
    store = Corrections(tmp_path / "c.db", "10 Second Ninja X")
    store.save("deck", "kart destesi")
    store.save("Two days", "İki gün")
    t = translate.Translator(tmp_path / "c.db", game="10 Second Ninja X", corrections=store)
    texts = ["One day", "deck", "Two days", "One day"]
    assert t.translate(texts) == ["TOne day", "kart destesi", "İki gün", "TOne day"]
    assert asked == ["One day"]
    assert [(r.source, r.manual) for r in store.rows()] == [("deck", True), ("Two days", True), ("One day", False)]
    store.reset("deck")
    assert t.translate(["deck"]) == ["güverte"]  # _FIXES yeniden geçerli
    t.close()
    store.close()
