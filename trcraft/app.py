"""Arayüz: oyunu seç, "Türkçe Yap"a bas. Gerisi otomatik."""

from __future__ import annotations

import json
import os
import queue
import threading
import traceback
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from . import __version__, engine, scan, update
from .backup import Backup, BackupError
from .translate import Cancelled, TranslateError, Translator

KEY_URL = "https://www.deepl.com/your-account/keys"
BG, CARD, HOVER = "#14161c", "#1d2029", "#292d3a"
TEXT, DIM = "#f2f3f7", "#9aa1b2"
RED, RED_HOVER, GREEN, YELLOW = "#e5384f", "#c52c41", "#3ecf8e", "#f0b849"
FONT = "Segoe UI"


def data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "TrCraft"


@dataclass
class Settings:
    path: Path
    deepl_key: str = ""
    simple_letters: list[str] = field(default_factory=list)  # Türkçe harfleri göstermeyen oyunlar
    folders: list[str] = field(default_factory=list)  # elle eklenen oyunlar

    @classmethod
    def load(cls, path: Path) -> Settings:
        s = cls(path)
        try:
            saved = json.loads(path.read_text("utf-8"))
            for name in ("deepl_key", "simple_letters", "folders"):
                if isinstance(saved.get(name), type(getattr(s, name))):
                    setattr(s, name, saved[name])
        except (OSError, ValueError, AttributeError):
            pass
        return s

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = {"deepl_key": self.deepl_key, "simple_letters": self.simple_letters, "folders": self.folders}
        self.path.write_text(json.dumps(body, ensure_ascii=False, indent=1), "utf-8")


def friendly(error: BaseException) -> str:
    if isinstance(error, (TranslateError, BackupError, update.UpdateError)):
        return str(error)
    if isinstance(error, PermissionError):
        return "Windows dosyaya yazmama izin vermedi. Oyunu kapatıp tekrar dene. Yine olmazsa TrCraft'ı yönetici olarak çalıştır."
    if isinstance(error, OSError):
        return f"Dosya okunamadı ya da yazılamadı: {error.strerror or error}"
    return "Beklenmedik bir hata oldu. Ayrıntısı hata.txt dosyasına yazıldı."


