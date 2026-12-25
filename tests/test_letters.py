"""Yazı tipi işlerinin planlanması ve yamanın onlarla birlikte yazılması."""

import importlib
import json
from types import SimpleNamespace

import pytest

from trcraft import engine, letters
from trcraft.backup import Backup
from trcraft.model import FontFix, FormatError


class Fake:
    """Her metni "ğış çâ <metin>" yapar."""

    def translate(self, texts, progress=None, cancel=None):
        return ["ğış çâ " + t for t in texts]


def providers(monkeypatch, **made):
    """Sağlayıcıları sahteleriyle değiştirir; verilmeyen sağlayıcı yok sayılır."""
    real = importlib.import_module

    def load(name, package=None):
        if name.lstrip(".") not in letters._PROVIDERS:
            return real(name, package)
        short = name.rsplit(".", 1)[-1]
        if short not in made:
            raise ImportError(short)
        return SimpleNamespace(fixes=made[short])

    monkeypatch.setattr(letters.importlib, "import_module", load)


def append(mark):
    return lambda data: data + mark


def fail(_data):
    raise FormatError("olmaz")


def one(rel, lacks, apply, adds=False):
    return lambda _game, _read: iter([FontFix(rel, lacks, apply, adds)])


@pytest.fixture
def game(tmp_path):
    root = tmp_path / "oyun"
    (root / "lang").mkdir(parents=True)
    (root / "lang/en.json").write_text(json.dumps({"a": "New Game"}), "utf-8")
    (root / "a.ttf").write_bytes(b"font")
    return root


def text(game):
    return json.loads((game / "lang/en.json").read_text("utf-8"))["a"]


def patch(game, tmp_path, **kwargs):
    backup = Backup(tmp_path / "yedek", game)
    return backup, engine.patch(backup, ["lang/en.json"], Fake(), **kwargs)


def test_failed_and_broken_providers(game, monkeypatch):
    def broken(_game, _read):
        raise RuntimeError("bozuk")
        yield

    providers(monkeypatch, ttf=one("a.ttf", "ğış", fail), gmsprite=broken, unityfont=one("a.ttf", "ç", append(b"1")))
    plan = letters.plan(game, lambda rel: (game / rel).read_bytes())
    assert plan.plain == "ğış" and plan.drawn == "" and [f.lacks for f in plan.fixes["a.ttf"]] == ["ç"]


def test_browser_games_need_nothing(game, monkeypatch):
    providers(monkeypatch, ttf=one("a.ttf", "ğ", fail))
    (game / "nw.dll").write_bytes(b"")
    plan = letters.plan(game, lambda rel: None)
    assert not plan.plain and not plan.fixes


def test_fonts_are_written_and_restored(game, tmp_path, monkeypatch):
    providers(monkeypatch, ttf=one("a.ttf", "ğış", append(b"+")), renpyfont=one("yeni/b.ttf", "ğ", lambda _d: b"yeni", adds=True))
    backup, result = patch(game, tmp_path)
    assert text(game) == "ğış çâ New Game" and (game / "a.ttf").read_bytes() == b"font+"
    assert (game / "yeni/b.ttf").read_bytes() == b"yeni" and result.added == "ğış" and not result.simplified
    # İkinci yama özgün dosyadan yapılır, harfler üst üste eklenmez.
    backup, result = patch(game, tmp_path)
    assert (game / "a.ttf").read_bytes() == b"font+" and result.added == "ğış"
    assert not backup.restore().failed
    assert (game / "a.ttf").read_bytes() == b"font" and not (game / "yeni/b.ttf").exists()


def test_only_missing_letters_are_simplified(game, tmp_path, monkeypatch):
    providers(monkeypatch, ttf=one("a.ttf", "ğçâ", fail))
    _backup, result = patch(game, tmp_path)
    assert text(game) == "gış ca New Game" and result.simplified == "âçğ" and (game / "a.ttf").read_bytes() == b"font"


def test_text_then_font_in_the_same_file(game, tmp_path, monkeypatch):
    seen = []
    providers(monkeypatch, ttf=one("lang/en.json", "ğ", lambda d: (seen.append(d), d + b"\n")[1]))
    patch(game, tmp_path)
    assert "New Game" in seen[-1].decode() and seen[-1] != seen[0] and (game / "lang/en.json").read_bytes() == seen[-1] + b"\n"


