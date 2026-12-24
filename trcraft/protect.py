"""Yer tutucuları (%s, {0}, <b>, \\n, renk kodu...) çeviri sırasında korur.

Çeviri servisi bir işareti kaybeder ya da sırasını tehlikeli biçimde bozarsa metin
işaretlerden bölünüp parça parça çevrilir. O yolda işaretler servise hiç gitmez.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable

NEWLINE = r"\r?\n|\\r\\n|\\n"
TOKEN = re.compile(
    r"""
      <[^<>\n]{1,200}>                                  # <b>, <color=#fff>, <br/>
    | \$\{[^{}\n]*\} | \{\{[^{}\n]*\}\} | \{[^{}\n]*\}  # ${x} {{x}} {0} {name}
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
MARK = re.compile(r"\{\s*(\d+)\s*\}")

BatchTranslate = Callable[[list[str]], list[str]]


def tokens(text: str) -> list[str]:
    return re.findall(NEWLINE, text) + TOKEN.findall(text)


def is_safe(source: str, translated: str) -> bool:
    """İşaretlerin hepsi duruyor mu ve sırası önemli olanlar aynı sırada mı?"""
    for number in re.findall(r"(?<![%\w])(\d+)%(?![\w%])", source):  # "90%" Türkçede "%90" yazılır, işaret değildir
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
        result = "".join(row)
        out.append(result if is_safe(source, result) else None)
    return out


def _unmask(text: str, marks: list[str]) -> str | None:
    found = [int(n) for n in MARK.findall(text)]
    if sorted(found) != list(range(len(marks))):
        return None
    return MARK.sub(lambda m: marks[int(m.group(1))], text)
