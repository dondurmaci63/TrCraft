"""Güçlü yerel model: sahte llama-server ile satır denetimi, yedekler, kapanma ve belleğe göre seçim."""

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_local import get, pack, server  # noqa: F401

from trcraft import gemma, local, translate

FAKE = Path(__file__).with_name("sahte_llama.py")


class Quick:
    def __init__(self, _folder):
        self.asked = []

    def translate(self, texts):
        self.asked += texts
        return ["K" + t for t in texts]

    def close(self):
        pass


@pytest.fixture
def make(monkeypatch, tmp_path):
    rules = {"answers": {"New Game": "Yeni Oyun"}, "log": str(tmp_path / "log.txt")}
    real, made = subprocess.Popen, []

    def popen(command, env, **kwargs):
        return real([sys.executable, str(FAKE), *command[1:]], env=env | {"FAKE_LLAMA": json.dumps(rules)}, **kwargs)

    monkeypatch.setattr(gemma.subprocess, "Popen", popen)
    monkeypatch.setattr(local, "SERVER", tmp_path / "llama-server")
    monkeypatch.setattr(local, "Model", Quick)

    def build(**more):
        answers = more.pop("answers", {})
        rules.update(more)
        rules["answers"].update(answers)
        made.append(gemma.Gemma(tmp_path, pack({"g.gguf": b"x"}, ".g")))
        return made[-1]

    build.runs = lambda: [json.loads(line) for line in (tmp_path / "log.txt").read_text("utf-8").splitlines()]
    yield build
    for g in made:
        g.close()


def test_lines_marks_capitals_and_spaces(make):
    g = make(answers={"ENGINE ROOM": "Makine dairesi", "{0}% done": "{0}% bitti", "Hi {0}": "Selam {0}"})
    assert g.translate([" ENGINE ROOM ", "{0}% done", "Hi {0}", "Play", "HP", "{0}"]) == [
        " MAKİNE DAİRESİ ", "%{0} bitti", "Selam {0}", "Oyna", "HP", "{0}",
    ]  # fmt: skip
    assert len(make.runs()) == 1 and g._quick is None
    args = make.runs()[0]["args"]
    assert args[args.index("--host") + 1] == "127.0.0.1" and "--offline" in args and g._key not in args


def test_bad_line_is_asked_alone_then_goes_to_small_model(make):
    g = make(answers={"Take {0}": ["Al", "Al {0}"], "Lost {0}": "Yok", "Good morning": "早上好"})
    assert g.translate(["Take {0}", "Lost {0}", "Good morning", "Bye now"]) == ["Al {0}", "KLost {0}", "KGood morning", "<Bye now>"]


def test_long_line_is_asked_in_numbered_pieces(make):
    words = [f"This is sentence number {n} of a very long story." for n in range(20)]
    asked, g = [], make()
    real = g._ask
    g._ask = lambda lines, first=1: asked.append(lines) or real(lines, first)
    text = " " + "  ".join(words) + "\t"
    out = g.translate([text, "Bye now"])
    assert out[0].replace("<", "").replace(">", "") == text and out[1] == "<Bye now>"
    pieces = asked[-1][:-1]
    assert len(pieces) == 5 and all(len(p) <= gemma._PIECE for p in pieces) and g._quick is None


def test_skipped_sentences_are_noticed(make):
    text = "The king is dead. No one has claimed the throne. The guards have left. Follow the light, it will lead you home."
    g = make(answers={text: ["Kral öldü.", "Kral öldü. Taht boş. Muhafızlar gitti. Işığı izle, seni eve götürür."]})
    assert g.translate([text, "Bye now"])[0].endswith("götürür.")
    g = make(answers={text: "Kral öldü."})
    assert g.translate([text]) == ["K" + text]


def test_multiline_goes_to_small_model(make):
    g = make()
    assert g.translate(["One\nTwo", "Three"]) == ["KOne\nTwo", "<Three>"]


