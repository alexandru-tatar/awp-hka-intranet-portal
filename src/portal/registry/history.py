"""Verlauf der Prüfungen in SQLite (HKA-85): Grundlage für Verfügbarkeit, Antwortzeit und Ereignisse im Monitor.

Der Prober schreibt jede Prüfung (Zeitpunkt, Ergebnis, Antwortzeit) und jeden Statuswechsel. Die Statusseite liest
daraus die Verfügbarkeit der letzten 24 Stunden und 7 Tage, eine Zeitleiste in Stunden und die letzten Ereignisse.
Die Datei liegt neben der Statusdatei (``/var/lib/portal/status/monitor.db``); der Verlauf übersteht so einen Neustart.

Schema-Änderungen nur über nummerierte Migrationen mit ``PRAGMA user_version`` (Regel aus HKA-84). Ältere Einträge
als ``keep_days`` löscht :meth:`ProbeHistory.prune` (der Prober ruft es einmal pro Stunde auf).

Ein Fehler beim Schreiben wird protokolliert und nicht weitergegeben: Menü und Status laufen auch ohne Verlauf.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Final, Iterable

from loguru import logger

HOUR: Final = 3600
DAY: Final = 24 * HOUR

#: Migrationen; Index + 1 = ``user_version`` nach der Migration. Nur anhängen, nie ändern.
MIGRATIONS: Final[tuple[str, ...]] = (
    """
    CREATE TABLE probe (
        slug TEXT    NOT NULL,
        at   INTEGER NOT NULL,          -- Unix-Zeit in Sekunden
        ok   INTEGER NOT NULL,          -- 1 = /healthz mit 200
        ms   INTEGER                    -- Antwortzeit, NULL ohne Antwort
    );
    CREATE INDEX probe_slug_at ON probe (slug, at);
    CREATE TABLE event (
        id         INTEGER PRIMARY KEY,
        slug       TEXT    NOT NULL,
        at         INTEGER NOT NULL,
        from_state TEXT    NOT NULL,
        to_state   TEXT    NOT NULL
    );
    CREATE INDEX event_at ON event (at);
    """,
)


@dataclass(frozen=True)
class Bucket:
    """Eine Stunde der Zeitleiste.

    :ivar start: Beginn (Unix-Zeit)
    :ivar checks: Anzahl Prüfungen
    :ivar failures: Davon fehlgeschlagen
    :ivar avg_ms: Mittlere Antwortzeit der erfolgreichen Prüfungen, ``None`` ohne Messung
    """
    start: int
    checks: int = 0
    failures: int = 0
    avg_ms: int | None = None

    @property
    def level(self) -> str:
        """Zustand für die Anzeige: ``none`` (keine Prüfung), ``ok``, ``partial`` oder ``down``.

        :return: Zustand
        :rtype: str
        """
        if self.checks == 0:
            return "none"
        if self.failures == 0:
            return "ok"
        return "down" if self.failures == self.checks else "partial"


@dataclass(frozen=True)
class AppHistory:
    """Kennzahlen einer App aus dem Verlauf.

    :ivar checks_24h: Prüfungen in 24 Stunden
    :ivar availability_24h: Anteil erfolgreicher Prüfungen in 24 Stunden (0–1), ``None`` ohne Prüfung
    :ivar availability_7d: Dasselbe für 7 Tage
    :ivar last_ms: Antwortzeit der letzten erfolgreichen Prüfung
    :ivar avg_ms_24h: Mittlere Antwortzeit in 24 Stunden (nur erfolgreiche Prüfungen)
    :ivar p95_ms_24h: 95-%-Wert der Antwortzeit in 24 Stunden
    :ivar buckets: 24 Stunden, älteste zuerst
    """
    checks_24h: int = 0
    availability_24h: float | None = None
    availability_7d: float | None = None
    last_ms: int | None = None
    avg_ms_24h: int | None = None
    p95_ms_24h: int | None = None
    buckets: tuple[Bucket, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Event:
    """Ein Statuswechsel.

    :ivar slug: App
    :ivar at: Zeitpunkt (Unix-Zeit)
    :ivar from_state: Status vorher
    :ivar to_state: Status nachher
    """
    slug: str
    at: int
    from_state: str
    to_state: str


class ProbeHistory:
    """Verlauf der Prüfungen in einer SQLite-Datei; sicher aus Prober (Event-Loop) und Handlern (Thread-Pool)."""

    def __init__(self, path: Path, *, keep_days: int = 30, clock: Callable[[], float] = time.time) -> None:
        """Konstruktor: öffnet die Datei und führt offene Migrationen aus.

        :param path: SQLite-Datei; der Ordner muss existieren und beschreibbar sein
        :param keep_days: Wie lange Einträge bleiben
        :param clock: Uhr (Unix-Zeit), für Tests
        :raises sqlite3.Error: Falls die Datei nicht geöffnet werden kann
        """
        self.path: Final = path
        self.keep_days: Final = keep_days
        self._clock = clock
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=5)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._migrate()
        self._last_prune = 0.0

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            with self._lock:
                self._conn.execute("BEGIN")
                try:
                    for statement in filter(str.strip, script.split(";")):
                        self._conn.execute(statement)
                    self._conn.execute(f"PRAGMA user_version = {number}")
                    self._conn.execute("COMMIT")
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
            logger.info("monitor_db_migrated path={} version={}", self.path, number)

    def close(self) -> None:
        """Die Verbindung schließen."""
        with self._lock:
            self._conn.close()

    def now(self) -> int:
        """Aktuelle Unix-Zeit der Uhr dieses Verlaufs.

        :return: Sekunden
        :rtype: int
        """
        return int(self._clock())

    def record_probe(self, slug: str, ok: bool, ms: int | None) -> None:
        """Eine Prüfung speichern.

        :param slug: App
        :param ok: Ergebnis
        :param ms: Antwortzeit in Millisekunden, ``None`` ohne Antwort
        """
        self._write("INSERT INTO probe (slug, at, ok, ms) VALUES (?, ?, ?, ?)", (slug, self.now(), int(ok), ms))
        if self._clock() - self._last_prune >= HOUR:
            self.prune()

    def record_event(self, slug: str, from_state: str, to_state: str) -> None:
        """Einen Statuswechsel speichern.

        :param slug: App
        :param from_state: Status vorher
        :param to_state: Status nachher
        """
        self._write("INSERT INTO event (slug, at, from_state, to_state) VALUES (?, ?, ?, ?)",
                    (slug, self.now(), from_state, to_state))

    def prune(self) -> None:
        """Einträge löschen, die älter als ``keep_days`` sind."""
        self._last_prune = self._clock()
        cutoff = self.now() - self.keep_days * DAY
        self._write("DELETE FROM probe WHERE at < ?", (cutoff,))
        self._write("DELETE FROM event WHERE at < ?", (cutoff,))

    def _write(self, sql: str, params: tuple) -> None:
        try:
            with self._lock:
                self._conn.execute(sql, params)
        except sqlite3.Error as exc:
            logger.warning("monitor_db_write_failed path={} reason={}", self.path, exc)

    def _read(self, sql: str, params: Iterable) -> list[tuple]:
        try:
            with self._lock:
                return self._conn.execute(sql, tuple(params)).fetchall()
        except sqlite3.Error as exc:
            logger.warning("monitor_db_read_failed path={} reason={}", self.path, exc)
            return []

    def summary(self, slugs: Iterable[str]) -> dict[str, AppHistory]:
        """Kennzahlen je App.

        :param slugs: Apps
        :return: Kennzahlen je App; Apps ohne Prüfung bekommen leere Kennzahlen mit 24 leeren Stunden
        :rtype: dict[str, AppHistory]
        """
        slugs = list(slugs)
        now = self.now()
        first_hour = (now // HOUR - 23) * HOUR
        since_24h, since_7d = now - DAY, now - 7 * DAY
        marks = ",".join("?" * len(slugs))
        result: dict[str, AppHistory] = {}
        if not slugs:
            return result
        hours: dict[str, dict[int, tuple[int, int, int | None]]] = {s: {} for s in slugs}
        for slug, hour, checks, failures, avg_ms in self._read(
                f"SELECT slug, at / {HOUR} * {HOUR}, count(*), sum(1 - ok), avg(CASE WHEN ok = 1 THEN ms END) FROM probe "
                f"WHERE at >= ? AND slug IN ({marks}) GROUP BY slug, at / {HOUR}", [first_hour, *slugs]):
            hours[slug][hour] = (checks, failures, None if avg_ms is None else round(avg_ms))
        totals = {slug: (c24, ok24, c7, ok7) for slug, c24, ok24, c7, ok7 in self._read(
            f"SELECT slug, sum(at >= ?), sum(CASE WHEN at >= ? THEN ok ELSE 0 END), count(*), sum(ok) "
            f"FROM probe WHERE at >= ? AND slug IN ({marks}) GROUP BY slug", [since_24h, since_24h, since_7d, *slugs])}
        latencies: dict[str, list[int]] = {s: [] for s in slugs}
        for slug, ms in self._read(
                f"SELECT slug, ms FROM probe WHERE at >= ? AND ok = 1 AND ms IS NOT NULL AND slug IN ({marks}) "
                f"ORDER BY slug, ms", [since_24h, *slugs]):
            latencies[slug].append(ms)
        # rowid wächst mit jeder Prüfung: die größte rowid je App ist die letzte erfolgreiche Prüfung (ein Index-Lauf).
        last = {slug: ms for slug, ms in self._read(
            f"SELECT slug, ms FROM probe WHERE rowid IN (SELECT max(rowid) FROM probe WHERE ok = 1 AND ms IS NOT NULL "
            f"AND at >= ? AND slug IN ({marks}) GROUP BY slug)", [since_24h, *slugs])}
        for slug in slugs:
            c24, ok24, c7, ok7 = totals.get(slug, (0, 0, 0, 0))
            values = latencies[slug]
            result[slug] = AppHistory(
                checks_24h=c24 or 0,
                availability_24h=(ok24 / c24) if c24 else None,
                availability_7d=(ok7 / c7) if c7 else None,
                last_ms=last.get(slug),
                avg_ms_24h=round(sum(values) / len(values)) if values else None,
                p95_ms_24h=values[min(len(values) - 1, int(len(values) * 0.95))] if values else None,
                buckets=tuple(Bucket(start, *hours[slug].get(start, (0, 0)))
                              for start in range(first_hour, first_hour + 24 * HOUR, HOUR)),
            )
        return result

    def events(self, limit: int = 15, slug: str | None = None) -> list[Event]:
        """Letzte Statuswechsel, neueste zuerst.

        :param limit: Höchstzahl
        :param slug: Nur diese App, ``None`` für alle
        :return: Ereignisse
        :rtype: list[Event]
        """
        if slug is None:
            rows = self._read("SELECT slug, at, from_state, to_state FROM event ORDER BY at DESC, id DESC LIMIT ?",
                              [limit])
        else:
            rows = self._read("SELECT slug, at, from_state, to_state FROM event WHERE slug = ? "
                              "ORDER BY at DESC, id DESC LIMIT ?", [slug, limit])
        return [Event(*row) for row in rows]

    def daily(self, slug: str, days: int = 7, *, utc_offset: Callable[[int], int] = lambda _ts: 0) -> list[Bucket]:
        """Prüfungen je Kalendertag (Ortszeit), älteste zuerst; der letzte Tag ist heute.

        :param slug: App
        :param days: Anzahl Tage
        :param utc_offset: Abstand der Ortszeit zu UTC in Sekunden für einen Zeitpunkt (Sommer-/Winterzeit)
        :return: Ein Eintrag je Tag; ``start`` ist Mitternacht Ortszeit als Unix-Zeit
        :rtype: list[Bucket]
        """
        now = self.now()
        offset = utc_offset(now)
        today = (now + offset) // DAY * DAY - offset
        starts = [today - i * DAY for i in range(days - 1, -1, -1)]
        counts: dict[int, tuple[int, int]] = {}
        for at, ok in self._read("SELECT at, ok FROM probe WHERE slug = ? AND at >= ?", [slug, starts[0]]):
            index = min((at - starts[0]) // DAY, days - 1)
            checks, failures = counts.get(index, (0, 0))
            counts[index] = (checks + 1, failures + (1 - ok))
        return [Bucket(start, *counts.get(i, (0, 0))) for i, start in enumerate(starts)]
