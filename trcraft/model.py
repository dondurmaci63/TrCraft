"""Bütün parçaların ortak kullandığı küçük tipler."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Unit:
    """Çevrilecek tek bir metin. `id` aynı dosyada tektir ve dosya değişmedikçe aynı kalır."""

    id: str
    text: str


class FormatError(Exception):
    """Dosya beklenen biçimde değil ya da güvenle yazılamıyor. Mesaj kullanıcıya gösterilir."""


@dataclass
class FontFix:
    """Bir oyun dosyasındaki yazı tipine eksik Türkçe harfleri ekleme işi."""

    rel: str
    lacks: str  # bu iş yapılamazsa oyunda görünmeyecek harfler (hepsi değilse yalnız onlar sadeleşir)
    apply: Callable[[bytes], bytes]  # dosyanın içeriği (metni yamalanmış olabilir) -> harfli hali; olmazsa FormatError
    adds: bool = False  # oyunda olmayan yeni dosya; apply(b"") içeriğini verir
    group: str = ""  # aynı gruptaki işler birlikte yapılır; biri olmazsa hiçbiri yapılmaz