def test_failure_while_writing_simplifies_and_retries(game, tmp_path, monkeypatch):
    """Önden denemeyi geçip yamalı baytta olmayan iş: grubundaki dosya da değişmez."""
    def fixes(_game, _read):
        yield FontFix("a.ttf", "ş", append(b"+"), group="cift")
        yield FontFix("lang/en.json", "ş", lambda d: d if "ğ".encode() not in d and b"u011f" not in d else fail(d), group="cift")

    providers(monkeypatch, gmsprite=fixes)
    (game / "lang/en.json").write_text(json.dumps({"a": "New Game"}), "utf-8")
    backup, result = patch(game, tmp_path)
    assert text(game) == "ğıs çâ New Game" and (game / "a.ttf").read_bytes() == b"font"
    assert result.simplified == "ş" and not result.added and "a.ttf" not in backup.files


def test_foreign_file_is_never_replaced(game, tmp_path, monkeypatch):
    providers(monkeypatch, renpyfont=one("a.ttf", "ğ", lambda _d: b"yeni", adds=True))
    _backup, result = patch(game, tmp_path)
    assert (game / "a.ttf").read_bytes() == b"font" and text(game).startswith("gış") and result.simplified == "ğ"


def test_a_group_fails_together_before_writing(game, monkeypatch):
    def fixes(_game, _read):
        yield FontFix("a.ttf", "ğ", append(b"+"), group="cift")
        yield FontFix("lang/en.json", "ş", fail, group="cift")
        yield FontFix("a.ttf", "ı", append(b"-"), group="cift")
        yield FontFix("a.ttf", "ç", append(b"1"))
        yield FontFix("a.ttf", "ö", append(b"2"))

    providers(monkeypatch, gmsprite=fixes)
    plan = letters.plan(game, lambda rel: (game / rel).read_bytes())
    assert [f.lacks for f in plan.fixes["a.ttf"]] == ["ç", "ö"] and list(plan.fixes) == ["a.ttf"]
    assert set(plan.plain) == set("ğşı") and plan.drawn == plan.plain


def test_dropped_group_leaves_nothing_from_the_last_patch(game, tmp_path, monkeypatch):
    broken = []

    def fixes(_game, _read):
        yield FontFix("a.ttf", "ğ", append(b"+"), group="cift")
        yield FontFix("lang/en.json", "ğ", lambda d: fail(d) if broken else d, group="cift")

    providers(monkeypatch, gmsprite=fixes)
    patch(game, tmp_path)
    assert (game / "a.ttf").read_bytes() == b"font+"
    broken.append(True)
    patch(game, tmp_path)
    assert (game / "a.ttf").read_bytes() == b"font" and text(game).startswith("gış")


@pytest.mark.parametrize("fonts_first", [False, True])
def test_unselected_file_keeps_its_translation(game, tmp_path, monkeypatch, fonts_first):
    """İkinci yamada seçilmeyen dosyada yazı tipi de varsa önceki çevirisi silinmez."""
    (game / "lang/b.json").write_text(json.dumps({"a": "Old Road"}), "utf-8")
    font = {"ttf": one("lang/b.json", "ğ", append(b"\n"))}
    providers(monkeypatch, **(font if fonts_first else {}))
    backup = Backup(tmp_path / "yedek", game)
    before = (game / "lang/b.json").read_bytes()
    engine.patch(backup, ["lang/en.json", "lang/b.json"], Fake())
    providers(monkeypatch, **font)
    for _ in range(2):
        result = engine.patch(backup, ["lang/en.json"], Fake())
        now = (game / "lang/b.json").read_bytes()
        assert json.loads(now)["a"] == "ğış çâ Old Road" and now.endswith(b"}\n") and not now.endswith(b"\n\n")
        assert result.added == "ğ"
    assert not backup.restore().failed and (game / "lang/b.json").read_bytes() == before


def test_user_can_keep_every_letter(game, tmp_path, monkeypatch):
    providers(monkeypatch, ttf=one("a.ttf", "ğçâ", fail))
    _backup, result = patch(game, tmp_path, simple_letters=False)
    assert text(game) == "ğış çâ New Game" and not result.simplified
