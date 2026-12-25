"""Düz metin tabanlı oyun dosyaları.

Dosya baştan yazılmaz: çevrilecek metinlerin yeri bulunur ve yalnız o aralıklar
değiştirilir. Böylece yorumlar, boşluklar ve dokunulmayan her şey aynen kalır.
Birim kimliği (id), metnin çözülmüş dosyadaki başlangıç konumudur.
"""

from __future__ import annotations

import codecs
import html
import json
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePath

from ..model import FormatError, Unit

EXTENSIONS = {
    ".json", ".csv", ".tsv", ".po", ".srt", ".vtt", ".ini", ".properties", ".lang", ".loc",
    ".strings", ".xml", ".resx", ".yml", ".yaml", ".rpy", ".txt",
}  # fmt: skip


@dataclass
class Span:
    start: int
    end: int
    text: str
    encode: Callable[[str], str]


# --- kodlama ---------------------------------------------------------------


def decode(data: bytes) -> tuple[str, str, bytes]:
    """(metin, kodlama, BOM). İkili dosyada FormatError."""
    for bom, enc in (
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if data.startswith(bom):
            try:
                return data[len(bom) :].decode(enc), enc, bom
            except UnicodeDecodeError as e:
                raise FormatError("Dosyanın kodlaması bozuk") from e
    if b"\0" in data:
        raise FormatError("Metin dosyası değil")
    try:
        return data.decode("utf-8"), "utf-8", b""
    except UnicodeDecodeError:
        if _japanese(data):
            return data.decode("cp932"), "cp932", b""
        # cp1254, Batı Avrupa kodlamasının Türkçe harfli eşi: kalan baytlar aynen korunur.
        return data.decode("cp1254", "surrogateescape"), "cp1254", b""


def _japanese(data: bytes) -> bool:
    try:
        text = data.decode("cp932")
        return len(re.findall("[\u3041-\u30ff]", text)) > 1 and text.encode("cp932") == data
    except UnicodeError:
        return False


def _ascii(ch: str) -> str:
    """'ğ' -> 'g'. Karşılığı yoksa boş."""
    return unicodedata.normalize("NFKD", ch.replace("ı", "i")).encode("ascii", "ignore").decode()


def _encode(text: str, enc: str, bom: bytes) -> bytes:
    if enc in ("cp1254", "cp932"):
        out = bytearray()
        for ch in text:
            try:
                out += ch.encode(enc, "surrogateescape")
            except UnicodeEncodeError:
                out += _ascii(ch).encode() or b"?"
        return bytes(out)
    return bom + text.encode(enc)


# --- neyin çevrileceği -----------------------------------------------------

_MARKUP = re.compile(r"<[^<>]*>|\{[^{}]*\}|\[[^\[\]]*\]|%[-+0#]*\d*(?:\.\d+)?[a-zA-Z]|\\[a-zA-Z]")
_NOT_TEXT = re.compile(
    r"(?:https?://|www\.)\S+$|[\w.-]+@[\w.-]+$|#?[0-9a-fA-F]{6,}$|\S*[_\\/]\S*$|\S+\.\w{2,5}$|[a-z]+[A-Z]\w*$"
)
_DATA = re.compile(r'\s*(?:\{\s*"[^"]*"\s*:|\[\s*\{\s*")')  # metnin içine gömülü JSON
_WORDS = {"true", "false", "null", "none", "nil", "undefined", "utf-8"}


def _alphabet(text: str) -> bool:
    """Yazı tipinin harf dizisi ("AaBbCc...", "ABCDEF...") ya da simge listesi mi? Çevrilirse oyunun yazısı bozulur."""
    if len(text) < 20:
        return False
    letters = "".join(dict.fromkeys(c for c in text.lower() if "a" <= c <= "z"))
    return "abcdefghijklmnop" in letters or (len(set(text)) > 20 and sum(c.isalpha() for c in text) * 8 < len(text))


def looks_translatable(text: str) -> bool:
    """Oyuncunun okuyacağı bir metin mi, yoksa kimlik/yol/sayı mı?"""
    if _alphabet(text):
        return False
    core = _MARKUP.sub(" ", text).strip()
    if sum(ch.isalpha() for ch in core) < 2 or core.lower() in _WORDS or _DATA.match(text):
        return False
    if " " not in core:
        if _NOT_TEXT.match(core) or (any(c.isdigit() for c in core) and "-" not in core):
            return False
    return True


ENGLISH = {"en", "eng", "english", "en-us", "en-gb", "en_us", "en_gb", "enus", "engb", "en-en", "en_en"}
OTHER_LANGUAGES = {
    "de", "deu", "ger", "german", "de-de", "de_de", "fr", "fra", "fre", "french", "fr-fr", "fr_fr", "fr-ca",
    "es", "spa", "spanish", "es-es", "es_es", "es-mx", "es_mx", "latam", "es-419", "it", "ita", "italian",
    "it-it", "it_it", "pt", "por", "portuguese", "pt-br", "pt_br", "ptbr", "pt-pt", "pt_pt", "brazilian",
    "ru", "rus", "russian", "ru-ru", "ru_ru", "pl", "pol", "polish", "pl-pl", "pl_pl", "ja", "jp", "jpn",
    "japanese", "ja-jp", "ja_jp", "ko", "kor", "kr", "korean", "koreana", "ko-kr", "ko_kr", "zh", "chi", "cn",
    "chinese", "schinese", "tchinese", "zh-cn", "zh_cn", "zh-tw", "zh_tw", "zh-hans", "zh-hant", "zhcn", "zhtw",
    "tr", "tur", "turkish", "tr-tr", "tr_tr", "nl", "dutch", "nl-nl", "nl_nl", "sv", "swedish", "sv-se", "sv_se",
    "da", "danish", "da-dk", "fi", "finnish", "fi-fi", "no", "norwegian", "cs", "cz", "czech", "cs-cz", "cs_cz",
    "hu", "hungarian", "hu-hu", "uk", "ua", "ukrainian", "uk-ua", "uk_ua", "ar", "arabic", "ar-sa", "th", "thai",
    "th-th", "vi", "vietnamese", "ro", "romanian", "bg", "bulgarian", "el", "greek", "id", "indonesian",
    "latin", "simplified chinese", "traditional chinese",
}  # fmt: skip


def language_of(label: str) -> str | None:
    """'en', 'other' ya da None. 'English (US)' ve 'text_en' gibi başlıkları da tanır."""
    s = label.strip().strip('"').lower()
    if s in ENGLISH:
        return "en"
    if s in OTHER_LANGUAGES:
        return "other"
    m = re.match(r"([a-z ]+?)\s*[(\[]", s) or re.search(r"[_.\-\s\[]([a-z]{2,}(?:[-_][a-z]{2})?)\]?$", s)
    if m:
        s = m.group(1).strip()
        return "en" if s in ENGLISH else "other" if s in OTHER_LANGUAGES else None
    return None


_SKIP_KEYS = {
    "id", "guid", "uuid", "key", "type", "path", "file", "filename", "icon", "image", "img", "sprite", "texture",
    "sound", "audio", "sfx", "music", "url", "link", "color", "colour", "font", "class", "tag", "tags", "version",
    "locale", "lang", "language", "code", "event", "script", "prefab", "animation", "scene", "encoding", "format",
    "parent", "ref", "hash", "note", "comment", "author", "translator",
}  # fmt: skip


# --- JSON ------------------------------------------------------------------

_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\],:]|//[^\n]*|/\*.*?\*/|[^\s{}\[\],:"/]+|\s+', re.S)


