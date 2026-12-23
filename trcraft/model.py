"""Bütün parçaların ortak kullandığı küçük tipler."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Unit:
    """Çevrilecek tek bir metin. `id` aynı dosyada tektir ve dosya değişmedikçe aynı kalır."""

    id: str
    text: str


class FormatError(Exception):
    """Dosya beklenen biçimde değil ya da güvenle yazılamıyor. Mesaj kullanıcıya gösterilir."""
