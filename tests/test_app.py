"""Uygulamayı sahte oyunlarla baştan sona dener: uyarılar, yazma, düzeltme, geri alma. Ekran yoksa atlanır."""

import json
import os
import sys
import time
import tkinter
from dataclasses import replace
from pathlib import Path
from tkinter import ttk

import pytest

from trcraft import app as ui
from trcraft import local, risk, scan, shortcut, stores, translate, update

SOURCE = {"play": "Play the game", "bye": "See you later {0}", "win": "You won"}


def steady(make, tries: int = 5):
    """Windows sunucusu art arda pencere açılırken Tcl'in kendi dosyalarını ara sıra okuyamıyor; yalnız o hatada yeniden dener."""
    for left in reversed(range(tries)):
        try:
            return make()
        except tkinter.TclError as e:
            if not left or not any(m in str(e) for m in ("Can't find a usable", '"tcl_findLibrary"')):
                raise
            time.sleep(0.5)


def screen() -> bool:
    if sys.platform == "win32":  # orada ekran hep var; bir aksaklık testleri sessizce atlatmasın
        return True
    try:
        tkinter.Tk().destroy()
    except tkinter.TclError:
        return False
    return True


pytestmark = pytest.mark.skipif(not screen(), reason="ekran yok")


class Bench:
    """Uygulama + tek sahte oyun. `answers`: soru pencerelerine verilecek yanıtlar; `asked`: sorulanlar."""

    def __init__(self, tmp: Path, monkeypatch):
        self.dir = tmp / "Oyun ğış"
        self.dir.mkdir()
        self.file = self.dir / "en.json"
        self.file.write_text(json.dumps(SOURCE), "utf-8")
        self.original = self.file.read_bytes()
        self.data = tmp / "veri"
        self.data.mkdir()
        self.asked: list[str] = []
        self.answers: list[bool] = []
        self.sent: list[str] = []
        self.patch = monkeypatch
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda _t, text, **_k: (self.asked.append(text), self.answers.pop(0))[1])
        monkeypatch.setattr(translate, "_google", lambda texts, _s: (self.sent.extend(texts), ["TR " + t for t in texts])[1])
        monkeypatch.setattr(risk, "running", lambda _d: "")
        self.app: ui.App | None = None

    def open(self, note: str = "") -> ui.App:
        games = [stores.Game("Deneme", self.dir, "Steam"), stores.Game("Işık", self.dir / "yok", "Steam")]
        self.app = steady(lambda: ui.App(self.data, games, note))
        self.app.report_callback_exception = self._fail
        self.errors: list[BaseException] = []
        return self.app

    def _fail(self, _type, error, _tb) -> None:
        self.errors.append(error)

    def until(self, done, seconds: float = 20) -> None:
        end = time.monotonic() + seconds
        while not done():
            assert time.monotonic() < end, f"bitmedi: {self.status}"
            self.app.update()
            time.sleep(0.01)
        self.app.update()
        assert not self.errors

    @property
    def status(self) -> str:
        return self.app.status.cget("text")

    def select(self) -> None:
        self.app.select(self.app.games[0])
        self.until(lambda: self.app.found is not None )

    def translate(self) -> None:
        self.app.translate()
        self.until(lambda: not self.app.busy)

    def text(self) -> dict[str, str]:
        return json.loads(self.file.read_text("utf-8"))


@pytest.fixture
def bench(tmp_path, monkeypatch):
    b = Bench(tmp_path, monkeypatch)
    yield b
    if b.app:
        b.app.cancel.set()
        b.app.destroy()


def find(parent, kind, text: str = ""):
    for child in parent.winfo_children():
        if isinstance(child, kind) and (not text or child.cget("text") == text):
            return child
        if inner := find(child, kind, text):
            return inner
    return None


def dialog(b: Bench):
    b.app.update()
    return next(w for w in b.app.winfo_children() if isinstance(w, ui.ctk.CTkToplevel))


