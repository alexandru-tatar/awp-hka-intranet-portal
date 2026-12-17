"""Registry in SQLite (HKA-74, 03 §2): App-Daten in einer Datenbank statt im Manifest-Ordner.

Die Datei liegt unter ``/var/lib/portal/registry/registry.db`` (``registry.db`` in der Konfiguration). WAL-Modus,
Fremdschlüssel an, jeder Schreibvorgang in einer eigenen Transaktion mit ``BEGIN IMMEDIATE``. Läuft schon eine andere,
wartet der Schreiber bis ``lock_timeout`` und lehnt dann mit PF-204 ab. Wird ein Manifest abgelehnt, bleibt die Datenbank
unverändert.

Bewusst reduziertes Schema gegenüber 03 §2.1 (Entscheidung im Team, HKA-74): Der Ablauf über ``portal-deploy`` kennt keinen
Image-Digest, und den Status setzt der Prober im Speicher (``status.json``, ``monitor.db``). Deshalb fehlen in ``apps`` die
Spalten ``image_digest``, ``status`` und die Prüffelder, und es gibt keine Tabelle ``deployments``. Eine stillgelegte App
behält ihre Zeile (Besitzer und Zeitpunkt der Stilllegung, 03 §6); aus ``retired.json`` übernommene Namen ohne Manifest
haben ``manifest_json`` und ``version`` leer.

``audit`` ist nur anhängbar (Trigger). Jeder Schreibvorgang legt dort eine Zeile an; ihre höchste ``id`` ist der
Fingerabdruck, an dem das Portal Änderungen erkennt (:class:`SqliteSource`).

Schema-Änderungen nur über nummerierte Migrationen mit ``PRAGMA user_version`` (wie ``history.py``). Ist die Datei neuer als
der Code, wird sie nicht geöffnet.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Final, Iterator

from loguru import logger

from .cli_texts import day, say
from .models import AppView, format_time
from .registration import (
    LOCK_TIMEOUT_SECONDS, OWNER_RE, SLUG_COOLDOWN_DAYS, SLUG_RE, Entry, InvalidRoles, NotRegistered, Rejected,
    RegistryError, _name_taken, parse_manifest,
)
from .validation import ManifestInvalid, ManifestValidator

#: Migrationen; Index + 1 = ``user_version`` nach der Migration. Nur anhängen, nie ändern.
MIGRATIONS: Final[tuple[tuple[str, ...], ...]] = (
    (
        """
        CREATE TABLE apps (
          slug          TEXT PRIMARY KEY
                          CHECK (length(slug) BETWEEN 3 AND 31
                                 AND slug GLOB '[a-z]*'
                                 AND NOT slug GLOB '*[^a-z0-9-]*'),
          manifest_json TEXT CHECK (manifest_json IS NULL OR json_valid(manifest_json)),
          version       TEXT,
          owner_repo    TEXT,                      -- NULL: von Hand eingerichtet (aus dem Manifest-Ordner übernommen)
          registered_at TEXT NOT NULL,             -- ISO-8601 UTC
          updated_at    TEXT NOT NULL,
          retired_at    TEXT,
          CHECK (retired_at IS NOT NULL OR (manifest_json IS NOT NULL AND version IS NOT NULL))
        )
        """,
        """
        CREATE TABLE audit (
          id     INTEGER PRIMARY KEY AUTOINCREMENT,
          ts     TEXT NOT NULL,
          actor  TEXT NOT NULL,
          action TEXT NOT NULL,
          slug   TEXT,
          detail TEXT
        )
        """,
        """
        CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
          BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END
        """,
        """
        CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
          BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END
        """,
    ),
    (
        # HKA-177: Das Portal reserviert den Namen, bevor es das Projekt im GitLab anlegt. Die Reservierung bindet den
        # Namen an das Projekt, ohne ein Manifest; die erste Registrierung desselben Projekts löst sie ab.
        """
        CREATE TABLE reservations (
          slug        TEXT PRIMARY KEY
                        CHECK (length(slug) BETWEEN 3 AND 31
                               AND slug GLOB '[a-z]*'
                               AND NOT slug GLOB '*[^a-z0-9-]*'),
          owner_repo  TEXT NOT NULL,
          reserved_at TEXT NOT NULL
        )
        """,
    ),
    (
        # Meine Apps: wer welche App im Portal angelegt hat, damit die Person jederzeit zur Seite der App zurückfindet.
        # Eine Zeile je Projekt im GitLab; ``failed_step`` ist gesetzt, falls das Anlegen nach dem Fork abbrach.
        """
        CREATE TABLE created_apps (
          slug         TEXT PRIMARY KEY
                         CHECK (length(slug) BETWEEN 3 AND 31
                                AND slug GLOB '[a-z]*'
                                AND NOT slug GLOB '*[^a-z0-9-]*'),
          repo         TEXT NOT NULL,
          creator      TEXT NOT NULL,
          gitlab_login TEXT NOT NULL DEFAULT '',
          template     TEXT NOT NULL DEFAULT '',
          url          TEXT NOT NULL DEFAULT '',
          clone_url    TEXT NOT NULL DEFAULT '',
          created_at   TEXT NOT NULL,
          failed_step  TEXT
        )
        """,
        "CREATE INDEX created_apps_creator ON created_apps (creator, created_at)",
    ),
)
SCHEMA_VERSION: Final = len(MIGRATIONS)
ADMIN_ACTOR: Final = "admin"


class DatabaseTooNew(RegistryError):
    """Die Datenbank hat eine höhere Schema-Version als der Code (kein stilles Zurückstufen)."""


def _iso(moment: datetime) -> str:
    """Zeitpunkt für die Datenbank: ISO-8601 in UTC, auf Sekunden.

    :param moment: Zeitpunkt mit Zeitzone
    :return: z. B. ``2026-12-14T09:00:00+00:00``
    :rtype: str
    """
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path, *, timeout: float = LOCK_TIMEOUT_SECONDS) -> sqlite3.Connection:
    """Die Datenbank öffnen, bei Bedarf anlegen und offene Migrationen ausführen.

    Die Verbindung arbeitet ohne automatische Transaktionen (``isolation_level=None``); Schreiber beginnen sie selbst.

    :param path: SQLite-Datei; der Ordner muss existieren
    :param timeout: Sekunden, die auf eine Sperre gewartet wird
    :return: Offene Verbindung
    :rtype: sqlite3.Connection
    :raises DatabaseTooNew: Falls die Datei eine neuere Schema-Version hat
    :raises sqlite3.Error: Falls die Datei nicht geöffnet werden kann
    """
    conn = sqlite3.connect(path, isolation_level=None, timeout=timeout, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            conn.execute("PRAGMA journal_mode = WAL")
        _migrate(conn, path)
    except BaseException:
        conn.close()
        raise
    return conn


def _migrate(conn: sqlite3.Connection, path: Path) -> None:
    """Offene Migrationen ausführen, jede in einer eigenen Transaktion.

    :param conn: Offene Verbindung
    :param path: Pfad der Datei, für Meldungen
    :raises DatabaseTooNew: Falls die Datei neuer ist als der Code
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise DatabaseTooNew(say("db.too_new", path=path, found=version, known=SCHEMA_VERSION))
    for number in range(version + 1, SCHEMA_VERSION + 1):
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] >= number:  # ein anderer Prozess war schneller
                conn.execute("ROLLBACK")
                continue
            for statement in MIGRATIONS[number - 1]:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        logger.info("registry_db_migrated path={} version={}", path, number)


