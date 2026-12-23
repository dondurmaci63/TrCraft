import dataclasses
import hashlib
import json
import random
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from trcraft import update


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_a):
        pass


def package(folder, text):
    (folder / "_internal" / "alt").mkdir(parents=True)
    (folder / "TrCraft.exe").write_text(text)
    (folder / "_internal" / "alt" / "a.dll").write_text(text)
    return folder


def state(folder):
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Yerel yayın sunucusu: publish(sürüm, **değişiklik) son yayını yazar."""
    web = tmp_path / "web"
    new = package(tmp_path / "paket" / "TrCraft", "yeni")
    web.mkdir()
    with zipfile.ZipFile(web / "TrCraft.zip", "w") as z:
        for p in new.rglob("*"):
            z.write(p, p.relative_to(new.parent))
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=web))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(update, "API", f"{base}/latest.json")
    data = (web / "TrCraft.zip").read_bytes()

    def publish(tag, **change):
        asset = {
            "name": "TrCraft.zip",
            "browser_download_url": f"{base}/TrCraft.zip",
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "size": len(data),
        } | change
        (web / "latest.json").write_text(json.dumps({"tag_name": tag, "assets": [asset]}))

    yield publish
    server.shutdown()
    server.server_close()


def test_newer(site):
    assert update.newer("1.0.0") is None  # hiç yayın yok (404)
    for tag, found in (("v1.0.0", None), ("v0.9.9", None), ("v1.10.0", "1.10.0"), ("deneme", None)):
        site(tag)
        got = update.newer("1.9.0" if found else "1.0.0")
        assert (got.version if got else None) == found
    site("v2.0.0", name="baska.zip")
    assert update.newer("1.0.0") is None
    site("v2.0.0", digest=None)
    with pytest.raises(update.UpdateError):
        update.newer("1.0.0")


def test_offline(monkeypatch):
    monkeypatch.setattr(update, "API", "http://127.0.0.1:9/latest")
    with pytest.raises(update.UpdateError, match="İnternet"):
        update.newer()


def test_download_verifies(site, tmp_path):
    staging, seen = tmp_path / "veri" / "guncelleme", []
    site("v2.0.0")
    exe = update.download(update.newer("1.0.0"), staging, seen.append, threading.Event())
    assert exe.read_text() == "yeni" and seen[-1] == 1.0
    site("v2.0.0", digest="sha256:" + "0" * 64)
    with pytest.raises(update.UpdateError, match="bozuk"):
        update.download(update.newer("1.0.0"), staging, seen.append, threading.Event())
    assert not exe.exists()
    stop = threading.Event()
    stop.set()
    with pytest.raises(update.Stopped):
        update.download(update.newer("1.0.0"), staging, seen.append, stop)


def test_install_and_clean(tmp_path):
    app, new = package(tmp_path / "app", "eski"), package(tmp_path / "g" / "TrCraft", "yeni")
    (app / "TrCraft.exe").rename(app / "Benim TrCraft.exe")  # kullanıcı adını değiştirmiş olabilir
    (app / "_internal" / "artik.dll").write_text("eski")
    (app / "odev.docx").write_text("dokunma")
    exe = app / "Benim TrCraft.exe"
    update.install(exe, new, wait=0)
    update.clean(exe, tmp_path / "g", wait=0)
    assert state(app) == {"Benim TrCraft.exe": "yeni", "_internal/alt/a.dll": "yeni", "odev.docx": "dokunma"}
    assert not (tmp_path / "g").exists()


@pytest.mark.parametrize("broken", range(4))
def test_failed_install_puts_old_back(tmp_path, monkeypatch, broken):
    app, new = package(tmp_path / "app", "eski"), package(tmp_path / "yeni", "yeni")
    before, real, calls = state(app), update._rename, []

    def rename(old, target, wait):
        calls.append(old)
        if len(calls) == broken + 1:
            raise PermissionError(old)
        real(old, target, wait)

    monkeypatch.setattr(update, "_rename", rename)
    with pytest.raises(PermissionError):
        update.install(app / "TrCraft.exe", new, wait=0)
    assert state(app) == before


def test_full_disk_leaves_old(tmp_path, monkeypatch):
    app, new = package(tmp_path / "app", "eski"), package(tmp_path / "yeni", "yeni")
    before = state(app)

    def full(*_a):
        raise OSError(28, "No space left")

    monkeypatch.setattr(update.shutil, "copy2", full)
    with pytest.raises(OSError):
        update.install(app / "TrCraft.exe", new, wait=0)
    assert state(app) == before


class Ranged(BaseHTTPRequestHandler):
    """TrCraft.zip'i parça parça da veren sunucu."""

    def do_GET(self):
        body, asked = self.server.files[self.path[1:]], self.headers.get("Range")
        a, b = 0, len(body)
        if asked:
            first, _, last = asked[6:].partition("-")
            a, b = int(first), int(last) + 1 if last else b
        self.server.sent.append((self.path[1:], b - a))
        self.send_response(206 if asked else 200)
        if asked:
            self.send_header("Content-Range", f"bytes {a}-{b - 1}/{len(body)}")
        self.send_header("Content-Length", str(b - a))
        self.end_headers()
        if self.path[1:] == self.server.cut:  # yanıt yarıda kopar
            b = (a + b) // 2
        elif self.path[1:] == self.server.stuck:  # bağlantı açık ama veri gelmiyor
            self.server.free.wait(20)
        self.wfile.write(body[a:b])

    def log_message(self, *_a):
        pass


