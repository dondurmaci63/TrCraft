import hashlib
import json
import threading
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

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
