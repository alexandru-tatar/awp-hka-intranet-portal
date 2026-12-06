"""Änderungsprotokoll der Verwaltungsseite in SQLite (HKA-141): wer hat wann eine App, Rolle oder Freigabe geändert.

Jede Änderung über ``/_portal/admin`` wird ein Eintrag mit Zeitpunkt, Person (Subject und Name), Art der Änderung,
Objekt sowie altem und neuem Wert. Die Seite ``/_portal/admin/protokoll`` zeigt die Einträge nur an.

Einträge lassen sich nur anhängen: Die Klasse hat kein Ändern oder Löschen, und Trigger in der Datenbank lehnen
``UPDATE`` und ``DELETE`` ab. Löschfristen gibt es (noch) nicht, die Datei wächst also mit jeder Änderung.

Nicht im Protokoll stehen Änderungen außerhalb der Verwaltungsseite: Registrieren und Entfernen über
``python -m portal.registry`` (Pipeline) sowie von Hand bearbeitete Dateien (``grants.yml``, Manifeste).

Schema-Änderungen nur über nummerierte Migrationen mit ``PRAGMA user_version`` (Regel aus HKA-84).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Final

from loguru import logger

#: Arten von Änderungen; die Oberfläche übersetzt sie über ``audit.action.<art>``.
ACTIONS: Final = frozenset({
    "app_remove",          # App stillgelegt; alt: Rollen der App, neu: keine
    "app_roles",           # Rollen einer App geändert
    "grant_set",           # zusätzliche Rollen einer Person gesetzt oder geändert
    "grant_delete",        # zusätzliche Rollen einer Person gelöscht
    "maintainer_add",      # Person als Maintainer der Dokumentation freigegeben
    "maintainer_remove",   # Freigabe als Maintainer entfernt
})

#: Migrationen; Index + 1 = ``user_version`` nach der Migration. Nur anhängen, nie ändern.
MIGRATIONS: Final[tuple[str, ...]] = (
    """
    CREATE TABLE change (
        id           INTEGER PRIMARY KEY,
        at           INTEGER NOT NULL,          -- Unix-Zeit in Sekunden
        actor_sub    TEXT    NOT NULL,          -- Subject der Person, die geändert hat
        actor_name   TEXT    NOT NULL,          -- Anzeigename zum Zeitpunkt der Änderung
        action       TEXT    NOT NULL,          -- siehe ACTIONS
        object       TEXT    NOT NULL,          -- Slug der App oder Subject der Person
        object_label TEXT,                      -- Anzeigename des Objekts, falls bekannt
        old_value    TEXT,                      -- JSON-Liste oder NULL (gab es vorher nicht)
        new_value    TEXT                       -- JSON-Liste oder NULL (gibt es danach nicht mehr)
    );
    CREATE INDEX change_at ON change (at);
    CREATE TRIGGER change_no_update BEFORE UPDATE ON change
        BEGIN SELECT RAISE(ABORT, 'audit entries cannot be changed'); END;
    CREATE TRIGGER change_no_delete BEFORE DELETE ON change
        BEGIN SELECT RAISE(ABORT, 'audit entries cannot be deleted'); END;
    """,
)


@dataclass(frozen=True)
class AuditEntry:
    """Ein Eintrag im Protokoll.

    :ivar id: Laufende Nummer
    :ivar at: Zeitpunkt (Unix-Zeit)
    :ivar actor_sub: Subject der Person, die geändert hat
    :ivar actor_name: Anzeigename dieser Person
    :ivar action: Art der Änderung, siehe :data:`ACTIONS`
    :ivar object: Slug der App oder Subject der Person
    :ivar object_label: Anzeigename des Objekts, ``None`` falls unbekannt
    :ivar old_value: Wert vorher, ``None`` falls es ihn nicht gab
    :ivar new_value: Wert nachher, ``None`` falls es ihn nicht mehr gibt
    """
    id: int
    at: int
    actor_sub: str
    actor_name: str
    action: str
    object: str
    object_label: str | None
    old_value: tuple[str, ...] | None
    new_value: tuple[str, ...] | None


class AuditLog:
    """Protokoll in einer SQLite-Datei; sicher aus mehreren Threads (Handler im Thread-Pool)."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        """Konstruktor: öffnet die Datei und führt offene Migrationen aus.

        :param path: SQLite-Datei; der Ordner muss existieren und beschreibbar sein
        :param clock: Uhr (Unix-Zeit), für Tests
        :raises sqlite3.Error: Falls die Datei nicht geöffnet werden kann
        """
        self.path: Final = path
        self._clock = clock
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=5)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            with self._lock:
                try:
                    # Trigger enthalten selbst ein Semikolon: das ganze Skript auf einmal ausführen
                    self._conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
                except BaseException:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise
            logger.info("audit_db_migrated path={} version={}", self.path, number)

    def close(self) -> None:
        """Die Verbindung schließen."""
        with self._lock:
            self._conn.close()

    def record(self, *, actor_sub: str, actor_name: str, action: str, object: str,
               old: list[str] | tuple[str, ...] | frozenset[str] | None,
               new: list[str] | tuple[str, ...] | frozenset[str] | None,
               object_label: str | None = None) -> None:
        """Eine Änderung anhängen. Werte werden sortiert gespeichert.

        Ein Fehler beim Schreiben bricht die Änderung nicht ab (sie ist schon geschehen), sondern steht mit allen
        Angaben als Fehler im Log, damit nichts verloren geht.

        :param actor_sub: Subject der Person, die geändert hat
        :param actor_name: Anzeigename dieser Person
        :param action: Art der Änderung, siehe :data:`ACTIONS`
        :param object: Slug der App oder Subject der Person
        :param old: Wert vorher, ``None`` falls es ihn nicht gab
        :param new: Wert nachher, ``None`` falls es ihn nicht mehr gibt
        :param object_label: Anzeigename des Objekts, falls bekannt
        :raises ValueError: Bei unbekannter Art der Änderung
        """
        if action not in ACTIONS:
            raise ValueError(f"unknown audit action {action!r}")
        params = (int(self._clock()), actor_sub, actor_name, action, object, object_label, _dump(old), _dump(new))
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO change (at, actor_sub, actor_name, action, object, object_label, old_value, new_value)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", params)
        except sqlite3.Error as exc:
            logger.error("audit_write_failed path={} reason={} entry={}", self.path, exc, params)

    def entries(self, *, limit: int = 100, before: int | None = None) -> list[AuditEntry]:
        """Die neuesten Einträge, neueste zuerst.

        :param limit: Höchstens so viele
        :param before: Nur Einträge mit kleinerer laufender Nummer (für „Ältere Einträge“)
        :return: Die Einträge, leer bei einem Lesefehler
        :rtype: list[AuditEntry]
        """
        sql = ("SELECT id, at, actor_sub, actor_name, action, object, object_label, old_value, new_value FROM change"
               + (" WHERE id < ?" if before is not None else "") + " ORDER BY id DESC LIMIT ?")
        params = (before, limit) if before is not None else (limit,)
        try:
            with self._lock:
                rows = self._conn.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            logger.warning("audit_db_read_failed path={} reason={}", self.path, exc)
            return []
        return [AuditEntry(*row[:7], _load(row[7]), _load(row[8])) for row in rows]


def _dump(value: list[str] | tuple[str, ...] | frozenset[str] | None) -> str | None:
    return None if value is None else json.dumps(sorted(value), ensure_ascii=False)


def _load(raw: str | None) -> tuple[str, ...] | None:
    return None if raw is None else tuple(json.loads(raw))
