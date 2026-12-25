"""Çeviri servisleri ve önbellek."""

from __future__ import annotations

import html
import http.client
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
from typing import TYPE_CHECKING

from . import protect, quality

if TYPE_CHECKING:  # local.py bu modülü kullanır; çalışırken yalnız gerekince yüklenir
    from . import local
    from .gemma import Gemma
    from .corrections import Corrections

# Ücretsiz ve Pro anahtarların adresi ayrı. ":fx" ile biten anahtar ücretsiz hesabındır.
_GRACE = 10  # bir parça hata verince yoldaki öbür isteklerin beklendiği en uzun süre (sn)
# Şüpheli çevirileri ikinci kez sorma sınırları
_SECOND_SECONDS = 90
_SECOND_MOST = 300  # metin
_SECOND_DEEPL = 10_000  # oyun başına ömür boyu DeepL karakteri
DEEPL_HOSTS = ("https://api-free.deepl.com", "https://api.deepl.com")


# Tek başına anlamı belirsiz yazıların o oyundaki doğru karşılığı. Bu oyun bir gemide geçiyor.
_FIXES = {
    "10 second ninja x": {
        "deck": "güverte",
        "engine room": "makine dairesi",
        "We need to get to the engine room and stop this.": "Makine dairesine gidip bunu durdurmalıyız.",
        "You been to the engine room yet?": "Makine dairesine uğradın mı?",
        "Legacy Levels": "Eski Seviyeler",
        "Three star all Legacy levels.": "Tüm Eski Seviyelerde üç yıldız al.",
        "costume dept.": "kostüm bölümü",
    }
}


class TranslateError(Exception):
    """Çeviri servisi yanıt vermedi. Mesaj kullanıcıya gösterilir."""


class Cancelled(Exception):
    pass


class _Unreachable(TranslateError):
    pass


class _HTTPFailure(TranslateError):
    def __init__(self, code: int):
        super().__init__(f"Çeviri servisi hata verdi (kod {code}). Biraz bekleyip tekrar dene.")
        self.code = code


def _post(url: str, data: bytes | None, headers: dict[str, str], waits: tuple[float, ...] = (2, 5, 15)) -> bytes:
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
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            if pause is None:
                raise _Unreachable("Çeviri servisine ulaşılamadı. İnternet bağlantını kontrol et.") from e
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
_QUOTA = "DeepL'in karakter hakkı doldu, kalan metinleri Google Çeviri çevirdi."
_TO_DEEPL = "Google Çeviri takıldı, kalan metinleri DeepL çevirdi."
_FELL_BACK = "İnternetteki servise ulaşamadım, kalan metinleri bilgisayarındaki yerel çeviri çevirdi."
_NO_MODEL = "Yerel çeviri modeli henüz inmemiş. Önce ayarlardan indir."
_DEEPL_BATCH = 50  # DeepL bir istekte en çok bu kadar metin alır
_LOCAL_BATCH = 16  # küçük parça: ilerleme sık kaydedilsin
_STRONG_BATCH, _STRONG_TOGETHER = 8, 4  # güçlü model aynı anda birkaç küçük parçada daha hızlı (gemma.TOGETHER)
_WEAKER = "Güçlü yerel model bu bilgisayarda açılamadı, metinleri küçük yerel model çevirdi. Büyük programları kapatıp yeniden deneyebilirsin."


def _unreachable(error: TranslateError) -> bool:
    """Bağlantı yok ya da servis meşgul/arızalı. Yanlış anahtar gibi hatalar sayılmaz."""
    return isinstance(error, _Unreachable) or (isinstance(error, _HTTPFailure) and (error.code == 429 or error.code >= 500))


def _usable(key: str) -> bool:
    return bool(key) and key.isascii() and key.isprintable()


def _deepl_hosts(key: str) -> tuple[str, ...]:
    return DEEPL_HOSTS if key.endswith(":fx") else DEEPL_HOSTS[::-1]


def deepl_usage(key: str) -> tuple[int, int] | None:
    """(kullanılan, toplam) karakter; öğrenilemezse None. Sormak hak harcamaz."""
    if not _usable(key):
        return None
    for host in _deepl_hosts(key):
        try:
            raw = _post(f"{host}/v2/usage", None, {"Authorization": f"DeepL-Auth-Key {key}", "User-Agent": "TrCraft"}, ())
            usage = json.loads(raw)
            return int(usage["character_count"]), int(usage["character_limit"])
        except _HTTPFailure as e:
            if e.code not in (401, 403):
                return None
        except (TranslateError, ValueError, KeyError, TypeError):
            return None
    return None


