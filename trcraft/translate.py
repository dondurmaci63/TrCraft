"""Çeviri servisleri ve önbellek."""

from __future__ import annotations

import html
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import protect

# Ücretsiz ve Pro anahtarların adresi ayrı. ":fx" ile biten anahtar ücretsiz hesabındır.
_GRACE = 10  # bir parça hata verince yoldaki öbür isteklerin beklendiği en uzun süre (sn)
DEEPL_HOSTS = ("https://api-free.deepl.com", "https://api.deepl.com")


# Tek başına anlamı belirsiz sözcüklerin o oyundaki doğru karşılığı
_FIXES = {"10 second ninja x": {"deck": "güverte"}}  # gemi güvertesi, kart destesi değil


class TranslateError(Exception):
    """Çeviri servisi yanıt vermedi. Mesaj kullanıcıya gösterilir."""


class Cancelled(Exception):
    pass


class _HTTPFailure(TranslateError):
    def __init__(self, code: int):
        super().__init__(f"Çeviri servisi hata verdi (kod {code}). Biraz bekleyip tekrar dene.")
        self.code = code


def _post(url: str, data: bytes, headers: dict[str, str], waits: tuple[float, ...] = (2, 5, 15)) -> bytes:
    """Geçici hatalarda bekleyip yeniden dener."""
    for pause in (*waits, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=90) as r:
                if "/sorry/" in r.url:
                    raise _HTTPFailure(429)
                return r.read()
        except urllib.error.HTTPError as e:
            code = 429 if "/sorry/" in (e.url or "") else e.code
            if code not in (429, 500, 502, 503, 504, 529) or pause is None:
                raise _HTTPFailure(code) from e
            after = e.headers.get("Retry-After", "") if e.headers else ""
            if after.isdigit():
                pause = min(max(pause, int(after)), 60)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if pause is None:
                raise TranslateError("Çeviri servisine ulaşılamadı. İnternet bağlantını kontrol et.") from e
        time.sleep(pause)
    raise AssertionError