def test_translate_fix_and_restore(bench):
    bench.open()
    bench.select()
    assert not bench.app.details.winfo_children()
    bench.translate()
    assert bench.text() == {"play": "TR Play the game", "bye": "TR See you later {0}", "win": "TR You won"}
    assert not bench.asked

    bench.app._open_corrections()
    w = dialog(bench)
    tree, box = find(w, ttk.Treeview), find(w, ui.ctk.CTkTextbox)
    bench.app.update()
    first, second, _ = tree.get_children()
    assert tree.item(first, "values")[0] == SOURCE["play"]
    box.delete("1.0", "end")
    box.insert("1.0", "Oyunu oyna")
    tree.selection_set(second)  # başka satıra geçince kendiliğinden saklanır
    bench.app.update()
    assert tree.item(first, "values")[1] == "Oyunu oyna"
    box.delete("1.0", "end")
    box.insert("1.0", "Görüşürüz")  # {0} eksik: satırda kalır, neden kaybolmaz
    tree.selection_set(first)
    bench.app.update()
    assert tree.selection() == (second,)
    assert box.get("1.0", "end-1c") == "Görüşürüz"
    box.insert("end", " {0}")
    bench.sent.clear()
    find(w, ui.ctk.CTkButton, "Oyuna uygula").invoke()
    bench.until(lambda: not bench.app.busy)
    assert bench.text() == {"play": "Oyunu oyna", "bye": "Görüşürüz {0}", "win": "TR You won"}
    assert not bench.sent

    bench.app.restore()
    bench.until(lambda: not bench.app.busy)
    assert bench.file.read_bytes() == bench.original


def test_corrections_reset_search_and_empty(bench):
    bench.open()
    bench.select()
    bench.app._open_corrections()
    assert "Yeniden çevir" in bench.status
    bench.translate()
    bench.app._open_corrections()
    w = dialog(bench)
    tree, box, search = find(w, ttk.Treeview), find(w, ui.ctk.CTkTextbox), find(w, ui.ctk.CTkEntry)
    bench.app.update()
    box.delete("1.0", "end")
    box.insert("1.0", "Işıkla oyna")
    find(w, ui.ctk.CTkButton, "Kaydet").invoke()
    search.insert(0, "IŞIK")
    search._entry.focus_force()
    bench.app.update()
    search._entry.event_generate("<KeyRelease>")
    bench.app.update()
    assert len(tree.get_children()) == 1
    find(w, ui.ctk.CTkButton, "Sıfırla").invoke()
    assert box.get("1.0", "end-1c") == "TR Play the game"


def test_anticheat_warns_and_user_decides(bench):
    (bench.dir / "EasyAntiCheat").mkdir()
    (bench.dir / "EasyAntiCheat" / "EasyAntiCheat_EOS_Setup.exe").write_bytes(b"")
    bench.open()
    bench.select()
    assert "Easy Anti-Cheat" in bench.status and "ban" in bench.status
    bench.answers = [False]
    bench.translate()
    assert "BANLANABİLİR" in bench.asked[0] and bench.file.read_bytes() == bench.original
    bench.answers = [True]
    bench.translate()
    assert bench.text()["play"] == "TR Play the game"
    bench.select()
    assert "Çevrim içi oynamadan önce" in bench.status


def test_online_game_gets_a_mild_note(bench):
    managed = bench.dir / "Oyun_Data" / "Managed"
    managed.mkdir(parents=True)
    (managed / "Mirror.dll").write_bytes(b"")
    bench.open()
    bench.select()
    assert "çevrim içi modu olabilir" in bench.status
    bench.translate()
    assert not bench.asked


def test_running_game_asks_first(bench):
    bench.open()
    bench.select()
    bench.patch.setattr(risk, "running", lambda _d: "oyun.exe")
    bench.answers = [False]
    bench.translate()
    assert "oyun.exe" in bench.asked[0] and bench.file.read_bytes() == bench.original


def test_blocked_file_touches_nothing(bench):
    bench.open()
    bench.select()
    bench.patch.setattr(risk, "blocked", lambda paths: paths[0])
    bench.translate()
    assert "en.json" in bench.status and not bench.sent and bench.file.read_bytes() == bench.original


def test_local_service_downloads_once_then_translates(bench):
    ready = []

    def download(folder, progress, cancel):
        progress(0.5)
        ready.append(folder)

    class Model:
        def __init__(self, _folder):
            pass

        def translate(self, texts):
            return ["Yerel " + t for t in texts]

        def close(self):
            pass

    bench.patch.setattr(local, "download", download)
    bench.patch.setattr(local, "ready", lambda _f: bool(ready))
    bench.patch.setattr(local, "usable", lambda _f: bool(ready))
    bench.patch.setattr(local, "Model", Model)
    (bench.data / "ayarlar.json").write_text('{"service": "local"}', "utf-8")
    bench.open()
    bench.select()
    bench.app.translate()
    bench.until(lambda: ready and not bench.app.busy and bench.app.backup.is_patched)
    assert bench.text()["play"] == "Yerel Play the game" and not bench.sent