def _json_strings(text: str) -> Iterator[tuple[tuple, int, int, str]]:
    """Bütün string değerleri (yol, başlangıç, bitiş, metin) olarak gezer. Yorumlara ve fazladan virgüle dayanır."""
    stack: list[list] = []  # [tür, sıradaki anahtar/indis, anahtar bekleniyor mu]
    pos = 0
    while pos < len(text):
        m = _JSON_TOKEN.match(text, pos)
        if not m:
            raise FormatError("JSON okunamadı")
        tok, pos = m.group(), m.end()
        c = tok[0]
        if c.isspace() or (c == "/" and len(tok) > 1):
            continue
        if c in "{[":
            stack.append(["{", None, True] if c == "{" else ["[", 0, False])
        elif c in "}]":
            if not stack or stack.pop()[0] != ("{" if c == "}" else "["):
                raise FormatError("JSON parantezleri uyuşmuyor")
        elif c == ",":
            if stack and stack[-1][0] == "[":
                stack[-1][1] += 1
            elif stack:
                stack[-1][2] = True
        elif c == ":":
            if stack:
                stack[-1][2] = False
        elif c == '"':
            try:
                value = json.loads(tok, strict=False)
            except ValueError as e:
                raise FormatError("JSON metni okunamadı") from e
            if stack and stack[-1][0] == "{" and stack[-1][2]:
                stack[-1][1] = value
            else:
                yield tuple(s[1] for s in stack), m.start(), m.end(), value
    if stack:
        raise FormatError("JSON yarım kalmış")


