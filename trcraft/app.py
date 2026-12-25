"""Arayüz: oyunu seç, "Türkçe Yap"a bas. Gerisi otomatik."""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import traceback
import webbrowser
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk

from . import __version__, engine, formats, letters, local, risk, scan, shortcut, stores, update
from .backup import Backup, BackupError
from .corrections import Corrections
from .translate import Cancelled, TranslateError, Translator, deepl_usage

KEY_URL = "https://www.deepl.com/your-account/keys"
MODEL_URL = "https://huggingface.co/quickmt/quickmt-en-tr"
ICON = Path(__file__).with_name("simge.ico")
RESCAN = "↻  Oyunları Tara"
MAX_ROWS = 2000  # düzeltme listesinde bir kerede görünen satır
SERVICES = {"deepl": "DeepL", "google": "Google", "local": "Yerel (internetsiz)"}
_SAVED = ("service", "deepl_key", "simple_letters", "auto_simple", "folders", "shortcut_asked")
BG, CARD, HOVER = "#14161c", "#1d2029", "#292d3a"
TEXT, DIM = "#f2f3f7", "#9aa1b2"
RED, RED_HOVER, GREEN, YELLOW = "#e5384f", "#c52c41", "#3ecf8e", "#f0b849"
FONT = "Segoe UI"


def data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "TrCraft"


def lower(text: str) -> str:
    """Aramada İ/I/ı/i farkı aranmasın."""
    return text.lower().replace("i̇", "i").replace("ı", "i")


@dataclass
class Settings:
    path: Path
    service: str = ""  # SERVICES'ten biri; boşsa anahtar varsa DeepL, yoksa Google
    deepl_key: str = ""
    simple_letters: dict[str, bool] = field(default_factory=dict)  # kullanıcı bu oyunda harfleri sadeleştirdi mi
    auto_simple: dict[str, bool] = field(default_factory=dict)  # son yamada uygulama kendisi sadeleştirdi mi
    folders: list[str] = field(default_factory=list)  # elle eklenen oyunlar
    shortcut_asked: bool = False

    @property
    def engine(self) -> str:
        if self.service in ("google", "local"):
            return self.service
        return "deepl" if self.deepl_key else "google"

    @classmethod
    def load(cls, path: Path) -> Settings:
        s = cls(path)
        try:
            saved = json.loads(path.read_text("utf-8"))
            for name in _SAVED:
                if isinstance(saved.get(name), type(getattr(s, name))):
                    setattr(s, name, saved[name])
        except (OSError, ValueError, AttributeError):
            pass
        return s

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = {name: getattr(self, name) for name in _SAVED}
        self.path.write_text(json.dumps(body, ensure_ascii=False, indent=1), "utf-8")


def _letter_names(found: str) -> str:
    """İletide harfler küçük halleriyle, hep aynı sırayla."""
    small = found.replace("İ", "ı").lower()
    order = "ğgıişsçcöoüuâaîû"
    return ", ".join(sorted(set(small), key=order.find))


def friendly(error: BaseException) -> str:
    if isinstance(error, (TranslateError, BackupError, update.UpdateError)):
        return str(error)
    if isinstance(error, PermissionError):
        return (
            "Windows dosyaya yazmama izin vermedi. Oyunu kapatıp tekrar dene. Yine olmazsa antivirüsünün "
            "klasör korumasında (fidye yazılımı koruması) TrCraft'a izin ver."
        )
    if isinstance(error, ImportError):
        return (
            "TrCraft'ın bir parçası eksik. Antivirüsün onu karantinaya almış olabilir; oradan geri yükle "
            "ya da TrCraft.zip'i yeniden indirip tamamını ayıkla."
        )
    if isinstance(error, OSError):
        return f"Dosya okunamadı ya da yazılamadı: {error.strerror or error}"
    return "Beklenmedik bir hata oldu. Ayrıntısı hata.txt dosyasına yazıldı."