def test_local_download_can_be_cancelled(bench):
    def download(_folder, _progress, cancel):
        assert cancel.wait(10)
        raise local.Stopped

    bench.patch.setattr(local, "download", download)
    bench.open()
    bench.app._get_model()
    bench.app.update()
    bench.app.primary.invoke()
    bench.until(lambda: not bench.app.busy)
    assert "durdurdun" in bench.status
    bench.app.primary.invoke()
    assert "oyununu seç" in bench.status


def test_fast_download_does_not_freeze_window(bench):
    """Hızlı indirmede ilerleme, çizilebileceğinden sık gelir; pencere yine de Vazgeç'e yanıt vermeli."""
    pressed = []

    def download(_folder, progress, cancel):
        end = time.monotonic() + 8
        while not cancel.is_set():
            for _ in range(200):
                progress(0.42)
            time.sleep(0.001)
            assert time.monotonic() < end, "pencere dondu"
        raise local.Stopped

    def press():
        pressed.append(bench.status)
        bench.app.primary.invoke()

    bench.patch.setattr(local, "download", download)
    bench.open()
    bench.app._get_model()
    bench.app.after(500, press)
    bench.until(lambda: not bench.app.busy)
    assert pressed and "%42" in pressed[0]
    assert "durdurdun" in bench.status
    assert bench.app._events.qsize() <= 1


def test_settings(bench):
    bench.open()
    bench.app._open_settings()
    w = dialog(bench)
    choice, save = find(w, ui.ctk.CTkSegmentedButton), find(w, ui.ctk.CTkButton, "Kaydet")
    assert choice.get() == "Google"
    for name in ui.SERVICES.values():
        find(choice, ui.ctk.CTkButton, name).invoke()
        bench.app.update()
    find(choice, ui.ctk.CTkButton, "DeepL").invoke()
    save.invoke()  # anahtarsız DeepL kaydedilmez
    assert w.winfo_exists()
    assert bench.app.settings.service != "deepl"  # pencere X ile kapatılırsa eski seçim kalsın
    find(w, ui.ctk.CTkEntry).insert(0, "gizli:fx")
    save.invoke()
    assert ui.Settings.load(bench.data / "ayarlar.json").engine == "deepl"


def test_old_settings_keep_working(tmp_path):
    path = tmp_path / "ayarlar.json"
    path.write_text('{"deepl_key": "a:fx", "folders": []}', "utf-8")
    assert ui.Settings.load(path).engine == "deepl"
    path.write_text("{}", "utf-8")
    assert ui.Settings.load(path).engine == "google"


def test_first_launch_offers_shortcut_once(bench, tmp_path):
    made = []
    bench.patch.setattr(update, "installed_exe", lambda: tmp_path / "TrCraft.exe")
    bench.patch.setattr(update, "newer", lambda: None)
    bench.patch.setattr(shortcut, "exists", lambda: False)
    bench.patch.setattr(shortcut, "create", lambda exe: made.append(exe))
    bench.open()
    assert "kısayol" in bench.status and not made
    bench.app.primary.invoke()
    assert made == [tmp_path / "TrCraft.exe"] and "masaüstünde" in bench.status
    bench.app.destroy()
    bench.open()
    assert "kısayol" not in bench.status


@pytest.mark.parametrize("note", [update.UPDATED, update.FAILED])
def test_update_note_hides_shortcut_question(bench, tmp_path, note):
    bench.patch.setattr(update, "installed_exe", lambda: tmp_path / "TrCraft.exe")
    bench.patch.setattr(update, "newer", lambda: None)
    bench.patch.setattr(update, "clean", lambda *_a: None)
    bench.patch.setattr(shortcut, "exists", lambda: False)
    bench.open(note)
    bench.app.update()
    assert "ncelle" in bench.status and not bench.app.primary.winfo_ismapped() and not bench.app.second.winfo_ismapped()


def _unsure(bench, *counts):
    real = scan.find_text_files

    def find(*a, **k):
        found = real(*a, **k)
        one = found.files[0]
        found.files = [replace(one, sure=False), *(replace(one, rel=f"{n}.json", count=n, sure=False) for n in counts)]
        return found

    bench.patch.setattr(scan, "find_text_files", find)


