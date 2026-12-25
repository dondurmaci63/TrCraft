"""Unity dosyaları (.assets, level*, data.unity3d, .bundle): TextAsset ve bilinen yerelleştirme yapıları.

Yalnız TextAsset, I2 Localization, Unity Localization StringTable ve oyunların kendi yaptığı çok
dilli tablolar (dil sütunları açıkça belli olanlar) değiştirilir; başka hiçbir string alanına
dokunulmaz. .resS/.resource yan dosyaları yazılmaz.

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
# Oyunun kendi dil tablosu olabilecek sınıflar: düzenine bakılır, tablo değilse nesne okunmaz.
_TABLE_CLASS = re.compile(r"text|lang|locali[sz]|transl|string|dialog|subtitle|i18n|l10n", re.I)
_LANGUAGE_LIST = re.compile(r"lang|locale|culture", re.I)
_SYSTEM_ENGLISH, _SYSTEM_LAST = 10, 43  # UnityEngine.SystemLanguage
_ENGLISH = re.compile(r"en|eng|english|en[-_ ]?(us|gb|uk)|english[-_ (].*", re.I)
_OTHER_LANGUAGE = re.compile(
    r"(german|french|spanish|italian|russian|polish|portuguese|japanese|korean|chinese|turkish"
    r"|de|fr|es|it|ru|pl|pt|ja|jp|ko|kr|zh|cn|tr)([-_ ]?(de|fr|es|it|ru|pl|pt|br|jp|kr|cn|tw|hans|hant|simplified|traditional))?",
    re.I,
)
_COMMON_WORDS = re.compile(r"\b(the|you|and|to|of|is|your|for|with|this)\b", re.I)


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

    class Generator(TypeTreeGenerator):
        def get_nodes_up(self, assembly, fullname):
            key = (assembly, fullname)
            if key not in self.cache:
                self.cache[key] = _repaired(super().get_nodes_up(assembly, fullname))
            return self.cache[key]

    generator = Generator(version)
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


def _repaired(node):
    """Üreticinin iki yanlışı: string[] alanına "string" der; m_Enabled'dan sonraki hizalamayı yazmaz.

    UnityPy düğüm türünü kurulurken sakladığı için alanı değiştirmek yetmez, düğüm yeniden kurulur.
    """
    kind, flag, element = node.m_Type, node.m_MetaFlag, _element(node)
    if kind == "string" and element is not None and element.m_Type != "char":
        kind = "vector"
    if node.m_Level == 1 and node.m_Name == "m_Enabled":
        flag = (flag or 0) | 0x4000
    return type(node)(
        node.m_Level, kind, node.m_Name, node.m_ByteSize, node.m_Version,
        [_repaired(child) for child in node.m_Children], m_MetaFlag=flag,
    )


def _element(node):
    """Dizi alanının öğe düğümü; alan dizi değilse None."""
    if len(node.m_Children) != 1 or node.m_Children[0].m_Type != "Array":
        return None
    return node.m_Children[0].m_Children[-1]


def _is_string(node) -> bool:
    return node is not None and node.m_Type == "string"


def _table_fields(node):
    """Oyunun kendi dil tablosu: (satırlar, metin dizisi, dil listesi) ya da (satırlar, İngilizce alan, None)."""
    fields = [(child.m_Name, _element(child)) for child in node.m_Children if child.m_Type != "string"]
    languages = [
        name for name, item in fields
        if item is not None and _LANGUAGE_LIST.search(name) and item.m_Type in ("int", "string")
    ]
    for rows, item in fields:
        if item is None or item.m_Type == "string":
            continue
        lists = [c.m_Name for c in item.m_Children if c.m_Type != "string" and _is_string(_element(c))]
        if len(languages) == 1 and len(lists) == 1:
            return rows, lists[0], languages[0]
        texts = [c.m_Name for c in item.m_Children if c.m_Type == "string"]
        english = [name for name in texts if _ENGLISH.fullmatch(name.removeprefix("m_"))]
        if len(english) == 1 and any(_OTHER_LANGUAGE.fullmatch(name.removeprefix("m_")) for name in texts):
            return rows, english[0], None
    return None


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


def _english_column(languages: list) -> int | None:
    if len(languages) < 2 or len(set(languages)) != len(languages):
        return None
    if all(isinstance(value, int) for value in languages):
        if not all(0 <= value <= _SYSTEM_LAST for value in languages) or _SYSTEM_ENGLISH not in languages:
            return None
        return languages.index(_SYSTEM_ENGLISH)
    return next((i for i, value in enumerate(languages) if _ENGLISH.fullmatch(str(value).strip())), None)


def _same_everywhere(values: list[str], column: int) -> bool:
    """Latin harfli bütün dillerde aynı bırakılmış metin özel addır (Buck, Freeburg)."""
    others = [v for i, v in enumerate(values) if i != column and v and all(ord(c) < 0x250 for c in v)]
    return len(others) >= 3 and all(v == values[column] for v in others)


def _own_table_slots(tree: dict, fields, checked: bool = False):
    """Oyunun kendi dil tablosu: yalnız İngilizce sütunu.

    checked: tablo özgün dosyada denetlendi; sütun artık Türkçe olduğundan içeriğe bakmadan bütün satırlar.
    """
    if fields is None:
        return
    rows, texts, languages = tree[fields[0]], fields[1], fields[2]
    if languages is None:
        for number, row in enumerate(rows):
            yield str(number), row, texts
        return
    column = _english_column(tree[languages])
    if column is None:
        return
    width = len(tree[languages])
    found = [(str(i), row[texts]) for i, row in enumerate(rows) if len(row[texts]) == width]
    if checked:
        yield from ((number, values, column) for number, values in found)
        return
    # Dil numaraları oyuna özel olabilir: seçilen sütun gerçekten İngilizce görünmeli.
    score = [sum(bool(_COMMON_WORDS.search(values[i])) for _n, values in found) for i in range(width)]
    if not score[column] or score[column] < max(score):
        return
    names = {number for number, values in found if values[column] and _same_everywhere(values, column)}
    if len(names) * 2 > sum(bool(values[column]) for _n, values in found):
        names = set()  # öteki diller çevrilmemiş, İngilizce ile doldurulmuş
    for number, values in found:
        if number not in names:
            yield number, values, column


def _text_asset(obj, prefix: str, tr, seen: dict, _known):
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


def _script(obj, seen: dict):
    """(bilinen sınıf mı, tablo alanları). Aynı betiği kullanan binlerce nesne için bir kez bakılır."""
    pointer = obj.parse_monobehaviour_head().m_Script
    key = (id(obj.assets_file), pointer.m_FileID, pointer.m_PathID)
    if key not in seen:
        seen[key] = (False, None)  # düzen üretilemezse yeniden deneme
        name = pointer.deref_parse_as_object().m_ClassName
        if name in _SCRIPT_CLASSES:
            seen[key] = (True, None)
        elif _TABLE_CLASS.search(name):
            seen[key] = (False, _table_fields(obj.generate_monobehaviour_node()))
    return seen[key]


def _behaviour(obj, prefix: str, tr, seen: dict, known_ids):
    try:
        if _typetreeless(obj):
            if obj.assets_file.environment.typetree_generator is None:
                return []
            known, fields = _script(obj, seen)
        else:
            node = obj.serialized_type.node
            known = any(n.m_Name in ("mSource", "m_TableData") for n in node.m_Children)
            fields = None if known else _table_fields(node)
        if not known and fields is None:
            return []  # metin alanı yok; nesneyi çözmeye gerek yok
        tree = obj.parse_as_dict()
        slots = [*_i2_slots(tree), *_table_slots(tree)] if known else [*_own_table_slots(tree, fields, known_ids is not None)]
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
        if not text or (fields and known_ids is not None and unit_id not in known_ids):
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


def _walk(files, tr=None, known_ids=None):
    """Bütün birimleri döndürür; tr verilirse nesneleri yerinde değiştirir. known_ids: bkz. reread."""
    units, seen = [], {}
    for asset in files:
        file_prefix = f"{asset.name}/" if len(files) > 1 else ""
        for obj in list(asset.objects.values()):
            handler = {"TextAsset": _text_asset, "MonoBehaviour": _behaviour}.get(obj.type.name)
            if handler is None:
                continue
            try:
                units += handler(obj, f"{file_prefix}{obj.path_id}/", tr, seen, known_ids)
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


def reread(path, patched: bytes, ids: set[str]) -> list[Unit]:
    """Yamalı dosyanın metinleri. ids: özgün dosyadaki birimler; oyunun dil tablosundan yalnız bunlar okunur."""
    with _opened(patched, _check_path(path, exists=False)) as (_env, _main, files):
        return _walk(files, known_ids=ids)


def apply_path(path, tr: dict[str, str], source: bytes | None = None) -> bytes:
    """source verilirse içerik oradan (yedekten) gelir; yan dosyalar yine path'in klasöründen."""
    path = _check_path(path, exists=source is None)
    with _opened(source, path) as (_env, main, files):
        _walk(files, tr)
        out = _save(main, files)
    if out is not None:
        return out
    return Path(path).read_bytes() if source is None else source