def test_too_big_request_goes_to_small_model(make):
    g = make()
    assert g.translate(["Huge text"]) == ["KHuge text"] and len(make.runs()) == 1


def test_relative_folder(make, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert gemma.Gemma(Path("m"), pack({"g.gguf": b"x"}, ".g")).file == tmp_path / "m" / "g.gguf"


@pytest.mark.parametrize("how", [{"dead": "card"}, {"crash": "Boom"}, {"full": "Boom"}])
def test_card_trouble_restarts_on_processor(make, how):
    g = make(**how)
    assert g.translate(["Boom", "Bye now"]) == ["<Boom>", "<Bye now>"]
    runs = [r["args"] for r in make.runs()]
    assert len(runs) == 2 and "--device" not in runs[0] and runs[1][-2:] == ["--device", "none"]


def test_crash_noticed_by_another_request_also_leaves_the_card(make):
    g = make()
    process = g._start()
    process.kill()
    process.wait()
    assert g.translate(["Bye now"]) == ["<Bye now>"]
    g._failed(process, OSError())  # çöken isteğin geç gelen bildirimi yenisini kapatmaz
    assert g.translate(["See you"]) == ["<See you>"]
    runs = [r["args"] for r in make.runs()]
    assert len(runs) == 2 and runs[1][-2:] == ["--device", "none"]


def together(g, texts):
    with ThreadPoolExecutor(4) as pool:
        return [t for out in pool.map(lambda t: g.translate([t]), texts) for t in out]


@pytest.mark.parametrize("length, most", [(1, 4), (5000, 1)])  # uzunlar ortak bağlamı taşırmasın diye sırayla
def test_asks_together_while_context_has_room(make, tmp_path, length, most):
    g = make(slow=0.2)
    texts = [f"Line {'x' * length} {i}" for i in range(8)]
    assert together(g, texts) == [f"<{t}>" for t in texts]
    assert len(make.runs()) == 1 and int((tmp_path / "log.txt.most").read_text()) == most


@pytest.mark.parametrize("how", [{"crash": "Boom"}, {"full": "Boom"}])
def test_crash_while_asking_together_restarts_once(make, how):
    g = make(slow=0.1, **how)
    texts = ["Boom one", "Bye now", "Boom two", "See you", "Boom three", "Hello there"]
    assert together(g, texts) == [f"<{t}>" for t in texts]
    assert len(make.runs()) == 2 and g._free == gemma._CONTEXT


def test_translator_asks_together_and_falls_back_once(make, monkeypatch, tmp_path):
    monkeypatch.setattr(local, "usable", lambda _f: True)
    monkeypatch.setattr(local, "tag", lambda folder, weak=False: "local-kucuk" if weak else "local-buyuk")
    texts = [f"Line number {i}" for i in range(80)]
    for dead, sign in ((None, "G{}"), ("always", "K{}")):
        g, loads = make(dead=dead, slow=0.05, answers={x: "G" + x for x in texts}), []
        monkeypatch.setattr(local, "load", lambda f, weak=False: loads.append(weak) or (Quick(f) if weak else g))  # noqa: B023
        t = translate.Translator(tmp_path / f"{dead}.db", "local", model=tmp_path)
        assert t.translate(texts) == [sign.format(x) for x in texts]
        assert loads == ([False, True] if dead else [False]) and len(t.notes) == bool(dead)
        t.close()
    assert int((tmp_path / "log.txt.most").read_text()) == 4


def test_never_starting_is_an_error(make):
    with pytest.raises(local.ModelError, match="açamadım"):
        make(dead="always").translate(["Bye now"])


def test_close_stops_the_process_and_stays_closed(make):
    g = make()
    g.translate(["Bye now"])
    process = g._process
    g.close()
    assert process.poll() is not None
    with pytest.raises(local.ModelError):
        g.translate(["Bye now"])


@pytest.mark.skipif(sys.platform != "win32", reason="job nesnesi yalnız Windows'ta")
def test_child_dies_with_parent(tmp_path):
    code = (
        "import subprocess, sys, os; from trcraft import gemma\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "gemma._tie(p); print(p.pid, flush=True); sys.stdin.readline(); os._exit(1)"
    )
    parent = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    pid = parent.stdout.readline().strip()
    alive = lambda: pid in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout  # noqa: E731
    assert alive()
    parent.communicate("\n", timeout=30)
    until = time.monotonic() + 10
    while alive() and time.monotonic() < until:
        time.sleep(0.2)
    assert not alive()


def test_translator_uses_small_model_when_strong_fails(make, monkeypatch, tmp_path):
    g = make(dead="always")
    monkeypatch.setattr(local, "usable", lambda _f: True)
    monkeypatch.setattr(local, "load", lambda folder, weak=False: Quick(folder) if weak else g)
    monkeypatch.setattr(local, "tag", lambda folder, weak=False: "local-kucuk" if weak else "local-buyuk")
    t = translate.Translator(tmp_path / "c.db", "local", model=tmp_path)
    assert t.translate(["Bye now", "See you"]) == ["KBye now", "KSee you"]
    assert t.notes == [translate._WEAKER]
    assert {k.split("|")[0] for (k,) in t._db.execute("SELECT k FROM ceviri")} == {"local-kucuk"}
    t.close()
    # sonraki tur: Gemma yine açılamaz ama küçük modelin çevirdikleri yeniden çevrilmez
    asked = []
    monkeypatch.setattr(Quick, "translate", lambda self, texts: asked.extend(texts) or ["K" + x for x in texts])
    t = translate.Translator(tmp_path / "c.db", "local", model=tmp_path)
    assert t.translate(["Bye now", "Fresh", "See you"]) == ["KBye now", "KFresh", "KSee you"] and asked == ["Fresh"]
    t.close()


def test_small_model_that_cannot_load_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "usable", lambda _f: True)
    monkeypatch.setattr(local, "SERVER", tmp_path / "yok")
    t = translate.Translator(tmp_path / "c.db", "local", model=tmp_path)
    with pytest.raises(local.ModelError, match="açamadım"):
        t.translate(["Bye now"])
    t.close()


