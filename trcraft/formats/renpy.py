"""Ren'Py: .rpa, .rpyc ve .rpy içindeki oyuncu metinleri.

Özgün dosyalar değiştirilmez. Yanlarına, İngilizce -> Türkçe sözlüğünü ekrana
basılırken uygulayan küçük bir .rpy dosyası eklenir; geri alma o dosyayı siler.

Oyun dosyasındaki pickle güvenilmez veridir: hiçbir gerçek sınıf ya da işlev
çözülmez, her ad sahte bir düğüme karşılık gelir.
"""

from __future__ import annotations

import ast
import hashlib
import io
import pickle
import re
import struct
import textwrap
import zlib
from pathlib import Path, PurePosixPath

from ..model import FormatError, Unit
from . import plain

_MAX_SCRIPT = 64 * 1024 * 1024
_MAX_INDEX = 64 * 1024 * 1024
_MAX_PICKLE = 256 * 1024 * 1024
_OWN = "zz_trcraft_"


# --- güvenli pickle --------------------------------------------------------


class _Node:
    """Pickle'daki her nesnenin yerine geçen, hiçbir şey çalıştırmayan düğüm."""

    kind = ""

    def __init__(self, *args, **kwargs):
        if args:
            self.__dict__["_args"] = args

    def __setstate__(self, state):
        if (
            isinstance(state, tuple)
            and len(state) == 2
            and isinstance(state[1], dict)
            and (state[0] is None or isinstance(state[0], dict))
        ):
            self.__dict__.update(state[0] or {})
            self.__dict__.update(state[1])
        elif isinstance(state, dict):
            self.__dict__.update(state)
        else:
            self.__dict__["_state"] = state

    def append(self, item):
        self.__dict__.setdefault("_list", []).append(item)

    def extend(self, items):
        self.__dict__.setdefault("_list", []).extend(items)

    def add(self, item):
        self.append(item)

    def __setitem__(self, key, value):
        self.append((key, value))


class _Expr(str):
    """renpy.ast.PyExpr: ek bilgileri atılmış düz metin."""

    def __new__(cls, text="", *args):
        return super().__new__(cls, text)

    def __setstate__(self, state):
        pass


class _ScriptUnpickler(pickle.Unpickler):
    def __init__(self, data: bytes):
        super().__init__(io.BytesIO(data), encoding="utf-8", errors="surrogateescape")
        self._classes: dict[tuple[str, str], type] = {}

    def find_class(self, module, name):
        if name == "PyExpr":
            return _Expr
        key = (module, name)
        if key not in self._classes:
            self._classes[key] = type("_Fake", (_Node,), {"kind": name})
        return self._classes[key]


def _latin1(text, encoding="latin1"):
    return str(text).encode("latin-1")


class _IndexUnpickler(pickle.Unpickler):
    """.rpa dizini yalnız temel tiplerden oluşur; bytes için kendi eşdeğerlerimizi veririz."""

    def find_class(self, module, name):
        if (module, name) == ("_codecs", "encode"):
            return _latin1
        if module in ("builtins", "__builtin__") and name == "bytes":
            return lambda: b""
        raise pickle.UnpicklingError("izin verilmeyen tür")


def _inflate(data: bytes, limit: int) -> bytes:
    d = zlib.decompressobj()
    out = d.decompress(data, limit)
    if d.unconsumed_tail or not d.eof:
        raise FormatError("Sıkıştırılmış veri bozuk ya da fazla büyük")
    return out


# --- .rpyc -----------------------------------------------------------------


def _rpyc_payload(data: bytes) -> bytes:
    if not data.startswith(b"RENPY RPC2"):
        return _inflate(data, _MAX_PICKLE)
    pos = 10
    while True:
        slot, start, length = struct.unpack_from("<III", data, pos)
        pos += 12
        if slot == 0:
            raise FormatError(".rpyc içinde betik verisi yok")
        if slot == 1:
            return _inflate(data[start : start + length], _MAX_PICKLE)


def _seq(value) -> list | tuple:
    if isinstance(value, (list, tuple)):
        return value
    if isinstance(value, _Node):
        return value.__dict__.get("_list", [])
    return []


def _rpyc_texts(data: bytes) -> list[str]:
    try:
        root = _ScriptUnpickler(_rpyc_payload(data)).load()
        return _walk(root)
    except FormatError:
        raise
    except Exception as e:  # güvenilmez veri: her türlü bozukluk aynı sonuca çıkar
        raise FormatError(".rpyc okunamadı") from e


