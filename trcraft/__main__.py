import sys
from pathlib import Path


def check() -> None:
    """Paketlenen .exe'nin bütün parçaları içinde mi? Eksikse hata koduyla kapanır (derleme sırasında kullanılır)."""
    import urllib.request

    from TypeTreeGeneratorAPI import TypeTreeGenerator
    from UnityPy.helpers.Tpk import get_typetree_node  # noqa: F401

    from trcraft import app  # noqa: F401
    from trcraft.formats import gmfont, locres, pak, renpy, unity  # noqa: F401

    TypeTreeGenerator("2021.3.1f1")
    urllib.request.urlopen("https://github.com", timeout=60).close()  # güncelleme ve çeviri için HTTPS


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
    if sys.argv[1:] == ["--check"]:
        check()
    elif len(sys.argv) == 3 and sys.argv[1] == "--install":
        install(Path(sys.argv[2]))
    else:
        from trcraft.app import main

        main(sys.argv[1] if len(sys.argv) == 2 else "")
