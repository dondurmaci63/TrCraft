"""Çevirileri elle düzeltme: her oyunun metinleri ceviri.db içinde ayrı bir tabloda durur."""

from __future__ import annotations

import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import protect


@dataclass(frozen=True)
class Row:
    source: str
    text: str
    manual: bool


def _problem(source: str, text: str) -> str:
    """is_safe tutmadığında kullanıcıya neyin yanlış olduğunu söyler."""
    want, have = Counter(protect.tokens(source)), Counter(protect.tokens(text))
    shown = lambda c: ", ".join("satır sonu" if "\n" in t or t in ("\\n", "\\r\\n") else t for t in c)  # noqa: E731
    parts = []
    if want - have:
        parts.append(f"eksik işaret: {shown(want - have)}")
    if have - want:
        parts.append(f"fazla işaret: {shown(have - want)}")
    if not parts and (odd := protect.changed_marks(source, text)):
        parts.append(f"özgün metindeki sayısı tutmayan karakter: {' '.join(odd)}")
    detail = "; ".join(parts) or "işaretlerin sırası özgün metindekiyle aynı olmalı"
    return f"Bu haliyle kaydedemem, oyun bozulabilir ({detail})."


class Corrections:
    def __init__(self, db_path: Path, game: str):
        self.game = game
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS duzeltme "
                "(game TEXT NOT NULL, source TEXT NOT NULL, auto TEXT, manual TEXT, PRIMARY KEY (game, source))"
            )

    def rows(self) -> list[Row]:
        with self._lock:
            found = self._db.execute(
                "SELECT source, COALESCE(manual, auto), manual IS NOT NULL FROM duzeltme WHERE game=? ORDER BY rowid", (self.game,)
            ).fetchall()
        return [Row(source, text, bool(manual)) for source, text, manual in found]

    def manual(self) -> dict[str, str]:
        with self._lock:
            found = self._db.execute("SELECT source, manual FROM duzeltme WHERE game=? AND manual IS NOT NULL", (self.game,))
            return dict(found.fetchall())

    def save(self, source: str, text: str) -> None:
        if not text.strip():
            raise ValueError("Çeviri boş olamaz. Otomatik çeviriye dönmek istiyorsan sıfırla.")
        if "\r\n" in source:  # yazı kutusu yalnız "\n" verir
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        text = protect.clean(source, text)
        if not protect.is_safe(source, text):
            raise ValueError(_problem(source, text))
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO duzeltme (game, source, manual) VALUES (?,?,?) "
                "ON CONFLICT (game, source) DO UPDATE SET manual=excluded.manual",
                (self.game, source, text),
            )

    def reset(self, source: str) -> None:
        """Otomatik çeviriye döner. Otomatiği hiç olmayan satır silinir; sonraki çeviride yeniden oluşur."""
        with self._lock, self._db:
            self._db.execute("UPDATE duzeltme SET manual=NULL WHERE game=? AND source=?", (self.game, source))
            self._db.execute("DELETE FROM duzeltme WHERE game=? AND source=? AND auto IS NULL", (self.game, source))

    def record(self, translations: dict[str, str]) -> None:
        """Otomatik çevirileri yazar. Elle düzeltilmiş satıra dokunmaz."""
        with self._lock, self._db:
            self._db.executemany(
                "INSERT INTO duzeltme (game, source, auto) VALUES (?,?,?) "
                "ON CONFLICT (game, source) DO UPDATE SET auto=excluded.auto WHERE manual IS NULL",
                [(self.game, source, text) for source, text in translations.items()],
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()
