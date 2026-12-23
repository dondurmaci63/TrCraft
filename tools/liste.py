"""Paketteki her dosyanın özetini yazar: python tools/liste.py dist/TrCraft TrCraft.json (exe.yml çalıştırır).

Uygulamadaki Güncelle bu listeyle yalnız değişen dosyaları indirir.
"""

import hashlib
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}
Path(sys.argv[2]).write_text(json.dumps(files, ensure_ascii=False, indent=0), encoding="utf-8")