class App(ctk.CTk):
    def __init__(self, data: Path | None = None, games: list[scan.Game] | None = None, note: str = ""):
        super().__init__(fg_color=BG)
        self.data = data or data_dir()
        self.settings = Settings.load(self.data / "ayarlar.json")
        self.game: scan.Game | None = None
        self.backup: Backup | None = None
        self.found: scan.ScanResult | None = None
        self.busy = False  # oyuna yazan bir iş sürüyor
        self.closing = False
        self.cancel = threading.Event()
        self.checks: dict[str, ctk.BooleanVar] = {}
        self._events: queue.Queue[Callable[[], None]] = queue.Queue()
        self._rows: dict[str, ctk.CTkButton] = {}

        self.title("TrCraft")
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

        own = [scan.Game(Path(p).name, Path(p), "Elle eklendi") for p in self.settings.folders if Path(p).is_dir()]
        installed = scan.installed_games() if games is None else games
        known = {str(g.path).lower() for g in installed}
        self.games = [*installed, *(g for g in own if str(g.path).lower() not in known)]
        self._list_games()
        self._welcome()
        self._after_update(note)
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
        self.search.bind("<KeyRelease>", lambda _e: self._list_games())
        self.list = ctk.CTkScrollableFrame(side, fg_color=CARD, corner_radius=0)
        self.list.grid(row=2, column=0, sticky="nsew", padx=6)
        self.list.grid_columnconfigure(0, weight=1)
        quiet = {"fg_color": "transparent", "hover_color": HOVER, "text_color": DIM, "anchor": "w", "height": 36, "font": (FONT, 13)}
        ctk.CTkButton(side, text="+  Oyun klasörü ekle", command=self._add_folder, **quiet).grid(row=3, column=0, sticky="ew", padx=12)
        ctk.CTkButton(side, text="Ayarlar", command=self._open_settings, **quiet).grid(
            row=5, column=0, sticky="ew", padx=12, pady=(0, 14)
        )
        self.update_button = ctk.CTkButton(side, text="Güncelle", command=self._update, **quiet)
        if update.installed_exe():
            self.update_button.grid(row=4, column=0, sticky="ew", padx=12)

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
        self.toggle = ctk.CTkButton(
            m, text="", width=10, height=30, fg_color="transparent", hover_color=HOVER, text_color=DIM, font=(FONT, 13),
            command=self._toggle_details,
        )  # fmt: skip
        self.toggle.grid(row=4, column=0, sticky="w", pady=(22, 6))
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

    def _set_details(self, open_: bool) -> None:
        self.toggle.configure(text="Ayrıntıları gizle" if open_ else "Ayrıntılar")
        self.details.grid() if open_ else self.details.grid_remove()

    def _toggle_details(self) -> None:
        self._set_details(not self.details.winfo_ismapped())

    def _welcome(self) -> None:
        self.name.configure(text="Hangi oyunu Türkçe yapalım?")
        if self.games:
            self._show("Soldan oyununu seç, metin dosyalarını ben bulurum.")
        else:
            self._show("Yüklü oyun bulamadım. Oyunun kurulu olduğu klasörü göster.", primary=("Oyun klasörü seç", self._add_folder))

    def _list_games(self) -> None:
        for row in self.list.winfo_children():
            row.destroy()
        self._rows = {}
        want = self.search.get().strip().lower()
        for i, g in enumerate(g for g in self.games if want in g.name.lower()):
            label = g.name if len(g.name) <= 28 else g.name[:27] + "…"
            b = ctk.CTkButton(
                self.list, text=label, anchor="w", height=38, corner_radius=8, font=(FONT, 14), text_color=TEXT,
                fg_color=HOVER if g == self.game else "transparent", hover_color=HOVER, command=lambda g=g: self.select(g),
            )  # fmt: skip
            b.grid(row=i, column=0, sticky="ew", pady=1)
            self._rows[str(g.path)] = b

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
        game = next((g for g in self.games if g.path.resolve() == path), None)
        if game is None:
            game = scan.Game(path.name, path, "Elle eklendi")
            self.games.append(game)
            self.settings.folders.append(str(path))
            self.settings.save()
            self._list_games()
        self.select(game)

    # --- arka plan işleri ---

    def _pump(self) -> None:
        try:
            while True:
                self._events.get_nowait()()
        except queue.Empty:
            pass
        if self.closing and not self.busy:
            self.destroy()
            return
        self.after(50, self._pump)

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

    def select(self, game: scan.Game) -> None:
        if self.busy:
            return
        self.cancel.set()  # önceki oyunun taraması varsa bırak
        cancel = self.cancel = threading.Event()
        self.game, self.found = game, None
        for path, row in self._rows.items():
            row.configure(fg_color=HOVER if path == str(game.path) else "transparent")
        self.name.configure(text=game.name)
        self._show("Metin dosyaları aranıyor…", bar=0)

        def current() -> bool:
            return self.cancel is cancel

        def progress(f: float, _name: str) -> None:
            self._events.put(lambda: self.bar.set(f) if current() and self.found is None else None)

        def work() -> Callable[[], None]:
            backup = Backup(self.data / "yedek", game.path)
            found = scan.find_text_files(game.path, backup.original_path, progress, cancel.is_set)
            return lambda: self._scanned(backup, found) if current() else None

        self._run(work, lambda msg: self._show(msg, YELLOW, ("Tekrar dene", lambda: self.select(game))) if current() else None)

    def _scanned(self, backup: Backup, found: scan.ScanResult) -> None:
        self.backup, self.found = backup, found
        self._fill_details()
        self._ready()

    def _fill_details(self) -> None:
        for w in self.details.winfo_children():
            w.destroy()
        self.checks = {}
        assert self.found and self.game
        letters = ctk.BooleanVar(value=str(self.game.path) in self.settings.simple_letters)

        def save_letters() -> None:
            path = str(self.game.path)
            self.settings.simple_letters = [p for p in self.settings.simple_letters if p != path] + ([path] if letters.get() else [])
            self.settings.save()

        ctk.CTkSwitch(
            self.details, text="Oyunda ğ, ı, ş yerine kutu ya da boşluk çıkıyorsa aç", variable=letters, command=save_letters,
            font=(FONT, 13), progress_color=RED,
        ).grid(sticky="w", padx=10, pady=(8, 12))  # fmt: skip
        shown = self.found.files[:200]
        for f in self.found.files:
            self.checks[f.rel] = ctk.BooleanVar(value=f.sure)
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
            self._show("Bu oyun Türkçe. Orijinal dosyaların güvende.", GREEN, ("Orijinale Döndür", self.restore), again, details=True)
        elif not files:
            self._show("Bu oyunda açabildiğim bir metin dosyası yok." + notes, YELLOW)
        elif not chosen:
            text = "Metin olabilecek dosyalar buldum ama emin değilim. Aşağıdan doğru olanları işaretle."
            self._show(text, YELLOW, details=True)
            self._set_details(True)
        else:
            warn = "\nBu oyunda hile koruması var, değişen dosyayı kabul etmeyebilir." if self.found.anticheat else ""
            text = f"{len(chosen)} dosyada {count} metin buldum. Hazırım!"
            self._show(text + warn + notes, YELLOW if warn else DIM, ("Türkçe Yap", self.translate), details=True)

    # --- çeviri ve geri alma ---

    def translate(self) -> None:
        assert self.found and self.backup and self.game
        rels, backup, game = self._chosen(), self.backup, self.game
        if self.busy or not rels:
            return
        if self.found.anticheat and not messagebox.askyesno(
            "TrCraft",
            "Bu oyunda hile koruması var. Çevrimiçi oynarken değişen dosyalar yüzünden oyun açılmayabilir "
            "ya da hesabın ceza alabilir.\n\nYine de devam edeyim mi?",
            icon="warning",
            default="no",
        ):
            return
        self.busy = True
        cancel = self.cancel = threading.Event()
        simple = str(game.path) in self.settings.simple_letters
        key = self.settings.deepl_key

        def stop() -> None:
            cancel.set()
            self.primary.configure(state="disabled", text="Durduruluyor…")

        self._show("Başlıyorum…", primary=("Durdur", stop), bar=0)

        def progress(f: float, text: str) -> None:
            stage = f"Türkçeye çevriliyor…  %{int(f * 100)}" if f < 0.85 else "Oyuna ekleniyor…"

            def draw() -> None:
                if self.busy:
                    self.bar.set(f)
                    self.status.configure(text=stage)

            self._events.put(draw)

        def work() -> Callable[[], None]:
            translator = Translator(self.data / "ceviri.db", "deepl" if key else "google", "en", key, game.name)
            try:
                result = engine.patch(backup, rels, translator, simple_letters=simple, progress=progress, cancel=cancel)
            except Cancelled:
                return lambda: self._finished("Durdurdum. Bu turda oyunda hiçbir şey değişmedi.", DIM)
            finally:
                translator.close()
            return lambda: self._translated(result, translator.notes)

        self._run(work, lambda msg: self._finished(msg, YELLOW))

    def _finished(self, text: str, color: str) -> None:
        self.busy = False
        self._ready()
        self.status.configure(text=text, text_color=color)

    def _translated(self, r: engine.PatchResult, notes: list[str]) -> None:
        if not r.files:
            why = next(iter(r.skipped.values()), "çevrilecek yeni metin yok")
            self._finished(f"Oyunda bir şey değiştirmedim: {why}.", YELLOW)
            return
        lines = ["Oyunun artık Türkçe! Oyun dilini İngilizce bırak, yazılar Türkçe görünecek."]
        if r.kept:
            lines.append(f"{r.kept} metni bozmamak için İngilizce bıraktım.")
        if r.skipped:
            lines.append(f"{len(r.skipped)} dosyaya güvenli olmadığı için dokunmadım.")
        self._finished("\n".join(lines + notes), GREEN)

    def restore(self) -> None:
        if self.busy or not self.backup:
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

    # --- TrCraft'ın kendi güncellemesi ---

    def _after_update(self, note: str) -> None:
        """Açılışta: az önceki güncellemenin sonucunu söyler, yoksa sessizce yeni sürüm arar."""
        exe = update.installed_exe()
        if not exe:
            return
        if note in (update.UPDATED, update.FAILED):
            threading.Thread(target=update.clean, args=(exe, self.data / "guncelleme"), daemon=True).start()
        if note == update.UPDATED:
            self.status.configure(text=f"TrCraft {__version__} sürümüne güncellendi. Soldan oyununu seç.", text_color=GREEN)
            return
        if note == update.FAILED:
            text = "Güncelleme kurulamadı, eski sürümle devam ediyorsun. Açık başka TrCraft penceresi varsa kapatıp tekrar dene."
            self.status.configure(text=text, text_color=YELLOW)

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
        self.busy = True
        self.cancel.set()  # süren tarama varsa bırak
        cancel = self.cancel = threading.Event()
        self.name.configure(text="TrCraft güncellemesi")

        def stop() -> None:
            cancel.set()
            self.primary.configure(state="disabled", text="Durduruluyor…")

        self._show("Yeni sürüm aranıyor…", primary=("Vazgeç", stop), bar=0)

        def progress(f: float) -> None:
            def draw() -> None:
                if self.busy:
                    self.bar.set(f)
                    self.status.configure(text=f"Yeni sürüm indiriliyor…  %{int(f * 100)}")

            self._events.put(draw)

        def back() -> None:
            if self.game:
                self.select(self.game)
            else:
                self._welcome()

        def finished(text: str, color: str) -> None:
            self.busy = False
            self._show(text, color, ("Tamam", back))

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

    def _open_settings(self) -> None:
        w = ctk.CTkToplevel(self, fg_color=BG)
        w.title("Ayarlar")
        w.geometry("520x330")
        w.resizable(False, False)
        w.transient(self)
        w.after(150, lambda: w.winfo_exists() and (w.lift(), w.grab_set()))
        ctk.CTkLabel(w, text="Daha iyi çeviri", font=(FONT, 20, "bold"), text_color=TEXT).pack(anchor="w", padx=28, pady=(24, 6))
        about = (
            "DeepL anahtarını girersen çevirileri DeepL yapar ve Türkçesi daha doğal olur. Boş bırakırsan Google Çeviri "
            "kullanılır. Oyun metinleri çeviri için bu servise gönderilir. Anahtar yalnızca bu bilgisayarda saklanır."
        )
        ctk.CTkLabel(w, text=about, font=(FONT, 13), text_color=DIM, wraplength=460, justify="left").pack(anchor="w", padx=28)
        key = ctk.CTkEntry(w, height=40, show="•", border_width=0, fg_color=CARD, font=(FONT, 13), placeholder_text="DeepL anahtarı")
        if self.settings.deepl_key:
            key.insert(0, self.settings.deepl_key)
        key.pack(fill="x", padx=28, pady=(16, 6))
        ctk.CTkButton(
            w, text="DeepL anahtarımı aç", fg_color="transparent", hover_color=HOVER, text_color=RED, font=(FONT, 13), width=10,
            command=lambda: webbrowser.open(KEY_URL),
        ).pack(anchor="w", padx=22)  # fmt: skip

        def save() -> None:
            self.settings.deepl_key = key.get().strip()
            self.settings.save()
            w.destroy()

        row = ctk.CTkFrame(w, fg_color="transparent")
        row.pack(side="bottom", fill="x", padx=28, pady=22)
        ctk.CTkLabel(row, text=f"TrCraft {__version__}", font=(FONT, 12), text_color=DIM).pack(side="left")
        ctk.CTkButton(row, text="Kaydet", height=40, width=120, fg_color=RED, hover_color=RED_HOVER, font=(FONT, 14, "bold"), command=save).pack(
            side="right"
        )

    def _close(self) -> None:
        """Yazma sürüyorsa önce temizce bitmesini bekler."""
        self.cancel.set()
        self.closing = True


def main(note: str = "") -> None:
    ctk.set_appearance_mode("dark")
    App(note=note).mainloop()
    os._exit(0)  # bütün yazma işleri bitti; yanıt bekleyen bir çeviri isteği kapanışı geciktirmesin
