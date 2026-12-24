"""Yamalama akışı: oku, çevir, denetle, yedekle, yaz."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import formats
from .backup import Backup, BackupError
from .formats import addressables, plain
from .model import FormatError
from .translate import Cancelled, Translator

Progress = Callable[[float, str], None]
_SIMPLE = str.maketrans("ğĞıİşŞ", "gGiIsS")


@dataclass
class PatchResult:
    files: list[str] = field(default_factory=list)
    texts: int = 0
    kept: int = 0  # güvenle çevrilemediği için özgün bırakılan metin
    skipped: dict[str, str] = field(default_factory=dict)


def patch(
    backup: Backup,
    rels: list[str],
    translator: Translator,
    *,
    simple_letters: bool = False,
    progress: Progress = lambda f, s: None,
    cancel: threading.Event | None = None,
) -> PatchResult:
    """Bütün çeviri ve denetim bitmeden oyuna dokunmaz. Yazarken hata çıkarsa bu turda yazdıklarını geri alır."""
    cancel = cancel or threading.Event()
    result = PatchResult()

    # 1. Oku
    units: dict[str, dict[str, str]] = {}
    for rel in rels:
        try:
            found = formats.extract(rel, backup.target(rel), backup.original_path(rel))
        except FormatError as e:
            result.skipped[rel] = str(e)
            continue
        units[rel] = {u.id: u.text for u in found if plain.looks_translatable(u.text)}
    texts = list(dict.fromkeys(t for f in units.values() for t in f.values()))
    if not texts:
        return result

    # 2. Çevir
    progress(0.02, f"{len(texts)} farklı metin çevriliyor")
    done = translator.translate(texts, lambda f: progress(0.02 + 0.83 * f, "Çevriliyor"), cancel)
    table = {s: t for s, t in zip(texts, done, strict=True) if t is not None}

    # 3. Yaz (dosya dosya; hepsi bellekte tutulmaz)
    outputs = {rel: formats.sidecar(rel) or rel for rel in units}
    before = {out: dict(backup.files[out]) for out in outputs.values() if out in backup.files}
    old_bytes: dict[str, bytes] = {}
    written: list[str] = []

    def keep(out: str) -> None:
        """Bu dosyaya yazılmak üzere: hata çıkarsa dönülecek hali sakla."""
        if out in before and out not in old_bytes and backup.target(out).exists():
            old_bytes[out] = backup.target(out).read_bytes()
        if out not in written:
            written.append(out)

    try:
        for i, (rel, file_units) in enumerate(units.items()):
            if cancel.is_set():
                raise Cancelled
            progress(0.85 + 0.15 * i / len(units), rel)
            source, out = backup.original_path(rel), outputs[rel]
            tr = {k: table[v] for k, v in file_units.items() if v in table}
            result.kept += len(file_units) - len(tr)
            if simple_letters and not formats.adds_letters(rel):
                tr = {k: v.translate(_SIMPLE) for k, v in tr.items()}
            if not tr:
                continue
            try:
                patched = formats.build(rel, backup.target(rel), source, tr)
                catalog = _open_catalog(backup, rel, source)
            except FormatError as e:
                result.skipped[rel] = str(e)
                continue
            adds = out != rel
            original = b"" if adds else source.read_bytes()
            if patched == original:
                continue
            need = len(original) + len(patched) + 50_000_000
            if min(shutil.disk_usage(p).free for p in (backup.game_dir, backup.dir.parent)) < need:
                raise BackupError("Diskte yedek için yeterli yer yok.")
            if catalog:
                if catalog[0] in backup.files and catalog[0] not in written:
                    before.setdefault(catalog[0], dict(backup.files[catalog[0]]))
                keep(catalog[0])
                backup.write(*catalog)
            keep(out)
            if adds:
                backup.add(out, patched)
            else:
                backup.write(rel, original, patched)
            result.files.append(rel)
            result.texts += len(tr)
    except BaseException:
        _rollback(backup, written, before, old_bytes)
        raise
    progress(1.0, "Bitti")
    return result


def _open_catalog(backup: Backup, rel: str, source: Path) -> tuple[str, bytes, bytes] | None:
    """Unity'nin değişen paketi reddetmemesi için catalog'da yapılacak değişiklik: (yol, özgün, yeni)."""
    catalog = addressables.catalog_of(rel, backup.game_dir)
    if not catalog:
        return None
    original_at, target = backup.original_path(catalog), backup.target(catalog)
    current = target.read_bytes() if target.exists() else original_at.read_bytes()
    patched = addressables.without_crc(catalog, current, source.stat().st_size)
    return None if patched == current else (catalog, original_at.read_bytes(), patched)


def _rollback(backup: Backup, written: list[str], before: dict[str, dict[str, str]], old_bytes: dict[str, bytes]) -> None:
    """Bu turda yazılanları bir önceki hale getirir: yeni yamalananı özgününe, zaten yamalı olanı eski yamasına."""
    for rel in written:
        if rel in old_bytes:
            try:
                backup.put_back(rel, before[rel], old_bytes[rel])
            except OSError:  # kilitli dosya diğerlerini engellemesin; kaydı duruyor, sonra geri alınabilir
                continue
    backup.restore([rel for rel in written if rel not in old_bytes and rel in backup.files])
