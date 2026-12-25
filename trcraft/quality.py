"""Makine çevirisinin bilinen hatalarını bulur ve güvenle düzeltilebilenleri düzeltir."""

from __future__ import annotations

import re
from collections import Counter

from . import protect

_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
# Türkçede de sözcük olan İngilizceler (can, her, an, on, at, in, am, as, he) bilerek yok.
_ENGLISH = frozenset(
    "the you your with and of to are was were for this that these those have has not will from they them their there "
    "what when where which who how why would could should been being about into just some any my our we she his "
    "its be by or".split()
)
# Türkçede yinelenmesi doğal sözcükler
_DOUBLES = frozenset(
    "yavaş tek sık adım bir çok güle ha he hah ho hi bay mışıl şıkır tıkır pıtır vızır teker ikişer birer azar uzun kara "
    "yan baş gün zaman parça kat damla sıra renk çeşit dalga küme demet avuç sessiz derin tatlı hızlı usul ağır koşa "
    "kapı ev köşe diz omuz yüz göz el kol ara buram pırıl ışıl tir zangır fokur şırıl çıtır lıkır hop vay hey of oh ah "
    "tik tak vız vızz bip pat güm şap miyav hav mee möö cik için parlak sulu hemen".split()
)
_FOLD = str.maketrans("çğıöşü", "cgiosu")
_DOUBLES_FOLDED = frozenset(w.translate(_FOLD) for w in _DOUBLES)  # harfleri sadeleşmiş metin de tanınsın
_LATIN = re.compile(r"(?:(?<![oi])us|um|is|ii|ae|ere|ens|arum|orum)$")  # tür adının ikinci sözcüğünde güçlü Latince sonlar
_LATINISH = re.compile(r"(?:us|um|is|ii|ae|ere|ens|a|o|ex|ox|ix)$")
_GENUS = re.compile(r"(?:us|is|um|ia|ae|a|o)$")
_LATIN_NAME = re.compile(r"[A-Z][a-z]*(?:us|um|is|a|ae|ens|are|ere|ire)")
_NOT_LATIN = frozenset(
    "bonus status virus focus campus cactus crisis basis axis tennis analysis minus plus radius bus this his thus items maximum "
    "minimum medium museum album stadium premium platinum titanium uranium sodium helium drum forum serum vacuum "
    "sphere here there "
    "where were mere open happens listens green queen seventeen kitchen extra ultra mega data area idea camera banana".split()
)
_BINOMIAL = re.compile(r"\s*([A-Z][a-z]{3,}) ([A-Za-z][a-z]{2,})\s*")
_SMALL_WORDS = frozenset("ve ile veya ya de da ki için mi mı mu mü".split())


def lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def upper(text: str) -> str:
    return text.replace("i", "İ").replace("ı", "I").upper()


def species(texts: list[str]) -> set[str]:
    """Latince tür adları ("Apis caducus"): hiç çevrilmez. Kuşkuda kalan ad listeye girmez."""
    pairs = {t: m.groups() for t in texts if (m := _BINOMIAL.fullmatch(t))}
    total = Counter(genus for genus, _ in pairs.values())
    latin = Counter(genus for genus, name in pairs.values() if _LATIN.search(name.lower()))
    latinish = Counter(genus for genus, name in pairs.values() if _LATINISH.search(name.lower()))
    # Aynı ilk sözcükle en az 5 ad, çoğu Latince görünümlüyse o bir cins adıdır ("Apis Paene" de öyle).
    genera = {
        g
        for g, n in total.items()
        if n >= 5 and latin[g] >= 3 and latinish[g] * 2 >= n and _GENUS.search(g) and g.lower() not in _NOT_LATIN
    }

    def is_species(genus: str, name: str) -> bool:
        if genus in genera:
            return True
        if not name.islower() or genus.lower() in _NOT_LATIN or name in _NOT_LATIN:
            return False
        return bool(_GENUS.search(genus) and _LATIN.search(name))

    return {t for t, (genus, name) in pairs.items() if is_species(genus, name)}


_MARKS = re.compile(f"(?:{protect.NEWLINE})|(?x:{protect.TOKEN.pattern})")


def _bare(text: str) -> str:
    return _MARKS.sub(" · ", text)  # işaretin iki yanındaki sözcükler yan yana sayılmasın


def _sentences(text: str) -> int:
    return len(re.findall(r"[^\W\d_][^.!?]*[.!?]+(?=\s|$)", text))


def _doubled(words: list[str]) -> bool:
    return any(a == b for a, b in zip(words, words[1:]))