@pytest.mark.parametrize(("ram", "size"), [(31.9, "7,5 GB"), (15.7, "7,5 GB"), (11.8, "5,4 GB"), (7.8, "3,5 GB"), (3.9, "404 MB"), (0, "404 MB")])
def test_model_fits_the_memory(monkeypatch, ram, size):
    monkeypatch.setattr(local, "SERVER", FAKE)
    monkeypatch.setattr(local, "memory", lambda: ram)
    assert local.size_text() == size


def test_memory_is_known():
    assert 0.5 < local.memory() < 10000


def test_upgrade_downloads_only_the_new_model(server, tmp_path, monkeypatch):  # noqa: F811
    get(tmp_path)
    assert local.ready(tmp_path) and local.tag(tmp_path) == "local-abcdef01"
    server.data["g.gguf"] = b"gemma" * 1000
    big = local.Pack("a/c", "99999999aa", pack({"g.gguf": server.data["g.gguf"]}, "").files, ".g", 1)
    monkeypatch.setattr(local, "GEMMA", (big,))
    monkeypatch.setattr(local, "SERVER", FAKE)
    assert local.usable(tmp_path) and not local.ready(tmp_path)
    assert local.tag(tmp_path) == "local-abcdef01"  # büyüğü inmeden küçüğü çalışır
    server.ranges.clear()
    get(tmp_path)
    assert len(server.ranges) == 1 and local.ready(tmp_path)
    assert local.tag(tmp_path) == "local-99999999" and local.tag(tmp_path, weak=True) == "local-abcdef01"
    assert isinstance(local.load(tmp_path), gemma.Gemma)
    local.remove(tmp_path)
    assert not (tmp_path / "g.gguf").exists() and not (tmp_path / "model.bin").exists()
