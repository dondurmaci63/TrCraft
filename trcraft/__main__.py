import sys
from pathlib import Path


def check(model: str = "") -> None:
    """Paketlenen .exe'nin bütün parçaları içinde mi? Eksikse hata koduyla kapanır (derleme sırasında kullanılır).

    `model` verilirse yerel çeviriyi o klasöre indirip birkaç cümle çevirir, sonucu deneme.txt'ye yazar.
    """
    import tempfile
    import threading
    import urllib.request

    import ctranslate2  # noqa: F401
    import sentencepiece  # noqa: F401

    from TypeTreeGeneratorAPI import TypeTreeGenerator
    from UnityPy.helpers.Tpk import get_typetree_node  # noqa: F401

    from trcraft import app, letters, local, shortcut, ttf
    from trcraft.formats import gmfont, gmqoi, gmsprite, locres, pak, renpy, renpyfont, unity, unityfont  # noqa: F401

    assert letters.plan and not ttf.lacks(b"")  # fontTools da paketin içinde
    TypeTreeGenerator("2021.3.1f1")
    urllib.request.urlopen("https://github.com", timeout=60).close()  # güncelleme ve çeviri için HTTPS
    assert app.ICON.is_file()
    with tempfile.TemporaryDirectory() as folder:
        assert shortcut.create(Path(sys.executable), Path(folder)).stat().st_size
    if model:
        if not local.ready(Path(model)):
            local.download(Path(model), lambda _f: None, threading.Event())
        texts = ["New Game", "Resume", "Welcome, ninja! Press {0} to jump.", "{0} lives left", "ENGINE ROOM", "You did it. Impressive."]
        small = local.load(Path(model), weak=True).translate(texts)
        engine = local.load(Path(model))
        out = engine.translate(texts)
        rows = [f"{a} => {b}  (küçük model: {c})" for a, b, c in zip(texts, out, small, strict=True)]
        Path(model, "deneme.txt").write_text("\n".join([local.tag(Path(model)), *rows]), "utf-8")
        engine.close()
        assert small[0] == "Yeni Oyun" and "{0}" in small[2]
        assert local.strong() and not isinstance(engine, local.Model)
        assert out[0] == "Yeni Oyun" and "{0}" in out[2] and "{0}" in out[3]


def install(exe: Path) -> None:
    """Yeni sürüm, indiği klasörden bununla açılır ve `exe`'nin yerine geçer."""
    from trcraft import update

    try:
        update.install(exe, Path(sys.executable).parent)
    except OSError:
        import traceback

        from trcraft.app import data_dir

        (data_dir() / "hata.txt").write_text(traceback.format_exc(), "utf-8")
        update.start(exe, update.FAILED)
    else:
        update.start(exe, update.UPDATED)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--check"]:
        # Penceresiz .exe hatayı ancak bir kutuda gösterir; derleme sunucusu okuyabilsin diye dosyaya yazılır.
        import faulthandler
        import traceback

        with open("denetim.txt", "w", encoding="utf-8") as report:
            faulthandler.dump_traceback_later(1800 if sys.argv[2:] else 100, file=report)  # takılırsa nerede takıldığı görünsün
            try:
                check(*sys.argv[2:])
            except Exception:
                traceback.print_exc(file=report)
                sys.exit(1)
            finally:
                faulthandler.cancel_dump_traceback_later()
    elif len(sys.argv) == 3 and sys.argv[1] == "--install":
        install(Path(sys.argv[2]))
    else:
        from trcraft.app import main

        main(sys.argv[1] if len(sys.argv) == 2 else "")
