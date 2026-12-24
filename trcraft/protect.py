"""Yer tutucuları (%s, {0}, <b>, \\n, renk kodu...) çeviri sırasında korur.

Çeviri servisi bir işareti kaybeder ya da sırasını tehlikeli biçimde bozarsa metin
işaretlerden bölünüp parça parça çevrilir. O yolda işaretler servise hiç gitmez.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable

NEWLINE = r"\r?\n|\\r\\n|\\n"
TOKEN = re.compile(
    r"""
      <[^<>\n]{1,200}>                                  # <b>, <color=#fff>, <br/>
    | \$\{[^{}\n]*\} | \{\{[^{}\n]*\}\} | \{[^{}\n]*\}  # ${x} {{x}} {0} {name}
    | \{(?:[^{}\n]|\{(?:[^{}\n]|\{[^{}\n]*\})*\})*\}    # {n, plural, one {# elma} other {# elma}}
    | \|(?:plural|ordinal|gender|hpp)\([^()\n]*\)       # Unreal: {n}|plural(one=...,other=...)
    | \[[^\[\]\n]{1,80}\]                               # [name], [b], [color=red]
    | %\([\w.]+\)[a-zA-Z]                               # %(isim)s
    | %(?:\d+\$)?[-+0\#]*(?:\d+|\*)?(?:\.\d+)?(?:hh|h|ll|l|z)?[sdiufFeEgGxXcp@](?![a-zA-Z])
    | %\d+ | %% | %\w+%                                 # %1, %%, %PLAYER%
    | \$\w+(?:\|[^$\s]*)?\$ | §.                        # Paradox: $VAR$, §Y
    | \\[A-Za-z]{1,8}(?:\[[^\[\]\n]*\]|<[^<>\n]*>)      # RPG Maker: \V[1], \N<Ad>
    | \\[{}.|!><^$\\"'] | \\[GgtrabfvW](?![a-zA-Z])     # \. \! \G \t \"
    | \\u[0-9a-fA-F]{4}
    | &(?:[a-zA-Z]{2,8}|\#\d+);                         # &nbsp;
    | \^\d | https?://\S+
    | [\u2190-\u23ff\u2460-\u27bf\ue000-\uf8ff]          # ◆ ▵ ⑬: çoğu oyunda tuş ya da eşya simgesi
    """,
    re.X,
)
_ORDERED = re.compile(r"%[^\d%(]|<|\{\}|§|\[/|%\d+[a-zA-Z.]")
_MULTILINE_ICU = re.compile(r"\{\s*\w+\s*,\s*(?:plural|select|selectordinal)\b")
MARK = re.compile(r"\{\s*(\d+)\s*\}")

BatchTranslate = Callable[[list[str]], list[str]]


def tokens(text: str) -> list[str]:
    return re.findall(NEWLINE, text) + TOKEN.findall(text)


# Çevirmenin kendiliğinden eklediği, oyunun yazı tipinde ya da dosya biçiminde sorun çıkaran işaretler.
_HIDDEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\xad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\ufffd]")
_PLAIN_MARKS = {
    "\t": " ", "\x85": " ", "\u2028": " ", "\u2029": " ", "\xa0": " ", "\u2009": " ", "\u202f": " ",
    "’": "'", "‘": "'", "‚": "'", "‹": "'", "›": "'", "…": "...", "–": "-", "—": "-", ";": ",",
}  # fmt: skip
_QUOTES = "“”„«»"
_SAME = "{}[]<>|\\^"  # sayısı değişirse metni okuyan kod şaşar
_NOT_MORE = "~@#$_=`*&%"


def clean(source: str, text: str) -> str:
    """Özgün metinde olmayan tırnak ve görünmez karakterleri zararsız eşlerine çevirir. İşaretlere dokunmaz.

    Bazı oyunlar metni kaçışsız biçimde başka bir dosyanın içine yapıştırır; tek bir yeni çift tırnak oyunu kapatır.
    """
    bare = TOKEN.sub("", source)
    curly = "“" in bare
    opened = False

    def fix(part: str) -> str:
        nonlocal opened
        part = unicodedata.normalize("NFC", part.replace("i\u0307", "i"))
        part = _HIDDEN.sub(lambda m: m.group() if m.group() in source else "", part)
        out = []
        for ch in part:
            if ch in _QUOTES and ch not in bare:
                ch = '"'
            if ch == '"' and '"' not in bare:
                ch = ("”" if opened else "“") if curly else "'"
                opened = not opened
            elif ch in _PLAIN_MARKS and ch not in bare:
                ch = _PLAIN_MARKS[ch]
            out.append(ch)
        return "".join(out)

    out, pos = [], 0
    for m in TOKEN.finditer(text):
        out += [fix(text[pos : m.start()]), m.group()]
        pos = m.end()
    return "".join(out) + fix(text[pos:])


_FIRST = re.compile(r"[\s\"'“‘(¿¡*-]*([^\W\d_])")


def tidy(source: str, text: str) -> str:
    """clean + cümle başındaki büyük harf ('Beekeeper' -> 'arıcı' değil 'Arıcı')."""
    text = clean(source, text)
    a, b = _FIRST.match(source), _FIRST.match(text)
    if a and b and a.group(1).isupper() and b.group(1).islower():
        big = {"i": "İ", "ı": "I"}.get(b.group(1), b.group(1).upper())
        text = text[: b.start(1)] + big + text[b.end(1) :]
    return text


def changed_marks(source: str, translated: str) -> list[str]:
    """Metni okuyan kodun özel anlam verebileceği, sayısı değişmiş karakterler."""
    return [c for c in _SAME if source.count(c) != translated.count(c)] + [
        c for c in _NOT_MORE if translated.count(c) > source.count(c)
    ]


def is_safe(source: str, translated: str) -> bool:
    """İşaretlerin hepsi duruyor mu ve sırası önemli olanlar aynı sırada mı?"""
    if source == translated:
        return True
    if changed_marks(source, translated) or _MULTILINE_ICU.search(TOKEN.sub("", source)):
        return False
    for number in re.findall(r"(?<![%\w])(\d+(?:-\d+)?)%(?![\w%])", source):  # "90%" Türkçede "%90" yazılır, işaret değildir
        if f"%{number}" not in TOKEN.findall(source):
            translated = re.sub(rf"%{number}(?!\d)", f"{number}% ", translated, count=1)
    a, b = tokens(source), tokens(translated)
    if Counter(a) != Counter(b):
        return False
    return [t for t in a if _ORDERED.match(t)] == [t for t in b if _ORDERED.match(t)]


def _split_edges(line: str) -> tuple[str, str, str]:
    """Baştaki ve sondaki boşluk/işaretleri ayırır: '<b>Selam</b>' -> '<b>', 'Selam', '</b>'."""
    start, end = 0, len(line)
    spans = [m.span() for m in TOKEN.finditer(line)]
    while start < end:
        if line[start].isspace():
            start += 1
        elif spans and spans[0][0] == start:
            start = spans.pop(0)[1]
        else:
            break
    while end > start:
        if line[end - 1].isspace():
            end -= 1
        elif spans and spans[-1][1] == end:
            end = spans.pop()[0]
        else:
            break
    return line[:start], line[start:end], line[end:]


def _words(piece: str) -> tuple[str, str, str]:
    """', you have ' -> ', ', 'you have', ' '. Kenardaki noktalama işarete yapışık kalmalı."""
    m = re.match(r"([^\w]*)(.*?)(\s*)$", piece, re.S)
    return m.group(1), m.group(2), m.group(3)


def _has_letters(s: str) -> bool:
    return any(c.isalpha() for c in s)


def translate_texts(texts: list[str], batch: BatchTranslate) -> list[str | None]:
    """Metinleri çevirir. Güvenle çevrilemeyen metin için None döner (özgün hali kalmalı)."""
    lines: list[list[str]] = [re.split(f"({NEWLINE})", t) for t in texts]
    jobs: dict[str, str] = {}  # maskeli metin -> çeviri
    plan: list[list] = []
    for parts in lines:
        row = []
        for i, part in enumerate(parts):
            if i % 2 or not _has_letters(TOKEN.sub("", part)):
                row.append(part)
                continue
            pre, core, post = _split_edges(part)
            marks: list[str] = []
            masked = TOKEN.sub(lambda m: marks.append(m.group()) or f"{{{len(marks) - 1}}}", core)
            jobs[masked] = ""
            row.append((pre, core, post, masked, marks))
        plan.append(row)
    keys = list(jobs)
    jobs = dict(zip(keys, batch(keys), strict=True))

    # İkinci tur: işareti bozulan satırlar parça parça çevrilir.
    retry: dict[str, str] = {}
    for row in plan:
        for i, item in enumerate(row):
            if isinstance(item, str):
                continue
            pre, core, post, masked, marks = item
            done = _unmask(jobs[masked], marks)
            if done is not None:
                done = tidy(core, done)
            if done is not None and done.strip() and is_safe(core, done):
                row[i] = pre + done.strip() + post
            else:
                for piece in re.split(r"\{\d+\}", masked):
                    if _has_letters(piece):
                        retry[_words(piece)[1]] = ""
    if retry:
        keys = list(retry)
        retry = dict(zip(keys, batch(keys), strict=True))

    out: list[str | None] = []
    for source, row in zip(texts, plan, strict=True):
        for i, item in enumerate(row):
            if isinstance(item, str):
                continue
            pre, core, post, masked, marks = item
            built = [pre]
            for n, piece in enumerate(re.split(r"\{(\d+)\}", masked)):
                if n % 2:
                    built.append(marks[int(piece)])
                elif _has_letters(piece):
                    lead, words, trail = _words(piece)
                    built.append(lead + retry[words].strip() + trail)
                else:
                    built.append(piece)
            row[i] = "".join(built) + post
        result = clean(source, "".join(row))
        out.append(result if is_safe(source, result) else None)
    return out


def _unmask(text: str, marks: list[str]) -> str | None:
    found = [int(n) for n in MARK.findall(text)]
    if sorted(found) != list(range(len(marks))):
        return None
    return MARK.sub(lambda m: marks[int(m.group(1))], text)
