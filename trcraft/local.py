"""Bilgisayarda çalışan yerel çeviri: modeli indirme ve kullanma.

Model: quickmt/quickmt-en-tr (CC-BY-4.0). translate.py bu modülü yalnız gerekince içeride yükler.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import re
import shutil
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .translate import TranslateError

REVISION = "32ae64a2a1373c6057dac8d641cba8e10d0549c6"
BASE_URL = f"https://huggingface.co/quickmt/quickmt-en-tr/resolve/{REVISION}"
FILES = {  # ad: (boyut, sha256)
    "config.json": (223, "66edc5d58ceb812a41b4b784497001f815c35400884f40984b19de29e1bc3d69"),
    "model.bin": (401699775, "79394af8333ac9a41cda7813cd7e00c3c324e228aac34dcb7d03afce146ef5d2"),
    "source_vocabulary.json": (335254, "d4c23c0b330328199b2bc2dfed7eff3ae8b163314b0ee6d24f8a03f60687b55e"),
    "src.spm.model": (586127, "5c4b6f8bf657c61b0219015022eba70ae06f19c7ae4ac9bd7dbacdb9bafa2ea4"),
    "target_vocabulary.json": (407444, "e8ae340558f907c249f17fd82c002e742b3a0cebb96f2cd72561749cdbaee521"),
    "tgt.spm.model": (604393, "453f064230753d99aecab739b8de017e91836692acd2566812de6f96ffa83f26"),
}
SIZE = sum(size for size, _ in FILES.values())
_DONE = ".tamam"
_TRIES = 5  # hiç ilerlemeden üst üste denenecek en çok sayı
_PAUSE = 2.0
_SPARE = 50_000_000
_OFFLINE = "Yerel çeviri modelini indiremedim. İnternet bağlantını kontrol edip tekrar dene, kaldığım yerden sürdürürüm."
_BROKEN = "İnen model dosyası bozuk çıktı, o yüzden sildim. Tekrar dene."
_DISK = "Model dosyalarını diske yazamadım. Diskte yer olduğunu kontrol edip tekrar dene."
_LOAD = "Yerel çeviri modelini açamadım. Ayarlardan modeli silip yeniden indir."


class ModelError(TranslateError):
    """Mesaj kullanıcıya gösterilir."""


class Stopped(Exception):
    """Kullanıcı vazgeçti."""


def ready(folder: Path) -> bool:
    """Hızlı denetim: indirme bitmiş mi, boyutlar tutuyor mu? sha indirirken bakılır."""
    try:
        if (folder / _DONE).read_text(encoding="utf-8").strip() != REVISION:
            return False
        return all((folder / name).stat().st_size == size for name, (size, _) in FILES.items())
    except (OSError, ValueError):
        return False


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def download(folder: Path, progress: Callable[[float], None], cancel: threading.Event) -> None:
    """Eksik dosyaları indirip doğrular. Yarıda kalan `.part` dosyasından sürer."""
    total = sum(size for size, _ in FILES.values())
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _DONE).unlink(missing_ok=True)
        have = sum(min(max(_size(folder / n), _size(folder / f"{n}.part")), s) for n, (s, _) in FILES.items())
        if shutil.disk_usage(folder).free < total - have + _SPARE:
            raise ModelError(f"Diskte yer yetmiyor: model için yaklaşık {(total - have + _SPARE) // 1_000_000} MB boş yer gerekli.")
        done = 0
        for name, (size, sha) in FILES.items():
            if cancel.is_set():
                raise Stopped
            target, part = folder / name, folder / f"{name}.part"
            if _size(target) != size or _sha(target) != sha:
                _fetch(f"{BASE_URL}/{name}", part, size, lambda got: progress((done + got) / total), cancel)
                if _sha(part) != sha:
                    part.unlink()
                    raise ModelError(_BROKEN)
                os.replace(part, target)
            done += size
            progress(done / total)
        (folder / _DONE).write_text(REVISION, encoding="utf-8")
    except OSError as e:
        raise ModelError(_DISK) from e


def _fetch(url: str, part: Path, size: int, progress: Callable[[int], None], cancel: threading.Event) -> None:
    """`part` dosyasını `size` bayta tamamlar. Bağlantı koparsa kaldığı yerden yeniden dener."""
    failures = 0
    while (start := _size(part)) != size:
        if start > size:
            part.unlink()
            continue
        headers = {"User-Agent": "TrCraft"}
        if start:
            headers["Range"] = f"bytes={start}-"
        error: Exception | None = None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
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
                        f.write(block)  # disk hatası download'da yakalanır
                        progress(got)
            if got > size:
                part.unlink()
                raise ModelError(_BROKEN)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                part.unlink(missing_ok=True)
            elif e.code < 500 and e.code not in (408, 429):
                raise ModelError(f"Model sunucusu dosyayı vermedi (kod {e.code}). Daha sonra tekrar dene.") from e
            error = e
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            error = e
        if _size(part) == size:
            return
        failures = 0 if _size(part) > start else failures + 1
        if failures >= _TRIES:
            raise ModelError(_OFFLINE) from error
        if cancel.wait(_PAUSE * failures):
            raise Stopped


def remove(folder: Path) -> None:
    """Yalnız modelin kendi dosyalarını siler; klasör boşaldıysa onu da."""
    try:
        for name in (_DONE, *FILES, *(f"{n}.part" for n in FILES)):
            (folder / name).unlink(missing_ok=True)
    except OSError as e:
        raise ModelError("Model dosyalarını silemedim. TrCraft'ı kapatıp açtıktan sonra tekrar dene.") from e
    try:
        folder.rmdir()
    except OSError:
        pass  # içinde başka dosya var ya da klasör zaten yok


# --- metin işleme ---

# Kısa menü yazıları: model tek sözcükte bağlamı bilemiyor. Anahtarlar küçük harfli.
_TERMS = {
    "play": "Oyna", "start": "Başlat", "start game": "Oyunu Başlat", "new game": "Yeni Oyun", "continue": "Devam Et",
    "resume": "Devam Et", "quit": "Çıkış", "exit": "Çıkış", "quit game": "Oyundan Çık", "exit game": "Oyundan Çık", "back": "Geri",
    "next": "İleri", "previous": "Önceki", "save": "Kaydet", "load": "Yükle", "save game": "Oyunu Kaydet", "load game": "Oyun Yükle",
    "delete": "Sil", "options": "Ayarlar", "settings": "Ayarlar", "controls": "Kontroller", "audio": "Ses", "sound": "Ses",
    "video": "Görüntü", "graphics": "Grafikler", "display": "Ekran", "language": "Dil", "music": "Müzik",
    "sound effects": "Ses Efektleri", "volume": "Ses Düzeyi", "music volume": "Müzik Sesi", "master volume": "Ana Ses",
    "brightness": "Parlaklık", "resolution": "Çözünürlük", "fullscreen": "Tam Ekran", "full screen": "Tam Ekran",
    "windowed": "Pencere Modu", "vsync": "Dikey Eşitleme", "subtitles": "Altyazılar", "difficulty": "Zorluk", "easy": "Kolay",
    "normal": "Normal", "hard": "Zor", "on": "Açık", "off": "Kapalı", "yes": "Evet", "no": "Hayır", "ok": "Tamam", "okay": "Tamam",
    "cancel": "İptal", "confirm": "Onayla", "accept": "Kabul Et", "decline": "Reddet", "apply": "Uygula", "reset": "Sıfırla",
    "default": "Varsayılan", "defaults": "Varsayılanlar", "retry": "Tekrar Dene", "try again": "Tekrar Dene",
    "restart": "Yeniden Başlat", "pause": "Duraklat", "paused": "Duraklatıldı", "menu": "Menü", "main menu": "Ana Menü",
    "pause menu": "Duraklatma Menüsü", "level": "Bölüm", "level complete": "Bölüm Tamamlandı", "level completed": "Bölüm Tamamlandı",
    "level select": "Bölüm Seçimi", "next level": "Sonraki Bölüm", "stage": "Aşama", "chapter": "Kısım", "mission": "Görev",
    "mission complete": "Görev Tamamlandı", "mission failed": "Görev Başarısız", "quest": "Görev", "quests": "Görevler",
    "objective": "Hedef", "objectives": "Hedefler", "game over": "Oyun Bitti", "you win": "Kazandın", "you lose": "Kaybettin",
    "you died": "Öldün", "victory": "Zafer", "defeat": "Yenilgi", "score": "Puan", "high score": "En Yüksek Puan",
    "leaderboard": "Skor Tablosu", "leaderboards": "Skor Tabloları", "achievements": "Başarımlar", "statistics": "İstatistikler",
    "stats": "İstatistikler", "credits": "Yapımcılar", "tutorial": "Eğitim", "help": "Yardım", "lives": "Can", "health": "Can",
    "ammo": "Cephane", "weapon": "Silah", "weapons": "Silahlar", "armor": "Zırh", "shield": "Kalkan", "inventory": "Envanter",
    "items": "Eşyalar", "item": "Eşya", "equipment": "Ekipman", "equip": "Kuşan", "unequip": "Çıkar", "skills": "Yetenekler",
    "upgrade": "Yükselt", "upgrades": "Yükseltmeler", "shop": "Mağaza", "store": "Mağaza", "buy": "Satın Al", "sell": "Sat",
    "coins": "Jeton", "gold": "Altın", "map": "Harita", "jump": "Zıpla", "attack": "Saldır", "interact": "Etkileşim",
    "loading": "Yükleniyor", "saving": "Kaydediliyor", "locked": "Kilitli", "unlocked": "Açıldı", "skip": "Atla",
    "select": "Seç", "close": "Kapat", "open": "Aç", "multiplayer": "Çok Oyunculu", "single player": "Tek Oyunculu",
    "singleplayer": "Tek Oyunculu", "online": "Çevrimiçi", "offline": "Çevrimdışı", "new": "Yeni",
    "legacy levels": "Eski Seviyeler", "hard mode": "Zor Mod", "easy mode": "Kolay Mod", "normal mode": "Normal Mod",
    "double jump": "Çift Zıplama", "total stars": "Toplam Yıldız", "total time": "Toplam Süre", "best time": "En İyi Süre",
    "rebind keyboard": "Klavye Tuşlarını Değiştir", "rebind controller": "Kol Tuşlarını Değiştir",
    "flash intensity": "Parlama Şiddeti", "special thanks": "Özel Teşekkürler", "boss rush": "Boss Maratonu",
}  # fmt: skip
_TERM = re.compile(r"(\s*)(.*?)((?:\.\.\.|…|[:!])*\s*)", re.S)
_SENTENCE_END = re.compile(r"""[.!?…]+["'”’)\]]*(\s+)""")
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|St|Sr|Jr|Lt|Sgt|Capt|Col|Gen|Mt|vs|e\.g|i\.e))\.$", re.I)
_MARK = re.compile(r"\{\d+\}")
_MAX_PIECES = 200  # bundan uzun cümle bölünür