class Translator:
    def __init__(
        self,
        cache_path: Path,
        engine: str = "google",
        source: str = "en",
        key: str = "",
        game: str = "",
        model: Path | None = None,
        corrections: Corrections | None = None,
    ):
        if engine == "deepl" and not _usable(key):
            raise TranslateError(_BAD_KEY)
        self.engine, self.source, self.key, self.game = engine, source, key, game
        self.model, self.corrections = model, corrections
        if engine == "local" and not self._model_ready():
            raise TranslateError(_NO_MODEL)
        self._local_model: local.Model | Gemma | None = None
        self._weak = False  # güçlü yerel model çalışmadı, küçüğüyle sürülüyor
        self._model_lock = threading.Lock()
        self._offline = False
        self.notes: list[str] = []
        self._hosts = list(_deepl_hosts(key))
        self._quota_full = False
        self._google_error: TranslateError | None = None  # Google takıldıysa bir daha denenmez
        self._lock = threading.Lock()
        self._closed = False
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(cache_path, timeout=30, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS ceviri (k TEXT PRIMARY KEY, v TEXT NOT NULL)")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._db.close()
            model = self._local_model
        if model:
            model.close()  # çalışan çeviri de hemen kesilir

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
        """Yer tutucuları koruyarak çevirir. Önceden çevrilenler ve elle düzeltilenler servise gönderilmez."""
        manual = self.corrections.manual() if self.corrections else {}
        manual = {s: protect.clean(s, t) for s, t in manual.items()}
        manual = {s: t for s, t in manual.items() if protect.is_safe(s, t)}
        cancel = cancel or threading.Event()
        ready = self._ready([t for t in texts if t not in manual])
        todo = [t for t in texts if t not in manual and t not in ready]
        done = dict(zip(todo, protect.translate_texts(todo, lambda b: self._batch(b, progress, cancel)), strict=True))
        if self.source in ("en", "auto"):
            done = self._second(done, cancel)
            done = {s: t if t is None else quality.polish(s, t) for s, t in done.items()}
            done = quality.unify_terms(done, {**done, **ready, **manual})
        done |= ready | manual
        results = [done[t] for t in texts]
        if self.corrections:
            self.corrections.record({t: done for t, done in zip(texts, results) if done is not None})
        return results

    def _ready(self, texts: list[str]) -> dict[str, str]:
        """Servise sormaya gerek olmayanlar: oyuna özel düzeltme, bilinen menü yazısı, Latince tür adı."""
        ready = {t: v for t, v in _FIXES.get(self.game.casefold(), {}).items() if t in texts}
        if self.source not in ("en", "auto"):
            return ready
        from . import local

        kept = quality.species(texts)
        for t in texts:
            if t in ready:
                continue
            term = local._term(t)
            if term is not None:
                ready[t] = term
            elif t in kept:
                ready[t] = t
        return ready

    def _second(self, done: dict[str, str | None], cancel: threading.Event) -> dict[str, str | None]:
        """Şüpheli çeviriyi yeniden sorar; yalnız daha az şüpheliyse değiştirir. Hata yamayı düşürmez."""
        if self.engine == "local" or self._offline or self._google_error:
            return done
        bad = [s for s, t in done.items() if t is not None and quality.problems(s, t)]
        if not bad:
            return done
        scope = f"ikinci:{self.engine}:{self.game}:{int(_usable(self.key))}|{self.source}|"
        out, left = dict(done), []
        for s in bad:
            with self._lock:
                row = self._db.execute("SELECT v FROM ceviri WHERE k=?", (scope + s,)).fetchone()
            if row is None:
                left.append(s)
            elif len(quality.problems(s, row[0])) < len(quality.problems(s, out[s])) and protect.is_safe(s, row[0]):
                out[s] = row[0]
        stop = threading.Event()

        def ask(source: str) -> str:
            best, complete = out[source], True
            alone = lambda batch: [_google([x], self.source)[0] for x in batch]  # noqa: E731
            steps = [(source, alone)]
            # Aynen kalmış kısa ad büyük olasılıkla özel addır: zorlanıp çevrilmesin, yalnız tek başına sorulur.
            short = len(source.split()) <= 3 and not re.search(r"[.!?]", source) and not quality.shouted(source)
            proper = best == source and short
            if not proper and (quality.shouted(source) or quality.titled(source)):
                calm = quality.outside_tokens(source, str.lower)
                steps.append((re.sub(r"[a-z]", lambda m: m.group().upper(), calm, count=1), alone))
            if not proper and _usable(self.key):
                steps.append((source, self._second_deepl))
            for text, service in steps:
                if stop.is_set() or not quality.problems(source, best):
                    break
                try:
                    found = protect.translate_texts([text], service)[0]
                except Exception:  # ikinci tur isteğe bağlı: eldeki çeviri kalır, sonraki yamada yine denenir
                    complete = False
                    if service is alone:
                        stop.set()
                    continue
                if found is None:
                    continue
                found = quality.polish(source, found)
                if protect.is_safe(source, found) and len(quality.problems(source, found)) < len(quality.problems(source, best)):
                    best = found
            if complete and not stop.is_set():
                with self._lock:
                    if not self._closed:
                        with self._db:
                            self._db.execute("INSERT OR REPLACE INTO ceviri VALUES (?,?)", (scope + source, best))
            return best

        pool = ThreadPoolExecutor(4)
        jobs = {pool.submit(ask, s): s for s in left[:_SECOND_MOST]}
        pending, until = set(jobs), time.monotonic() + _SECOND_SECONDS
        try:
            while pending and time.monotonic() < until:
                ready, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for job in ready:
                    if job.exception() is None:
                        out[jobs[job]] = job.result()
                if cancel.is_set():
                    raise Cancelled
        finally:
            stop.set()
            pool.shutdown(wait=False, cancel_futures=True)
        return out

    def _second_deepl(self, texts: list[str]) -> list[str]:
        """İkinci turun DeepL isteği; oyunun payı ya da anahtarın hakkı bittiyse hata verir."""
        key, size = f"ikinci-harcama|{self.game}", sum(map(len, texts))
        with self._lock:
            row = self._db.execute("SELECT v FROM ceviri WHERE k=?", (key,)).fetchone()
            spent = int(row[0]) if row else 0
            if spent + size > _SECOND_DEEPL:
                raise TranslateError("İkinci tur için DeepL payı doldu.")
            with self._db:
                self._db.execute("INSERT OR REPLACE INTO ceviri VALUES (?,?)", (key, str(spent + size)))
        out = self._deepl(texts)
        if out is None or len(out) != len(texts):
            raise TranslateError(_QUOTA)
        return out

    def _call(self, chunk: list[str], cancel: threading.Event) -> tuple[str, list[str]]:
        """(kullanılan servis, çeviriler)"""
        if self.engine != "local" and not self._offline:
            try:
                return self._online(chunk)
            except TranslateError as e:
                if not (_unreachable(e) and self.source in ("en", "auto") and self._model_ready()):
                    raise
                with self._lock:
                    if not self._offline:  # kalan parçalar servisi bir daha beklemez
                        self._offline = True
                        self.notes.append(_FELL_BACK)
        out = self._local(chunk, cancel)
        return self._local_tag(), out  # adı sonra sorulur: arada küçük modele geçilmiş olabilir

    def _online(self, chunk: list[str]) -> tuple[str, list[str]]:
        if self.engine == "deepl":
            out = self._deepl(chunk)
            if out is not None:
                return "deepl", out
            self._note(_QUOTA)
            return "google", _google(chunk, self.source)
        if self._google_error is None:
            try:
                return "google", _google(chunk, self.source)
            except TranslateError as e:
                self._google_error = e
        return "deepl", self._backup_deepl(chunk, self._google_error)

    def _backup_deepl(self, chunk: list[str], error: TranslateError) -> list[str]:
        """Google takılınca DeepL çevirir. O da olmazsa Google'ın hatası, ne yapılacağı eklenerek yükselir."""
        if not self.key:
            advice = "Ayarlara DeepL anahtarını eklersen böyle durumlarda kalan metinleri DeepL çevirir."
        elif not _usable(self.key):
            advice = _BAD_KEY
        else:
            out: list[str] = []
            try:
                for i in range(0, len(chunk), _DEEPL_BATCH):
                    part = chunk[i : i + _DEEPL_BATCH]
                    done = self._deepl(part)
                    if done is None:
                        advice = "DeepL'in karakter hakkı da dolmuş."
                        break
                    if len(done) == len(part):
                        self._remember("deepl", part, done)
                    out += done
                else:
                    self._note(_TO_DEEPL)
                    return out
            except TranslateError as e:
                advice = _BAD_KEY if str(e) == _BAD_KEY else ""
        if isinstance(error, _Unreachable):  # internet yok; anahtar öğüdü işe yaramaz
            raise error
        kind = _Unreachable if _unreachable(error) else TranslateError
        raise kind(f"{error} {advice}".strip()) from error

    def _note(self, text: str) -> None:
        with self._lock:
            if text not in self.notes:
                self.notes.append(text)

    def _model_ready(self) -> bool:
        if self.model is None:
            return False
        from . import local

        return local.usable(self.model)

    def _local_tag(self) -> str:
        from . import local

        return local.tag(self.model, self._weak)

    def _local(self, texts: list[str], cancel: threading.Event) -> list[str]:
        from . import local

        out: list[str] = []
        while len(out) < len(texts):
            if cancel.is_set():
                raise Cancelled
            if self._weak:
                with self._model_lock:  # küçük model aynı anda tek iş yapar
                    out += self._small(local, texts[len(out) : len(out) + _LOCAL_BATCH])
                continue
            model = self._load(local)
            try:
                if isinstance(model, local.Model):
                    with self._model_lock:
                        out += model.translate(texts[len(out) : len(out) + _LOCAL_BATCH])
                else:
                    out += model.translate(texts[len(out) : len(out) + _STRONG_BATCH])
            except TranslateError:
                if cancel.is_set() or self._closed:
                    raise Cancelled from None
                if isinstance(model, local.Model):
                    raise
                with self._model_lock:
                    if not self._weak:  # aynı anda çalışan başka bir parça çoktan geçmediyse
                        model.close()
                        self._weak, self._local_model = True, None
                        self._note(_WEAKER)
        return out

    def _small(self, local, texts: list[str]) -> list[str]:
        """Güçlü model açılmayınca: küçüğün önceki turda çevirdikleri yeniden çevrilmez."""
        tag, done = local.tag(self.model, True), {}
        with self._lock:
            if self._closed:
                raise Cancelled
            for t in texts:
                if row := self._db.execute("SELECT v FROM ceviri WHERE k=?", (self._cache_key(t, tag),)).fetchone():
                    done[t] = row[0]
        left = [t for t in texts if t not in done]
        if left:
            done.update(zip(left, self._load(local).translate(left), strict=True))
        return [done[t] for t in texts]

    def _load(self, local) -> local.Model | Gemma:
        with self._lock:
            if self._closed:
                raise Cancelled
            if self._local_model is None:
                self._local_model = local.load(self.model, self._weak)
            return self._local_model

    def _deepl(self, texts: list[str]) -> list[str] | None:
        """Karakter hakkı dolduysa None."""
        if self._quota_full:
            return None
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
                    self._quota_full = True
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
        # Google takılınca DeepL'in çevirdikleri de aranır: aynı metin için hak iki kez harcanmasın.
        engines = [self._local_tag()] if self.engine == "local" else ["google", "deepl"] if self.engine == "google" else ["deepl"]
        for t in texts:  # bu sırada çalışan istek yok, kilit gerekmez
            for engine in engines:
                row = self._db.execute("SELECT v FROM ceviri WHERE k=?", (self._cache_key(t, engine),)).fetchone()
                if row:
                    done[t] = row[0]
                    break
        local = (2500, _LOCAL_BATCH, 1)
        if self.engine == "local":
            from .local import tag

            if self._local_tag() != tag(self.model, True):
                local = (2500, _STRONG_BATCH, _STRONG_TOGETHER)
        limits = {"deepl": (6000, _DEEPL_BATCH, 4), "local": local}
        max_chars, max_items, workers = limits.get(self.engine, (4000, 100, 4))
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
            used, out = self._call(chunk, cancel)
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
