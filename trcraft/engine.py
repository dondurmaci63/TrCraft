"""Yamalama akışı: oku, çevir, denetle, yedekle, yaz."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import formats, letters
from .backup import ADDED, Backup, BackupError
from .formats import addressables, plain
from .model import FontFix, FormatError
from .translate import Cancelled, Translator

Progress = Callable[[float, str], None]
_FORCED = "ğĞıİşŞ"  # kullanıcı "harfler kutu çıkıyor" dediğinde sadeleşenler


@dataclass
class PatchResult:
    files: list[str] = field(default_factory=list)
    texts: int = 0
    kept: int = 0  # güvenle çevrilemediği için özgün bırakılan metin
    skipped: dict[str, str] = field(default_factory=dict)
    added: str = ""  # oyunun yazı tipine eklenen harfler
    simplified: str = ""  # metinde sadeleştirilen harfler


class _FontFailed(Exception):
    def __init__(self, fix: FontFix):
        super().__init__(fix.rel)
        self.fix = fix


def patch(
    backup: Backup,
    rels: list[str],
    translator: Translator,
    *,
    simple_letters: bool | None = None,
    progress: Progress = lambda f, s: None,
    cancel: threading.Event | None = None,
) -> PatchResult:
    """Bütün çeviri ve denetim bitmeden oyuna dokunmaz. Yazarken hata çıkarsa bu turda yazdıklarını geri alır.

    simple_letters: None ise yalnız yazı tipine eklenemeyen harfler sadeleşir, True hepsini, False hiçbirini sadeleştirir.
    """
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

    # 3. Yaz. Bir yazı tipi işi yazarken olmazsa bu tur geri alınır, harfleri sadeleştirilip yeniden yazılır.
    plan = letters.Plan()
    if table:
        progress(0.85, "Yazı tipleri denetleniyor")
        plan = letters.plan(backup.game_dir, _reader(backup), cancel)
        if cancel.is_set():
            raise Cancelled
    while True:
        try:
            _write(backup, units, table, plan, simple_letters, result, progress, cancel)
            break
        except _FontFailed as e:
            plan.drop(e.fix)
            result = PatchResult(skipped=dict(result.skipped))
    progress(1.0, "Bitti")
    return result


def _reader(backup: Backup) -> Callable[[str], bytes | None]:
    def read(rel: str) -> bytes | None:
        """Dosyanın özgün içeriği; yoksa ya da TrCraft'ın eklediği dosyaysa None."""
        if backup.files.get(rel, {}).get("ozgun") == ADDED:
            return None
        path = backup.original_path(rel)
        return path.read_bytes() if path.is_file() else None

    return read


def _write(
    backup: Backup,
    units: dict[str, dict[str, str]],
    table: dict[str, str],
    plan: letters.Plan,
    simple_letters: bool | None,
    result: PatchResult,
    progress: Progress,
    cancel: threading.Event,
) -> None:
    """Dosya dosya yazar (hepsi bellekte tutulmaz); hata çıkarsa bu turda yazdıklarını geri alır."""
    outputs = {rel: formats.sidecar(rel) or rel for rel in units}
    jobs: dict[str, str] = {out: rel for rel, out in outputs.items()}  # yazılacak dosya -> metnin okunduğu dosya
    # Vazgeçilen yazı tipi işinin önceki yamadan kalan dosyası özgününe döner (grup yarım kalmasın).
    revert = {r for r in plan.dropped if "harf" in backup.files.get(r, {})}
    for rel in [*plan.fixes, *sorted(revert)]:
        jobs.setdefault(rel, rel)
    before = {out: dict(backup.files[out]) for out in jobs if out in backup.files}
    old_bytes: dict[str, bytes] = {}
    written: list[str] = []
    used: set[str] = set()

    def keep(out: str) -> None:
        """Bu dosyaya yazılmak üzere: hata çıkarsa dönülecek hali sakla."""
        if out in before and out not in old_bytes and backup.target(out).exists():
            old_bytes[out] = backup.target(out).read_bytes()
        if out not in written:
            written.append(out)

    try:
        for i, (out, rel) in enumerate(jobs.items()):
            if cancel.is_set():
                raise Cancelled
            progress(0.85 + 0.15 * i / len(jobs), rel)
            file_units = units.get(rel, {}) if outputs.get(rel) == out else {}
            tr = {k: table[v] for k, v in file_units.items() if v in table}
            result.kept += len(file_units) - len(tr)
            drawn = formats.adds_letters(rel)
            simple = plan.drawn if drawn else plan.plain + (_FORCED if simple_letters else "")
            if simple_letters is False:
                simple = ""
            changed = {k: letters.simplify(v, simple) for k, v in tr.items()}
            used |= {c for k, v in tr.items() if changed[k] != v for c in v if c in simple}
            tr = changed
            fixes = plan.fixes.get(out, [])
            adds = out != rel or any(f.adds for f in fixes)
            patched, source, catalog, texted = None, None, None, bool(tr)
            try:
                if not (adds and fixes):
                    source = backup.original_path(rel)
                if tr:
                    patched = formats.build(rel, backup.target(rel), source, tr)
            except FormatError as e:
                result.skipped[rel] = str(e)
                tr = {}
            if patched is None and not fixes and out not in revert:
                continue
            original = b"" if adds else source.read_bytes()
            if adds and fixes and out not in backup.files and backup.target(out).exists():
                raise _FontFailed(fixes[0])  # aynı adlı yabancı dosya ezilmez
            if patched is None:
                patched = original
                entry = backup.files.get(rel, {})
                if fixes and not adds and entry.get("harf") != "yalniz" and source != backup.target(rel):
                    # Bu tur seçilmeyen ya da çevrilemeyen dosyada önceki çeviri var: silinmez.
                    if "harf" in entry:
                        result.added += "".join(f.lacks for f in fixes)
                        continue
                    patched, texted = backup.target(rel).read_bytes() if backup.target(rel).exists() else original, True
            for fix in fixes:
                try:
                    patched = fix.apply(patched)
                except BackupError:
                    raise
                except Exception as e:
                    raise _FontFailed(fix) from e
            if patched == original and not (out in revert and backup.target(out).read_bytes() != original):
                continue
            if source is not None:
                try:
                    catalog = _open_catalog(backup, rel, source)
                except FormatError as e:
                    if fixes:
                        raise _FontFailed(fixes[0]) from e
                    result.skipped[rel] = str(e)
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
                backup.target(out).parent.mkdir(parents=True, exist_ok=True)
                backup.add(out, patched)
            else:
                backup.write(rel, original, patched, ("metinli" if texted else "yalniz") if fixes else "")
            result.files.append(rel)
            result.texts += len(tr)
            result.added = "".join(dict.fromkeys(result.added + "".join(f.lacks for f in fixes)))
    except BaseException:
        _rollback(backup, written, before, old_bytes)
        raise
    result.added = "".join(c for c in dict.fromkeys(result.added) if c not in used)
    result.simplified = "".join(sorted(used))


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
