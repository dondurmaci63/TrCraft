"""Çok bağlantılı indirme: kopma, vazgeçme, sürdürme, parça vermeyen ve sınır koyan sunucular."""

import hashlib
import random
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from trcraft import fetch

BODY = random.Random(1).randbytes(5_000_003)
SHA = hashlib.sha256(BODY).hexdigest()


class Site:
    def __init__(self):
        self.body, self.asked, self.live, self.most = BODY, [], 0, 0
        self.ranges, self.cut, self.limit, self.code, self.delay = True, 0, 99, 0, 0.0
        self.lock = threading.Lock()


@pytest.fixture
def site(monkeypatch):
    s = Site()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            with s.lock:
                s.live += 1
                s.most = max(s.most, s.live)
                s.asked.append(self.headers.get("Range"))
                code = s.code or (429 if s.live > s.limit else 0)
                cut = not code and s.cut > 0
                s.cut -= cut
            try:
                if code:
                    self.send_error(code)
                    return
                a, b, asked = 0, len(s.body), self.headers.get("Range")
                if asked and s.ranges:
                    first, _, last = asked[6:].partition("-")
                    a, b = int(first), int(last) + 1 if last else b
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {a}-{b - 1}/{len(s.body)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(b - a))
                self.end_headers()
                end = (a + b) // 2 if cut else b
                for at in range(a, end, 16384):
                    self.wfile.write(s.body[at : min(at + 16384, end)])
                    time.sleep(s.delay)
            except OSError:
                pass
            finally:
                with s.lock:
                    s.live -= 1

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.daemon_threads = True
    threading.Thread(target=http.serve_forever, daemon=True).start()
    s.url = f"http://127.0.0.1:{http.server_port}/dosya"
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(fetch, "_PAUSE", 0.01)
    monkeypatch.setattr(fetch, "_SMALL", 200_000)
    monkeypatch.setattr(fetch, "_WINDOW", 2_000_000)
    yield s
    http.shutdown()
    http.server_close()


def get(site, part, progress=lambda n: None, cancel=None, sha=SHA):
    fetch.fetch(site.url, part, len(BODY), sha, progress, cancel or threading.Event())


def test_many_connections(site, tmp_path):
    site.delay, seen = 0.002, []
    get(site, tmp_path / "p", seen.append)
    assert (tmp_path / "p").read_bytes() == BODY
    assert 2 < site.most <= fetch.LANES and seen[-1] <= len(BODY) and seen == sorted(seen)


def test_cut_connections_continue(site, tmp_path):
    site.cut = 12
    get(site, tmp_path / "p")
    assert (tmp_path / "p").read_bytes() == BODY


def test_network_error_while_reading_continues(site, tmp_path, monkeypatch):
    real, left = fetch._open, [ssl.SSLError("bad record mac"), OSError("network name is no longer available")]

    def opened(*args, **kwargs):
        r = real(*args, **kwargs)
        read = r.read1

        def read1(n=-1):
            if left:
                raise left.pop()
            return read(n)

        r.read1 = read1
        return r

    monkeypatch.setattr(fetch, "_open", opened)
    get(site, tmp_path / "p")
    assert (tmp_path / "p").read_bytes() == BODY and not left


def test_server_without_ranges(site, tmp_path):
    site.ranges = False
    get(site, tmp_path / "p")
    assert (tmp_path / "p").read_bytes() == BODY


@pytest.mark.parametrize("limit", [1, 3])
def test_server_limits_connections(site, tmp_path, limit):
    site.limit, site.delay = limit, 0.001
    get(site, tmp_path / "p")
    assert (tmp_path / "p").read_bytes() == BODY


def test_cancel_then_continue(site, tmp_path):
    part, cancel = tmp_path / "p", threading.Event()
    site.delay = 0.003
    with pytest.raises(fetch.Stopped):
        get(site, part, lambda n: part.stat().st_size > 1_000_000 and cancel.set(), cancel)
    kept = part.read_bytes()
    assert 1_000_000 < len(kept) < len(BODY) and BODY.startswith(kept)  # yarım dosya hep baştan kesintisiz
    site.asked.clear()
    get(site, part)
    assert part.read_bytes() == BODY
    assert min(int(r[6:].split("-")[0]) for r in site.asked) == len(kept)


def test_cancel_does_not_wait_for_stuck_server(site, tmp_path):
    site.delay, cancel = 20, threading.Event()
    threading.Timer(0.3, cancel.set).start()
    began = time.monotonic()
    with pytest.raises(fetch.Stopped):
        get(site, tmp_path / "p", cancel=cancel)
    assert time.monotonic() - began < 3


def test_part_of_older_version_continues(site, tmp_path):
    (tmp_path / "p").write_bytes(BODY[:1_234_567])
    get(site, tmp_path / "p")
    assert (tmp_path / "p").read_bytes() == BODY


@pytest.mark.parametrize("start", [b"", b"bozuk" * 1000, b"x" * (len(BODY) + 5)])
def test_wrong_content(site, tmp_path, start):
    (tmp_path / "p").write_bytes(start)
    if len(start) > len(BODY):  # fazlalık atılır, baştan iner
        get(site, tmp_path / "p")
        return
    with pytest.raises(fetch.Broken):
        get(site, tmp_path / "p", sha=SHA if start else "0" * 64)
    assert not (tmp_path / "p").exists()


def test_errors(site, tmp_path):
    site.code = 404
    with pytest.raises(fetch.Refused, match="404"):
        get(site, tmp_path / "p")
    site.code = 503
    with pytest.raises(fetch.Offline):
        get(site, tmp_path / "p")
    site.url = "http://127.0.0.1:9/x"
    with pytest.raises(fetch.Offline):
        get(site, tmp_path / "p")


def test_broken_proxy_is_bypassed(site, tmp_path, monkeypatch):
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    get(site, tmp_path / "p")
    assert (tmp_path / "p").read_bytes() == BODY
    assert fetch.read(site.url) == BODY


def test_curl_is_windows_own_and_https_only(monkeypatch, tmp_path):
    exe = tmp_path / "System32" / "curl.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(fetch.sys, "platform", "win32")
    command = fetch._curl("https://ornek/dosya")
    assert command[0] == str(exe) and command[-1] == "https://ornek/dosya" and "=https" in command
    assert fetch._curl("http://ornek/dosya") is None
