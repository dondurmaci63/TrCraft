"""Büyük dosya indirme: aynı anda birkaç bağlantı, kaldığı yerden devam, inerken doğrulama.

Parçalar bellekte bekletilip diske hep sırayla yazılır. Bu yüzden yarım dosya her an "baştan şuraya kadar tamam"dır:
devam etmek için ayrı kayıt gerekmez ve dosyanın özeti ikinci kez okumadan çıkar.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

LANES = 8
_SMALL, _LARGE = 2 << 20, 16 << 20  # parça boyu; bağlantı hızlandıkça büyür
_WINDOW = 96 << 20  # sırasını bekleyen parçaların bellekte tutacağı en çok yer
_TRIES = 5  # hiç ilerlemeden üst üste denenecek en çok sayı
_PAUSE = 2.0
_NET = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)


class Stopped(Exception):
    """Kullanıcı vazgeçti."""


class Offline(Exception):
    """Sunucuya ulaşılamadı."""


class Broken(Exception):
    """İnen dosya beklenen dosya değil."""


class Refused(Exception):
    def __init__(self, code: int):
        super().__init__(f"kod {code}")
        self.code = code


class NoRange(Exception):
    """Sunucu ya da aradaki ağ dosyayı parça parça vermiyor."""


def size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def sha_of(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _open(url: str, start: int = 0, end: int | None = None):
    headers = {"User-Agent": "TrCraft"}
    if start or end is not None:
        headers["Range"] = f"bytes={start}-{'' if end is None else end - 1}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)


def _direct(url: str, start: int = 0):
    """Sistem vekilini atlayan bağlantı: bozuk ya da kapalı bir vekil ayarı indirmeyi engellemesin."""
    headers = {"User-Agent": "TrCraft"}
    if start:
        headers["Range"] = f"bytes={start}-"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(urllib.request.Request(url, headers=headers), timeout=30)


def _curl(url: str) -> list[str] | None:
    """Windows'un kendi curl.exe'siyle komut; yoksa ya da adres https değilse None. PATH'te aranmaz."""
    exe = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "curl.exe"
    if sys.platform != "win32" or not url.startswith("https://") or not exe.is_file():
        return None
    safe = ["--fail", "--location", "--proto", "=https", "--proto-redir", "=https", "--silent"]
    slow = ["--connect-timeout", "30", "--speed-limit", "1", "--speed-time", "60"]
    return [str(exe), *safe, *slow, "--user-agent", "TrCraft", url]


def read(url: str) -> bytes:
    """Küçük dosya: olağan yol, vekilsiz bağlantı, sonra curl. Sunucunun HTTP hatası olduğu gibi çıkar."""
    try:
        with _open(url) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code != 407:  # vekil parola istiyorsa öbür yollar denenir
            raise
        first: Exception = e
    except (OSError, http.client.HTTPException) as e:
        first = e
    try:
        with _direct(url) as r:
            return r.read()
    except (OSError, http.client.HTTPException):
        pass
    if command := _curl(url):
        try:
            done = subprocess.run(command, capture_output=True, timeout=90, creationflags=_HIDDEN)
            if done.returncode == 0:
                return done.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    raise first


