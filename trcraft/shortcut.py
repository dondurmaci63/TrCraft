"""Masaüstü kısayolu. Windows'un kendi arayüzüyle (IShellLink) yapılır; betik ya da komut satırı çalıştırılmaz."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

NAME = "TrCraft.lnk"
_DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"
_SHELL_LINK = "{00021401-0000-0000-C000-000000000046}"
_ISHELLLINK = "{000214F9-0000-0000-C000-000000000046}"
_IPERSISTFILE = "{0000010B-0000-0000-C000-000000000046}"


class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


def _guid(text: str):
    guid = _GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid))
    return ctypes.byref(guid)


def _method(obj: ctypes.c_void_p, index: int, *types):
    """COM nesnesinin tablosundaki `index` sıralı işlev. Hata kodu dönerse OSError verir."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    call = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[index])
    return lambda *args: call(obj, *args)


def _release(obj: ctypes.c_void_p) -> None:
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(obj)


def desktop() -> Path:
    """OneDrive'a taşınmış olsa da gerçek masaüstü klasörü."""
    path = ctypes.c_wchar_p()
    ctypes.oledll.shell32.SHGetKnownFolderPath(_guid(_DESKTOP), 0, None, ctypes.byref(path))
    try:
        return Path(path.value or "")
    finally:
        free = ctypes.windll.ole32.CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(path, ctypes.c_void_p))


def exists() -> bool:
    try:
        return sys.platform == "win32" and (desktop() / NAME).exists()
    except OSError:
        return False


def create(exe: Path, folder: Path | None = None) -> Path:
    """`exe` için masaüstüne (ya da `folder` içine) kısayol koyar, varsa yeniler."""
    ole = ctypes.oledll.ole32
    ctypes.windll.ole32.CoInitialize(None)  # bu iş parçacığında zaten açıksa zararsız
    target = (folder or desktop()) / NAME
    link, file = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        ole.CoCreateInstance(_guid(_SHELL_LINK), None, 1, _guid(_ISHELLLINK), ctypes.byref(link))
        text = wintypes.LPCWSTR
        _method(link, 20, text)(os.fspath(exe))  # SetPath
        _method(link, 9, text)(os.fspath(exe.parent))  # SetWorkingDirectory
        _method(link, 7, text)("Oyunları Türkçe yap")  # SetDescription
        _method(link, 17, text, ctypes.c_int)(os.fspath(exe), 0)  # SetIconLocation
        _method(link, 0, ctypes.c_void_p, ctypes.c_void_p)(_guid(_IPERSISTFILE), ctypes.byref(file))  # QueryInterface
        _method(file, 6, text, wintypes.BOOL)(os.fspath(target), True)  # Save
    finally:
        for obj in (file, link):
            if obj:
                _release(obj)
        ctypes.windll.ole32.CoUninitialize()
    return target
