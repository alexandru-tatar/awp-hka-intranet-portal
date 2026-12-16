"""Profilbilder als Dateien: ein Bild je Person, der Dateiname ist eine Prüfsumme des Subjects."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Final

KEY_RE: Final = re.compile(r"^[0-9a-f]{32}$")


class AvatarStore:
    """Liest und schreibt Profilbilder in einem Ordner."""

    def __init__(self, directory: Path) -> None:
        """:param directory: Ordner der Bilder, entsteht beim ersten Speichern"""
        self._dir = directory

    @staticmethod
    def key(sub: str) -> str:
        """Schlüssel einer Person, ohne dass ihr Kürzel in Adressen oder Dateinamen steht.

        :param sub: Subject des IdP
        :return: 32 Hexadezimalziffern
        :rtype: str
        """
        return hashlib.sha256(sub.encode()).hexdigest()[:32]

    def find(self, key: str) -> tuple[Path, str] | None:
        """Ein Bild suchen.

        :param key: Schlüssel aus :meth:`key`
        :return: Datei und Stand (ändert sich mit jedem neuen Bild) oder ``None``
        :rtype: tuple[Path, str] | None
        """
        if KEY_RE.fullmatch(key) is None:
            return None
        path = self._dir / f"{key}.webp"
        try:
            return path, f"{path.stat().st_mtime_ns:x}"
        except OSError:
            return None

    def save(self, sub: str, data: bytes) -> None:
        """Das Bild einer Person speichern oder ersetzen.

        :param sub: Subject des IdP
        :param data: Fertiges WebP-Bild
        :raises OSError: Falls der Ordner nicht beschreibbar ist
        """
        self._dir.mkdir(parents=True, exist_ok=True)
        handle, tmp = tempfile.mkstemp(dir=self._dir, suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.replace(tmp, self._dir / f"{self.key(sub)}.webp")
        except OSError:
            Path(tmp).unlink(missing_ok=True)
            raise

    def delete(self, sub: str) -> None:
        """Das Bild einer Person löschen; ohne Bild passiert nichts.

        :param sub: Subject des IdP
        """
        (self._dir / f"{self.key(sub)}.webp").unlink(missing_ok=True)
