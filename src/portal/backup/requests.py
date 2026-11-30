"""Sicherung aus dem Portal anfordern (HKA-85), ohne dass das Portal Docker oder die Archive erreicht.

Das Portal legt nur eine leere Datei ``<backup_dir>/requests/<slug>`` an (``_all`` für alle Apps). Auf der VM bemerkt
die systemd-Unit ``hka-app-backup-request.path`` die Datei und startet ``hka-app-backup requests``. Das Skript prüft den
Namen noch einmal, löscht die Datei und sichert. Der Inhalt der Datei wird nicht gelesen.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from .status import SLUG_RE

ALL: Final = "_all"


class BackupRequestError(Exception):
    """Die Anforderung konnte nicht abgelegt werden (Ordner fehlt oder ist nicht beschreibbar)."""


class BackupRequests:
    """Anforderungen im Ordner ``requests`` ablegen und lesen."""

    def __init__(self, directory: Path) -> None:
        """Konstruktor.

        :param directory: Ordner ``<backup_dir>/requests``
        """
        self.directory: Final = directory

    @property
    def available(self) -> bool:
        """Ob das Portal Anforderungen ablegen kann.

        :return: ``True``, falls der Ordner existiert und beschreibbar ist
        :rtype: bool
        """
        return self.directory.is_dir() and os.access(self.directory, os.W_OK | os.X_OK)

    def pending(self) -> frozenset[str]:
        """Offene Anforderungen.

        :return: Kurznamen, dazu ``_all`` für „alle Apps“
        :rtype: frozenset[str]
        """
        try:
            names = {p.name for p in self.directory.iterdir() if p.is_file()}
        except OSError:
            return frozenset()
        return frozenset(n for n in names if n == ALL or SLUG_RE.match(n))

    def request(self, target: str) -> bool:
        """Eine Sicherung anfordern.

        :param target: Kurzname oder ``_all``
        :return: ``True`` bei neuer Anforderung, ``False`` falls schon eine offen ist
        :rtype: bool
        :raises ValueError: Bei einem ungültigen Namen
        :raises BackupRequestError: Falls die Datei nicht angelegt werden kann
        """
        if target != ALL and not SLUG_RE.match(target):
            raise ValueError(target)
        try:
            fd = os.open(self.directory / target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
        except FileExistsError:
            return False
        except OSError as exc:
            raise BackupRequestError(str(exc)) from exc
        os.close(fd)
        return True