@dataclass(frozen=True)
class MigrationReport:
    """Ergebnis von :func:`migrate_from_files`.

    :ivar added: Übernommene Apps (aktive und stillgelegte)
    :ivar present: Schon in der Datenbank, unverändert gelassen
    :ivar skipped: Nicht übernommen, je Eintrag ``(Datei, Grund)``
    """
    added: list[str] = field(default_factory=list)
    present: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


class DbRegistrar:
    """Registrierung und Verwaltung der Apps in der SQLite-Registry, mit derselben Schnittstelle wie ``Registrar``."""

    def __init__(self, db_path: Path, validator: ManifestValidator, role_vocabulary: tuple[str, ...], *,
                 lock_timeout: float = LOCK_TIMEOUT_SECONDS,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        """Konstruktor; legt die Datenbank an, falls sie fehlt.

        :param db_path: SQLite-Datei der Registry
        :param validator: Prüft das Manifest wie das Portal selbst
        :param role_vocabulary: Erlaubte Rollen, für die Meldung bei Fehlern
        :param lock_timeout: Sekunden, die auf einen laufenden Schreibvorgang gewartet wird
        :param now: Uhr für Zeitpunkte und Sperrfrist, mit Zeitzone
        :raises RegistryError: Falls die Datenbank nicht geöffnet werden kann oder zu neu ist
        """
        self._path = db_path
        self._validator = validator
        self._roles = role_vocabulary
        self._lock_timeout = lock_timeout
        self._now = now
        with self._read():
            pass

    @property
    def path(self) -> Path:
        """Pfad der Datenbank.

        :return: Pfad
        :rtype: Path
        """
        return self._path

    def check(self, raw: bytes, owner: str) -> dict:
        """Alles prüfen, was ``register`` prüft, aber nichts schreiben.

        :param raw: Inhalt der manifest.json
        :param owner: Repository im Format ``owner/name``
        :return: Das Manifest
        :rtype: dict
        :raises Rejected: PF-104 bei ungültigem Manifest, PF-202 bei fremdem Besitzer des Namens
        :raises RegistryError: Falls die Datenbank nicht lesbar ist
        """
        manifest = parse_manifest(raw, self._validator, self._roles)
        with self._read() as conn:
            self._check_name(manifest["slug"], owner, self._row(conn, manifest["slug"]))
            self._check_reservation(conn, manifest["slug"], owner)
        return manifest

    def register(self, raw: bytes, owner: str) -> tuple[dict, bool]:
        """Das Manifest prüfen, den Besitzer binden und die App speichern.

        Ein ungültiges Manifest wird abgelehnt, bevor die Datenbank angefasst wird; eine Ablehnung wegen des Namens
        bricht die Transaktion ab. In beiden Fällen bleibt die Datenbank unverändert.

        :param raw: Inhalt der manifest.json
        :param owner: Repository im Format ``owner/name``
        :return: Das Manifest und ob die App schon registriert war
        :rtype: tuple[dict, bool]
        :raises Rejected: PF-104, PF-202, oder PF-204 bei laufendem Schreibvorgang
        :raises RegistryError: Falls die Datenbank nicht geschrieben werden kann
        """
        manifest = parse_manifest(raw, self._validator, self._roles)
        slug, now = manifest["slug"], _iso(self._now())
        text = json.dumps(manifest, ensure_ascii=False)
        with self._write() as conn:
            row = self._row(conn, slug)
            self._check_name(slug, owner, row)
            self._check_reservation(conn, slug, owner)
            conn.execute("DELETE FROM reservations WHERE slug = ?", (slug,))
            known = row is not None and row["owner_repo"] == owner and row["retired_at"] is None
            if row is None:
                conn.execute(
                    "INSERT INTO apps (slug, manifest_json, version, owner_repo, registered_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)", (slug, text, manifest["version"], owner, now, now))
            else:
                conn.execute(
                    "UPDATE apps SET manifest_json = ?, version = ?, owner_repo = ?, updated_at = ?, retired_at = NULL"
                    " WHERE slug = ?", (text, manifest["version"], owner, now, slug))
            self._audit(conn, owner, "app_put", slug, {"version": manifest["version"]})
        return manifest, known

    def reserve(self, slug: str, owner: str) -> bool:
        """Einen Namen für ein Projekt reservieren, ohne ein Manifest abzulegen (HKA-177, wie ``Registrar.reserve``).

        Die spätere Registrierung desselben Projekts gelingt und löst die Reservierung ab; jedes andere Projekt wird mit
        PF-202 abgelehnt. Ist der Name schon für dasselbe Projekt reserviert oder registriert, ändert sich nichts.

        :param slug: Name der App, schon auf Form und reservierte Namen geprüft
        :param owner: Projekt im Format ``gruppe/name``
        :return: ``True``, wenn die Reservierung neu ist
        :rtype: bool
        :raises ValueError: Falls ``owner`` nicht das Format ``gruppe/name`` hat oder ``slug`` nicht passt
        :raises Rejected: PF-202, falls der Name vergeben oder gesperrt ist; PF-204 bei laufendem Schreibvorgang
        :raises RegistryError: Falls die Datenbank nicht geschrieben werden kann
        """
        if SLUG_RE.fullmatch(slug) is None or OWNER_RE.fullmatch(owner) is None:
            raise ValueError("slug oder owner ungültig")
        with self._write() as conn:
            row = self._row(conn, slug)
            self._check_name(slug, owner, row)
            self._check_reservation(conn, slug, owner)
            if row is not None and row["owner_repo"] == owner and row["retired_at"] is None:
                return False
            done = conn.execute("INSERT OR IGNORE INTO reservations (slug, owner_repo, reserved_at) VALUES (?, ?, ?)",
                                (slug, owner, _iso(self._now()))).rowcount
            if done:
                self._audit(conn, owner, "app_reserve", slug, None)
        return bool(done)

    def release(self, slug: str, owner: str) -> bool:
        """Eine Reservierung wieder aufheben (das Anlegen ist gescheitert, bevor das Projekt entstand).

        :param slug: Name der App
        :param owner: Projekt im Format ``gruppe/name``, das reserviert hat
        :return: ``True``, wenn die Reservierung entfernt wurde
        :rtype: bool
        :raises Rejected: PF-204 bei laufendem Schreibvorgang
        :raises RegistryError: Falls die Datenbank nicht geschrieben werden kann
        """
        with self._write() as conn:
            done = conn.execute("DELETE FROM reservations WHERE slug = ? AND owner_repo = ?", (slug, owner)).rowcount
            if done:
                self._audit(conn, owner, "app_release", slug, None)
        return bool(done)

    def entries(self) -> list[Entry]:
        """Alle Apps: registrierte, von Hand eingerichtete und stillgelegte, nach Namen sortiert.

        :return: Die Einträge
        :rtype: list[Entry]
        :raises RegistryError: Falls die Datenbank nicht lesbar ist
        """
        with self._read() as conn:
            rows = conn.execute("SELECT slug, owner_repo, version, retired_at FROM apps ORDER BY slug").fetchall()
        return [Entry(row["slug"], row["owner_repo"], None if row["retired_at"] else row["version"],
                      datetime.fromisoformat(row["retired_at"]) if row["retired_at"] else None) for row in rows]

    def remove(self, slug: str, owner: str) -> None:
        """Eine App stilllegen: Zeitpunkt merken, Besitzer und Manifest behalten.

        :param slug: Name der App
        :param owner: Repository im Format ``owner/name``; muss der Besitzer sein
        :raises NotRegistered: Falls es zu dem Namen keine aktive, registrierte App gibt
        :raises Rejected: PF-202 bei fremdem Besitzer, PF-204 bei laufendem Schreibvorgang
        :raises RegistryError: Falls die Datenbank nicht geschrieben werden kann
        """
        self._retire(slug, owner)

    def remove_as_admin(self, slug: str) -> None:
        """Eine App als Plattform-Admin stilllegen, ohne den Besitzer zu kennen (Verwaltungsseite).

        :param slug: Name der App
        :raises NotRegistered: Falls es zu dem Namen keine aktive App gibt
        :raises Rejected: PF-204 bei laufendem Schreibvorgang
        :raises RegistryError: Falls die Datenbank nicht geschrieben werden kann
        """
        self._retire(slug, None)

    def set_roles(self, slug: str, roles: list[str] | tuple[str, ...] | frozenset[str]) -> list[str]:
        """Die Rollen einer aktiven App ändern: ``roles`` im Manifest ersetzen und erneut prüfen.

        :param slug: Name der App
        :param roles: Neue Rollen, mindestens eine, alle aus dem Vokabular
        :return: Die Rollen vorher, sortiert (für das Änderungsprotokoll, HKA-141)
        :rtype: list[str]
        :raises NotRegistered: Falls es zu dem Namen keine aktive App gibt
        :raises InvalidRoles: Falls keine oder eine unbekannte Rolle übergeben wird
        :raises Rejected: PF-204 bei laufendem Schreibvorgang
        :raises RegistryError: Falls das Manifest danach ungültig wäre oder nicht geschrieben werden kann
        """
        wanted = sorted(set(roles))
        unknown = [role for role in wanted if role not in self._roles]
        if not wanted or unknown:
            raise InvalidRoles(unknown or ["(keine Rolle)"])
        with self._write() as conn:
            row = self._row(conn, slug)
            if row is None or row["retired_at"] is not None:
                raise NotRegistered(slug)
            manifest = json.loads(row["manifest_json"])
            before = manifest.get("roles")
            manifest["roles"] = wanted
            try:
                # lenient: nur die Rollen ändern sich, ältere Manifeste ohne englische Felder bleiben änderbar (HKA-101)
                self._validator.validate(manifest, lenient=True)
            except ManifestInvalid as exc:
                raise RegistryError(say("reg.would_be_invalid", file=slug, detail=exc)) from exc
            conn.execute("UPDATE apps SET manifest_json = ? WHERE slug = ?",
                         (json.dumps(manifest, ensure_ascii=False), slug))
            self._audit(conn, ADMIN_ACTOR, "roles_set", slug, {"roles": wanted})
        return sorted(role for role in before if isinstance(role, str)) if isinstance(before, list) else []

    def _retire(self, slug: str, owner: str | None) -> None:
        """Eine App stilllegen, mit Besitzerprüfung (``owner``) oder ohne (``None``, Plattform-Admin).

        :param slug: Name der App
        :param owner: Erwarteter Besitzer oder ``None``
        :raises NotRegistered: Falls es zu dem Namen keine aktive App gibt
        :raises Rejected: PF-202 bei fremdem Besitzer, PF-204 bei laufendem Schreibvorgang
        """
        with self._write() as conn:
            row = self._row(conn, slug)
            if row is None or row["retired_at"] is not None or (owner is not None and row["owner_repo"] is None):
                raise NotRegistered(slug)
            if owner is not None and row["owner_repo"] != owner:
                raise Rejected(
                    "PF-202", say("pf202r.title"), say("pf202r.what", slug=slug), say("pf202r.why"),
                    [say("pf202r.check_owner"), say("pf202r.ask")],
                    [say("pf202.foreign_detail", slug=slug, owner=owner)],
                )
            conn.execute("UPDATE apps SET retired_at = ? WHERE slug = ?", (_iso(self._now()), slug))
            self._audit(conn, owner or ADMIN_ACTOR, "app_retire", slug, None)

    def _check_name(self, slug: str, owner: str, row: sqlite3.Row | None) -> None:
        """Prüfen, ob das Repository den Namen verwenden darf (03 §6, wie ``Registrar``).

        :param slug: Name der App
        :param owner: Repository im Format ``owner/name``
        :param row: Bisherige Zeile oder ``None``
        :raises Rejected: PF-202, falls der Name einem anderen Repository gehört, gesperrt ist oder von Hand
            eingerichtet wurde
        """
        if row is None:
            return
        bound = row["owner_repo"]
        if bound is None:
            if row["retired_at"] is None:
                raise _name_taken(slug, say("pf202.by_hand", slug=slug), [say("pf202.by_hand_db", slug=slug)])
            return
        if bound == owner:
            return
        if row["retired_at"] is None:
            raise _name_taken(slug, say("pf202.foreign", slug=slug), [say("pf202.foreign_detail", slug=slug, owner=owner)])
        retired_at = datetime.fromisoformat(row["retired_at"])
        free_at = retired_at.timestamp() + SLUG_COOLDOWN_DAYS * 86400
        if self._now().timestamp() < free_at:
            raise _name_taken(
                slug, say("pf202.locked", slug=slug),
                [say("pf202.locked_detail", slug=slug, retired=day(retired_at),
                     free=day(datetime.fromtimestamp(free_at, timezone.utc)), days=SLUG_COOLDOWN_DAYS)],
            )

    @staticmethod
    def _check_reservation(conn: sqlite3.Connection, slug: str, owner: str) -> None:
        """Prüfen, ob ein anderes Projekt den Namen reserviert hat (HKA-177).

        :param conn: Offene Verbindung
        :param slug: Name der App
        :param owner: Projekt, das den Namen verwenden will
        :raises Rejected: PF-202, falls die Reservierung einem anderen Projekt gehört
        """
        res = conn.execute("SELECT owner_repo FROM reservations WHERE slug = ?", (slug,)).fetchone()
        if res is not None and res["owner_repo"] != owner:
            raise _name_taken(slug, say("pf202.foreign", slug=slug), [say("pf202.foreign_detail", slug=slug, owner=owner)])

    @staticmethod
    def _row(conn: sqlite3.Connection, slug: str) -> sqlite3.Row | None:
        """Die Zeile einer App.

        :param conn: Offene Verbindung
        :param slug: Name der App
        :return: Zeile oder ``None``
        :rtype: sqlite3.Row | None
        """
        return conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()

    def _audit(self, conn: sqlite3.Connection, actor: str, action: str, slug: str | None, detail: dict | None) -> None:
        """Eine Zeile in ``audit`` anhängen.

        :param conn: Verbindung mit laufender Transaktion
        :param actor: Wer (Repository oder ``admin``)
        :param action: Was
        :param slug: Betroffene App
        :param detail: Weitere Angaben als JSON
        """
        conn.execute("INSERT INTO audit (ts, actor, action, slug, detail) VALUES (?, ?, ?, ?, ?)",
                     (_iso(self._now()), actor, action, slug, json.dumps(detail, ensure_ascii=False) if detail else None))

    @contextlib.contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        """Kurzlebige Verbindung zum Lesen.

        :raises RegistryError: Falls die Datenbank nicht geöffnet werden kann
        """
        try:
            conn = connect(self._path, timeout=self._lock_timeout)
        except sqlite3.Error as exc:
            raise RegistryError(say("db.unavailable", path=self._path, detail=exc)) from exc
        try:
            yield conn
        except sqlite3.Error as exc:
            raise RegistryError(say("db.unavailable", path=self._path, detail=exc)) from exc
        finally:
            conn.close()

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Schreibtransaktion mit ``BEGIN IMMEDIATE``; bei jeder Ausnahme ``ROLLBACK``.

        :raises Rejected: PF-204, falls ein anderer Schreibvorgang die Sperre länger als ``lock_timeout`` hält
        :raises RegistryError: Bei anderen Fehlern der Datenbank
        """
        with self._read() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc) or "busy" in str(exc):
                    raise Rejected("PF-204", say("pf204.title"), say("pf204.what"), say("pf204.why"),
                                   [say("pf204.todo")]) from None
                raise
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise


class SqliteSource:
    """Quelle der App-Daten aus der SQLite-Registry (erfüllt ``RegistrySource``).

    Liest alle nicht stillgelegten Apps. Manifeste werden wie im Manifest-Ordner nachsichtig geprüft (fehlende englische
    Felder nur gewarnt); ein ungültiges wird protokolliert und übersprungen. Mit ``probe`` beginnt jede App bei
    ``registering``, als Zeitpunkt der Bereitstellung gilt ``updated_at``; ohne Prober ist jede App ``healthy``.
    """

    def __init__(self, db_path: Path, validator: ManifestValidator, *, probe: bool = False) -> None:
        """Konstruktor.

        :param db_path: SQLite-Datei der Registry; wird beim ersten Lesen angelegt
        :param validator: Prüft jedes Manifest
        :param probe: ``True``, wenn der Prober den Status setzt
        """
        self.db_path = db_path
        self.validator = validator
        self.probe = probe

    def load(self) -> dict[str, AppView]:
        """Alle aktiven Apps laden.

        :return: Apps nach Slug
        :rtype: dict[str, AppView]
        """
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT slug, manifest_json, updated_at FROM apps WHERE retired_at IS NULL"
                                " ORDER BY slug").fetchall()
        finally:
            conn.close()
        apps: dict[str, AppView] = {}
        for row in rows:
            try:
                manifest = json.loads(row["manifest_json"])
                self.validator.validate(manifest, lenient=True)
            except (ValueError, ManifestInvalid) as exc:
                logger.error("manifest_rejected slug={} reason={}", row["slug"], exc)
                continue
            status = "registering" if self.probe else "healthy"
            deployed = format_time(datetime.fromisoformat(row["updated_at"])) if self.probe else None
            apps[row["slug"]] = AppView.from_manifest(manifest, status=status, last_probe_at=None,
                                                      last_deployed_at=deployed)
        return apps

    def fingerprint(self) -> int:
        """Höchste ``id`` in ``audit``; jeder Schreibvorgang hängt dort eine Zeile an.

        :return: Vergleichbarer Wert, 0 bei leerer Registry
        :rtype: int
        """
        conn = connect(self.db_path)
        try:
            return conn.execute("SELECT coalesce(max(id), 0) FROM audit").fetchone()[0]
        finally:
            conn.close()


def migrate_from_files(db_path: Path, manifests_dir: Path, owners_file: Path | None, validator: ManifestValidator,
                       *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> MigrationReport:
    """Den alten Stand (Manifest-Ordner, ``owners.json``, ``retired.json``) einmal in die Datenbank übernehmen (AK2).

    Gültige Manifeste werden mit ihrem Besitzer übernommen, ungültige oder doppelte gemeldet und übersprungen.
    Stillgelegte Namen aus ``retired.json`` werden mit Besitzer und Zeitpunkt übernommen, damit die Sperrfrist gilt.
    Was schon in der Datenbank steht, bleibt unverändert; ein zweiter Lauf ändert also nichts. Alles in einer Transaktion.

    :param db_path: SQLite-Datei der Registry
    :param manifests_dir: Bisheriger Manifest-Ordner
    :param owners_file: Bisherige Besitzerdatei oder ``None``; daneben liegt ``retired.json``
    :param validator: Prüft jedes Manifest
    :param now: Uhr für ``registered_at`` und ``audit``
    :return: Was übernommen, gelassen oder übersprungen wurde
    :rtype: MigrationReport
    :raises RegistryError: Falls Besitzerdatei oder ``retired.json`` kaputt sind oder die Datenbank nicht schreibbar ist
    """
    from .registration import Registrar  # gleiche Lese-Regeln wie bisher, auch für kaputte Dateien

    owners: dict[str, str] = {}
    retired: dict[str, datetime] = {}
    if owners_file is not None:
        legacy = Registrar(manifests_dir, owners_file, validator, ())
        owners, retired = legacy._read_owners(), legacy._read_retired()
    report = MigrationReport()
    manifests: dict[str, tuple[dict, str]] = {}
    for path in sorted(manifests_dir.glob("*.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            validator.validate(manifest, lenient=True)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ManifestInvalid) as exc:
            report.skipped.append((path.name, str(exc)))
            continue
        if manifest["slug"] in manifests:
            report.skipped.append((path.name, say("migrate.duplicate", slug=manifest["slug"])))
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        manifests[manifest["slug"]] = (manifest, _iso(modified))
    registrar = DbRegistrar(db_path, validator, ())
    stamp = _iso(now())
    with registrar._write() as conn:
        for slug in sorted(set(manifests) | set(retired)):
            if registrar._row(conn, slug) is not None:
                report.present.append(slug)
                continue
            manifest, modified = manifests.get(slug, (None, stamp))
            retired_at = _iso(retired[slug]) if slug in retired and manifest is None else None
            conn.execute(
                "INSERT INTO apps (slug, manifest_json, version, owner_repo, registered_at, updated_at, retired_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (slug, json.dumps(manifest, ensure_ascii=False) if manifest else None,
                 manifest["version"] if manifest else None, owners.get(slug), modified, modified, retired_at))
            report.added.append(slug)
        if report.added:
            conn.execute("INSERT INTO audit (ts, actor, action, slug, detail) VALUES (?, ?, ?, ?, ?)",
                         (stamp, ADMIN_ACTOR, "migrate", None, json.dumps({"added": report.added})))
    return report


def backup(db_path: Path, target: Path) -> int:
    """Konsistente Kopie der laufenden Datenbank (``sqlite3.Connection.backup``, AK4), danach geprüft.

    Die Kopie entsteht als Hilfsdatei neben dem Ziel und ersetzt es erst, wenn ``PRAGMA integrity_check`` ``ok`` meldet.

    :param db_path: SQLite-Datei der Registry
    :param target: Zieldatei; der Ordner muss existieren
    :return: Anzahl der Apps in der Kopie
    :rtype: int
    :raises RegistryError: Falls die Datenbank fehlt, nicht kopiert werden kann oder die Kopie nicht lesbar ist
    """
    if not db_path.exists():
        raise RegistryError(say("db.missing", path=db_path))
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    os.close(fd)
    try:
        source = connect(db_path)
        try:
            copy = sqlite3.connect(tmp)
            try:
                source.backup(copy)
                copy.execute("PRAGMA journal_mode = DELETE")  # Kopie als eine Datei, ohne -wal und -shm
                check = copy.execute("PRAGMA integrity_check").fetchone()[0]
                apps = copy.execute("SELECT count(*) FROM apps").fetchone()[0]
            finally:
                copy.close()
        finally:
            source.close()
        if check != "ok":
            raise RegistryError(say("db.backup_broken", detail=check))
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except sqlite3.Error as exc:
        raise RegistryError(say("db.backup_failed", detail=exc)) from exc
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
    return apps
