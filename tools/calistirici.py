"""Gemma'yı çalıştıran llama.cpp dosyalarını trcraft/llama klasörüne koyar (paketlemeden önce çalıştırılır)."""

import hashlib
import io
import os
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13660/"
WINDOWS = "llama-b13660-bin-win-vulkan-x64.zip", "a78c12840b056c82637b896e7fbbd9007d8b9de26c524b67ff0aeb830380b541"
LINUX = "llama-b13660-bin-ubuntu-x64.tar.gz", "daf703512f64147961c5f64b437c86908ca8cd00f516623fc9ca713f5cefa18c"
LICENSE = "https://raw.githubusercontent.com/ggml-org/llama.cpp/b13660/LICENSE"
# Visual C++ çalışma zamanı her bilgisayarda kurulu değil
RUNTIME = "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"
TARGET = Path(__file__).parents[1] / "trcraft" / "llama"


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def _wanted(name: str) -> bool:
    if name.startswith("LICENSE"):
        return True
    if "rpc" in name or ("-impl" in name and "server" not in name):  # kullanılmayan parçalar
        return False
    return name in ("llama-server.exe", "llama-server") or name.endswith(".dll") or ".so" in name


def main() -> None:
    name, sha = WINDOWS if sys.platform == "win32" else LINUX
    data = _get(BASE + name)
    if hashlib.sha256(data).hexdigest() != sha:
        raise SystemExit(f"{name} beklenen dosya değil")
    TARGET.mkdir(exist_ok=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for item in filter(_wanted, z.namelist()):
                (TARGET / Path(item).name).write_bytes(z.read(item))
        for item in RUNTIME:
            shutil.copy(Path(os.environ["SystemRoot"], "System32", item), TARGET)
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            for item in t.getmembers():
                if _wanted(Path(item.name).name):
                    item.name = Path(item.name).name
                    t.extract(item, TARGET, filter="data")
    (TARGET / "LICENSE").write_bytes(_get(LICENSE))


if __name__ == "__main__":
    main()