def _walk(root) -> list[str]:
    found: list[str] = []
    seen: set[int] = set()
    stack = [root]
    while stack:
        o = stack.pop()
        if isinstance(o, str):
            found += _marked(o)
            continue
        if not isinstance(o, (_Node, list, tuple, dict, set, frozenset)) or id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, _Node):
            d = o.__dict__
            kind = type(o).kind
            if kind.startswith("Translate") and d.get("language") is not None:
                continue  # başka bir dilin hazır çevirisi
            if kind in ("Say", "TranslateSay") and isinstance(d.get("what"), str):
                found.append(str(d["what"]))
            elif kind == "Menu":
                for item in _seq(d.get("items")):
                    pair = _seq(item)
                    if pair and isinstance(pair[0], str):
                        found.append(str(pair[0]))
            children = list(d.values())
        elif isinstance(o, dict):
            children = [x for pair in o.items() for x in pair]
        else:
            children = list(o)
        stack.extend(reversed(children))
    return found


# --- .rpy ------------------------------------------------------------------

_MARKED = re.compile(
    r"""(?<![\w.])__?\(\s*([uU]?(?:"(?!"")(?:[^"\\\n]|\\.)*"|'(?!'')(?:[^'\\\n]|\\.)*'))\s*\)"""
)


def _marked(code: str) -> list[str]:
    """Python kodundaki _("...") ve __("...") metinleri."""
    if "_(" not in code:
        return []
    out = []
    for m in _MARKED.finditer(code):
        try:
            out.append(ast.literal_eval(m.group(1)))
        except (ValueError, SyntaxError):
            continue
    return out


def _unescape(raw: str) -> str:
    """Ren'Py'nin betikteki metni ekrana vermeden önce yaptığı dönüşüm."""

    def one(m):
        c = m.group(1)
        if c == "n":
            return "\n"
        if c[0] == "u" and len(c) > 1:
            return chr(int(c[1:], 16))
        return c * 2 if c in "%{[" else c

    return re.sub(r"\\(u[0-9a-fA-F]{1,4}|.)", one, re.sub(r"[ \n\r]+", " ", raw))


def _rpy_texts(data: bytes) -> list[str]:
    text, _, _ = plain.decode(data)
    out = []
    for span in plain._spans_rpy(text, "x.rpy"):
        if not text[: span.start - 1].endswith("_("):
            out.append(_unescape(span.text))
    return out + _marked(text)


# --- .rpa ------------------------------------------------------------------


def _skipped(parts: tuple[str, ...]) -> bool:
    """Hazır çeviriler, Ren'Py'nin kendi dosyaları ve bizim eklediklerimiz."""
    low = [p.lower() for p in parts]
    if "game" in low:
        low = low[len(low) - low[::-1].index("game") :]
    else:
        low = low[-3:]
    return "tl" in low[:-1] or "renpy" in low[:-1] or bool(low and low[-1].startswith(_OWN))


def rpa_index(f) -> tuple[dict, int]:
    """Açık .rpa dosyasının dizini ve anahtarı."""
    head = f.readline(64).split()
    try:
        if head[0] == b"RPA-3.0":
            offset, key = int(head[1], 16), int(head[2], 16)
        elif head[0] == b"RPA-2.0":
            offset, key = int(head[1], 16), 0
        else:
            raise FormatError("Tanınmayan .rpa arşivi (şifreli ya da özel biçim)")
        f.seek(offset)
        packed = f.read(_MAX_INDEX + 1)
        index = _IndexUnpickler(io.BytesIO(_inflate(packed, _MAX_PICKLE)), encoding="latin-1").load()
        if not isinstance(index, dict):
            raise FormatError(".rpa dizini okunamadı")
    except FormatError:
        raise
    except Exception as e:
        raise FormatError(".rpa dizini okunamadı") from e
    return index, key


def _rpa_texts(path: Path) -> list[str]:
    with path.open("rb") as f:
        index, key = rpa_index(f)
        scripts: dict[str, dict[str, list]] = {}
        try:
            for name, chunks in index.items():
                p = PurePosixPath(str(name).replace("\\", "/"))
                ext = p.suffix.lower()
                if ext in (".rpy", ".rpyc") and not _skipped(("game", *p.parts)):
                    scripts.setdefault(str(p.with_suffix("")), {})[ext] = chunks
        except Exception as e:
            raise FormatError(".rpa dizini okunamadı") from e

        found: list[str] = []
        failed = read = 0
        for stem in sorted(scripts):
            # Derlenmiş hali Ren'Py'nin gerçekten çalıştırdığıdır; okunamazsa kaynağa bakılır.
            for ext in (".rpyc", ".rpy"):
                if ext not in scripts[stem]:
                    continue
                try:
                    data = rpa_entry(f, scripts[stem][ext], key)
                    found += _rpyc_texts(data) if ext == ".rpyc" else _rpy_texts(data)
                    read += 1
                    break
                except FormatError:
                    continue
            else:
                failed += 1
    if failed and not read:
        raise FormatError("Arşivdeki betiklerin hiçbiri okunamadı")
    return found


