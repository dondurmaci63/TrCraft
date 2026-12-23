"""Uygulamanın kendini güncellemesi.

Açık uygulama kendi dosyalarını değiştiremez. Bu yüzden yeni sürüm önce ayrı bir klasöre iner, oradan `--install` ile
açılır, eski uygulama kapanınca dosyaları değiştirir ve yeni uygulamayı başlatır. Terslik olursa eskisi geri konur.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import __version__

API = "https://api.github.com/repos/dondurmaci63/TrCraft/releases/latest"
ZIP, EXE, INTERNAL = "TrCraft.zip", "TrCraft.exe", "_internal"
UPDATED, FAILED = "--updated", "--update-failed"
_OFFLINE = "Güncelleme sunucusuna ulaşamadım. İnternet bağlantını kontrol edip tekrar dene."
_BROKEN = "İnen güncelleme eksik ya da bozuk, o yüzden kurmadım. Biraz sonra tekrar dene."


class UpdateError(Exception):
    """Mesaj kullanıcıya gösterilir."""


class Stopped(Exception):
    """Kullanıcı vazgeçti."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    sha256: str
    size: int


def installed_exe() -> Path | None:
    """Çalışan TrCraft.exe; kaynak koddan çalışırken None."""
    return Path(sys.executable) if getattr(sys, "frozen", False) else None


def _number(version: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version)
    return tuple(map(int, m.groups())) if m else None


def _open(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "TrCraft"}), timeout=30)


def newer(current: str = __version__) -> Release | None:
    """Yayındaki sürüm bundan yeniyse onu döndürür."""
    try:
        with _open(API) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # henüz yayın yok
            return None
        raise UpdateError(_OFFLINE) from e
    except (OSError, ValueError) as e:
        raise UpdateError(_OFFLINE) from e
    latest, mine = _number(body.get("tag_name") or ""), _number(current)
    if latest is None or mine is None or latest <= mine:
        return None
    asset = next((a for a in body.get("assets", []) if a["name"] == ZIP), None)
    if asset is None:  # yayın hazırlanıyor, dosya henüz yüklenmedi
        return None
    kind, _, sha = (asset.get("digest") or "").partition(":")
    if kind != "sha256" or not sha:
        raise UpdateError(_BROKEN)
    return Release(".".join(map(str, latest)), asset["browser_download_url"], sha.lower(), asset["size"])


def check_writable(folder: Path) -> None:
    probe = folder / f"trcraft-{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise UpdateError(
            f"TrCraft'ın bulunduğu klasöre yazamıyorum: {folder}\nTrCraft klasörünü Belgeler gibi bir yere taşıyıp tekrar dene."
        ) from e


def download(release: Release, staging: Path, progress: Callable[[float], None], cancel: threading.Event) -> Path:
    """İndirir, doğrular, açar. Yeni sürümün .exe yolunu döndürür."""
    _remove(staging)
    staging.mkdir(parents=True, exist_ok=True)
    archive, sha, got = staging / ZIP, hashlib.sha256(), 0
    try:
        with _open(release.url) as r, archive.open("wb") as f:
            while block := r.read(1 << 18):
                if cancel.is_set():
                    raise Stopped
                f.write(block)
                sha.update(block)
                got += len(block)
                progress(min(got / max(release.size, 1), 1.0))
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise UpdateError(_OFFLINE) from e
    if sha.hexdigest() != release.sha256:
        raise UpdateError(_BROKEN)
    with zipfile.ZipFile(archive) as z:
        z.extractall(staging)
    archive.unlink()
    exe = staging / "TrCraft" / EXE
    if not exe.is_file() or not (exe.parent / INTERNAL).is_dir():
        raise UpdateError(_BROKEN)
    if cancel.is_set():
        raise Stopped
    return exe


def start(exe: Path, *args: str, folder: Path | None = None) -> None:
    # Paketli bir uygulama başka bir paketliyi açarken kendi ortamını ona geçirmemeli
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    subprocess.Popen([str(exe), *args], cwd=folder or exe.parent, env=env)


def install(exe: Path, source: Path, wait: float = 30.0) -> None:
    """`exe` ile yanındaki `_internal`'ı `source` klasöründekilerle değiştirir. Hata olursa eskileri yerine koyar.

    Klasördeki başka hiçbir dosyaya dokunmaz: kullanıcı TrCraft'ı dolu bir klasöre açmış olabilir.
    """
    pairs = [(source / INTERNAL, exe.parent / INTERNAL), (source / EXE, exe)]
    if not all(p.exists() for pair in pairs for p in pair):
        raise FileNotFoundError(exe)
    moved: list[Path] = []
    try:
        for new, old in pairs:  # uzun süren kopyalama, çalışan sürüme dokunmadan önce biter
            _remove(_side(old, ".yeni"))
            _remove(_side(old, ".eski"))
            (shutil.copytree if new.is_dir() else shutil.copy2)(new, _side(old, ".yeni"))
        for _, old in pairs:
            _rename(old, _side(old, ".eski"), wait)  # eski uygulama kapanana kadar Windows izin vermez
            moved.append(old)
            _rename(_side(old, ".yeni"), old, wait)
    except OSError:
        for old in reversed(moved):
            if old.exists():
                _rename(old, _side(old, ".yeni"), wait)
            _rename(_side(old, ".eski"), old, wait)
        raise
    finally:
        for _, old in pairs:
            _remove(_side(old, ".yeni"))


def clean(exe: Path, staging: Path, wait: float = 15.0) -> None:
    """Kurulumdan kalanları siler. Kurucu henüz kapanmamış olabilir, o yüzden birkaç kez dener."""
    left = [staging, _side(exe, ".eski"), _side(exe.parent / INTERNAL, ".eski")]
    until = time.monotonic() + wait
    while True:
        for path in left:
            _remove(path)
        if not any(p.exists() for p in left) or time.monotonic() > until:
            return
        time.sleep(0.5)


def _side(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _rename(old: Path, new: Path, wait: float) -> None:
    until = time.monotonic() + wait
    while True:
        try:
            old.rename(new)
            return
        except PermissionError:
            if time.monotonic() > until:
                raise
            time.sleep(0.2)
