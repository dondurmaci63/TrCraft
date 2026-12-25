"""Hangi yazı tipine Türkçe harf eklenecek, hangi harfler sadeleşecek?"""

from __future__ import annotations

import importlib
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .backup import BackupError
from .model import FontFix

_PROVIDERS = ("ttf", "formats.gmsprite", "formats.unityfont", "formats.renpyfont")
_DRAWN = "formats.gmsprite"  # lacks'i, harfini kendi çizen GameMaker data.win'inin metnine de uygulanır
# Tarayıcıyla çalışan oyunlar (RPG Maker MV/MZ gibi) eksik harfi Windows'un yazı tipinden alır.
_BROWSER = {"nw.dll", "nw_elf.dll", "chrome_100_percent.pak"}
# Yerine yazılacak harfler
_PLAIN = dict(zip("ğĞıİşŞçÇöÖüÜâÂîÎûÛ", "gGiIsScCoOuUaAiIuU", strict=True))


def simplify(text: str, letters: str) -> str:
    """`letters` içindeki harfleri benzer düz harfle değiştirir."""
    return text.translate({ord(c): _PLAIN[c] for c in letters if c in _PLAIN})


@dataclass
class Plan:
    fixes: dict[str, list[FontFix]] = field(default_factory=dict)
    plain: str = ""  # eklenemeyen, metinde sadeleşecek harfler
    drawn: str = ""  # bunlardan GameMaker data.win metninde de sadeleşecekler
    sources: dict[int, str] = field(default_factory=dict)  # id(fix) -> sağlayıcı
    dead: set[tuple[str, str]] = field(default_factory=set)  # (sağlayıcı, grup): biri olmadı, hiçbiri yapılmaz
    dropped: set[str] = field(default_factory=set)  # vazgeçilen dosyalar; önceki yamadan kaldıysa özgününe döner

    def add(self, fix: FontFix, source: str) -> None:
        self.fixes.setdefault(fix.rel, []).append(fix)
        self.sources[id(fix)] = source

    def lose(self, lacks: str, source: str) -> None:
        self.plain = "".join(dict.fromkeys(self.plain + lacks))
        if source == _DRAWN:
            self.drawn = "".join(dict.fromkeys(self.drawn + lacks))

    def drop(self, failed: FontFix, source: str = "") -> None:
        """Olmayan işi (ve grubundakileri) çıkarır, harflerini sadeleşeceklere ekler."""
        source = source or self.sources[id(failed)]
        self.lose(failed.lacks, source)
        self.dropped.add(failed.rel)
        if failed.group:
            self.dead.add((source, failed.group))
        for rel in list(self.fixes):
            for fix in list(self.fixes[rel]):
                if fix is failed or (failed.group and fix.group == failed.group and self.sources[id(fix)] == source):
                    self.lose(fix.lacks, source)
                    self.dropped.add(rel)
                    self.fixes[rel].remove(fix)
            if not self.fixes[rel]:
                del self.fixes[rel]


def plan(game: Path, read: Callable[[str], bytes | None], cancel: threading.Event | None = None) -> Plan:
    """Bütün sağlayıcıların işlerini toplar; her iş özgün dosyada önden denenir, olmayanın harfleri sadeleşir."""
    result = Plan()
    if any(_BROWSER & {f.lower() for f in files} for _folder, _dirs, files in os.walk(game)):
        return result
    tried: dict[str, bytes] = {}  # aynı dosyanın sıradaki işi öncekinin çıktısında denenir
    for source in _PROVIDERS:
        try:
            module = importlib.import_module("." + source, __package__)
            for fix in module.fixes(game, read):
                if cancel and cancel.is_set():
                    return result
                if (source, fix.group) in result.dead:
                    result.drop(fix, source)
                    continue
                try:
                    data = b"" if fix.adds else tried.get(fix.rel)
                    if data is None:
                        data = read(fix.rel)
                    out = fix.apply(data)
                except BackupError:
                    raise
                except Exception:  # FormatError ya da beklenmedik hata: harfler sadeleşir
                    result.drop(fix, source)
                    tried = {}  # bırakılan işin çıktısı sonrakine taşınmasın
                else:
                    result.add(fix, source)
                    tried = {fix.rel: out}  # yalnız son dosya bellekte kalsın
        except BackupError:
            raise
        except Exception:  # sağlayıcının hatası (ya da yokluğu) yamayı düşürmez
            continue
    return result