def rpa_entry(f, chunks: list, key: int) -> bytes:
    out = bytearray()
    try:
        for chunk in chunks:
            offset, length = chunk[0] ^ key, chunk[1] ^ key
            start = chunk[2] if len(chunk) > 2 else b""
            if isinstance(start, str):
                start = start.encode("latin-1")
            rest = length - len(start)
            if not 0 <= rest <= _MAX_SCRIPT - len(out):
                raise FormatError("Arşivdeki betik fazla büyük ya da bozuk")
            f.seek(offset)
            body = f.read(rest)
            if len(body) != rest:
                raise FormatError("Arşiv yarım kalmış")
            out += start + body
    except FormatError:
        raise
    except Exception as e:
        raise FormatError(".rpa içindeki betik okunamadı") from e
    return bytes(out)


# --- ortak arayüz ----------------------------------------------------------


def _id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()


def _read(path: Path) -> bytes:
    if path.stat().st_size > _MAX_SCRIPT:
        raise FormatError("Betik dosyası fazla büyük")
    return path.read_bytes()


def extract_path(path: Path) -> list[Unit]:
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in (".rpa", ".rpyc", ".rpy"):
        raise FormatError("Ren'Py dosyası değil")
    if _skipped(path.parts):
        return []
    try:
        if ext == ".rpa":
            texts = _rpa_texts(path)
        elif ext == ".rpyc":
            texts = _rpyc_texts(_read(path))
        else:
            compiled = path.with_suffix(".rpyc")
            if compiled.is_file():
                try:
                    _rpyc_texts(_read(compiled))
                    return []  # aynı betik .rpyc üzerinden sayılıyor
                except FormatError:
                    pass
            texts = _rpy_texts(_read(path))
    except OSError as e:
        raise FormatError("Dosya okunamadı") from e
    return [Unit(_id(t), t) for t in dict.fromkeys(texts) if t.strip()]


def sidecar(rel: str) -> str:
    p = PurePosixPath(rel.replace("\\", "/"))
    digest = hashlib.sha1(str(p).encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return str(p.parent / f"{_OWN}{digest}.rpy")


# Üretilen kod Python 2 ve 3 Ren'Py'de çalışmalı.
_SCRIPT = """\
# TrCraft tarafından eklendi. Bu dosyayı ve .rpyc eşini silmek oyunu özgün haline döndürür.
init 999 python:
    import os as _trcraft_os

    def _trcraft_install(table):
        # Ren'Py tanımadığı config değişkenlerinde hata verir; ortak sözlük bu yüzden kendi adıyla durur.
        shared = globals().get("_trcraft_table")
        if shared is None:
            shared = globals()["_trcraft_table"] = {{}}

            def hook(old):
                def translate(text):
                    text = shared.get(text, text)
                    return text if old is None else old(text)

                return translate

            for name in ("say_menu_text_filter", "replace_text"):
                try:
                    setattr(config, name, hook(getattr(config, name)))
                except Exception:  # eski Ren'Py sürümünde bu ayar yok
                    pass
        shared.update(table)

    # .rpy silinip .rpyc eşi kalırsa (geri alma) çeviri uygulanmaz.
    try:
        _trcraft_me = _trcraft_os.path.join(config.basedir, renpy.get_filename_line()[0])
        if _trcraft_me.endswith(".rpyc"):
            _trcraft_me = _trcraft_me[:-1]
        _trcraft_orphan = _trcraft_os.path.exists(_trcraft_me + "c") and not _trcraft_os.path.exists(_trcraft_me)
    except Exception:
        _trcraft_orphan = False

    if not _trcraft_orphan:
        _trcraft_install({table})
"""


def _literal(text: str) -> str:
    return "u" + ascii(str(text))


def apply_path(path: Path, tr: dict[str, str]) -> bytes:
    """Eklenecek .rpy dosyasının içeriği."""
    path = Path(path)
    table = {u.text: tr[u.id] for u in extract_path(path) if u.id in tr and tr[u.id] != u.text}
    body = "{%s}" % "".join(f"\n            {_literal(k)}: {_literal(v)}," for k, v in table.items())
    script = _SCRIPT.format(table=body)
    _verify(script, table)
    return script.encode("utf-8")


def _verify(script: str, table: dict[str, str]) -> None:
    code = textwrap.dedent(script.split("init 999 python:\n", 1)[1])
    try:
        tree = ast.parse(code)
        call = tree.body[-1].body[0].value
        if ast.literal_eval(call.args[0]) != table:
            raise FormatError("Üretilen çeviri dosyası denetimi geçemedi")
    except (SyntaxError, ValueError, AttributeError, IndexError, MemoryError, RecursionError) as e:
        raise FormatError("Üretilen çeviri dosyası denetimi geçemedi") from e