_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _by_curl(url: str, part: Path, size: int, progress: Callable[[int], None], cancel: threading.Event) -> bool:
    command = _curl(url)
    if not command:
        return False
    try:
        process = subprocess.Popen(
            [*command[:-1], "--continue-at", "-", "--output", str(part), command[-1]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_HIDDEN,
        )
    except OSError:
        return False
    try:
        while process.poll() is None:
            if cancel.wait(0.2):
                raise Stopped
            progress(min(size_of(part), size))
            if size_of(part) > size:
                break
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if size_of(part) > size:
        part.unlink()
        raise Broken
    return process.returncode == 0 and size_of(part) == size


def fetch(url: str, part: Path, size: int, sha: str, progress: Callable[[int], None], cancel: threading.Event) -> None:
    """`part` dosyasını tamamlar ve doğrular; bozuksa siler. Disk hatası OSError olarak çıkar."""
    if size_of(part) > size:
        part.unlink()
    digest = None
    if size - size_of(part) > _SMALL:
        try:
            digest = _parallel(url, part, size, progress, cancel)
        except NoRange:
            pass  # inen kısım diskte; tek bağlantı sürdürür, olmuyorsa sebebini o bildirir
    if digest is None:
        try:
            _single(url, part, size, progress, cancel)
        except (Offline, Refused) as first:
            # İkinci yöntem: vekilsiz bağlantı, o da olmazsa curl. Hiçbiri olmazsa ilk hata bildirilir.
            if isinstance(first, Refused) and first.code != 407:
                raise
            try:
                _single(url, part, size, progress, cancel, _direct)
            except (Offline, Refused):
                if not _by_curl(url, part, size, progress, cancel):
                    raise first from None
        digest = sha_of(part)
    if digest != sha:
        part.unlink()
        raise Broken


def span(url: str, start: int, end: int, stop: threading.Event, got: Callable[[int], None] = lambda n: None) -> bytearray:
    """Dosyanın [start, end) aralığı; bağlantı koparsa kaldığı yerden sürer. Ağ hatasında Offline, sunucu parça vermiyorsa NoRange."""
    data, failures = bytearray(), 0
    while True:
        at = start + len(data)
        error: Exception | None = None
        try:
            with _open(url, at, end) as r:
                if r.status != 206 or not r.headers.get("Content-Range", "").startswith(f"bytes {at}-"):
                    raise NoRange
                while block := r.read1(1 << 18):
                    if stop.is_set():
                        raise Stopped
                    data += block
                    if start + len(data) > end:
                        raise NoRange
                    got(len(block))
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code not in (408, 429):
                raise NoRange from e
            error = e
        except (OSError, http.client.HTTPException) as e:  # burada diske yazılmaz: hepsi ağ hatası
            error = e
        if start + len(data) == end:
            return data
        failures = 0 if start + len(data) > at else failures + 1
        if failures >= _TRIES:
            raise Offline from error
        if stop.wait(_PAUSE * failures):
            raise Stopped


def _parallel(url: str, part: Path, size: int, progress: Callable[[int], None], cancel: threading.Event) -> str:
    """LANES bağlantıyla indirir, dosyanın özetini döndürür."""
    written = asked = received = size_of(part)
    ready: dict[int, bytearray] = {}
    again: list[tuple[int, int]] = []  # bağlantısı kopup kalan parçalar
    lanes, error = LANES, None
    turn, stop = threading.Condition(), threading.Event()

    def count(n: int) -> None:
        nonlocal received
        with turn:
            received += n

    def lane() -> None:
        nonlocal asked, lanes, error
        length = _SMALL
        while True:
            with turn:
                turn.wait_for(lambda: stop.is_set() or again or (asked < size and (asked == written or asked + length - written <= _WINDOW)))
                if stop.is_set():
                    return
                if again:
                    start, end = again.pop()
                else:
                    start, asked = asked, min(size, asked + length)
                    end = asked
            began, arrived = time.monotonic(), []
            try:
                data = span(url, start, end, stop, lambda n: (arrived.append(n), count(n)))
            except Stopped:
                return
            except Exception as e:
                count(-sum(arrived))
                with turn:  # sunucu bu kadar bağlantıyı kaldırmıyor olabilir: bu çekilir, kalanlar sürdürür
                    again.append((start, end))
                    lanes -= 1
                    if not lanes or not isinstance(e, Offline):
                        error = error or e
                    turn.notify_all()
                return
            speed = len(data) / max(time.monotonic() - began, 0.001)
            length = max(_SMALL, min(_LARGE, int(speed * 3)))  # her istek yaklaşık 3 saniye sürsün
            with turn:
                ready[start] = data
                turn.notify_all()

    digest = hashlib.sha256()
    with part.open("ab+") as f:
        f.seek(0)
        while block := f.read(1 << 20):
            if cancel.is_set():
                raise Stopped
            digest.update(block)
        try:
            for _ in range(LANES):  # daemon: takılan bağlantı ne vazgeçmeyi ne de kapanmayı bekletir
                threading.Thread(target=lane, daemon=True).start()
            while written < size:
                with turn:
                    turn.wait_for(lambda: written in ready or error, 0.2)
                    data, now, failure = ready.pop(written, None), received, error
                if cancel.is_set():
                    raise Stopped
                progress(now)
                if data is not None:
                    f.write(data)
                    digest.update(data)
                    with turn:
                        written += len(data)
                        turn.notify_all()
                elif failure:
                    raise failure
        finally:
            stop.set()
            with turn:
                turn.notify_all()
    return digest.hexdigest()


def _single(
    url: str, part: Path, size: int, progress: Callable[[int], None], cancel: threading.Event, opened: Callable | None = None
) -> None:
    failures = 0
    while (start := size_of(part)) != size:
        if start > size:
            part.unlink()
            continue
        error: Exception | None = None
        try:
            with (opened or _open)(url, start) as r:
                resumed = r.status == 206 and r.headers.get("Content-Range", "").startswith(f"bytes {start}-")
                if r.status == 206 and not resumed:
                    part.unlink(missing_ok=True)  # istemediğimiz bir aralık geldi: baştan
                    raise http.client.HTTPException("Content-Range")
                got = start if resumed else 0
                with part.open("ab" if resumed else "wb") as f:
                    while True:
                        if cancel.is_set():
                            raise Stopped
                        try:
                            block = r.read1(1 << 18)
                        except (OSError, http.client.HTTPException) as e:
                            error = e
                            break
                        if not block:
                            break
                        got += len(block)
                        if got > size:
                            break
                        f.write(block)  # disk hatası çağırana çıkar
                        progress(got)
            if got > size:
                part.unlink()
                raise Broken
        except urllib.error.HTTPError as e:
            if e.code == 416:
                part.unlink(missing_ok=True)
            elif e.code < 500 and e.code not in (408, 429):
                raise Refused(e.code) from e
            error = e
        except _NET as e:
            error = e
        if size_of(part) == size:
            return
        failures = 0 if size_of(part) > start else failures + 1
        if failures >= _TRIES:
            raise Offline from error
        if cancel.wait(_PAUSE * failures):
            raise Stopped
