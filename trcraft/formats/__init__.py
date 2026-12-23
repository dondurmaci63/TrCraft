"""Dosya adından doğru biçim modülünü seçer."""

from __future__ import annotations

import re
from pathlib import Path, PurePath
from types import ModuleType

from ..model import FormatError, Unit
from . import plain

UNITY_FILE = re.compile(r"(?:.+\.(?:assets|bundle|unity3d|ab|assetbundle)|level\d+|globalgamemanagers)$", re.I)
GAMEMAKER_FILE = re.compile(r"(?:data\.win|game\.(?:unx|ios|droid))$", re.I)
OWN_FILE = re.compile(r"(zz_trcraft_\w+\.rpyc?|.+-TrCraft_\d+_P\.pak)$", re.I)
_SIMPLE = str.maketrans("ğĞıİşŞ", "gGiIsS")


def module_for(name: str) -> ModuleType | None:
    file = PurePath(name).name
    ext = PurePath(name).suffix.lower()
    if OWN_FILE.match(file):
        return None
    if ext in {".rpy", ".rpyc", ".rpa"}:
        from . import renpy

        return renpy
    if ext == ".pak":
        from . import pak

        return pak
    if ext in plain.EXTENSIONS:
        return plain
    if ext == ".locres":
        from . import locres

        return locres
    if GAMEMAKER_FILE.match(file):
        from . import gamemaker

        return gamemaker
    if UNITY_FILE.match(file):
        from . import unity

        return unity
    return None


def sidecar(rel: str) -> str | None:
    """Biçim özgün dosyayı değiştirmek yerine yeni dosya ekliyorsa o dosyanın yolu."""
    make = getattr(module_for(rel), "sidecar", None)
    return make(rel) if make else None


_units: dict[tuple, list[Unit]] = {}


def forget() -> None:
    """Taramadan taramaya bellek birikmesin."""
    _units.clear()


def extract(rel: str, target: Path, original: Path) -> list[Unit]:
    """`target` oyundaki dosya, `original` özgün içeriğin durduğu yer (yamasızsa aynı dosya).

    Taramada okunan dosya yamalarken yeniden okunmaz; boyutu ya da tarihi değişmişse okunur.
    """
    key = (rel, _stamp(target), _stamp(original))
    if key not in _units:
        _units[key] = _extract(rel, target, original)
    return _units[key]


def _stamp(path: Path) -> tuple:
    try:
        stat = path.stat()
    except OSError:  # dosya yoksa kararı biçim modülü verir
        return str(path), None
    return str(path), stat.st_size, stat.st_mtime_ns


def _extract(rel: str, target: Path, original: Path) -> list[Unit]:
    module = module_for(rel)
    if hasattr(module, "sidecar"):
        return module.extract_path(target)
    if hasattr(module, "extract_path"):
        return module.extract_path(target, None if original == target else original.read_bytes())
    return module.extract(original.read_bytes(), rel)


def build(rel: str, target: Path, original: Path, tr: dict[str, str], simple_letters: bool = False) -> bytes:
    """Yazılacak baytları üretir ve yeniden okuyup sağlam mı diye bakar."""
    module = module_for(rel)
    if simple_letters:
        if hasattr(module, "upper_labels"):  # önce büyüt: "odası" sadeleşip "odasi" olursa "ODASİ" çıkar
            tr = module.upper_labels(original.read_bytes(), tr)
        tr = {k: v.translate(_SIMPLE) for k, v in tr.items()}
    if hasattr(module, "sidecar"):
        return module.apply_path(target, tr)
    data = original.read_bytes()
    if hasattr(module, "extract_path"):
        patched = module.apply_path(target, tr, data)
        same = [u.id for u in module.extract_path(target, patched)] == [u.id for u in extract(rel, target, original)]
    else:
        patched = module.apply(data, rel, tr)
        if hasattr(module, "intact"):
            same = module.intact(data, patched, tr)
        else:
            same = len(module.extract(patched, rel)) == len(extract(rel, target, original))
    if not same:
        raise FormatError("Yamalı dosya denetimi geçemedi, özgün hali bırakıldı")
    return patched