def _json_encode(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


RPGMAKER_FILE = re.compile(
    r"(Map\d{3}|CommonEvents|Troops|Actors|Classes|Items|Weapons|Armors|Skills|States|Enemies|System)\.json$"
)
_RPG_FIELDS = {"name", "nickname", "profile", "description", "message1", "message2", "message3", "message4"}
_RPG_SYSTEM = {"gameTitle", "terms", "armorTypes", "elements", "equipTypes", "skillTypes", "weaponTypes"}


def _rpgmaker_wanted(root, path: tuple, file: str) -> bool:
    if "parameters" in path:
        i = path.index("parameters")
        node = root
        for p in path[:i]:
            node = node[p]
        code, rest = node.get("code"), path[i + 1 :]
        return (
            (code in (401, 405) and rest == (0,))
            or (code == 102 and len(rest) == 2 and rest[0] == 0)
            or (code == 101 and rest == (4,))
        )
    if file.startswith("System"):
        return path[0] in _RPG_SYSTEM
    if file.startswith("Map"):
        return path == ("displayName",)
    if file.startswith(("CommonEvents", "Troops")):
        return False
    return len(path) == 2 and path[1] in _RPG_FIELDS


def is_rpgmaker(text: str, name: str) -> bool:
    file = PurePath(name).name
    if not RPGMAKER_FILE.match(file):
        return False
    head = text.lstrip()[:200]
    return head.startswith("[") and "null" in head[:20] or '"terms"' in text or '"tilesetId"' in text


# Metin değil oyun verisi olan yaygın JSON biçimleri: iskelet, resim atlası, harita, 3B model.
_JSON_DATA = (("bones", "slots"), ("bones", "skins"), ("frames", "meta"), ("tilesets", "layers"), ("meshes", "accessors"))
_INK_CHOICE = re.compile(
    r'\s*,\s*"/str"(?:\s*,\s*"str"\s*,\s*"\^(?:[^"\\]|\\.)*"\s*,\s*"/str")*\s*,\s*"/ev"\s*,\s*\{\s*"\*"'
)


def _spans_ink(text: str, encode: Callable[[str], str]) -> list[Span]:
    """Derlenmiş Ink hikâyesi: yalnız '^' ile başlayanlar metindir, ötekiler komut ve yer adıdır."""
    out, tag = [], False
    last = ""
    for _path, a, b, value in _json_strings(text):
        if value in ("#", "/#"):
            tag = value == "#"
        # Karşılaştırılan ya da saklanan metin ("evet" gibi) çevrilirse hikâye yanlış dala gider.
        elif value[:1] == "^" and not tag and (last != "str" or _INK_CHOICE.match(text, b)):
            out.append(Span(a, b, value[1:], lambda s: encode("^" + s)))
        last = value
    return out


def _spans_json(text: str, name: str) -> list[Span]:
    escaped = text.isascii() and re.search(r"\\u[0-9a-fA-F]{4}", text)  # dosya bilerek yalnız ASCII
    encode = json.dumps if escaped else _json_encode
    if '"inkVersion"' in text[:400]:
        return _spans_ink(text, encode)
    found = list(_json_strings(text))
    if is_rpgmaker(text, name):
        try:
            root = json.loads(text)
        except ValueError as e:
            raise FormatError("RPG Maker dosyası okunamadı") from e
        file = PurePath(name).name
        found = [f for f in found if _rpgmaker_wanted(root, f[0], file)]
    else:
        if any(all(re.search(rf'"{key}"\s*:\s*[\[{{]', text) for key in pair) for pair in _JSON_DATA):
            raise FormatError("Oyun verisi, metin değil")
        langs = [{language_of(k) for k in f[0] if isinstance(k, str) and k.lower() not in {"id", "no", "it"}} for f in found]
        if any("en" in s for s in langs):
            found = [f for f, s in zip(found, langs) if "other" not in s]
        found = [f for f in found if not _last_key_skipped(f[0])]
    return [Span(a, b, v, encode) for _, a, b, v in found]


def _last_key_skipped(path: tuple) -> bool:
    key = next((p for p in reversed(path) if isinstance(p, str)), "")
    return key.lower() in _SKIP_KEYS


# --- CSV / TSV -------------------------------------------------------------


def _csv_rows(text: str, d: str) -> list[list[tuple[int, int, str]]]:
    rows, row, i, n = [], [], 0, len(text)
    while i <= n:
        start = i
        if i < n and text[i] == '"':
            i += 1
            while True:
                j = text.find('"', i)
                if j < 0:
                    raise FormatError("CSV tırnağı kapanmamış")
                if text[j + 1 : j + 2] == '"':
                    i = j + 2
                    continue
                i = j + 1
                break
            value = text[start + 1 : i - 1].replace('""', '"')
            if i < n and text[i] not in d + "\r\n":
                raise FormatError("CSV tırnakları beklenmedik")
        else:
            while i < n and text[i] not in d + "\r\n":
                i += 1
            value = text[start:i]
        row.append((start, i, value))
        if i < n and text[i] == d:
            i += 1
            continue
        rows.append(row)
        row = []
        if i >= n:
            break
        i += 2 if text[i : i + 2] == "\r\n" else 1
        if i == n:
            break
    return rows


def _unnamed_english(rows: list[list[tuple[int, int, str]]], langs: list[str | None]) -> int:
    """Başlığı boş ya da bozuk İngilizce sütunu: çevirilerin solunda, satırların çoğunu dolduran metinler."""
    if langs.count("other") >= 2:
        best, col = max(
            ((len({r[c][2] for r in rows[1:] if len(r) > c and looks_translatable(r[c][2])}), c) for c in range(1, langs.index("other"))),
            default=(0, 0),
        )  # ilk sütun anahtardır, hiç seçilmez
        if best * 2 > len(rows) - 1:
            return col
    raise FormatError("İngilizce sütunu bulunamadı")


def _spans_csv(text: str, name: str) -> list[Span]:
    first = text.split("\n", 1)[0]
    d = "\t" if name.lower().endswith(".tsv") or "\t" in first else max(",;|", key=first.count)
    if d not in first:
        raise FormatError("Sütun bulunamadı")
    rows = _csv_rows(text, d)
    header = [c[2] for c in rows[0]]
    langs = [language_of(h) for h in header]
    if "en" in langs:
        col, body = langs.index("en"), rows[1:]
    else:
        source = [i for i, h in enumerate(header) if h.strip().lower() in {"text", "source", "value", "string", "dialogue"}]
        if source:
            col, body = source[0], rows[1:]
        elif len(header) == 2 and not all(langs):
            col, body = 1, rows
        else:
            col, body = _unnamed_english(rows, langs), rows[1:]

    # Hiç tırnaklı hücre yoksa oyun satırı büyük olasılıkla ayraçtan düz böler; tırnak eklemek sütunları kaydırır.
    quoted = any(text[a : a + 1] == '"' for row in rows for a, _, _ in row)

    def enc(s: str) -> str:
        if not quoted:
            s = _one_line(s)
            if d == ",":
                s = re.sub(r"\s*,\s*", " ", re.sub(r"(?<=\d),(?=\d)", ".", s))
            s = s.replace(d, {";": ",", "|": "/"}.get(d, " "))
            return re.sub(r'^"+', "", s)
        return '"' + s.replace('"', '""') + '"' if re.search(r'["\r\n]', s) or d in s else s

    def enc_quoted(s: str) -> str:
        return '"' + s.replace('"', '""') + '"'

    return [
        Span(a, b, v, enc_quoted if text[a : a + 1] == '"' else enc)
        for row in body
        if len(row) > col
        for a, b, v in [row[col]]
    ]


# --- satır tabanlı biçimler ------------------------------------------------

_Q = r'"((?:[^"\\]|\\.)*)"'


def _quote_safe(s: str) -> str:
    """Tırnak içindeki ham metin: kaçışlar olduğu gibi durur, yeni gelen çift tırnak kaçırılır."""
    s = re.sub(r'(?<!\\)((?:\\\\)*)"', r'\1\\"', s)
    if len(s) - len(s.rstrip("\\")) & 1:
        s += "\\"
    return s.replace("\r", "").replace("\n", "\\n")


def _one_line(s: str) -> str:
    return re.sub(r"[\r\n]+", " ", s)


_PAIR = re.compile(
    rf"^[ \t]*(?:{_Q}|([^\s=;#\[\]\"/][^=\r\n\t]*?))[ \t]*(?:=[ \t]*|\t+|(?<=\")[ \t]+)(?:{_Q}[ \t]*;?[ \t]*(?:\[[^\]\r\n]*\])?|([^\r\n]*?))[ \t]*\r?$",
    re.M,
)


def _properties(source: str, ascii_only: bool, encode: Callable[[str], str]) -> Callable[[str], str]:
    def run(s: str) -> str:
        if re.search(r"\{\d", source):  # Java MessageFormat: tek kesme işareti sonraki {0}'ı söndürür
            s = s.replace("''", "'").replace("'", "''" if "''" in source or "'" not in source else "'")
        s = encode(s)
        if ascii_only:
            s = "".join(c if c.isascii() else "".join(f"\\u{u:04x}" for u in _utf16(c)) for c in s)
        return s

    return run


def _utf16(ch: str) -> list[int]:
    raw = ch.encode("utf-16-be", "surrogatepass")
    return [int.from_bytes(raw[i : i + 2], "big") for i in range(0, len(raw), 2)]


def _continues(line: str) -> bool:
    """Satır sonundaki tek ters bölü: değer sonraki satırda sürüyor."""
    return bool((len(line) - len(line.rstrip("\\"))) & 1)


def _spans_pairs(text: str, name: str) -> list[Span]:
    out = []
    java = name.lower().endswith(".properties")
    for m in _PAIR.finditer(text):
        if java and (_continues(m.group().rstrip()) or _continues(text[max(0, m.start() - 200) : m.start()].rstrip("\r\n"))):
            continue
        key = (m.group(1) or m.group(2) or "").strip().lower()
        if key in _SKIP_KEYS:
            continue
        if m.group(3) is not None:
            out.append(Span(*m.span(3), m.group(3), _quote_safe))
        elif m.group(4):
            out.append(Span(*m.span(4), m.group(4), _one_line))
    if java:
        for s in out:
            s.encode = _properties(s.text, text.isascii(), s.encode)
    if not out:
        raise FormatError("anahtar=değer satırı yok")
    return out


def _spans_txt(text: str, name: str) -> list[Span]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if any(ln.strip() == "{" for ln in lines):  # Valve biçimi: süslü parantez ve bölüm adları sayılmaz
        lines = [ln for ln in lines if not re.match(r'\s*(?:[{}]|"[^"]*")\s*$', ln)]
    pairs = sum(1 for ln in lines if _PAIR.match(ln))
    if lines and pairs >= max(1, len(lines) * 0.5):
        return _spans_pairs(text, name)
    return [
        Span(m.start(1), m.end(1), m.group(1), _one_line) for m in re.finditer(r"^[ \t]*(\S[^\r\n]*?)[ \t]*\r?$", text, re.M)
    ]


_YAML = re.compile(
    rf"^[ \t]*(?:-[ \t]+)?(?:(\"[^\"\r\n]+\"|'[^'\r\n]+'|[^\s#'\"][^:\r\n]*?):\d*[ \t]+|-[ \t]+)"
    rf"(?:{_Q}|'((?:[^'\r\n]|'')*)'|([^\s\"'|>&*\[{{#!%@`][^\r\n]*?))(?:[ \t]+#[^\r\n]*)?[ \t]*\r?$",
    re.M,
)
_YAML_LINE = re.compile(r"([ \t]*(?:-[ \t]+)*)((?:\"[^\"]*\"|'[^']*'|[^\s#'\"\[{][^:]*?):\d*(?:[ \t]+|$))?(.*)")


def _yaml_multiline(text: str) -> set[int]:
    """Birden çok satıra yayılan değerlerin satır başları. Satır satır değiştirilirse YAML bozulur."""
    lines, pos = [], 0
    for line in text.splitlines(keepends=True):
        lines.append((pos, line.rstrip("\r\n")))
        pos += len(line)
    skip: set[int] = set()
    i = 0
    while i < len(lines):
        start, line = lines[i]
        i += 1
        lead, key, value = _YAML_LINE.match(line).groups()
        value = re.sub(r"^(?:[&!]\S*\s*)+", "", value.strip())  # &ad ve !tür işaretleri değer değildir
        if re.match(r"(?:---|\.\.\.)(?:\s|$)|%", line):
            continue
        if not value or value[0] == "#":
            continue
        base = len(lead) if key else lead.rfind("-") if "-" in lead else len(lead) - 1
        end = i
        if value[0] in "\"'":
            body = re.sub(r"\\.", "", value[1:]) if value[0] == '"' else value[1:].replace("''", "")
            if value[0] in body:
                continue
            while end < len(lines) and value[0] not in lines[end][1]:
                end += 1
            end += 1
        elif value[0] in "[{":
            depth = sum(value.count(c) for c in "[{") - sum(value.count(c) for c in "]}")
            while depth > 0 and end < len(lines):
                depth += sum(lines[end][1].count(c) for c in "[{") - sum(lines[end][1].count(c) for c in "]}")
                end += 1
        else:
            block = value[0] in "|>"
            while end < len(lines):
                nxt = lines[end][1]
                body = nxt.lstrip(" \t")
                if body and (len(nxt) - len(body) <= base or (not block and body[0] == "#")):
                    break
                end += 1
            while end > i and not lines[end - 1][1].strip():
                end -= 1
        if end > i:
            skip.update(p for p, _ in lines[i - 1 : end])
            i = end
    return skip


def _spans_yaml(text: str, name: str) -> list[Span]:
    out = []
    skip = _yaml_multiline(text)
    for m in _YAML.finditer(text):
        if m.start() in skip:
            continue
        if (m.group(1) or "").strip("\"' ").lower() in _SKIP_KEYS:
            continue
        if m.group(2) is not None:
            out.append(Span(*m.span(2), m.group(2), _quote_safe))
        elif m.group(3) is not None:
            out.append(Span(*m.span(3), m.group(3).replace("''", "'"), lambda s: _one_line(s).replace("'", "''")))
        else:
            out.append(Span(*m.span(4), m.group(4), _json_encode))
    if not out:
        raise FormatError("YAML metni yok")
    return out


_RPY = re.compile(
    rf"^[ \t]*(?:(\w+)(?:[ \t]+[\w@-]+)*[ \t]+)?{_Q}[ \t]*(?:(?:with|if)[ \t][^\r\n]*|\([^\r\n]*\))?:?[ \t]*(?:#[^\r\n]*)?\r?$",
    re.M,
)
_RPY_CALL = re.compile(rf"\b_\({_Q}\)")
_RPY_STATEMENTS = {
    "show", "scene", "hide", "image", "play", "stop", "queue", "voice", "define", "default", "jump", "call", "label",
    "style", "transform", "if", "elif", "while", "for", "python", "init", "return", "with", "at", "use", "add", "key",
    "screen", "import", "from", "text", "textbutton", "imagebutton", "background", "font", "old", "new", "translate",
    "action", "hover", "idle", "auto", "ground", "tag", "sound", "music", "on",
}  # fmt: skip


def _spans_rpy(text: str, name: str) -> list[Span]:
    out = {}
    for m in _RPY.finditer(text):
        if m.group(1) not in _RPY_STATEMENTS:
            out[m.start(2)] = Span(*m.span(2), m.group(2), _quote_safe)
    for m in _RPY_CALL.finditer(text):
        out[m.start(1)] = Span(*m.span(1), m.group(1), _quote_safe)
    return [out[k] for k in sorted(out)]


# --- PO --------------------------------------------------------------------

_PO_STR = r'((?:"(?:[^"\\]|\\.)*"[ \t]*\r?\n?[ \t]*)+)'
_PO = re.compile(rf"^(msgid|msgid_plural|msgstr(?:\[\d+\])?)[ \t]+{_PO_STR}", re.M)


def _po_text(raw: str) -> str:
    return "".join(re.findall(_Q, raw))


def _spans_po(text: str, name: str) -> list[Span]:
    out, msgid, plural = [], "", ""
    for m in _PO.finditer(text):
        kind, value = m.group(1), _po_text(m.group(2))
        if kind == "msgid":
            msgid, plural = value, value
        elif kind == "msgid_plural":
            plural = value
        elif msgid:
            end = m.start(2) + len(m.group(2).rstrip())
            source = value or (msgid if kind in ("msgstr", "msgstr[0]") else plural)
            out.append(Span(m.start(2), end, source, lambda s: f'"{_quote_safe(s)}"'))
    return out


# --- altyazı ---------------------------------------------------------------

_CUE = re.compile(r"^[^\r\n]*-->[^\r\n]*\r?\n((?:[^\r\n]*\S[^\r\n]*(?:\r?\n|\Z))+)", re.M)


def _spans_srt(text: str, name: str) -> list[Span]:
    nl = "\r\n" if "\r\n" in text else "\n"
    out = []
    for m in _CUE.finditer(text):
        raw = m.group(1).rstrip("\r\n")
        out.append(
            Span(m.start(1), m.start(1) + len(raw), raw.replace("\r\n", "\n"), lambda s: re.sub(r"\n{2,}", "\n", s).replace("\n", nl))
        )
    if not out:
        raise FormatError("Altyazı satırı yok")
    return out


# --- XML -------------------------------------------------------------------

_XML = re.compile(r"<!--.*?-->|<\?.*?\?>|<!DOCTYPE(?:[^<>\[]|\[.*?\]\s*(?=>))*>|<!\[CDATA\[(.*?)\]\]>|<(/?[\w:.-]+)((?:\"[^\"]*\"|'[^']*'|[^<>\"'])*)>|([^<]+)", re.S)
_XML_ATTR = re.compile(r"\b(text|caption|title|description|tooltip|label)\s*=\s*\"([^\"]*)\"", re.I)


_XML_DATA = re.compile(r"<(?:map|tileset|TextureAtlas|svg|plist|font|skeleton|COLLADA|animation)\b")
_XML_OWN = {"amp", "lt", "gt", "quot", "apos"}


def _xml_text(raw: str, narrow: bool, attribute: bool = False) -> tuple[str, Callable[[str], str]]:
    """(okunan metin, yazma işlevi). DTD'nin tanımladığı &ad; işaretleri olduğu gibi kalır."""
    own = set(re.findall(r"&([A-Za-z_][\w.-]*);", raw)) - _XML_OWN
    text = re.sub(r"&(#\d+|#[xX][0-9a-fA-F]+|amp|lt|gt|quot|apos);", lambda m: html.unescape(m.group()), raw)

    def encode(s: str) -> str:
        s = html.escape(s, quote=attribute).replace("&#x27;", "'")
        for entity in own:
            s = s.replace(f"&amp;{entity};", f"&{entity};")
        if "&#" in raw:
            s = s.replace("\r", "&#13;").replace("\n", "&#10;")
        return "".join(c if c.isascii() else f"&#{ord(c)};" for c in s) if narrow else s

    return text, encode


def _spans_xml(text: str, name: str) -> list[Span]:
    if not text.lstrip().startswith("<"):
        raise FormatError("XML değil")
    root = re.search(r"<[A-Za-z]", text)
    if root and _XML_DATA.match(text, root.start()):
        raise FormatError("Oyun verisi, metin değil")
    declared = re.match(r"\s*<\?xml[^>]*?encoding\s*=\s*[\"']([\w-]+)", text)
    narrow = bool(declared) and not declared.group(1).lower().startswith("utf")

    def cdata(raw: str) -> Callable[[str], str]:
        def encode(s: str) -> str:
            s = s.replace("]]>", "]] >")
            return "".join(c if c.isascii() or c in raw else _ascii(c) for c in s) if narrow else s

        return encode

    out, tag = [], ""
    for m in _XML.finditer(text):
        if m.group(2) is not None:
            tag = m.group(2).lower()
            base = m.start(3)
            for a in _XML_ATTR.finditer(m.group(3)):
                out.append(Span(base + a.start(2), base + a.end(2), *_xml_text(a.group(2), narrow, attribute=True)))
        elif m.group(1) is not None:
            out.append(Span(*m.span(1), m.group(1), cdata(m.group(1))))
        elif m.group(4) and m.group(4).strip() and tag.lstrip("/") not in _SKIP_KEYS:
            raw = m.group(4)
            a = m.start(4) + len(raw) - len(raw.lstrip())
            raw = raw.strip()
            out.append(Span(a, a + len(raw), *_xml_text(raw, narrow)))
    return out


# --- ortak giriş noktaları -------------------------------------------------

_BY_EXT = {
    ".json": _spans_json, ".csv": _spans_csv, ".tsv": _spans_csv, ".po": _spans_po, ".srt": _spans_srt,
    ".vtt": _spans_srt, ".ini": _spans_pairs, ".properties": _spans_pairs, ".lang": _spans_pairs, ".loc": _spans_pairs,
    ".strings": _spans_pairs, ".xml": _spans_xml, ".resx": _spans_xml, ".yml": _spans_yaml, ".yaml": _spans_yaml,
    ".rpy": _spans_rpy, ".txt": _spans_txt,
}  # fmt: skip


def _guess(text: str, name: str) -> list[Span]:
    """Uzantısı olmayan (Unity TextAsset gibi) içerikte biçimi içerikten bulur."""
    head = text.lstrip()[:1]
    if head and head in "{[":
        return _spans_json(text, name)
    if head == "<":
        return _spans_xml(text, name)
    if re.search(r"^msgid ", text, re.M):
        return _spans_po(text, name)
    if "-->" in text[:300]:
        return _spans_srt(text, name)
    try:
        return _spans_csv(text, name)
    except FormatError:
        return _spans_pairs(text, name)


def _spans(text: str, name: str) -> list[Span]:
    return _BY_EXT.get(PurePath(name).suffix.lower(), _guess)(text, name)


def extract(data: bytes, name: str) -> list[Unit]:
    text, _, _ = decode(data)
    return [Unit(str(s.start), s.text) for s in _spans(text, name)]


def apply(data: bytes, name: str, tr: dict[str, str]) -> bytes:
    text, enc, bom = decode(data)
    out, pos = [], 0
    for s in _spans(text, name):
        new = tr.get(str(s.start))
        if new is None or new == s.text:
            continue
        out += [text[pos : s.start], s.encode(new)]
        pos = s.end
    out.append(text[pos:])
    return _encode("".join(out), enc, bom)
