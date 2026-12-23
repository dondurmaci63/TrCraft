"""Derlenen paketle gerçek güncelleme denemesi (yalnızca Windows, GitHub Actions çalıştırır).

python tests/windows_update.py dist/TrCraft TrCraft.zip
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from trcraft import update  # noqa: E402


def running(exe):
    """Bu .exe'den açılmış süreçler: {pid: pencere başlığı}."""
    query = f"Get-Process | Where-Object Path -eq '{exe}' | ForEach-Object {{ \"$($_.Id)|$($_.MainWindowTitle)\" }}"
    out = subprocess.run(["pwsh", "-NoProfile", "-Command", query], capture_output=True, text=True, check=True).stdout
    return {int(pid): title for pid, title in (line.split("|", 1) for line in out.split("\n") if "|" in line)}


def until(what, ok, seconds=90):
    end = time.monotonic() + seconds
    while not ok():
        assert time.monotonic() < end, f"olmadı: {what}"
        time.sleep(1)
    print("tamam:", what, flush=True)


def main(built, archive):
    root = Path(tempfile.mkdtemp()).resolve()
    app, exe = root / "Benim Oyunlarım" / "TrCraft", root / "Benim Oyunlarım" / "TrCraft" / "TrCraft.exe"
    shutil.copytree(built, app)
    old_file, neighbour = app / "_internal" / "eski-surum.txt", app / "odev.txt"
    old_file.write_text("eski")
    neighbour.write_text("dokunma")
    # Yeni sürüm: aynı paket ve yanında onu tanıtan bir dosya
    web = root / "web"
    web.mkdir()
    shutil.copy2(archive, web / update.ZIP)
    with zipfile.ZipFile(web / update.ZIP, "a") as z:
        z.writestr("TrCraft/_internal/yeni-surum.txt", "yeni")
    data = (web / update.ZIP).read_bytes()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=web))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    asset = {"name": update.ZIP, "browser_download_url": f"{base}/{update.ZIP}", "size": len(data)}
    asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    (web / "latest").write_text(json.dumps({"tag_name": "v999.0.0", "assets": [asset]}))
    update.API = f"{base}/latest"
    staging = Path(os.environ["LOCALAPPDATA"]) / "TrCraft" / "guncelleme"

    def begin():
        old = subprocess.Popen([str(exe)], cwd=app)
        until("eski sürüm açık", lambda: running(exe).get(old.pid) == "TrCraft")
        staged = update.download(update.newer(), staging, lambda _f: None, threading.Event())
        update.start(staged, "--install", str(exe), folder=app)
        return old

    def leftovers():
        return [p for p in (staging, *app.glob("*.eski"), *app.glob("*.yeni")) if p.exists()]

    # 1. Eski uygulama kapanmıyor: vazgeçmeli, eskisi sağlam kalmalı ve yeniden açılmalı
    old = begin()
    until("kapanmayan eski sürümde vazgeçti", lambda: any(p != old.pid and t for p, t in running(exe).items()))
    assert old_file.exists() and not (app / "_internal" / "yeni-surum.txt").exists()
    until("artıklar silindi", lambda: not leftovers())
    for pid in running(exe):
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=True)
    until("hepsi kapandı", lambda: not running(exe))

    # 2. Olağan güncelleme
    old = begin()
    time.sleep(5)  # kurucu, eski uygulamanın kapanmasını beklerken
    assert old_file.exists()
    old.kill()
    old.wait()
    until("yeni sürüm açıldı", lambda: "TrCraft" in running(exe).values())
    assert not old_file.exists() and (app / "_internal" / "yeni-surum.txt").read_text() == "yeni"
    assert neighbour.read_text() == "dokunma"
    until("artıklar silindi", lambda: not leftovers())
    for pid in running(exe):
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=True)
    server.shutdown()


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