def problems(source: str, text: str) -> set[str]:
    """Çevirinin neden şüpheli göründüğü; boş küme: şüphe yok."""
    src, out = _bare(source), _bare(text)
    words = _WORD.findall(src)
    found = set()
    if text.strip().casefold() == source.strip().casefold():
        # "He/Him", kod adı, tür adı ve Latince görünümlü özel ad ("Clara Pharus") aynen kalabilir
        m = _BINOMIAL.fullmatch(source)
        name = all(_LATIN_NAME.fullmatch(w) for w in words) or bool(
            m and m.group(2).islower() and _GENUS.search(m.group(1)) and _LATINISH.search(m.group(2))
        )
        if sum(len(w) > 1 for w in words) >= 2 and " " in source.strip() and "_" not in source and not name:
            found.add("aynen")
        return found
    have = {w.lower() for w in words}
    if any(w.lower() in _ENGLISH and w.lower() in have for w in _WORD.findall(out)):
        found.add("ingilizce")
    said = _WORD.findall(lower(out))
    # Yalnız aralarında boşluk olanlar: "Vızz, vızz" yineleme değil
    again = re.findall(r"(?<![\w'’])([^\W\d_]{2,})[ \t]+(?=\1(?![\w'’]))", lower(out))
    doubled = [w for w in again if w.translate(_FOLD) not in _DOUBLES_FOLDED]
    if doubled and not _doubled([w.lower() for w in words]) and len(said) > 1:
        found.add("yineleme")
    a, b = len(src.strip()), len(out.strip())
    if (a >= 40 and b < 0.45 * a) or b > 2.5 * a + 20:
        found.add("uzunluk")
    if _sentences(src) >= 2 and _sentences(out) < _sentences(src) and b < 0.7 * a:
        found.add("cümle")
    return found


def shouted(source: str) -> bool:
    letters = "".join(_WORD.findall(_bare(source)))
    return len(letters) > 3 and letters.isupper()


def titled(source: str) -> bool:
    """Kısa başlık: 2-4 sözcüğün hepsi büyük harfle başlıyor, cümle noktalaması yok."""
    words = _bare(source).split()
    return 2 <= len(words) <= 4 and not re.search(r"[.!?,]", source) and all(w[:1].isupper() for w in words)


def outside_tokens(text: str, change) -> str:
    """change'i yalnız işaretlerin dışındaki parçalara uygular."""
    out, pos = [], 0
    for m in _MARKS.finditer(text):
        out += [change(text[pos : m.start()]), m.group()]
        pos = m.end()
    return "".join(out) + change(text[pos:])


def _recase(source: str, text: str) -> str:
    """Özgün BÜYÜK HARF ya da Başlık ise çeviri de öyle olur (Türkçe i/İ, ı/I ile)."""
    loud = shouted(source)
    if not loud and not titled(source):
        return text
    kept = {w.lower(): w for w in _WORD.findall(_bare(source))}  # çevrilmeyen ad özgün yazımıyla kalır

    def word(m: re.Match) -> str:
        w = m.group()
        if same := kept.get(w.lower()):
            return same
        if loud:
            return upper(w)
        return w if not w.islower() or w in _SMALL_WORDS else upper(w[0]) + w[1:]

    return outside_tokens(text, lambda piece: _WORD.sub(word, piece))  # kesme ekli sözcük tek sayılır


def polish(source: str, text: str) -> str:
    """Büyük/küçük harf, noktalama ve boşluk düzeltmesi. İşaretleri bozacaksa hiç dokunmaz."""
    if text == source:
        return text
    new = _recase(source, text)
    if not re.search(r"\s[?!,;:.]", source):
        new = re.sub(r"(?<=[^\W_])[ \t]+(?=[?!,;:.](?:\s|$|[?!.]))", "", new)
    if "  " not in source:
        new = re.sub(r"(?<=\S) {2,}(?=\S)", " ", new)
    for number in re.findall(r"(?<![%\w.,])(\d+)%(?![\w%])", source):  # Türkçede "%50"
        new = re.sub(rf"(?<![%\w.,]){number} ?%(?![\w%])", f"%{number}", new)
    new = re.sub(r"\bIdol(?=ü|$|\W)", "İdol", new)
    return new if new == text or protect.is_safe(source, new) else text


def unify_terms(done: dict[str, str], terms: dict[str, str]) -> dict[str, str]:
    """Kendi başına da geçen 2-3 sözcüklü ad, cümle içinde İngilizce kaldıysa kendi çevirisiyle değiştirilir."""
    names = {
        s: t
        for s, t in terms.items()
        if re.fullmatch(r"[A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+){1,2}", s) and t and s.lower() not in t.lower()
    }
    out = dict(done)
    for name in sorted(names, key=len, reverse=True):
        pattern = re.compile(rf"(?<![\w'’-]){re.escape(name)}(?![\w'’-])")  # ek almışsa dokunma
        for source, text in out.items():
            if text and source != name and name in text and name in source:
                new = pattern.sub(lambda _m, name=name: names[name], text)
                if new != text and protect.is_safe(source, new):
                    out[source] = new
    return out
