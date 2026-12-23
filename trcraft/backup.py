"""Özgün dosyaların yedeği ve geri dönüş.

Kural: bir oyun dosyası, özgün kopyası diske yazılıp özeti doğrulanmadan değiştirilmez.
Kayıt (kayit.json) dosya değişmeden önce yazılır; elektrik kesilse bile geri dönülebilir.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

ADDED = "eklendi"  # özgünü olmayan, TrCraft'ın eklediği dosya


class BackupError(Exception):
    """Mesaj kullanıcıya gösterilir."""


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".trcraft-tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class RestoreResult:
    restored: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)  # oyun güncellenmiş, dokunulmadı
    failed: dict[str, str] = field(default_factory=dict)


class Backup:
    """Tek bir oyunun yedeği."""

    def __init__(self, root: Path, game_dir: Path):
        self.game_dir = game_dir.resolve()
        slug = re.sub(r"[^\w-]+", "_", self.game_dir.name)[:40]
        tag = hashlib.sha256(str(self.game_dir).lower().encode()).hexdigest()[:10]
        self.dir = root / f"{slug}-{tag}"
        self._manifest = self.dir / "kayit.json"
        root.mkdir(parents=True, exist_ok=True)
        self.files: dict[str, dict[str, str]] = {}
        if self._manifest.exists():
            try:
                self.files = json.loads(self._manifest.read_text("utf-8"))["dosyalar"]
            except (ValueError, KeyError) as e:
                raise BackupError(f"Yedek kaydı okunamadı: {self._manifest}") from e

    def _save(self) -> None:
        body = {"oyun": str(self.game_dir), "dosyalar": self.files}
        self.dir.mkdir(exist_ok=True)
        _write_atomic(self._manifest, json.dumps(body, ensure_ascii=False, indent=1).encode())

    def _copy_of(self, rel: str) -> Path:
        return self.dir / "ozgun" / rel

    def target(self, rel: str) -> Path:
        path = (self.game_dir / rel).resolve()
        if not path.is_relative_to(self.game_dir):
            raise BackupError(f"Dosya oyun klasörünün dışında: {rel}")
        return path

    @property
    def is_patched(self) -> bool:
        return bool(self.files)

    def original_path(self, rel: str) -> Path:
        """Dosyanın özgün hali nerede: yamalıysa yedekte, değilse oyunda."""
        target = self.target(rel)
        entry = self.files.get(rel)
        if entry and entry["ozgun"] != ADDED and (not target.exists() or self._is_ours(entry, digest(target))):
            copy = self._copy_of(rel)
            if not copy.exists() or digest(copy) != entry["ozgun"]:
                raise BackupError(f"{rel} dosyasının yedeği bozulmuş. Oyunu mağazadan doğrulat.")
            return copy
        return target

    @staticmethod
    def _is_ours(entry: dict[str, str], current: str) -> bool:
        # "onceki": yeniden yamalama yarıda kesildiyse dosyada hâlâ önceki yamamız vardır.
        return current in (entry["yamali"], entry.get("onceki"))

    def add(self, rel: str, data: bytes) -> None:
        """Oyunda olmayan yeni bir dosya ekler (geri alırken silinir). Var olan yabancı dosyayı ezmez."""
        target = self.target(rel)
        if rel not in self.files and target.exists():
            raise BackupError(f"{rel} zaten var ve TrCraft'a ait değil, dokunulmadı.")
        self.files[rel] = {"ozgun": ADDED, "yamali": hashlib.sha256(data).hexdigest()}
        self._save()
        _write_atomic(target, data)

    def write(self, rel: str, original: bytes, patched: bytes) -> None:
        """Önce yedekler, sonra yamalı hali yazar."""
        target, copy = self.target(rel), self._copy_of(rel)
        want = hashlib.sha256(original).hexdigest()
        if not copy.exists() or digest(copy) != want:
            copy.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(copy, original)
            if digest(copy) != want:
                raise BackupError(f"{rel} yedeklenemedi, oyuna dokunulmadı.")
        entry = {"ozgun": want, "yamali": hashlib.sha256(patched).hexdigest()}
        if rel in self.files and target.exists():
            now = digest(target)  # kayda değil dosyaya bakılır: önceki yazma yarıda kalmış olabilir
            if self._is_ours(self.files[rel], now):
                entry["onceki"] = now
        self.files[rel] = entry
        self._save()
        _write_atomic(target, patched)

    def put_back(self, rel: str, entry: dict[str, str], data: bytes) -> None:
        """Yarım kalan yamalamada dosyayı ve kaydını önceki hale getirir."""
        target = self.target(rel)
        if not target.exists() or digest(target) != hashlib.sha256(data).hexdigest():
            _write_atomic(target, data)
        self.files[rel] = entry
        self._save()

    def restore(self, only: list[str] | None = None) -> RestoreResult:
        """Özgün dosyaları geri koyar. Oyun sonradan güncellenmişse yeni dosyayı ezmez."""
        result = RestoreResult()
        for rel in list(self.files) if only is None else only:
            entry = self.files[rel]
            target, copy = self.target(rel), self._copy_of(rel)
            try:
                current = digest(target) if target.exists() else None
                if entry["ozgun"] == ADDED:
                    # Adı TrCraft'a özel; oyun bu dosyayı değiştirmez, silmek güvenli.
                    target.unlink(missing_ok=True)
                    if target.suffix == ".rpy":
                        target.with_suffix(".rpyc").unlink(missing_ok=True)
                    result.restored.append(rel)
                    del self.files[rel]
                    self._save()
                    continue
                if current not in (None, entry["ozgun"]) and not self._is_ours(entry, current):
                    result.updated.append(rel)
                elif current != entry["ozgun"]:
                    if not copy.exists() or digest(copy) != entry["ozgun"]:
                        raise BackupError("yedek bozulmuş, oyunu mağazadan doğrulat")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _write_atomic(target, copy.read_bytes())
                    if digest(target) != entry["ozgun"]:
                        raise BackupError("geri yazılan dosya doğrulanamadı")
                    result.restored.append(rel)
                else:
                    result.restored.append(rel)
            except (OSError, BackupError) as e:
                result.failed[rel] = str(e)
                continue
            del self.files[rel]
            self._save()
            # Yedek kopya bilerek silinmez: yer kaplar ama ikinci bir güvencedir.
        return result