def _upper(text: str) -> str:
    return text.replace("i", "İ").replace("ı", "I").upper()


def _lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def _term(text: str) -> str | None:
    lead, core, tail = _TERM.fullmatch(text).groups()
    found = _TERMS.get(" ".join(core.lower().split()))
    if found is None:
        return None
    words = core.split()
    if core == "OK":
        pass  # "OK" kısaltmadır, bağırma değil
    elif core.isupper():
        found = _upper(found)
    elif core.islower():
        found = _lower(found)
    elif len(words) > 1 and all(w.islower() for w in words[1:]):
        found = found[0] + _lower(found[1:])
    return lead + found + tail


def _sentences(text: str) -> list[str]:
    """[cümle, boşluk, cümle, ...]. Kısaltmadan ve küçük harfle süren üç noktadan bölmez."""
    parts, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        if m.end() == len(text) or text[m.end()].islower() or _ABBREVIATION.search(text[start : m.start(1)]):
            continue
        parts += [text[start : m.start(1)], m.group(1)]
        start = m.end()
    return [*parts, text[start:]]


def _is_garbage(source: str, out: str) -> bool:
    repeat = re.compile(r"\b(\w+)(?:\W+\1\b){3}", re.I)
    return not out.strip() or len(out) > max(6 * len(source), 20) or bool(repeat.search(out) and not repeat.search(source))


