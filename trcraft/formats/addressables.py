"""Unity Addressables: oyun, değişen .bundle dosyasını catalog içindeki CRC sayısıyla karşılaştırıp reddeder.

CRC'nin 0 olması Unity'nin kendi "denetleme" ayarıdır; yamalanan paketin sayısı 0 yapılır.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import struct
from pathlib import Path, PurePosixPath

from ..model import FormatError

_CRC = re.compile(rb'"\0m\0_\0C\0r\0c\0"\0:\0((?:[0-9]\0)+)')
_REASON = "Oyun bu paketin değişip değişmediğini denetliyor ve denetim güvenle kapatılamadı"


def catalog_of(rel: str, game_dir: Path) -> str | None:
    """Paketin bağlı olduğu catalog dosyası. Paket Addressables'a ait değilse None."""
    if not rel.lower().endswith(".bundle"):
        return None
    for folder in PurePosixPath(rel).parents:
        if folder.name.lower() != "aa":
            continue
        for name in ("catalog.json", "catalog.bin"):
            if (game_dir / folder / name).is_file():
                return (folder / name).as_posix()
        raise FormatError(_REASON)
    return None


def without_crc(name: str, data: bytes, bundle_size: int) -> bytes:
    """Aynı uzunlukta, CRC denetimi kapalı catalog. Yeri kesin bulunamazsa FormatError."""
    return _from_json(data) if name.lower().endswith(".json") else _from_bin(data, bundle_size)


def _from_json(data: bytes) -> bytes:
    try:
        old = json.loads(data.decode("utf-8-sig"))["m_ExtraDataString"]
        raw = base64.b64decode(old, validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error) as e:
        raise FormatError(_REASON) from e
    # Kayıtların yeri uzunlukla bulunur: sayı, boşluklarla aynı uzunlukta kalır.
    new = _CRC.sub(lambda m: m.group()[: m.start(1) - m.start()] + "0".ljust(len(m.group(1)) // 2).encode("utf-16-le"), raw)
    if new == raw:
        return data
    text = old.encode()
    if data.count(text) != 1:
        raise FormatError(_REASON)
    return data.replace(text, base64.b64encode(new))


def _from_bin(data: bytes, bundle_size: int) -> bytes:
    """Kayıt: özet yeri, ad yeri, CRC, paket boyutu, ortak ayar yeri (hepsi 4 bayt)."""

    def inside(value: int) -> bool:
        return 0 < value & 0x3FFFFFFF < len(data)  # üstteki iki bit yazı türünü bildirir

    found = []
    size = struct.pack("<I", bundle_size)
    at = data.find(size, 12)
    while at != -1:
        if at + 8 <= len(data):
            digest, name, _crc, _size, common = struct.unpack_from("<5I", data, at - 12)
            if inside(digest) and inside(name) and inside(common):
                found.append(at - 4)
        at = data.find(size, at + 1)
    if len(found) != 1:
        raise FormatError(_REASON)
    return data[: found[0]] + bytes(4) + data[found[0] + 4 :]
