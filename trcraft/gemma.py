"""Güçlü yerel çeviri: Gemma 4, llama.cpp'nin llama-server'ı ile bu bilgisayarda çalışır.

llama-server gizli bir yan süreçtir: yalnız 127.0.0.1'i dinler, her açılışta değişen bir parola ister ve
TrCraft kapanınca (çökse bile) Windows onu da kapatır.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import local
from .local import _MARK, ModelError, Pack, _is_garbage, _ready_made, _sentences, _upper

PROMPT = """You translate video game text from English to Turkish for a professional localization studio.
The user sends numbered lines from the same game, in the order they appear in its files. Neighbouring lines are context.
Rules:
- Reply with the same numbers, one line each, translation only.
- Write what a Turkish player would naturally say. Translate the meaning of idioms and jokes, never word for word.
- Address the player as "sen", never "siz".
- Keep marks like {0} exactly as they are, each once.
- Keep ALL CAPS lines in capitals (Turkish İ/I), keep menu items short.
- Usual terms: level = bölüm, checkpoint = kontrol noktası, save = kayıt, controller = oyun kolu, rebind = tuşları değiştir, \
engine room = makine dairesi, crew quarters = mürettebat kamaraları, ammo = cephane."""
_CONTEXT = 8192  # aynı anda sorulan bütün istekler bunu paylaşır
TOGETHER = 4  # aynı anda sorulan istek
_LONGEST = 6000  # harf; daha uzun tek satırı küçük model cümle cümle çevirir
_PIECE = 80  # harf; uzun satır cümle sonlarından bu boyda numaralı parçalara bölünür: 200 harfte bile model cümle atlayabiliyor
_START = 900.0  # yavaş diskten 7 GB okumak dakikalar sürebilir (sn)
_ANSWER = 1800.0
_FAILED = "Güçlü yerel modeli açamadım."
_FOREIGN = re.compile(r"[\u0370-\u1cff\u2e80-\ud7ff\uf900-\ufaff]")  # Latin olmayan yazılar
_PERCENT = re.compile(r"(\{\d+\}|\b\d+(?:[.,]\d+)?)\s?%(?!\w)")


def _tie(process: subprocess.Popen) -> None:
    """Windows: TrCraft nasıl kapanırsa kapansın yan süreç de kapanır (job nesnesi, KILL_ON_JOB_CLOSE)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    global _job
    if _job is None:
        job = kernel.CreateJobObjectW(None, None)
        limits = ctypes.create_string_buffer(144)  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        struct.pack_into("<I", limits, 16, 0x2000)  # LimitFlags
        if not job or not kernel.SetInformationJobObject(job, 9, limits, len(limits)):
            return
        _job = job  # program bitince tutamaç kapanır, içindeki süreçler de
    kernel.AssignProcessToJobObject(_job, int(process._handle))


_job = None


