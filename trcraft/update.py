"""Uygulamanın kendini güncellemesi.

Açık uygulama kendi dosyalarını değiştiremez. Bu yüzden yeni sürüm önce ayrı bir klasöre iner, oradan `--install` ile
açılır, eski uygulama kapanınca dosyaları değiştirir ve yeni uygulamayı başlatır. Terslik olursa eskisi geri konur.
"""

from __future__ import annotations

import hashlib
import http.client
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
import zlib
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .fetch import LANES, Broken, NoRange, Offline, Refused, Stopped, fetch, sha_of, span

API = "https://api.github.com/repos/dondurmaci63/TrCraft/releases/latest"
ZIP, EXE, INTERNAL = "TrCraft.zip", "TrCraft.exe", "_internal"
LIST = "TrCraft.json"  # paketteki her dosyanın sha256 özeti; tools/liste.py yazar
_PIECE = 4 << 20
_TAIL = 1 << 20  # ZIP'in içindekiler bölümü buna sığar
UPDATED, FAILED = "--updated", "--update-failed"
_OFFLINE = "Güncelleme sunucusuna ulaşamadım. İnternet bağlantını kontrol edip tekrar dene."
_BROKEN = "İnen güncelleme eksik ya da bozuk, o yüzden kurmadım. Biraz sonra tekrar dene."


class UpdateError(Exception):
    """Mesaj kullanıcıya gösterilir."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    sha256: str
    size: int
    files: tuple[str, str] | None = None  # LIST dosyasının adresi ve özeti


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
    assets = {a["name"]: a for a in body.get("assets", [])}
    if ZIP not in assets:  # yayın hazırlanıyor, dosya henüz yüklenmedi
        return None
    found = {}
    for name in (ZIP, LIST):
        kind, _, sha = (assets.get(name, {}).get("digest") or "").partition(":")
        if kind == "sha256" and sha:
            found[name] = assets[name]["browser_download_url"], sha.lower()
    if ZIP not in found:
        raise UpdateError(_BROKEN)
    return Release(".".join(map(str, latest)), *found[ZIP], assets[ZIP]["size"], found.get(LIST))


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
    part = staging / f"{release.sha256[:16]}.part"
    if staging.is_dir():
        for old in staging.iterdir():
            if old != part:  # yarım kalan aynı güncelleme kaldığı yerden sürer
                _remove(old)
    staging.mkdir(parents=True, exist_ok=True)
    folder, mine = staging / "TrCraft", installed_exe()
    if not (release.files and mine and not part.exists() and _changed_only(release, mine, folder, progress, cancel)):
        _remove(folder)
        try:
            fetch(release.url, part, release.size, release.sha256, lambda got: progress(got / max(release.size, 1)), cancel)
        except (Offline, Refused) as e:
            raise UpdateError(_OFFLINE) from e
        except Broken as e:
            raise UpdateError(_BROKEN) from e
        with zipfile.ZipFile(part) as z:
            z.extractall(staging)
        part.unlink()
    exe = folder / EXE
    if not exe.is_file() or not (folder / INTERNAL).is_dir():
        raise UpdateError(_BROKEN)
    if cancel.is_set():
        raise Stopped
    return exe


def _changed_only(release: Release, exe: Path, folder: Path, progress: Callable[[float], None], cancel: threading.Event) -> bool:
    """Değişmeyen dosyaları kurulu sürümden alır, yalnız değişenleri ZIP'in içinden indirir. Olmazsa False: tamamı iner."""
    assert release.files
    url, sha = release.files
    partial = folder.with_name("parca.zip")
    pool, stop = ThreadPoolExecutor(LANES), threading.Event()

    def finished(jobs: Iterable[Future]) -> set[Future]:
        """Biten işler; takılan bağlantı vazgeçmeyi bekletmez."""
        while not (done := wait(jobs, 0.2, FIRST_COMPLETED).done):
            if cancel.is_set():
                raise Stopped
        return done

    def read_list() -> bytes:
        with _open(url) as r:
            return r.read()

    try:
        raw = finished([pool.submit(read_list)]).pop().result()
        if hashlib.sha256(raw).hexdigest() != sha:
            return False
        wanted: dict[str, str] = json.loads(raw)
        tail = max(0, release.size - _TAIL)
        with partial.open("wb") as f:  # ZIP'in yalnız gereken yerleri dolar, arası boş kalır
            f.seek(tail)
            f.write(finished([pool.submit(span, release.url, tail, release.size, stop)]).pop().result())
        with zipfile.ZipFile(partial) as z:
            entries = {i.filename: i for i in z.infolist() if not i.is_dir()}
            if entries.keys() != {f"TrCraft/{name}" for name in wanted}:
                return False
            starts = sorted(i.header_offset for i in entries.values()) + [z.start_dir]
        end_of = dict(zip(starts, starts[1:]))
        missing = []
        for name, digest in wanted.items():
            if cancel.is_set():
                raise Stopped
            have = exe if name == EXE else exe.parent / name
            if have.is_file() and sha_of(have) == digest:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(have, target)
            else:
                missing.append(entries[f"TrCraft/{name}"])
        total = sum(end_of[i.header_offset] - i.header_offset for i in missing)
        if total > release.size // 2:
            return False  # çoğu değişmiş: tamamını çok bağlantıyla indirmek daha hızlı
        got = 0

        def count(n: int) -> None:
            nonlocal got
            if stop.is_set():
                return
            got += n
            progress(min(got / max(total, 1), 1.0))

        pieces: list[list[int]] = []  # yan yana duranlar tek istekte iner
        for start, end in sorted((i.header_offset, end_of[i.header_offset]) for i in missing):
            if pieces and pieces[-1][1] == start and end - pieces[-1][0] <= _PIECE:
                pieces[-1][1] = end
            else:
                pieces.append([start, end])
        jobs = {pool.submit(span, release.url, a, b, stop, count): a for a, b in pieces}
        with partial.open("r+b") as f:
            while jobs:
                for job in finished(jobs):
                    if cancel.is_set():
                        raise Stopped
                    f.seek(jobs.pop(job))
                    f.write(job.result())
        with zipfile.ZipFile(partial) as z:
            z.extractall(folder.parent, missing)
        return all(sha_of(folder / name) == digest for name, digest in wanted.items())
    except Stopped:
        raise
    except (NoRange, Offline, OSError, ValueError, KeyError, zipfile.BadZipFile, zlib.error, http.client.HTTPException):
        return False
    finally:
        stop.set()
        pool.shutdown(wait=False, cancel_futures=True)
        _remove(partial)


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
