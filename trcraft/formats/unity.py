"""Unity dosyaları (.assets, level*, data.unity3d, .bundle): TextAsset ve bilinen yerelleştirme yapıları.

Yalnız TextAsset, I2 Localization ve Unity Localization StringTable değiştirilir; başka hiçbir
string alanına dokunulmaz. .resS/.resource yan dosyaları yazılmaz.

Typetree taşımayan yayın derlemelerinde alan düzeni oyunun DLL'lerinden (Mono ya da IL2CPP)
TypeTreeGeneratorAPI ile üretilir; yalnız extract_path/apply_path oyun klasörünü bilir.
Paket yoksa ya da üretim olmazsa o nesneler atlanır.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import os
import re
from pathlib import Path

import UnityPy
from fsspec.implementations.local import LocalFileSystem
from UnityPy.environment import Environment
from UnityPy.files import SerializedFile

from ..model import FormatError, Unit

_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
# Typetree'siz nesnelerde yalnız bu betik sınıfları için düzen üretilir.
_SCRIPT_CLASSES = {"LanguageSource", "LanguageSourceAsset", "StringTable"}


def _plain():
    return importlib.import_module("trcraft.formats.plain")


class _Disk(LocalFileSystem):
    """UnityPy açtığı dosyaları kapatmaz; Windows açık dosyanın üstüne yazdırmaz. Açılanlar burada tutulur."""

    cachable = False

    def __init__(self):
        super().__init__()
        self.opened = []

    def open(self, *args, **kwargs):
        file = super().open(*args, **kwargs)
        self.opened.append(file)
        return file


@contextlib.contextmanager
def _opened(source, path: str):
    """_load gibi; çıkarken oyunun açılan bütün dosyalarını kapatır."""
    disk = _Disk()
    try:
        yield _load(source, path, disk)
    finally:
        for file in disk.opened:
            file.close()


def _load(source, path: str | None = None, disk: _Disk | None = None):
    """(env, ana dosya, SerializedFile listesi). path verilirse yan dosyalar onun klasöründen bulunur."""
    try:
        if path is None:
            env = UnityPy.load(source)
            main = env.file  # bağımlılıklar sonradan env.files'a eklenebilir; ana dosyayı şimdi al
        else:
            env = Environment(fs=disk, path=os.path.dirname(path) or os.curdir)
            main = env.load_file(path if source is None else source, name=os.path.basename(path))
        found = list(_serialized(main))
    except Exception as exc:  # UnityPy bozuk girdide her tür hatayı verebiliyor
        raise FormatError(f"Unity dosyası okunamadı: {exc}") from exc
    if not found:
        raise FormatError("Unity dosyası değil.")
    if path is not None:
        _attach_generator(env, path, found)
    return env, main, found


def _typetreeless(obj) -> bool:
    return getattr(obj.serialized_type, "node", None) is None


def _attach_generator(env, path: str, files) -> None:
    data_dir = next((p for p in Path(path).resolve().parents if p.name.endswith("_Data")), None)
    if data_dir is None:
        return
    asset = next(
        (a for a in files if any(o.type.name == "MonoBehaviour" and _typetreeless(o) for o in a.objects.values())),
        None,
    )
    if asset is None:
        return
    il2cpp = data_dir.parent / "GameAssembly.dll"
    marker = il2cpp if il2cpp.is_file() else data_dir / "Managed"
    try:
        env.typetree_generator = _generator(str(data_dir), asset.unity_version, marker.stat().st_mtime_ns)
    except Exception:  # paket yok, DLL yok ya da okunamadı: typetree'siz nesneler atlanır
        pass


@functools.lru_cache(maxsize=1)  # GameAssembly büyük; her dosya için yeniden okuma
def _generator(data_dir: str, version: str, stamp: int):
    """stamp: oyun güncellenince önbellek yenilensin diye."""
    from UnityPy.helpers.TypeTreeGenerator import TypeTreeGenerator

    generator = TypeTreeGenerator(version)
    data = Path(data_dir)
    il2cpp = data.parent / "GameAssembly.dll"
    if il2cpp.is_file():
        metadata = data / "il2cpp_data" / "Metadata" / "global-metadata.dat"
        generator.load_il2cpp(il2cpp.read_bytes(), metadata.read_bytes())
    else:
        loaded = 0
        for dll in sorted((data / "Managed").glob("*.dll")):
            try:
                generator.load_dll(dll.read_bytes())
                loaded += 1
            except Exception:  # .NET olmayan bir DLL diğerlerini engellemesin
                continue
        if not loaded:
            raise FormatError("Okunabilir DLL yok.")
    return generator


def _serialized(node):
    if isinstance(node, SerializedFile):
        yield node
    else:
        for child in getattr(node, "files", {}).values():
            yield from _serialized(child)


def _asset_name(obj, tree: dict) -> str:
    """plain modülüne verilecek ad.

    Bilinen uzantı yoksa (ya da .txt ise) uzantısız ad verilir: plain biçimi içerikten bulur.
    .txt satır satır çevrilseydi içindeki CSV/anahtar tablosu bozulurdu.
    """
    try:
        container = obj.container or ""
    except Exception:  # konteyner dizini yalnız ad ipucu
        container = ""
    name = str(tree.get("m_Name") or "text")
    stem, own = os.path.splitext(name)
    for ext in (os.path.splitext(container)[1].lower(), own.lower()):
        if ext != ".txt" and ext in _plain().EXTENSIONS:
            return stem + ext
    return stem if own.lower() == ".txt" else name


def _is_text(raw: bytes) -> bool:
    try:
        if raw.startswith(_UTF16_BOMS):
            raw.decode("utf-16")
        else:
            raw.decode("utf-8")
            return b"\0" not in raw
    except UnicodeDecodeError:
        return False
    return True


def _i2_slots(tree: dict):
    """I2 Localization: İngilizce sütunundaki metin terimleri."""
    source = tree.get("mSource")
    if not isinstance(source, dict):
        return
    terms, languages = source.get("mTerms"), source.get("mLanguages")
    if not isinstance(terms, list) or not isinstance(languages, list):
        return
    codes = [str(lang.get("Code", "")).lower() for lang in languages]
    names = [str(lang.get("Name", "")).lower() for lang in languages]
    column = next((i for i, c in enumerate(codes) if re.fullmatch(r"en([-_].*)?", c)), None)
    if column is None:
        column = next((i for i, n in enumerate(names) if n.startswith("english")), None)
    if column is None:
        return
    for number, term in enumerate(terms):
        # TermType 0 = metin; diğerleri font, görsel, ses yolu
        if term.get("TermType", 0) != 0:
            continue
        values = term.get("Languages")
        if isinstance(values, list) and column < len(values) and isinstance(values[column], str):
            yield str(number), values, column


def _table_slots(tree: dict):
    """Unity Localization StringTable (yalnız en*)."""
    locale, rows = tree.get("m_LocaleId"), tree.get("m_TableData")
    if not isinstance(locale, dict) or not isinstance(rows, list):
        return
    if not re.fullmatch(r"en([-_].*)?", str(locale.get("m_Code", "")).lower()):
        return
    for row in rows:
        if isinstance(row, dict) and "m_Id" in row and isinstance(row.get("m_Localized"), str):
            yield str(row["m_Id"]), row, "m_Localized"


def _text_asset(obj, prefix: str, tr, seen: dict):
    tree = obj.parse_as_dict()
    script = tree.get("m_Script")
    if not isinstance(script, str):
        return []
    raw = script.encode("utf-8", "surrogateescape")
    if not raw or not _is_text(raw):
        return []
    plain = _plain()
    name = _asset_name(obj, tree)
    try:
        units = [Unit(prefix + u.id, u.text) for u in plain.extract(raw, name)]
    except FormatError:
        return []
    if tr is not None:
        changes = {u.id[len(prefix) :]: tr[u.id] for u in units if u.id in tr and tr[u.id] != u.text}
        if changes:
            new = plain.apply(raw, name, changes)
            if new != raw:
                tree["m_Script"] = new.decode("utf-8", "surrogateescape")
                obj.save_typetree(tree)
    return units


def _class_name(obj, seen: dict) -> str:
    """Aynı betiği kullanan binlerce nesne için betik bir kez okunur."""
    pointer = obj.parse_monobehaviour_head().m_Script
    key = (id(obj.assets_file), pointer.m_FileID, pointer.m_PathID)
    if key not in seen:
        seen[key] = pointer.deref_parse_as_object().m_ClassName
    return seen[key]


def _behaviour(obj, prefix: str, tr, seen: dict):
    try:
        if _typetreeless(obj):
            env = obj.assets_file.environment
            if env.typetree_generator is None:
                return []
            if _class_name(obj, seen) not in _SCRIPT_CLASSES:
                return []
        elif not any(n.m_Name in ("mSource", "m_TableData") for n in obj.serialized_type.node.m_Children):
            return []  # metin alanı yok; nesneyi çözmeye gerek yok
        tree = obj.parse_as_dict()
        slots = [*_i2_slots(tree), *_table_slots(tree)]
        if not slots:
            return []
        # Nesne aynen geri yazılamıyorsa hiç dokunma.
        raw = bytes(obj.get_raw_data())
        same = obj.save_typetree(tree) == raw
        obj.set_raw_data(raw)
    except Exception:  # typetree yok ya da okunamıyor
        return []
    if not same:
        return []
    units, changed = [], False
    for inner, holder, key in slots:
        unit_id, text = prefix + inner, holder[key]
        if not text:
            continue
        units.append(Unit(unit_id, text))
        if tr is not None and unit_id in tr and tr[unit_id] != text:
            holder[key] = tr[unit_id]
            changed = True
    if changed:
        try:
            obj.save_typetree(tree)
        except Exception as exc:
            raise FormatError(f"Unity nesnesi yazılamadı: {exc}") from exc
    return units


def _walk(files, tr=None):
    """Bütün birimleri döndürür; tr verilirse nesneleri yerinde değiştirir."""
    units, seen = [], {}
    for asset in files:
        file_prefix = f"{asset.name}/" if len(files) > 1 else ""
        for obj in list(asset.objects.values()):
            handler = {"TextAsset": _text_asset, "MonoBehaviour": _behaviour}.get(obj.type.name)
            if handler is None:
                continue
            try:
                units += handler(obj, f"{file_prefix}{obj.path_id}/", tr, seen)
            except FormatError:
                raise
            except Exception as exc:
                raise FormatError(f"Unity nesnesi işlenemedi ({obj.path_id}): {exc}") from exc
    return units


def _save(main, files) -> bytes | None:
    """Hiçbir nesne değişmediyse None."""
    if not any(asset.is_changed and any(o.data is not None and bytes(o.data) != _original(o)
                                        for o in asset.objects.values()) for asset in files):
        return None
    try:
        return bytes(main.save(packer="original"))
    except Exception as exc:
        raise FormatError(f"Unity dosyası yazılamadı: {exc}") from exc


def _original(obj) -> bytes:
    obj.reset()
    return bytes(obj.reader.read(obj.byte_size))


def extract(data: bytes, name: str) -> list[Unit]:
    _env, _main, files = _load(data)
    return _walk(files)


def apply(data: bytes, name: str, tr: dict[str, str]) -> bytes:
    _env, main, files = _load(data)
    _walk(files, tr)
    out = _save(main, files)
    return data if out is None else out


def _check_path(path, exists: bool = True) -> str:
    path = os.fspath(path)
    if exists and not os.path.isfile(path):
        raise FormatError(f"Dosya bulunamadı: {path}")
    if re.search(r"\.split\d+$", path):
        raise FormatError("Bölünmüş (.split) Unity dosyaları desteklenmiyor.")
    return path


def extract_path(path, source: bytes | None = None) -> list[Unit]:
    """source: apply_path ile aynı; yamalı oyunda özgün metinler yedekten okunur."""
    with _opened(source, _check_path(path, exists=source is None)) as (_env, _main, files):
        return _walk(files)


def apply_path(path, tr: dict[str, str], source: bytes | None = None) -> bytes:
    """source verilirse içerik oradan (yedekten) gelir; yan dosyalar yine path'in klasöründen."""
    path = _check_path(path, exists=source is None)
    with _opened(source, path) as (_env, main, files):
        _walk(files, tr)
        out = _save(main, files)
    if out is not None:
        return out
    return Path(path).read_bytes() if source is None else source