def _stay_awake() -> None:
    """Uzun çeviri sırasında Windows uykuya dalmasın: her çağrı boşta kalma sayacını sıfırlar."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(1)  # ES_SYSTEM_REQUIRED


def _grammar(first: int, count: int) -> str:
    """Yanıt tam bu numaralarla, her numarada tek satır olmak zorunda; satırlar kaymaz."""
    lines = ' "\\n" '.join(f'"{n}. " line' for n in range(first, first + count))
    return f"root ::= {lines}\nline ::= [^\\n]+"


def _bad(source: str, done: str) -> bool:
    return (
        sorted(_MARK.findall(source)) != sorted(_MARK.findall(done))
        or _is_garbage(source, done)
        or (len(source) > 60 and len(done) < 0.45 * len(source))  # cümle atlamış (ölçülen en kısa doğru çeviri: 0,6)
        or bool(_FOREIGN.search(done) and not _FOREIGN.search(source))
    )


def _pieces(line: str) -> list[str]:
    """Birleşince satırın aynısı; her parça sonundaki boşluğuyla."""
    pieces, parts = [""], _sentences(line)
    for n in range(0, len(parts), 2):
        sentence = "".join(parts[n : n + 2])
        if pieces[-1] and len(pieces[-1]) + len(sentence) > _PIECE:
            pieces.append("")
        pieces[-1] += sentence
    return pieces


class Gemma:
    """local.Model ile aynı arayüz. Çalıştırıcı ilk çeviride açılır; hiç açılmazsa ModelError."""

    def __init__(self, folder: Path, pack: Pack):
        self.folder, self.file = folder, (folder / next(iter(pack.files))).absolute()  # yan süreç başka klasörde açılır
        self._quick: local.Model | None = None
        self._process: subprocess.Popen | None = None
        self._port, self._key = 0, ""
        self._no_card = False  # ekran kartıyla olmadı, yalnız işlemci
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._starting = threading.Lock()
        self._quick_lock = threading.Lock()
        self._room, self._free = threading.Condition(), _CONTEXT

    def close(self) -> None:
        with self._lock:
            self._closed.set()
            self._kill()

    def _kill(self) -> None:
        if self._process:
            self._process.kill()
            self._process.wait()
            self._process = None

    # --- çalıştırıcı ---

    def _launch(self) -> subprocess.Popen:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self._port = s.getsockname()[1]
        self._key = secrets.token_urlsafe(24)
        command = [str(local.SERVER), "-m", str(self.file), "--host", "127.0.0.1", "--port", str(self._port)]
        # --no-ui, --offline: yalnız TrCraft kullansın, internete hiç çıkmasın
        command += ["-c", str(_CONTEXT), "-np", str(TOGETHER), "-kvu", "--cache-ram", "0", "--jinja", "--no-ui", "--offline"]
        if self._no_card:
            command += ["--device", "none"]
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 0
        with self._lock:
            if self._closed.is_set():
                raise ModelError(_FAILED)
            with (self.folder / local.LOG).open("wb") as log:
                self._process = subprocess.Popen(
                    command,
                    cwd=local.SERVER.parent,
                    env={k: v for k, v in os.environ.items() if not k.startswith("LLAMA_")} | {"LLAMA_API_KEY": self._key},
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
            _tie(self._process)
            return self._process

    def _start(self) -> subprocess.Popen:
        """Kapalıysa açar ve bir deneme çevirisi yaptırır; aynı anda gelenler aynı süreci kullanır."""
        with self._starting:
            process = self._process
            if process and process.poll() is None:
                return process
            if process:  # çöktü ama soran istek bunu daha bildirmedi
                self._failed(process, ModelError(_FAILED))
            return self._open()

    def _open(self) -> subprocess.Popen:
        """Ekran kartı sürücüsü sorun çıkarırsa yalnız işlemciyle açar."""
        while True:
            try:
                process, until = self._launch(), time.monotonic() + _START
                while not self._healthy():
                    if process.poll() is not None or time.monotonic() > until or self._closed.wait(0.25):
                        raise ModelError(_FAILED)
                if "oyun" not in self._ask(["New Game"])[0].lower():
                    raise ModelError(_FAILED)
                return process
            except (OSError, http.client.HTTPException, ModelError) as e:
                self._failed(self._process, e)

    def _failed(self, process: subprocess.Popen | None, error: Exception) -> None:
        """Bozulan süreci kapatır, sonraki yalnız işlemciyle açılır; o da bozulduysa ModelError."""
        with self._lock:
            if self._process is process:  # değilse aynı anda soran başka bir istek onu çoktan kapattı
                self._kill()
                if self._no_card:
                    self._closed.set()  # öteki istekler yeniden açmayı denemesin
                self._no_card = True
            if self._closed.is_set():
                raise ModelError(_FAILED) from error

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 5) -> tuple[int, bytes]:
        # http.client: Windows'un vekil sunucu ayarlarına uğramaz
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self._key}"}
            connection.request(method, path, json.dumps(body) if body else None, headers)
            answer = connection.getresponse()
            return answer.status, answer.read()
        finally:
            connection.close()

    def _healthy(self) -> bool:
        try:
            return self._request("GET", "/health")[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    @contextmanager
    def _share(self, need: int) -> Iterator[None]:
        """Ortak bağlamda yer açılana kadar bekletir; uzun satırlar aynı anda sorulup birbirini taşırmasın."""
        need = min(need, _CONTEXT)
        with self._room:
            self._room.wait_for(lambda: self._free >= need)
            self._free -= need
        try:
            yield
        finally:
            with self._room:
                self._free += need
                self._room.notify_all()

    def _ask(self, lines: list[str], first: int = 1) -> list[str]:
        """Aynı sayıda çeviri döndürür; gelmeyen satır boş kalır."""
        size = sum(map(len, lines))
        most = min(4000, 24 * len(lines) + size // 2)  # ölçülen: 3 harfe 1 belirteç
        body = {
            "messages": [
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": "\n".join(f"{n}. {t}" for n, t in enumerate(lines, first))},
            ],
            "temperature": 0,
            "max_tokens": most,
            "grammar": _grammar(first, len(lines)),
            "chat_template_kwargs": {"enable_thinking": False},
        }
        with self._share(500 + 8 * len(lines) + size // 2 + most):  # yönerge + satırlar + en uzun yanıt
            status, raw = self._request("POST", "/v1/chat/completions", body, _ANSWER)
        if status >= 500:  # ekran kartının belleği yetmedi gibi: çökmüş sayılır
            raise ConnectionError(f"kod {status}")
        if status != 200:  # istek sığmadı: bu satırları küçük model çevirir
            return [""] * len(lines)
        try:
            choice = json.loads(raw)["choices"][0]
            answer = choice["message"]["content"].split("\n")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            raise ModelError(_FAILED) from e
        if choice.get("finish_reason") == "length":
            answer.pop()  # yarım kalan satır
        found = {int(m[1]): m[2].strip() for line in answer if (m := re.match(r"(\d+)\. (.*)", line))}
        return [found.get(n, "") for n in range(first, first + len(lines))]

    # --- çeviri ---

    def _lines(self, lines: list[str]) -> list[str]:
        """Bir kez sorar; yan süreç çökerse bir kez de yalnız işlemciyle dener."""
        while True:
            process = self._start()
            try:
                out = self._ask(lines)
            except (OSError, http.client.HTTPException) as e:
                self._failed(process, e)
                continue
            return [_PERCENT.sub(r"%\1", b) if _PERCENT.search(a) else b for a, b in zip(lines, out, strict=True)]

    def translate(self, texts: list[str]) -> list[str]:
        """Aynı anda birkaç iş parçacığından çağrılabilir."""
        _stay_awake()
        out: list[str | None] = [_ready_made(t) for t in texts]
        todo = [i for i, done in enumerate(out) if done is None and len(texts[i]) <= _LONGEST and "\n" not in texts[i]]
        if todo:
            split = [_pieces(texts[i].strip()) for i in todo]
            answers = iter(self._lines([p.strip() for pieces in split for p in pieces]))
            for i, pieces in zip(todo, split, strict=True):
                whole = ""
                for piece, done in zip(pieces, [next(answers) for _ in pieces], strict=True):
                    line = piece.strip()
                    # Bozuk satır ya da olduğu gibi bırakılmış cümle: bir kez tek başına sorulur
                    if _bad(line, done) or (done == line and len(line.split()) > 2):
                        done = self._lines([line])[0]
                    if _bad(line, done):
                        break
                    whole += done + piece[len(line) :]
                else:
                    text = texts[i]
                    lead, tail = text[: len(text) - len(text.lstrip())], text[len(text.rstrip()) :]
                    out[i] = lead + (_upper(whole) if _MARK.sub("", text).isupper() else whole) + tail
        left = [i for i, done in enumerate(out) if done is None]
        if left:
            with self._quick_lock:
                self._quick = self._quick or local.Model(self.folder)
                small = self._quick.translate([texts[i] for i in left])
            for i, done in zip(left, small, strict=True):
                out[i] = done
        return out