@pytest.fixture
def delta(tmp_path, monkeypatch):
    """Kurulu eski sürüm + yayındaki yeni sürüm; tools/liste.py gerçekten çalışır."""
    rnd = random.Random(2)
    same, big = rnd.randbytes(6_000_000), rnd.randbytes(700_000)
    app, new = tmp_path / "app", tmp_path / "paket" / "TrCraft"
    for root, code in ((app, b"eski"), (new, b"yeni")):
        (root / "_internal" / "alt").mkdir(parents=True)
        (root / "TrCraft.exe").write_bytes(code)
        (root / "_internal" / "buyuk.dll").write_bytes(same)
        (root / "_internal" / "alt" / "ğ.dll").write_bytes(code + big)
    (new / "_internal" / "ek.txt").write_text("ek")
    (app / "TrCraft.exe").rename(app / "Benim.exe")
    pack = Path(shutil.make_archive(str(tmp_path / "TrCraft"), "zip", new.parent, "TrCraft"))
    listing = tmp_path / "TrCraft.json"
    subprocess.run([sys.executable, Path(__file__).parents[1] / "tools" / "liste.py", new, listing], check=True)
    http = ThreadingHTTPServer(("127.0.0.1", 0), Ranged)
    http.files, http.sent = {"TrCraft.zip": pack.read_bytes(), "TrCraft.json": listing.read_bytes()}, []
    http.cut = http.stuck = None
    http.free, http.daemon_threads = threading.Event(), True
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_port}"
    http.release = lambda: update.Release(
        "2.0.0", f"{base}/TrCraft.zip", hashlib.sha256(http.files["TrCraft.zip"]).hexdigest(), len(http.files["TrCraft.zip"]),
        (f"{base}/TrCraft.json", hashlib.sha256(listing.read_bytes()).hexdigest()),
    )  # fmt: skip
    http.new, http.app = new, app
    monkeypatch.setattr(update, "installed_exe", lambda: app / "Benim.exe")
    yield http
    http.free.set()
    http.shutdown()
    http.server_close()


def tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_only_changed_files_are_downloaded(delta, tmp_path):
    before, seen = tree(delta.app), []
    exe = update.download(delta.release(), tmp_path / "g", seen.append, threading.Event())
    assert tree(exe.parent) == tree(delta.new) and tree(delta.app) == before
    assert sum(n for _, n in delta.sent) < 2_000_000 and seen[-1] == 1.0  # 6,7 MB yerine
    assert [p.name for p in (tmp_path / "g").iterdir()] == ["TrCraft"]


@pytest.mark.parametrize("problem", ["liste", "kopuk", "eksik", "zip"])
def test_falls_back_to_whole_package(delta, tmp_path, problem):
    release = delta.release()
    if problem == "liste":
        delta.files["TrCraft.json"] = b"{}"
    elif problem == "kopuk":
        delta.cut = "TrCraft.json"
    elif problem == "eksik":
        raw = json.dumps({"TrCraft.exe": "0" * 64}).encode()
        delta.files["TrCraft.json"] = raw
        release = dataclasses.replace(release, files=(release.files[0], hashlib.sha256(raw).hexdigest()))
    else:  # listedeki özet ile paketteki dosya uyuşmuyor
        names = json.loads(delta.files["TrCraft.json"]) | {"_internal/ek.txt": "0" * 64}
        raw = json.dumps(names).encode()
        delta.files["TrCraft.json"] = raw
        release = dataclasses.replace(release, files=(release.files[0], hashlib.sha256(raw).hexdigest()))
    exe = update.download(release, tmp_path / "g", lambda f: None, threading.Event())
    assert tree(exe.parent) == tree(delta.new)
    assert sum(n for name, n in delta.sent if name == "TrCraft.zip") >= release.size


@pytest.mark.parametrize("name", ["TrCraft.json", "TrCraft.zip"])
def test_cancel_does_not_wait_for_a_stuck_server(delta, tmp_path, name):
    delta.stuck, cancel = name, threading.Event()
    threading.Timer(0.3, cancel.set).start()
    began = time.monotonic()
    with pytest.raises(update.Stopped):
        update.download(delta.release(), tmp_path / "g", lambda f: None, cancel)
    assert time.monotonic() - began < 3