class Model:
    """İndirilen modelle İngilizceden Türkçeye çevirir."""

    def __init__(self, folder: Path):
        try:
            import ctranslate2
            import sentencepiece

            # C++ tarafı "Ömer" gibi ASCII dışı yolları açamıyor: dosyaları Python okur.
            read = lambda name: (folder / name).read_bytes()  # noqa: E731
            self._source = sentencepiece.SentencePieceProcessor(model_proto=read("src.spm.model"))
            self._target = sentencepiece.SentencePieceProcessor(model_proto=read("tgt.spm.model"))
            names = ("config.json", "model.bin", "source_vocabulary.json", "target_vocabulary.json")
            self._translator = ctranslate2.Translator(
                "quickmt-en-tr",
                files={name: read(name) for name in names},
                device="cpu",
                compute_type="int8",
                inter_threads=1,
                intra_threads=max(1, min(8, (os.cpu_count() or 2) // 2)),
            )
        except Exception as e:  # eksik DLL, bozuk dosya, yetmeyen bellek...
            raise ModelError(_LOAD) from e

    def _pieces(self, text: str) -> list[str]:
        return self._source.encode(text, out_type=str)

    def _run(self, sentences: list[str]) -> list[str]:
        if not sentences:
            return []
        try:
            results = self._translator.translate_batch(
                [self._pieces(s) + ["</s>"] for s in sentences],  # sondaki işaret olmadan ilk cümle kaybolabiliyor
                beam_size=2,
                batch_type="tokens",
                max_batch_size=2048,
                max_decoding_length=256,
            )
            return [self._target.decode(r.hypotheses[0]) for r in results]
        except Exception as e:
            raise ModelError("Yerel çeviri sırasında hata oldu. Başka programları kapatıp tekrar dene.") from e

    def _split_long(self, text: str) -> list[str]:
        """[parça, boşluk, parça, ...]: uzun cümleyi ortaya en yakın virgülden, yoksa boşluktan böler."""
        if len(self._pieces(text)) <= _MAX_PIECES:
            return [text]
        cuts = list(re.finditer(r"(?<=[,;:])\s+", text)) or list(re.finditer(r"\s+", text))
        if not cuts:
            return [text]
        cut = min(cuts, key=lambda m: abs(m.start() - len(text) // 2))
        return [*self._split_long(text[: cut.start()]), cut.group(), *self._split_long(text[cut.end() :])]

    def _marked(self, sentences: list[str]) -> list[str]:
        """Çevirir; {n} eksik ya da fazla çıkarsa işaret yerine sayı koyup bir kez daha dener."""
        out = self._run(sentences)
        retry: list[tuple[int, str, dict[str, str]]] = []
        for i, (source, done) in enumerate(zip(sentences, out, strict=True)):
            marks = _MARK.findall(source)
            if sorted(marks) == sorted(_MARK.findall(done)):
                continue
            free = (str(n) for n in (7, 13, 29, 41, 53, 67, 83, 97, 113, 131, 149, 167) if str(n) not in source)
            numbers = dict(zip(dict.fromkeys(marks), free))
            if marks and len(numbers) == len(marks):
                retry.append((i, _MARK.sub(lambda m: numbers[m.group()], source), numbers))
        for (i, _, numbers), done in zip(retry, self._run([text for _, text, _ in retry]), strict=True):
            found = {mark: re.compile(rf"(?<!\d){n}(?!\d)") for mark, n in numbers.items()}
            if not _MARK.search(done) and all(len(p.findall(done)) == 1 for p in found.values()):
                for mark, pattern in found.items():
                    done = pattern.sub(mark, done)
                out[i] = done
        return out

    def translate(self, texts: list[str]) -> list[str]:
        out = list(texts)
        plans: list[tuple[int, bool, str, list[str], str]] = []  # (sıra, hepsi büyük, baş, parçalar, son)
        jobs: dict[str, str] = {}
        for i, text in enumerate(texts):
            term = _term(text)
            if term is not None:
                out[i] = term
                continue
            core = text.strip()
            letters = _MARK.sub("", core)
            if not any(c.isalpha() for c in letters):
                continue
            shout = letters.isupper()
            if shout and len(core) <= 3 and core.isalpha():  # HP, XP, FPS
                continue
            lead, tail = text[: len(text) - len(text.lstrip())], text[len(text.rstrip()) :]
            if shout:
                core = re.sub(r"[^\W\d_]", lambda m: m.group().upper(), core.lower(), count=1)
                core = re.sub(r"\bi\b", "I", core)
            parts: list[str] = []
            for n, part in enumerate(_sentences(core)):
                parts += [part] if n % 2 else self._split_long(part)
            for part in parts[::2]:
                if any(c.isalpha() for c in _MARK.sub("", part)):
                    jobs[part] = ""
            plans.append((i, shout, lead, parts, tail))
        keys = list(jobs)
        jobs = dict(zip(keys, self._marked(keys), strict=True))
        for i, shout, lead, parts, tail in plans:
            bad = False
            for n in range(0, len(parts), 2):
                done = jobs.get(parts[n])
                if done is None:
                    continue
                if _is_garbage(parts[n], done):
                    bad = True
                else:
                    parts[n] = done.strip()
            if shout and bad:
                continue  # özgün hali kalsın, Türkçe büyük harf İngilizceyi bozar
            joined = "".join(parts)
            out[i] = lead + (_upper(joined) if shout else joined) + tail
        return out
