"""Yerel model: sahte sunucudan indirme, metin işleme, yedek olarak kullanılma."""

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from trcraft import fetch, local, translate

DATA = {"config.json": b"{}" * 10, "model.bin": bytes(range(256)) * 4000}


class Server:
    def __init__(self):
        self.data = dict(DATA)
        self.ranges, self.cut, self.no_range = [], 0, False


def pack(data, mark, ram=0):
    return local.Pack("a/b", "abcdef0123", {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in data.items()}, mark, ram)


@pytest.fixture
def server(monkeypatch, tmp_path):
    state = Server()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers["User-Agent"] == "TrCraft"
            body = state.data[self.path.rsplit("/", 1)[1]]
            asked = self.headers.get("Range")
            state.ranges.append(asked)
            start = 0 if state.no_range or not asked else int(asked[6:-1])
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            chunk = body[start:]
            if state.cut and len(chunk) > 100:  # bağlantı yarıda kopar
                state.cut -= 1
                chunk = chunk[: len(chunk) // 2]
            self.wfile.write(chunk)

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    monkeypatch.setattr(local, "HOST", f"http://127.0.0.1:{http.server_port}")
    monkeypatch.setattr(local, "QUICK", pack(DATA, ".tamam"))
    monkeypatch.setattr(local, "SERVER", tmp_path / "yok")
    monkeypatch.setattr(fetch, "_PAUSE", 0)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield state
    http.shutdown()
    http.server_close()


def get(folder, cancel=None):
    seen = []
    local.download(folder, seen.append, cancel or threading.Event())
    return seen


def test_download_ready_and_remove(server, tmp_path):
    folder = tmp_path / "Ömer ğış"
    assert not local.ready(folder)
    seen = get(folder)
    assert local.ready(folder) and seen == sorted(seen) and seen[-1] == 1
    assert (folder / "model.bin").read_bytes() == DATA["model.bin"] and not list(folder.glob("*.part"))
    server.ranges.clear()
    get(folder)
    assert server.ranges == []  # inmiş dosya yeniden istenmez
    local.remove(folder)
    assert not folder.exists() and not local.ready(folder)


@pytest.mark.parametrize("no_range", [False, True])
def test_download_resumes_by_itself(server, tmp_path, no_range):
    server.cut, server.no_range = 2, no_range
    get(tmp_path)
    assert local.ready(tmp_path) and (tmp_path / "model.bin").read_bytes() == DATA["model.bin"]
    assert any(server.ranges)


def test_download_gives_up_when_nothing_arrives(server, tmp_path, monkeypatch):
    monkeypatch.setattr(local, "HOST", "http://127.0.0.1:1")
    with pytest.raises(local.ModelError, match="indiremedim"):
        get(tmp_path)


def test_broken_file_is_deleted(server, tmp_path):
    server.data["model.bin"] = b"x" * len(DATA["model.bin"])
    with pytest.raises(local.ModelError, match="bozuk"):
        get(tmp_path)
    assert not (tmp_path / "model.bin.part").exists() and not local.ready(tmp_path)


def test_cancel_keeps_part(server, tmp_path):
    cancel = threading.Event()
    with pytest.raises(local.Stopped):
        local.download(tmp_path, lambda f: f > 0.01 and cancel.set(), cancel)
    size = (tmp_path / "model.bin.part").stat().st_size
    assert 0 < size < len(DATA["model.bin"])
    server.ranges.clear()
    get(tmp_path)
    assert server.ranges == [f"bytes={size}-"] and local.ready(tmp_path)


def test_no_disk_space(server, tmp_path, monkeypatch):
    monkeypatch.setattr(local, "_SPARE", 10**18)
    with pytest.raises(local.ModelError, match="yer yetmiyor"):
        get(tmp_path)


class Fake(local.Model):
    def __init__(self, answer=lambda s: f"<{s}>"):
        self.answer, self.asked = answer, []

    def _pieces(self, text):
        return text.split()

    def _run(self, sentences):
        self.asked += sentences
        return [self.answer(s) for s in sentences]


def test_menu_terms():
    fake = Fake()
    source = ["Play", "START GAME", "new game", "Start game", "Loading...", " Score: ", "OK", "Ok", "Game Over!", "NO"]
    want = ["Oyna", "OYUNU BAŞLAT", "yeni oyun", "Oyunu başlat", "Yükleniyor...", " Puan: ", "Tamam", "Tamam", "Oyun Bitti!", "HAYIR"]
    assert fake.translate(source) == want and not fake.asked


def test_short_capitals_numbers_and_spaces_stay():
    fake = Fake()
    assert fake.translate(["HP", "FPS", "XP", "{0}", "12 / 30", ""]) == ["HP", "FPS", "XP", "{0}", "12 / 30", ""] and not fake.asked
    assert fake.translate([" Hello there \n"]) == [" <Hello there> \n"]


def test_capitals_use_turkish_letters():
    fake = Fake({"Engine room {0}": "Makine dairesi {0}"}.get)
    assert fake.translate(["ENGINE ROOM {0}"]) == ["MAKİNE DAİRESİ {0}"]


def test_sentences_are_translated_one_by_one():
    fake = Fake()
    text = "Mr. Smith vs. Dr. Who, e.g. here.  Impressive! Wait... what? OK then."
    assert fake.translate([text]) == ["<Mr. Smith vs. Dr. Who, e.g. here.>  <Impressive!> <Wait... what?> <OK then.>"]
    assert len(fake.asked) == 4


def test_very_long_sentence_is_split():
    fake = Fake(lambda s: s)
    text = " ".join(f"w{i}" + ("," if i % 50 == 0 else "") for i in range(500))
    assert fake.translate([text]) == [text]
    assert len(fake.asked) > 1 and all(len(s.split()) <= 200 for s in fake.asked)


def test_lost_mark_is_retried_with_numbers():
    fake = Fake(lambda s: "Hakların kaldı." if "{0}" in s else s.replace("You have", "Sende").replace("lives left.", "can kaldı."))
    assert fake.translate(["You have {0} lives left."]) == ["Sende {0} can kaldı."]
    assert fake.asked == ["You have {0} lives left.", "You have 7 lives left."]
    assert Fake(lambda s: "Yok.").translate(["Take {0} and {1}."]) == ["Yok."]


@pytest.mark.parametrize("junk", ["", "a" * 200, "evet evet evet evet"])
def test_nonsense_output_returns_source(junk):
    assert Fake(lambda s: junk).translate(["Open the door", "OPEN THE DOOR"]) == ["Open the door", "OPEN THE DOOR"]


def tiny_model(folder):
    """Rastgele ağırlıklı minicik gerçek model: yalnız yükleme ve çağırma yolunu sınar."""
    import io

    import numpy as np
    import sentencepiece
    from ctranslate2.specs import TransformerSpec

    folder.mkdir(parents=True)
    proto = io.BytesIO()
    corpus = ["open the door and play the game", "hello ninja welcome to the engine room"] * 20
    sentencepiece.SentencePieceTrainer.train(
        sentence_iterator=iter(corpus), model_writer=proto, vocab_size=40, hard_vocab_limit=False, minloglevel=2
    )
    for name in ("src.spm.model", "tgt.spm.model"):
        (folder / name).write_bytes(proto.getvalue())
    sp = sentencepiece.SentencePieceProcessor(model_proto=proto.getvalue())
    vocab = [sp.id_to_piece(i) for i in range(sp.get_piece_size())]
    rng, dim = np.random.default_rng(1), 8

    def linear(layer, out=dim, inp=dim):
        layer.weight = rng.random((out, inp), dtype=np.float32)
        layer.bias = np.zeros(out, dtype=np.float32)

    def norm(layer):
        layer.gamma, layer.beta = np.ones(dim, dtype=np.float32), np.zeros(dim, dtype=np.float32)

    def attention(layer, projections):
        for i, n in enumerate(projections):
            linear(layer.linear[i], dim * n)
        norm(layer.layer_norm)

    def feed(layer):
        linear(layer.linear_0)
        linear(layer.linear_1)
        norm(layer.layer_norm)

    spec = TransformerSpec.from_config(1, 2)
    encoder, decoder = spec.encoder, spec.decoder
    encoder.embeddings[0].weight = rng.random((len(vocab), dim), dtype=np.float32)
    decoder.embeddings.weight = rng.random((len(vocab), dim), dtype=np.float32)
    norm(encoder.layer_norm)
    norm(decoder.layer_norm)
    linear(decoder.projection, len(vocab))
    for layer in encoder.layer:
        attention(layer.self_attention, (3, 1))
        feed(layer.ffn)
    for layer in decoder.layer:
        attention(layer.self_attention, (3, 1))
        attention(layer.attention, (1, 2, 1))
        feed(layer.ffn)
    spec.register_source_vocabulary(vocab)
    spec.register_target_vocabulary([*vocab[:-2], vocab[-1], vocab[-2]])  # aynı olursa tek shared_vocabulary yazılır
    spec.validate()
    spec.save(str(folder))


def test_real_engine_loads_from_non_ascii_folder(tmp_path):
    folder = tmp_path / "Ömer ğış"
    tiny_model(folder)
    model = local.Model(folder)
    out = model.translate(["Open the door. Hello ninja!", "Play", "{0} rooms"])
    assert len(out) == 3 and all(isinstance(t, str) and t for t in out) and out[1] == "Oyna"


def test_unreadable_model_is_reported(tmp_path):
    with pytest.raises(local.ModelError, match="açamadım"):
        local.Model(tmp_path)


@pytest.fixture
def fake_model(monkeypatch, tmp_path):
    loaded, batches = [], []

    class Model:
        def __init__(self, folder):
            loaded.append(folder)

        def translate(self, texts):
            batches.append(len(texts))
            return ["Y" + t for t in texts]

        def close(self):
            pass

    monkeypatch.setattr(local, "Model", Model)
    monkeypatch.setattr(local, "usable", lambda folder: True)
    return loaded, batches


def test_local_engine_uses_small_batches_and_own_cache(fake_model, tmp_path):
    loaded, batches = fake_model
    many = [f"Line {'a' * i}" for i in range(1, 80)]
    t = translate.Translator(tmp_path / "c.db", "local", model=tmp_path)
    assert t.translate(many) == ["Y" + m for m in many]
    assert max(batches) <= 16 and len(loaded) == 1
    batches.clear()
    assert t.translate(many[:3]) == ["Y" + m for m in many[:3]] and not batches
    assert t._db.execute("SELECT k FROM ceviri").fetchone()[0].startswith(f"local-{local.QUICK.revision[:8]}|")


def test_local_engine_needs_model(tmp_path):
    with pytest.raises(translate.TranslateError, match="inmemiş"):
        translate.Translator(tmp_path / "c.db", "local", model=tmp_path)


@pytest.mark.parametrize("engine", ["google", "deepl"])
@pytest.mark.parametrize("error", [translate._Unreachable("yok"), translate._HTTPFailure(429), translate._HTTPFailure(503)])
def test_falls_back_when_service_unreachable(fake_model, tmp_path, monkeypatch, engine, error):
    loaded, _ = fake_model
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        raise error

    monkeypatch.setattr(translate, "_post", post)
    many = [f"Line {'a' * i}" for i in range(1, 1000)]
    t = translate.Translator(tmp_path / "c.db", engine, key="k:fx", model=tmp_path)
    assert t.translate(many) == ["Y" + m for m in many]
    assert t.notes == ["İnternetteki servise ulaşamadım, kalan metinleri bilgisayarındaki yerel çeviri çevirdi."]
    assert len(calls) <= 4 and len(loaded) == 1  # yalnız yoldaki ilk istekler bekledi


def test_bad_key_or_missing_model_does_not_fall_back(fake_model, tmp_path, monkeypatch):
    def post(url, data, headers, waits=()):
        raise translate._HTTPFailure(403)

    monkeypatch.setattr(translate, "_post", post)
    with pytest.raises(translate.TranslateError, match="anahtar"):
        translate.Translator(tmp_path / "c.db", "deepl", key="k", model=tmp_path).translate(["One day"])
    monkeypatch.setattr(translate, "_post", lambda *a: (_ for _ in ()).throw(translate._Unreachable("yok")))
    with pytest.raises(translate.TranslateError, match="yok"):
        translate.Translator(tmp_path / "c.db").translate(["One day"])


def test_post_reports_unreachable():
    with pytest.raises(translate._Unreachable):
        translate._post("http://127.0.0.1:1", json.dumps({}).encode(), {}, waits=())