def test_unsure_files_are_chosen_by_the_app(bench):
    _unsure(bench, 500, 200, 60)
    bench.open()
    bench.select()
    assert bench.app._chosen() == ["500.json", "200.json"]  # öbürleri çok az metin taşıyor
    assert "ben seçtim" in bench.status and bench.app.primary.cget("text") == "Türkçe Yap"
    assert not bench.app.details.winfo_ismapped()
    for box in bench.app.checks.values():
        box.set(False)
    bench.app._ready()
    assert "en az birini" in bench.status


def test_patched_file_stays_chosen_after_reopen(bench):
    _unsure(bench)
    bench.open()
    bench.select()
    bench.translate()
    bench.app.destroy()
    _unsure(bench, 500)
    bench.open()
    bench.select()
    assert bench.app._chosen() == ["en.json"]


def _no_fonts(_game, _read, _cancel):
    return ui.engine.letters.Plan()


def test_letters_stay_until_the_button_is_pressed(bench):
    bench.patch.setattr(translate, "_google", lambda texts, _s: (bench.sent.extend(texts), ["ığş " + t for t in texts])[1])
    bench.patch.setattr(ui.engine.letters, "plan", _no_fonts)
    (bench.data / "ayarlar.json").write_text(json.dumps({"letters": {str(bench.dir): True}}), "utf-8")  # eski sürümün kaydı
    bench.open()
    bench.select()
    assert not bench.app.letters.grid_info()
    bench.translate()
    assert all(t.startswith("Iğş") for t in bench.text().values()) and not bench.app.settings.simple_letters
    assert bench.app.letters.cget("text").startswith("Harfler kutu mu") and bench.app.letters.grid_info()
    count = len(bench.sent)
    bench.app.letters.invoke()
    bench.until(lambda: not bench.app.busy)
    assert all(t.startswith("Igs") for t in bench.text().values()) and len(bench.sent) == count  # yeniden çevrilmedi
    assert "yerlerine g, s yazdım" in bench.status and "geri getir" in bench.app.letters.cget("text")
    bench.app.destroy()
    bench.open()
    bench.select()
    bench.app.letters.invoke()
    bench.until(lambda: not bench.app.busy)
    assert all(t.startswith("Iğş") for t in bench.text().values())


def test_missing_letters_are_simplified_without_asking(bench):
    bench.patch.setattr(translate, "_google", lambda texts, _s: ["ığş " + t for t in texts])
    bench.patch.setattr(ui.engine.letters, "plan", lambda _g, _r, _c: ui.engine.letters.Plan(plain="ğş"))
    bench.open()
    bench.select()
    bench.translate()
    assert all(t.startswith("Igs") for t in bench.text().values()) and not bench.asked
    assert "ğ, ş göstermediği için yerlerine g, s" in bench.status and not bench.app.settings.simple_letters
    assert "geri getir" in bench.app.letters.cget("text")  # son söz kullanıcının
    bench.app.letters.invoke()
    bench.until(lambda: not bench.app.busy)
    assert all(t.startswith("Iğş") for t in bench.text().values()) and "Harfler kutu mu" in bench.app.letters.cget("text")


def test_added_letters_are_reported(bench):
    def plan(_game, _read, _cancel):
        found = ui.engine.letters.Plan()
        found.add(ui.engine.FontFix("yazi.ttf", "ğĞıİşŞ", lambda data: data + b"!"), "ttf")
        return found

    (bench.dir / "yazi.ttf").write_bytes(b"yazi")
    bench.patch.setattr(ui.engine.letters, "plan", plan)
    bench.open()
    bench.select()
    bench.translate()
    assert (bench.dir / "yazi.ttf").read_bytes() == b"yazi!"
    assert "Oyunun yazı tipinde olmayan ğ, ı, ş harflerini ekledim." in bench.status


def test_search_hides_rows(bench):
    bench.open()
    bench.app.search.insert(0, "ışık")
    bench.app._filter_games()
    shown = [bool(row.grid_info()) for row in bench.app._rows.values()]
    assert shown == [False, True]


def test_window_icon():
    assert ui.ICON.is_file() and os.path.getsize(ui.ICON) > 1000