def _google(texts: list[str], source: str) -> list[str]:
    q = urllib.parse.urlencode({"client": "gtx", "sl": source, "tl": "tr", "dt": "t"})
    body = urllib.parse.urlencode({"q": "\n".join(texts)}).encode()
    raw = _post(
        f"https://translate.googleapis.com/translate_a/single?{q}",
        body,
        {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Mozilla/5.0"},
    )
    try:
        out = "".join(part[0] or "" for part in json.loads(raw)[0]).split("\n")
    except (ValueError, TypeError, IndexError) as e:
        raise TranslateError("Google beklenmedik bir yanıt verdi. Biraz bekleyip tekrar dene.") from e
    if len(out) == len(texts):
        return out
    if len(texts) == 1:
        return [" ".join(out)]
    mid = len(texts) // 2  # satırlar karıştıysa küçük parçalarla yeniden sor
    return _google(texts[:mid], source) + _google(texts[mid:], source)


def _to_xml(text: str) -> str:
    """{0} gibi işaretleri DeepL'in dokunmadığı etiketlere çevirir."""
    return re.sub(r"\{(\d+)\}", r'<x id="\1"/>', html.escape(text, quote=False))


def _from_xml(text: str) -> str:
    return html.unescape(re.sub(r'<x id="(\d+)"\s*(?:/>|>\s*</x>)', r"{\1}", text))


_BAD_KEY = "DeepL anahtarın kabul edilmedi. Ayarlardan kontrol et."


class Translator:
    def __init__(self, cache_path: Path, engine: str = "google", source: str = "en", key: str = "", game: str = ""):
        if engine == "deepl" and not (key and key.isascii() and key.isprintable()):
            raise TranslateError(_BAD_KEY)
        self.engine, self.source, self.key, self.game = engine, source, key, game
        self.notes: list[str] = []
        self._hosts = list(DEEPL_HOSTS if key.endswith(":fx") else DEEPL_HOSTS[::-1])
        self._quota_full = False
        self._lock = threading.Lock()
        self._closed = False
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(cache_path, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS ceviri (k TEXT PRIMARY KEY, v TEXT NOT NULL)")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._db.close()

    def _remember(self, engine: str, texts: list[str], out: list[str]) -> None:
        """Her parça biter bitmez kaydedilir; iş yarıda kalırsa aynı metin için yeniden hak harcanmaz."""
        rows = [(self._cache_key(a, engine), b) for a, b in zip(texts, out)]
        with self._lock:
            if not self._closed:  # vazgeçilen işin geç gelen yanıtı
                with self._db:
                    self._db.executemany("INSERT OR REPLACE INTO ceviri VALUES (?,?)", rows)

    def _cache_key(self, text: str, engine: str) -> str:
        # DeepL oyunun adını bağlam olarak kullanır; bir oyunun çevirisi başka oyuna taşınmaz.
        scope = f"{engine}:{self.game}" if engine == "deepl" else engine
        return f"{scope}|{self.source}|{text}"

    def translate(
        self, texts: list[str], progress: Callable[[float], None] = lambda f: None, cancel: threading.Event | None = None
    ) -> list[str | None]:
        """Yer tutucuları koruyarak çevirir. Önceden çevrilenler internetten istenmez."""
        out = protect.translate_texts(texts, lambda b: self._batch(b, progress, cancel or threading.Event()))
        fixes = _FIXES.get(self.game.casefold(), {})
        return [fixes.get(source, done) for source, done in zip(texts, out, strict=True)]

    def _call(self, chunk: list[str]) -> tuple[str, list[str]]:
        """(kullanılan servis, çeviriler)"""
        if self.engine == "deepl" and not self._quota_full:
            out = self._deepl(chunk)
            if out is not None:
                return "deepl", out
        return "google", _google(chunk, self.source)

    def _deepl(self, texts: list[str]) -> list[str] | None:
        """Aylık karakter hakkı dolduysa None: kalanı Google çevirir."""
        body: dict = {
            "text": [_to_xml(t) for t in texts],
            "target_lang": "TR",
            "tag_handling": "xml",
            "split_sentences": "nonewlines",
            "preserve_formatting": True,
            "model_type": "prefer_quality_optimized",
            "context": f"Menu, dialogue and story texts of the video game {self.game}.",
        }
        if self.source != "auto":
            body["source_lang"] = self.source.upper()
        data = json.dumps(body, ensure_ascii=False).encode()
        headers = {"Content-Type": "application/json", "Authorization": f"DeepL-Auth-Key {self.key}", "User-Agent": "TrCraft"}
        for host in list(self._hosts):
            try:
                raw = _post(f"{host}/v2/translate", data, headers)
                break
            except _HTTPFailure as e:
                if e.code in (401, 403):  # anahtar öbür adresin olabilir
                    with self._lock:
                        if host in self._hosts:
                            self._hosts.remove(host)
                    continue
                if e.code == 456:
                    with self._lock:
                        if not self._quota_full:
                            self._quota_full = True
                            self.notes.append("DeepL'in bu ayki karakter hakkı doldu, kalan metinleri Google Çeviri çevirdi.")
                    return None
                if e.code == 413 and len(texts) > 1:
                    mid = len(texts) // 2
                    left, right = self._deepl(texts[:mid]), self._deepl(texts[mid:])
                    return None if left is None or right is None else left + right
                raise
        else:
            raise TranslateError(_BAD_KEY)
        try:
            out = [_from_xml(t["text"]) for t in json.loads(raw)["translations"]]
        except (ValueError, KeyError, TypeError) as e:
            raise TranslateError("DeepL beklenmedik bir yanıt verdi. Biraz bekleyip tekrar dene.") from e
        return out

    def _batch(self, texts: list[str], progress: Callable[[float], None], cancel: threading.Event) -> list[str]:
        done: dict[str, str] = {}
        for t in texts:  # bu sırada çalışan istek yok, kilit gerekmez
            row = self._db.execute("SELECT v FROM ceviri WHERE k=?", (self._cache_key(t, self.engine),)).fetchone()
            if row:
                done[t] = row[0]
        max_chars, max_items, workers = (6000, 50, 4) if self.engine == "deepl" else (4000, 100, 4)
        chunks: list[list[str]] = []
        size = 0
        for t in texts:
            if t in done:
                continue
            if not chunks or size + len(t) > max_chars or len(chunks[-1]) >= max_items:
                chunks.append([])
                size = 0
            chunks[-1].append(t)
            size += len(t) + 1

        def run(chunk: list[str]) -> dict[str, str]:
            if cancel.is_set():
                raise Cancelled
            used, out = self._call(chunk)
            if len(out) != len(chunk):
                raise TranslateError("Çeviri servisi eksik yanıt verdi. Tekrar dene.")
            self._remember(used, chunk, out)
            return dict(zip(chunk, out))

        if chunks:
            pool = ThreadPoolExecutor(workers)
            pending = {pool.submit(run, chunk) for chunk in chunks}
            try:
                while pending:
                    ready, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                    for future in ready:
                        done.update(future.result())
                    if ready:
                        progress(1 - len(pending) / len(chunks))
                    if cancel.is_set():
                        raise Cancelled
            except TranslateError:
                # Yoldaki istekler de bitip önbelleğe girsin: DeepL onların karakterini zaten saydı.
                pending = {f for f in pending if not f.cancel()}
                until = time.monotonic() + _GRACE
                while pending and not cancel.is_set() and time.monotonic() < until:
                    pending = wait(pending, timeout=0.2).not_done
                raise
            finally:
                pool.shutdown(wait=False, cancel_futures=True)  # takılan istek kullanıcıyı bekletmesin
        return [done[t] for t in texts]