def _left(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    hours, rest = divmod(minutes, 60)
    return "yaklaşık " + " ".join([f"{hours} sa"] * bool(hours) + [f"{rest} dk"] * bool(rest)) + " kaldı"


class App(ctk.CTk):
    def __init__(self, data: Path | None = None, games: list[stores.Game] | None = None, note: str = ""):
        super().__init__(fg_color=BG)
        self.data = data or data_dir()
        self.model = self.data / "yerel"
        self.settings = Settings.load(self.data / "ayarlar.json")
        self.game: stores.Game | None = None
        self.backup: Backup | None = None
        self.found: scan.ScanResult | None = None
        self.busy = False  # oyuna yazan bir iş sürüyor
        self.closing = False
        self.cancel = threading.Event()
        self.checks: dict[str, ctk.BooleanVar] = {}
        self._events: queue.Queue[Callable[[], None]] = queue.Queue()
        self._latest: Callable[[], None] = lambda: None  # son ilerleme çizimi
        self._drawing = False  # çizim sırada bekliyor
        self._rows: dict[str, ctk.CTkButton] = {}
        self._new: set[str] = set()  # son taramada bulunanlar, listede yeşil
        self.scanning = False
        self._quiet = False

        self.title("TrCraft")
        if sys.platform == "win32":
            self.iconbitmap(ICON)
        self.geometry("960x620")
        self.minsize(820, 540)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()
        self.main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew", padx=36, pady=30)
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(5, weight=1)
        self._build_main()

        self.games = self._with_manual(stores.installed_games(others=False) if games is None else games)
        self._list_games()
        self._welcome()
        self._after_update(note)
        if games is None:
            self._rescan(quiet=True)  # mağazasız oyunlar pencereyi bekletmeden gelsin
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(50, self._pump)

    # --- yerleşim ---

    def _build_sidebar(self) -> None:
        side = ctk.CTkFrame(self, width=270, fg_color=CARD, corner_radius=0)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.grid_columnconfigure(0, weight=1)
        side.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(side, text="TrCraft", font=(FONT, 24, "bold"), text_color=TEXT).grid(
            row=0, column=0, sticky="w", padx=20, pady=(22, 12)
        )
        self.search = ctk.CTkEntry(side, placeholder_text="Oyun ara", height=36, border_width=0, fg_color=HOVER, font=(FONT, 13))
        self.search.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 8))
        self.search.bind("<KeyRelease>", lambda _e: self._filter_games())
        self.list = ctk.CTkScrollableFrame(side, fg_color=CARD, corner_radius=0)
        self.list.grid(row=2, column=0, sticky="nsew", padx=6)
        self.list.grid_columnconfigure(0, weight=1)
        quiet = {"fg_color": "transparent", "hover_color": HOVER, "text_color": DIM, "anchor": "w", "height": 36, "font": (FONT, 13)}
        ctk.CTkButton(side, text="+  Oyun klasörü ekle", command=self._add_folder, **quiet).grid(row=4, column=0, sticky="ew", padx=12)
        self.rescan_button = ctk.CTkButton(side, text=RESCAN, command=self._rescan, **quiet)
        self.rescan_button.grid(row=3, column=0, sticky="ew", padx=12)
        ctk.CTkButton(side, text="Ayarlar", command=self._open_settings, **quiet).grid(
            row=6, column=0, sticky="ew", padx=12, pady=(0, 14)
        )
        self.update_button = ctk.CTkButton(side, text="Güncelle", command=self._update, **quiet)
        if update.installed_exe():
            self.update_button.grid(row=5, column=0, sticky="ew", padx=12)

    def _build_main(self) -> None:
        m = self.main
        self.name = ctk.CTkLabel(m, text="", font=(FONT, 28, "bold"), text_color=TEXT, anchor="w", justify="left", wraplength=580)
        self.name.grid(row=0, column=0, sticky="ew")
        self.status = ctk.CTkLabel(m, text="", font=(FONT, 15), text_color=DIM, anchor="w", justify="left", wraplength=580)
        self.status.grid(row=1, column=0, sticky="ew", pady=(8, 20))
        self.bar = ctk.CTkProgressBar(m, height=8, progress_color=RED, fg_color=HOVER)
        self.bar.grid(row=2, column=0, sticky="ew", pady=(0, 20))
        buttons = ctk.CTkFrame(m, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="w")
        self.primary = ctk.CTkButton(
            buttons, height=52, width=230, corner_radius=12, font=(FONT, 17, "bold"), fg_color=RED, hover_color=RED_HOVER
        )
        self.primary.grid(row=0, column=0, padx=(0, 12))
        self.second = ctk.CTkButton(
            buttons, height=52, width=170, corner_radius=12, font=(FONT, 15), fg_color=CARD, hover_color=HOVER, text_color=TEXT
        )
        self.second.grid(row=0, column=1)
        links = ctk.CTkFrame(m, fg_color="transparent")
        links.grid(row=4, column=0, sticky="w", pady=(22, 6))
        quiet = {"width": 10, "height": 30, "fg_color": "transparent", "hover_color": HOVER, "text_color": DIM, "font": (FONT, 13)}
        self.toggle = ctk.CTkButton(links, text="", command=self._toggle_details, **quiet)
        self.toggle.grid(row=0, column=0, padx=(0, 8))
        self.fix = ctk.CTkButton(links, text="Çevirileri düzelt", command=self._open_corrections, **quiet)
        self.fix.grid(row=0, column=1, padx=(0, 8))
        self.letters = ctk.CTkButton(links, text="", command=self._flip_letters, **quiet)
        self.letters.grid(row=0, column=2)
        self.details = ctk.CTkScrollableFrame(m, fg_color=CARD, corner_radius=12)
        self.details.grid(row=5, column=0, sticky="nsew")
        self.details.grid_columnconfigure(0, weight=1)

    def _show(
        self,
        status: str,
        color: str = DIM,
        primary: tuple[str, Callable[[], None]] | None = None,
        second: tuple[str, Callable[[], None]] | None = None,
        bar: float | None = None,
        details: bool = False,
        fix: bool = False,
    ) -> None:
        """Sağ tarafın tamamını tek yerden çizer."""
        self.status.configure(text=status, text_color=color)
        for button, what in ((self.primary, primary), (self.second, second)):
            if what:
                button.configure(text=what[0], command=what[1], state="normal")
                button.grid()
            else:
                button.grid_remove()
        if bar is None:
            self.bar.grid_remove()
        else:
            self.bar.set(bar)
            self.bar.grid()
        if details:
            self.toggle.grid()
        else:
            self.toggle.grid_remove()
            self._set_details(False)
        self.fix.grid() if fix else self.fix.grid_remove()
        path = str(self.game.path) if self.game else ""
        simple = self._simple(path)
        known = simple or path in self.settings.simple_letters
        if not fix or not path or not known and all(formats.adds_letters(rel) for rel in self._chosen()):
            self.letters.grid_remove()
        else:
            self.letters.configure(text="ğ, ı, ş harflerini geri getir" if simple else "Harfler kutu mu çıkıyor? Düzelt")
            self.letters.grid()

    def _set_details(self, open_: bool) -> None:
        if open_ and not self.details.winfo_children():
            self._fill_details()
        self.toggle.configure(text="Ayrıntıları gizle" if open_ else "Ayrıntılar")
        self.details.grid() if open_ else self.details.grid_remove()

    def _toggle_details(self) -> None:
        self._set_details(not self.details.winfo_ismapped())

    def _welcome(self) -> None:
        self.name.configure(text="Hangi oyunu Türkçe yapalım?")
        if self.games:
            hint = f"{self._summary()}\nSoldan oyununu seç, metin dosyalarını ben bulurum."
            self._show(hint)
            if update.installed_exe() and not self.settings.shortcut_asked and not shortcut.exists():
                text = f"{hint}\nTrCraft'a kolay ulaşman için masaüstüne\nkısayol koyayım mı?"
                self._show(text, primary=("Kısayol koy", self._add_shortcut), second=("Gerek yok", self._no_shortcut))
        else:
            self._show("Yüklü oyun bulamadım. Oyunun kurulu olduğu klasörü göster.", primary=("Oyun klasörü seç", self._add_folder))

    def _summary(self) -> str:
        """Hangi mağazadan kaç oyun bulundu: "12 oyun buldum: Steam 9, Epic 3"."""
        counts = Counter(g.store for g in self.games)
        return f"{len(self.games)} oyun buldum: " + ", ".join(f"{store} {n}" for store, n in counts.most_common())

    def _no_shortcut(self) -> None:
        self.settings.shortcut_asked = True
        self.settings.save()
        self._welcome()

    def _add_shortcut(self) -> None:
        self._no_shortcut()
        self.status.configure(text=self._make_shortcut() + " Soldan oyununu seç.")

    def _make_shortcut(self) -> str:
        exe = update.installed_exe()
        assert exe
        try:
            shortcut.create(exe)
        except OSError:
            self._log()
            return "Kısayolu koyamadım. TrCraft.exe'ye sağ tıklayıp Gönder > Masaüstü diyebilirsin."
        return "Kısayol masaüstünde!"

    def _filter_games(self) -> None:
        want = lower(self.search.get().strip())
        for g in self.games:
            row = self._rows[str(g.path)]
            row.grid() if want in lower(g.name) else row.grid_remove()

    def _list_games(self) -> None:
        for row in self.list.winfo_children():
            row.destroy()
        self._rows = {}
        for i, g in enumerate(self.games):
            label = g.name if len(g.name) <= 28 else g.name[:27] + "…"
            b = ctk.CTkButton(
                self.list, text=label, anchor="w", height=38, corner_radius=8, font=(FONT, 14),
                text_color=GREEN if str(g.path) in self._new else TEXT,
                fg_color=HOVER if self.game and g.path == self.game.path else "transparent", hover_color=HOVER, command=lambda g=g: self.select(g),
            )  # fmt: skip
            b.grid(row=i, column=0, sticky="ew", pady=1)
            self._rows[str(g.path)] = b
        self._filter_games()

    def _with_manual(self, games: list[stores.Game]) -> list[stores.Game]:
        return stores.with_manual(games, [Path(p) for p in self.settings.folders if os.path.isdir(p)])

    def _rescan(self, quiet: bool = False) -> None:
        """Oyunları yeniden arar. Oyun dosyalarına dokunmaz, o yüzden çeviri sürerken de çalışabilir."""
        self._quiet = quiet
        if not quiet:
            self.rescan_button.configure(text="Taranıyor…")
        if self.scanning:  # açılıştaki sessiz tarama sürüyor: sonucu bu kez söylenecek
            return
        self.scanning = True

        def work() -> Callable[[], None]:
            games = stores.installed_games()
            return lambda: self._rescanned(games)

        self._run(work, lambda _msg: self._rescan_note("Tarayamadım, tekrar dene"))

    def _rescan_note(self, text: str) -> None:
        """Sonucu düğmenin üstünde söyler; sağdaki seçili oyunun ekranı bozulmaz."""
        self.scanning = False
        if self._quiet:
            return
        self.rescan_button.configure(text=text)
        self.after(6000, lambda: None if self.scanning else self.rescan_button.configure(text=RESCAN))

    def _rescanned(self, installed: list[stores.Game]) -> None:
        games = self._with_manual(installed)
        if self.game and not stores.owner(games, self.game.path):
            games.append(self.game)  # açık olan oyun, işi sürerken listeden düşmesin
        new = [g for g in games if not stores.owner(self.games, g.path)]
        before = self.games, self._new
        self.games, self._new = games, set() if self._quiet else {str(g.path) for g in new}
        if before != (self.games, self._new):
            self._list_games()
        self._rescan_note(f"{len(new)} yeni oyun buldum" if new else "Yeni oyun yok")
        if self.game or self.busy:
            return
        if self._quiet:
            if new and self.status.cget("text_color") == DIM:  # güncelleme sonucu yazıyorsa silinmesin
                self._welcome()
        elif new:
            names = ", ".join(g.name for g in new[:5]) + (f" ve {len(new) - 5} oyun daha" if len(new) > 5 else "")
            self._show(f"Yeni bulduklarım: {names}\nSoldan oyununu seç.", GREEN)
        elif games:
            self._show(f"Yeni oyun yok. {self._summary()}\nListede olmayan oyunun klasörünü soldan ekleyebilirsin.")

    def _add_folder(self) -> None:
        if self.busy:
            return
        chosen = filedialog.askdirectory(title="Oyunun kurulu olduğu klasörü seç")
        if not chosen:
            return
        path = Path(chosen).resolve()
        if path.parent == path or path == Path.home():
            messagebox.showwarning("TrCraft", "Bu klasör çok geniş. Yalnızca oyunun kendi klasörünü seç.")
            return
        game = stores.owner(self.games, path)
        if game is None:
            game = stores.Game(path.name, path, "Elle eklendi")
            self.games.append(game)
            self.settings.folders.append(str(path))
            self.settings.save()
            self._list_games()
        self.select(game)

    # --- arka plan işleri ---

    def _pump(self) -> None:
        # Yalnız şu an bekleyenler: çalışırken yenileri eklenir, hepsini beklersek pencere donar.
        for _ in range(self._events.qsize()):
            self._events.get_nowait()()
        if self.closing and not self.busy:
            self.destroy()
            return
        self.after(50, self._pump)

    def _draw(self, draw: Callable[[], None]) -> None:
        """İlerlemeyi arayüzde çizer. Hızlı indirmede saniyede binlerce kez çağrılır; sırada hep yalnız sonuncusu bekler."""

        def run() -> None:
            self._drawing = False  # önce bu: arada gelen çizim ya şimdi görülür ya yeniden sıraya girer
            self._latest()

        self._latest = draw
        if not self._drawing:
            self._drawing = True
            self._events.put(run)

    def _run(self, work: Callable[[], Callable[[], None]], failed: Callable[[str], None]) -> None:
        """`work` ayrı iş parçacığında çalışır, döndürdüğü fonksiyon arayüzde çağrılır."""

        def body() -> None:
            try:
                done = work()
            except Exception as e:  # kullanıcıya her hatayı anlaşılır göster
                message = friendly(e)
                self._log()
                self._events.put(lambda: failed(message))
            else:
                self._events.put(done)

        threading.Thread(target=body, daemon=True).start()

    def _log(self) -> None:
        try:
            self.data.mkdir(parents=True, exist_ok=True)
            (self.data / "hata.txt").write_text(f"TrCraft {__version__}\n{traceback.format_exc()}", "utf-8")
        except OSError:
            pass

    # --- tarama ---

    def select(self, game: stores.Game) -> None:
        if self.busy:
            return
        self.cancel.set()  # önceki oyunun taraması varsa bırak
        cancel = self.cancel = threading.Event()
        self.game, self.found = game, None
        for path, row in self._rows.items():
            row.configure(fg_color=HOVER if path == str(game.path) else "transparent")
        self.name.configure(text=game.name)
        if stores.locked(game.path):
            text = (
                "Bu oyun Microsoft Store'un kilitli klasöründe (WindowsApps). Windows oradaki dosyaların değişmesine izin "
                "vermiyor, o yüzden Türkçe yapamıyorum. Oyununa dokunmadım."
            )
            self._show(text, YELLOW)
            return
        self._show("Metin dosyaları aranıyor…", bar=0)

        def current() -> bool:
            return self.cancel is cancel

        def progress(f: float, _name: str) -> None:
            self._draw(lambda: self.bar.set(f) if current() and self.found is None else None)

        def work() -> Callable[[], None]:
            backup = Backup(self.data / "yedek", game.path)
            found = scan.find_text_files(game.path, backup.original_path, progress, cancel.is_set)
            return lambda: self._scanned(backup, found) if current() else None

        self._run(work, lambda msg: self._show(msg, YELLOW, ("Tekrar dene", lambda: self.select(game))) if current() else None)

    def _scanned(self, backup: Backup, found: scan.ScanResult) -> None:
        self.backup, self.found = backup, found
        # Elle seçilip yamalanan dosya, uygulama yeniden açılınca da seçili gelsin.
        done = backup.files
        chosen = {f.rel for f in found.files if f.sure or f.rel in done or formats.sidecar(f.rel) in done}
        self.guessed = not chosen
        if self.guessed:  # emin olunan dosya yok: en çok metin taşıyanlar
            most = max((f.count for f in found.files), default=0)
            chosen = {f.rel for f in found.files if f.count * 5 >= most}
        self.checks = {f.rel: ctk.BooleanVar(value=f.rel in chosen) for f in found.files}
        for w in self.details.winfo_children():
            w.destroy()
        self._ready()

    def _fill_details(self) -> None:
        """Dosya listesi ilk açıldığında çizilir; çoğu kişi hiç açmıyor ve 200 kutu 1 saniye sürüyor."""
        assert self.found
        shown = self.found.files[:200]
        for f in shown:
            label = f.rel if len(f.rel) <= 62 else "…" + f.rel[-61:]
            ctk.CTkCheckBox(
                self.details, text=f"{label}   ({f.count} metin)", variable=self.checks[f.rel], font=(FONT, 13), text_color=DIM,
                fg_color=RED, hover_color=RED_HOVER, checkbox_width=18, checkbox_height=18, border_width=2, command=self._ready,
            ).grid(sticky="w", padx=10, pady=3)  # fmt: skip
        if len(self.found.files) > len(shown):
            more = len(self.found.files) - len(shown)
            ctk.CTkLabel(self.details, text=f"ve {more} dosya daha", text_color=DIM, font=(FONT, 13)).grid(sticky="w", padx=10)

    def _chosen(self) -> list[str]:
        return [rel for rel, v in self.checks.items() if v.get()]

    def _ready(self) -> None:
        """Taranmış oyunun bekleme ekranı."""
        assert self.found and self.backup
        files, notes = self.found.files, "".join(f"\n{n}" for n in self.found.notes)
        chosen = set(self._chosen())
        count = f"{sum(f.count for f in files if f.rel in chosen):,}".replace(",", ".")
        if self.backup.is_patched:
            again = ("Yeniden çevir", self.translate) if chosen else None
            text = "Bu oyun Türkçe. Orijinal dosyaların güvende."
            if self.found.risk.anticheat:
                text += "\nÇevrim içi oynamadan önce Orijinale Döndür."
            self._show(text, GREEN, ("Orijinale Döndür", self.restore), again, details=True, fix=True)
        elif not files:
            self._show("Bu oyunda açabildiğim bir metin dosyası yok." + notes, YELLOW)
        elif not chosen:
            self._show("Hiçbir dosya seçili değil. Ayrıntılar'dan en az birini işaretle.", YELLOW, details=True)
        else:
            warn = ""
            if self.found.risk.anticheat:
                warn = f"\nDikkat: Bu oyunda hile koruması var ({self.found.risk.anticheat}). Türkçe yaparsan hesabın ban yiyebilir."
            elif self.found.risk.online:
                warn = "\nBu oyunun çevrim içi modu olabilir. Türkçe yamayı tek kişilik oyunda kullanmak en güvenlisi."
            text = f"{len(chosen)} dosyada {count} metin buldum. Hazırım!"
            if self.guessed:
                text += "\nEn olası dosyaları ben seçtim. Oyunda sorun çıkarsa Orijinale Döndür yeter."
            self._show(text + warn + notes, YELLOW if warn else DIM, ("Türkçe Yap", self.translate), details=True)

    # --- çeviri ve geri alma ---

    @staticmethod
    def _ask(text: str) -> bool:
        return messagebox.askyesno("TrCraft", text, icon="warning", default="no")

    def _game_closed(self) -> bool:
        """Oyun açıksa sorar; oyunun yanında çalışan zararsız bir program da olabilir, karar kullanıcının."""
        assert self.game
        exe = risk.running(self.game.path)
        return not exe or self._ask(
            f"Oyun şu an açık görünüyor ({exe}). Açıkken dosyaları değiştirmek oyunu bozabilir.\n\n"
            "Önce oyunu kapatman en iyisi. Yine de devam edeyim mi?"
        )

    def _simple(self, path: str) -> bool:
        """Harfler oyunda şu an sade mi: son düğme isteği, yoksa son yamada uygulamanın yaptığı."""
        return self.settings.simple_letters.get(path, self.settings.auto_simple.get(path, False))

    def _flip_letters(self) -> None:
        """Türkçe harfler oyunda görünmüyorsa sadeleştirir ya da geri getirir; çeviriler kayıtlıdır."""
        assert self.game
        self.translate(not self._simple(str(self.game.path)))

    def translate(self, simple: bool | None = None, small: bool = False) -> None:
        """simple: düğmeyle istenen harf sadeleştirme; verilmezse son istek geçerli. small: büyük model inemedi, küçüğü yeter."""
        assert self.found and self.backup and self.game
        rels, backup, game = self._chosen(), self.backup, self.game
        if self.busy or not rels:
            return
        if self.settings.engine == "local" and not (local.usable if small else local.ready)(self.model):
            self._get_model(lambda: self.translate(simple, small=True))
            return
        if self.found.risk.anticheat and not self._ask(
            f"Bu oyunda hile koruması var: {self.found.risk.anticheat}.\n\nDosyaları değişmiş bir oyunla çevrim içi oynarsan "
            "hesabın kalıcı olarak BANLANABİLİR ya da oyun hiç açılmayabilir. TrCraft bu korumayı atlatmaz.\n\n"
            "Çevrim içi oynamadan önce mutlaka Orijinale Döndür.\n\nRiski kabul edip devam edeyim mi?"
        ):
            return
        if not self._game_closed():
            return
        stuck = risk.blocked([backup.target(formats.sidecar(rel) or rel) for rel in rels])
        if stuck:
            text = (
                f"{stuck.name} dosyasına yazamıyorum, o yüzden hiçbir şeye dokunmadım. Oyunu kapat; dosya salt okunursa "
                "bu işareti kaldır. Olmazsa antivirüsünün klasör korumasında TrCraft'a izin ver."
            )
            self.status.configure(text=text, text_color=YELLOW)
            return
        self.busy = True
        cancel = self.cancel = threading.Event()
        service, key = self.settings.engine, self.settings.deepl_key

        def stop() -> None:
            cancel.set()
            self.primary.configure(state="disabled", text="Durduruluyor…")

        self._show("Başlıyorum…", primary=("Durdur", stop), bar=0)

        first: tuple[float, float] | None = None  # ilk parçanın bittiği an ve oran; model açılışı hesaba girmesin
        top = 0.0

        def progress(f: float, text: str) -> None:
            nonlocal first, top
            stage = f"Türkçeye çevriliyor…  %{int(f * 100)}" if f < 0.85 else "Oyuna ekleniyor…"
            if f < top:  # işareti bozulan satırların ikinci turu; çubuk geri gitmez
                f, stage = top, "Son düzeltmeler yapılıyor…"
            elif f < 0.85 and service == "local":
                if f <= 0.02:
                    stage = "Yerel çeviri modeli açılıyor, birkaç dakika sürebilir…"
                else:
                    now = time.monotonic()
                    first = first or (now, f)
                    if f > first[1] and now - first[0] > 20:
                        stage += f"  ·  {_left((now - first[0]) * (0.85 - f) / (f - first[1]))}"
                    stage += "\nDurdurursan çevrilenler saklanır, sonra kaldığı yerden sürer."
            top = f

            def draw() -> None:
                if self.busy:
                    self.bar.set(f)
                    self.status.configure(text=stage)

            self._draw(draw)

        def work() -> Callable[[], None]:
            db = self.data / "ceviri.db"
            with closing(self._corrections(game)) as fixes:
                translator = Translator(db, service, "en", key, game.name, model=self.model, corrections=fixes)
                return patch(translator)

        def patch(translator: Translator) -> Callable[[], None]:
            try:
                plain = self.settings.simple_letters.get(str(game.path)) if simple is None else simple
                result = engine.patch(backup, rels, translator, simple_letters=plain, progress=progress, cancel=cancel)
            except Cancelled:
                return lambda: self._finished("Durdurdum. Bu turda oyunda hiçbir şey değişmedi.", DIM)
            finally:
                translator.close()
            return lambda: self._translated(result, translator.notes, simple)

        self._run(work, lambda msg: self._finished(msg, YELLOW))

    def _finished(self, text: str, color: str) -> None:
        self.busy = False
        self._ready()
        self.status.configure(text=text, text_color=color)

    def _translated(self, r: engine.PatchResult, notes: list[str], simple: bool | None) -> None:
        if not r.files:
            why = next(iter(r.skipped.values()), "çevrilecek yeni metin yok")
            self._finished(f"Oyunda bir şey değiştirmedim: {why}.", YELLOW)
            return
        assert self.game
        if simple is not None:  # yalnız düğmeye basılınca hatırlanır
            self.settings.simple_letters[str(self.game.path)] = simple
        self.settings.auto_simple[str(self.game.path)] = bool(r.simplified)
        self.settings.save()
        lines = ["Oyunun artık Türkçe! Oyun dilini İngilizce bırak, yazılar Türkçe görünecek."]
        if r.added:
            lines.append(f"Oyunun yazı tipinde olmayan {_letter_names(r.added)} harflerini ekledim.")
        if r.simplified:
            plain = _letter_names(letters.simplify(r.simplified, r.simplified))
            lines.append(f"Oyunun yazı tipi {_letter_names(r.simplified)} göstermediği için yerlerine {plain} yazdım.")
        if r.kept:
            lines.append(f"{r.kept} metni bozmamak için İngilizce bıraktım.")
        if r.skipped:
            lines.append(f"{len(r.skipped)} dosyaya güvenli olmadığı için dokunmadım.")
        self._finished("\n".join(lines + notes), GREEN)

    def restore(self) -> None:
        if self.busy or not self.backup or not self._game_closed():
            return
        self.busy = True
        backup = self.backup
        self._show("Orijinal dosyalar geri konuyor…", bar=0.5)

        def work() -> Callable[[], None]:
            r = backup.restore()

            def done() -> None:
                if r.failed:
                    rel, why = next(iter(r.failed.items()))
                    self._finished(f"{len(r.failed)} dosya geri dönemedi. {rel}: {why}\nOyunu kapatıp tekrar dene.", YELLOW)
                elif r.updated:
                    text = f"Oyun orijinal haline döndü. Oyun güncellendiği için {len(r.updated)} dosya zaten yeni haldeydi."
                    self._finished(text, GREEN)
                else:
                    self._finished("Oyun orijinal haline döndü.", GREEN)

            return done

        self._run(work, lambda msg: self._finished(msg, YELLOW))

    # --- indirmeler ---

    def _download_screen(self, title: str, start: str, label: str):
        """İndirme ekranını açar: (iptal bayrağı, ilerleme, bitiş) döndürür."""
        self.busy = True
        self.cancel.set()  # süren tarama varsa bırak
        cancel = self.cancel = threading.Event()
        self.name.configure(text=title)

        def stop() -> None:
            cancel.set()
            self.primary.configure(state="disabled", text="Durduruluyor…")

        self._show(start, primary=("Vazgeç", stop), bar=0)

        def progress(f: float) -> None:
            def draw() -> None:
                if self.busy:
                    self.bar.set(f)
                    self.status.configure(text=f"{label}  %{int(f * 100)}")

            self._draw(draw)

        def finished(text: str, color: str) -> None:
            self.busy = False
            self._show(text, color, ("Tamam", self._back))

        return cancel, progress, finished

    def _back(self) -> None:
        self.select(self.game) if self.game else self._welcome()

    def _get_model(self, then: Callable[[], None] | None = None) -> None:
        """Yerel çeviriyi bir kez indirir. `then` verilirse bitince oyunun ekranına dönüp onu çağırır."""
        size = local.size_text(self.model)
        label = f"Yerel çeviri indiriliyor ({size}, yalnız bir kez)…"
        cancel, progress, finished = self._download_screen("Yerel çeviri", label, label)

        def resume() -> None:
            assert self.game and then
            self.busy = False
            self.name.configure(text=self.game.name)
            self._ready()
            then()

        def stopped() -> None:
            finished("İndirmeyi durdurdun. Tekrar başlatırsan kaldığı yerden devam eder.", DIM)
            if then and local.usable(self.model):
                text = "İndirmeyi durdurdun, sonra kaldığı yerden sürer. İstersen şimdi elindeki küçük modelle çevireyim; Türkçesi daha zayıf olur."
                self._show(text, DIM, ("Küçük modelle çevir", resume), ("Vazgeç", self._back))

        def work() -> Callable[[], None]:
            try:
                local.download(self.model, progress, cancel)
            except local.ModelError:
                if then and local.usable(self.model):  # internet ya da yer yok: elindeki küçük modelle çevirir
                    return resume
                raise
            except local.Stopped:
                return stopped
            if then:
                return resume
            return lambda: finished("Yerel çeviri hazır! Artık internet olmadan da çeviri yapabilirsin.", GREEN)

        self._run(work, lambda msg: finished(msg, YELLOW))

    # --- TrCraft'ın kendi güncellemesi ---

    def _after_update(self, note: str) -> None:
        """Açılışta: az önceki güncellemenin sonucunu söyler, yoksa sessizce yeni sürüm arar."""
        exe = update.installed_exe()
        if not exe:
            return

        def say(text: str, color: str) -> None:
            if self.games:  # kısayol sorusunun düğmeleri bu yazının altında kalmasın
                self._show(text, color)
            else:
                self.status.configure(text=text, text_color=color)

        if note in (update.UPDATED, update.FAILED):
            threading.Thread(target=update.clean, args=(exe, self.data / "guncelleme"), daemon=True).start()
        if note == update.UPDATED:
            say(f"TrCraft {__version__} sürümüne güncellendi. Soldan oyununu seç.", GREEN)
            return
        if note == update.FAILED:
            text = "Güncelleme kurulamadı, eski sürümle devam ediyorsun. Açık başka TrCraft penceresi varsa kapatıp tekrar dene."
            say(text, YELLOW)

        def look() -> None:
            try:
                new = update.newer()
            except Exception:  # sormadan bakıyoruz, internet yoksa rahatsız etme
                return
            if new:
                self._events.put(lambda: self._offer(new.version))

        threading.Thread(target=look, daemon=True).start()

    def _offer(self, version: str) -> None:
        self.update_button.configure(
            text=f"Güncelle ({version})", fg_color=RED, hover_color=RED_HOVER, text_color=TEXT, anchor="center"
        )

    def _update(self) -> None:
        exe = update.installed_exe()
        if self.busy or not exe:
            return
        cancel, progress, finished = self._download_screen("TrCraft güncellemesi", "Yeni sürüm aranıyor…", "Yeni sürüm indiriliyor…")

        def leave() -> None:
            self.busy, self.closing = False, True

        def work() -> Callable[[], None]:
            new = update.newer()
            if not new:
                return lambda: finished(f"En yeni sürümü kullanıyorsun ({__version__}).", GREEN)
            update.check_writable(exe.parent)
            try:
                staged = update.download(new, self.data / "guncelleme", progress, cancel)
            except update.Stopped:
                return lambda: finished("Güncellemeden vazgeçtin, hiçbir şey değişmedi.", DIM)
            update.start(staged, "--install", str(exe), folder=exe.parent)
            return leave

        self._run(work, lambda msg: finished(msg, YELLOW))

    # --- ayarlar ---

    def _dialog(self, title: str, size: str) -> ctk.CTkToplevel:
        w = ctk.CTkToplevel(self, fg_color=BG)
        w.title(title)
        w.geometry(size)
        w.transient(self)
        w.after(150, lambda: w.winfo_exists() and (w.lift(), w.grab_set()))
        if sys.platform == "win32":  # customtkinter 200 ms sonra kendi simgesini koyuyor
            w.after(300, lambda: w.winfo_exists() and w.iconbitmap(ICON))
        return w

    def _open_settings(self) -> None:
        w = self._dialog("Ayarlar", "540x440")
        w.resizable(False, False)
        ctk.CTkLabel(w, text="Çeviriyi kim yapsın?", font=(FONT, 20, "bold"), text_color=TEXT).pack(anchor="w", padx=28, pady=(24, 10))
        choice = ctk.CTkSegmentedButton(
            w, values=list(SERVICES.values()), height=38, font=(FONT, 14), fg_color=CARD, unselected_color=CARD,
            unselected_hover_color=HOVER, selected_color=RED, selected_hover_color=RED_HOVER, text_color=TEXT,
            command=lambda _v: describe(),
        )  # fmt: skip
        choice.set(SERVICES[self.settings.engine])
        choice.pack(fill="x", padx=28)
        about = ctk.CTkLabel(w, font=(FONT, 13), text_color=DIM, wraplength=480, justify="left")
        about.pack(anchor="w", padx=28, pady=(12, 6))
        extra = ctk.CTkFrame(w, fg_color="transparent")
        extra.pack(fill="x", padx=28)
        link = {"fg_color": "transparent", "hover_color": HOVER, "text_color": RED, "font": (FONT, 13), "width": 10}
        key = ctk.CTkEntry(
            extra, height=40, show="•", border_width=0, fg_color=CARD, text_color=TEXT, font=(FONT, 13), placeholder_text="DeepL anahtarı"
        )
        if self.settings.deepl_key:
            key.insert(0, self.settings.deepl_key)
        key_link = ctk.CTkButton(extra, text="DeepL anahtarımı aç", command=lambda: webbrowser.open(KEY_URL), **link)
        credit = ctk.CTkButton(
            extra, text="Modeller: Gemma 4 (Apache 2.0), quickmt-en-tr (CC BY 4.0)", command=lambda: webbrowser.open(MODEL_URL), **link
        )

        def drop() -> None:
            if self.busy:
                return
            try:
                local.remove(self.model)
            except local.ModelError as e:
                self._log()
                about.configure(text=friendly(e))
            else:
                describe()

        delete = ctk.CTkButton(extra, text="İndirileni sil", command=drop, **link)

        usage = ctk.CTkLabel(extra, text="", font=(FONT, 13), text_color=DIM)

        def ask_usage(saved: str) -> None:
            found = deepl_usage(saved)
            if found:
                used, total = found
                text = f"Kalan DeepL hakkın: {max(total - used, 0):,} / {total:,} karakter".replace(",", ".")
                self._events.put(lambda: usage.configure(text=text) if w.winfo_exists() else None)

        if self.settings.deepl_key:
            threading.Thread(target=ask_usage, args=(self.settings.deepl_key,), daemon=True).start()

        def show_key() -> None:
            key.pack(fill="x", pady=(6, 6))
            usage.pack(anchor="w", padx=6)
            key_link.pack(anchor="w")

        def picked() -> str:
            return next(k for k, v in SERVICES.items() if v == choice.get())

        def describe() -> None:
            for child in extra.winfo_children():
                child.pack_forget()
            service = picked()
            if service == "deepl":
                about.configure(text="En doğal Türkçe. Ücretsiz bir DeepL anahtarı ister; anahtar yalnızca bu bilgisayarda saklanır.")
                show_key()
            elif service == "google":
                about.configure(
                    text="Anahtar istemez, hemen çalışır. Oyun metinleri çeviri için Google'a gönderilir.\n"
                    "İstersen DeepL anahtarını da yaz: Google takılırsa kalan metinleri DeepL çevirir."
                )
                show_key()
            else:
                here = local.ready(self.model)
                text = "Çeviriyi bilgisayarın yapar: hesap, anahtar ve internet gerekmez. "
                if local.strong():
                    text += "Yapay zekâ modelini belleğine göre TrCraft seçer; doğal çevirir ama yavaştır, büyük oyunlar saatler sürebilir. "
                else:
                    text += "Hızlıdır ama Türkçesi o kadar doğal değildir. "
                about.configure(text=text + ("İndirildi, kullanıma hazır." if here else f"Bir kez {local.size_text(self.model)} indirilir."))
                credit.pack(anchor="w")
                if local.leftovers(self.model):
                    delete.pack(anchor="w")

        def save() -> None:
            service, typed = picked(), key.get().strip()
            if service == "deepl" and not typed:
                about.configure(text="DeepL için anahtarını yapıştırman gerekiyor. Anahtarın yoksa Google'ı ya da Yerel'i seçebilirsin.")
                key.focus_set()
                return
            self.settings.service, self.settings.deepl_key = service, typed
            self.settings.save()
            w.destroy()
            if service == "local" and not self.busy and not local.ready(self.model):
                self._get_model()

        describe()
        row = ctk.CTkFrame(w, fg_color="transparent")
        row.pack(side="bottom", fill="x", padx=28, pady=22)
        ctk.CTkLabel(row, text=f"TrCraft {__version__}", font=(FONT, 12), text_color=DIM).pack(side="left")
        ctk.CTkButton(
            row, text="Kaydet", height=40, width=120, fg_color=RED, hover_color=RED_HOVER, font=(FONT, 14, "bold"), command=save
        ).pack(side="right")
        if update.installed_exe():
            short = ctk.CTkButton(w, text="Masaüstüne kısayol koy", **link)
            short.configure(command=lambda: short.configure(text=self._make_shortcut(), state="disabled"))
            short.pack(side="bottom", anchor="w", padx=28)

    # --- çevirileri düzeltme ---

    def _corrections(self, game: stores.Game) -> Corrections:
        return Corrections(self.data / "ceviri.db", game.name)

    def _open_corrections(self) -> None:
        """Çevrilen metinlerin listesi: birini seç, Türkçesini düzelt, oyuna uygula."""
        if self.busy or not self.game:
            return
        store = self._corrections(self.game)
        rows = {r.source: r for r in store.rows()}
        if not rows:
            store.close()
            self.status.configure(text="Bu oyunun çevirileri listede yok. Bir kez Yeniden çevir'e bas, sonra düzeltebilirsin.", text_color=DIM)
            return
        w = self._dialog("Çevirileri düzelt", "860x600")
        w.minsize(680, 480)
        w.grid_columnconfigure(0, weight=1)
        w.grid_rowconfigure(1, weight=1)
        search = ctk.CTkEntry(w, height=38, border_width=0, fg_color=CARD, font=(FONT, 13), placeholder_text="İngilizce ya da Türkçe ara")
        search.grid(row=0, column=0, sticky="ew", padx=20, pady=(20, 10))

        scale = w._get_window_scaling()  # Treeview Windows ölçeğini (%125, %150) kendisi bilmiyor
        style = ttk.Style(w)
        style.theme_use("clam")
        style.configure("Tr.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, borderwidth=0,
                        rowheight=round(30 * scale), font=(FONT, -round(13 * scale)))  # fmt: skip
        style.configure("Tr.Treeview.Heading", background=CARD, foreground=DIM, relief="flat", font=(FONT, -round(12 * scale)))
        style.map("Tr.Treeview", background=[("selected", HOVER)], foreground=[("selected", TEXT)])
        style.map("Tr.Treeview.Heading", background=[("active", CARD)])
        style.layout("Tr.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        box = ctk.CTkFrame(w, fg_color=CARD)
        box.grid(row=1, column=0, sticky="nsew", padx=20)
        box.grid_columnconfigure(0, weight=1)
        box.grid_rowconfigure(0, weight=1)
        tree = ttk.Treeview(box, columns=("en", "tr"), show="headings", style="Tr.Treeview", selectmode="browse")
        tree.heading("en", text="İngilizce", anchor="w")
        tree.heading("tr", text="Türkçe", anchor="w")
        tree.tag_configure("manual", foreground=GREEN)
        tree.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        bar = ctk.CTkScrollbar(box, command=tree.yview)
        bar.grid(row=0, column=1, sticky="ns", pady=8)
        tree.configure(yscrollcommand=bar.set)

        source = ctk.CTkLabel(w, text="", font=(FONT, 13), text_color=DIM, wraplength=800, justify="left", anchor="w")
        source.grid(row=2, column=0, sticky="ew", padx=20, pady=(12, 4))
        edit = ctk.CTkTextbox(w, height=70, fg_color=CARD, font=(FONT, 14), text_color=TEXT, wrap="word")
        edit.grid(row=3, column=0, sticky="ew", padx=20)
        foot = ctk.CTkFrame(w, fg_color="transparent")
        foot.grid(row=4, column=0, sticky="ew", padx=20, pady=(12, 20))
        foot.grid_columnconfigure(0, weight=1)
        info = ctk.CTkLabel(foot, text="", font=(FONT, 13), text_color=DIM, wraplength=440, justify="left", anchor="w")
        info.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        shown: dict[str, str] = {}  # tablodaki satır -> İngilizce metin
        now = ""  # düzenlenen İngilizce metin

        def values(text: str) -> tuple[str, str]:
            return text.replace("\n", " ⏎ "), rows[text].text.replace("\n", " ⏎ ")

        def fill() -> None:
            tree.delete(*tree.get_children())
            shown.clear()
            want = lower(search.get().strip())
            hits = [r for r in rows.values() if want in lower(r.source) or want in lower(r.text)]
            for r in hits[:MAX_ROWS]:
                shown[tree.insert("", "end", values=values(r.source), tags=("manual",) if r.manual else ())] = r.source
            text = f"{len(hits)} metin. Yeşiller senin düzelttiklerin."
            if len(hits) > MAX_ROWS:
                text = f"{len(hits)} metnin ilk {MAX_ROWS} tanesi görünüyor. Aradığını yukarıya yaz."
            info.configure(text=text, text_color=DIM)

        def refresh() -> None:
            rows.update({r.source: r for r in store.rows()})
            for item, text in shown.items():
                if text == now:
                    tree.item(item, values=values(text), tags=("manual",) if rows[text].manual else ())

        def keep() -> bool:
            """Kutudaki değişikliği saklar; metin geçersizse nedenini yazıp False döndürür."""
            text = edit.get("1.0", "end-1c")
            if not now or text == rows[now].text:
                return True
            try:
                store.save(now, text)
            except ValueError as e:
                info.configure(text=str(e), text_color=YELLOW)
                return False
            refresh()
            info.configure(text="Kaydettim. Bitince Oyuna uygula'ya bas.", text_color=GREEN)
            return True

        def show(text: str) -> None:
            nonlocal now
            now = text
            source.configure(text=text if len(text) < 400 else text[:400] + "…")
            edit.delete("1.0", "end")
            edit.insert("1.0", rows[text].text)
            edit.edit_reset()

        def pick(_event: object = None) -> None:
            chosen = tree.selection()
            if not chosen or shown[chosen[0]] == now:
                return
            if keep():
                show(shown[chosen[0]])
            else:  # düzeltilmeden başka satıra geçmesin, yazdığı kaybolmasın
                tree.selection_set([item for item, text in shown.items() if text == now])

        def reset() -> None:
            if now:
                store.reset(now)
                refresh()
                show(now)
                info.configure(text="Otomatik çeviriye döndü.", text_color=DIM)

        def close() -> None:
            store.close()
            w.destroy()

        def leave() -> None:
            if keep() or self._ask("Bu düzeltme kaydedilemedi: " + info.cget("text") + "\n\nKaydetmeden kapatayım mı?"):
                close()

        def apply() -> None:
            if keep():
                close()
                self.translate()

        plain = {"height": 40, "font": (FONT, 14), "fg_color": CARD, "hover_color": HOVER}
        ctk.CTkButton(foot, text="Sıfırla", width=90, command=reset, **plain).grid(row=0, column=1, padx=(0, 8))
        ctk.CTkButton(foot, text="Kaydet", width=90, command=keep, **plain).grid(row=0, column=2, padx=(0, 8))
        ctk.CTkButton(
            foot, text="Oyuna uygula", width=130, height=40, font=(FONT, 14, "bold"), fg_color=RED, hover_color=RED_HOVER, command=apply
        ).grid(row=0, column=3)
        search.bind("<KeyRelease>", lambda _e: fill())
        tree.bind("<<TreeviewSelect>>", pick)
        w.protocol("WM_DELETE_WINDOW", leave)
        fill()
        tree.selection_set(tree.get_children()[0])

    def _close(self) -> None:
        """Yazma sürüyorsa önce temizce bitmesini bekler."""
        self.cancel.set()
        self.closing = True


def main(note: str = "") -> None:
    ctk.set_appearance_mode("dark")
    App(note=note).mainloop()
    os._exit(0)  # bütün yazma işleri bitti; yanıt bekleyen bir çeviri isteği kapanışı geciktirmesin
