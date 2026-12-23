import sys


def check() -> None:
    """Paketlenen .exe'nin bütün parçaları içinde mi? Eksikse hata koduyla kapanır (derleme sırasında kullanılır)."""
    from TypeTreeGeneratorAPI import TypeTreeGenerator
    from UnityPy.helpers.Tpk import get_typetree_node  # noqa: F401

    from trcraft import app  # noqa: F401
    from trcraft.formats import gmfont, locres, pak, renpy, unity  # noqa: F401

    TypeTreeGenerator("2021.3.1f1")


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        check()
    else:
        from trcraft.app import main

        main()