@pytest.mark.parametrize("stopped", [False, True])
def test_small_model_is_enough_when_big_one_cannot_download(bench, stopped):
    class Model:
        def __init__(self, _folder):
            pass

        def translate(self, texts):
            return ["Yerel " + t for t in texts]

        def close(self):
            pass

    def download(*_):
        raise local.Stopped if stopped else local.ModelError("internet yok")

    bench.patch.setattr(local, "download", download)
    bench.patch.setattr(local, "ready", lambda _f: False)
    bench.patch.setattr(local, "usable", lambda _f: True)
    bench.patch.setattr(local, "Model", Model)
    (bench.data / "ayarlar.json").write_text('{"service": "local"}', "utf-8")
    bench.open()
    bench.select()
    bench.app.translate()
    if stopped:
        bench.until(lambda: not bench.app.busy)
        assert "küçük modelle" in bench.status and not bench.app.backup.is_patched
        bench.app.primary.invoke()
    bench.until(lambda: not bench.app.busy and bench.app.backup.is_patched)
    assert bench.text()["play"] == "Yerel Play the game"


def test_time_left():
    from trcraft.app import _left

    assert [_left(s) for s in (5, 600, 3600, 5400)] == ["yaklaşık 1 dk kaldı", "yaklaşık 10 dk kaldı", "yaklaşık 1 sa kaldı", "yaklaşık 1 sa 30 dk kaldı"]


def test_locked_store_game_is_explained(bench):
    bench.open()
    path = bench.dir.parent / "WindowsApps" / "Oyun"
    path.mkdir(parents=True)
    bench.app.select(stores.Game("Kilitli", path, "Xbox"))
    bench.app.update()
    assert "WindowsApps" in bench.status and "dokunmadım" in bench.status
    assert not bench.app.primary.winfo_ismapped()


def test_welcome_counts_games_by_store(bench):
    bench.open()
    assert bench.app._summary() == "2 oyun buldum: Steam 2"


# --- Oyunları Tara ---


def rescan(b, games) -> None:
    b.patch.setattr(stores, "installed_games", lambda others=True: list(games))
    b.app.rescan_button.invoke()
    assert "Taranıyor" in b.app.rescan_button.cget("text")
    b.until(lambda: not b.app.scanning)


def test_rescan_adds_new_games(bench, tmp_path):
    bench.open()
    new = stores.Game("Yeni Oyun", tmp_path / "yeni", "Diğer")
    rescan(bench, [*bench.app.games, new])
    assert "Yeni Oyun" in bench.status and "1 yeni oyun" in bench.app.rescan_button.cget("text")
    assert bench.app._rows[str(new.path)].cget("text_color") == ui.GREEN
    rescan(bench, bench.app.games)
    assert "Yeni oyun yok" in bench.status
    assert bench.app._rows[str(new.path)].cget("text_color") == ui.TEXT


def test_rescan_keeps_the_open_game_and_its_screen(bench, tmp_path):
    bench.open()
    bench.select()
    before = bench.status
    rescan(bench, [stores.Game("Yeni", tmp_path / "yeni", "Epic")])  # açık oyun artık mağazada görünmüyor
    assert bench.status == before and bench.app.found and bench.app.primary.winfo_manager()
    assert [g.name for g in bench.app.games] == ["Yeni", "Deneme"]
    assert bench.app._rows[str(bench.dir)].cget("fg_color") == ui.HOVER
    bench.translate()
    assert bench.app.backup.is_patched


def test_rescan_keeps_manual_folders_and_reports_failure(bench, tmp_path):
    bench.open()
    manual = tmp_path / "elle"
    manual.mkdir()
    bench.app.settings.folders.append(str(manual))
    rescan(bench, [])
    assert [g.store for g in bench.app.games] == ["Elle eklendi"]
    bench.patch.setattr(stores, "installed_games", lambda others=True: 1 / 0)
    bench.app.rescan_button.invoke()
    bench.until(lambda: not bench.app.scanning)
    assert "Tarayamadım" in bench.app.rescan_button.cget("text") and len(bench.app.games) == 1


def test_start_looks_for_other_games_quietly(bench, tmp_path):
    found = [stores.Game("Mağaza", tmp_path / "m", "Steam")]
    other = stores.Game("Bağımsız", tmp_path / "b", "Diğer")
    bench.patch.setattr(stores, "installed_games", lambda others=True: found + [other] * others)
    bench.app = steady(lambda: ui.App(bench.data))
    bench.app.report_callback_exception, bench.errors = bench._fail, []
    bench.until(lambda: not bench.app.scanning)
    assert bench.app.games == [*found, other] and "Diğer 1" in bench.status
    assert bench.app.rescan_button.cget("text") == ui.RESCAN
