"""Meine Apps: wer welche App im Portal angelegt hat (Tabelle ``created_apps`` in ``registry.db``).

Die Ergebnisseite nach „Neue App“ gibt es nur einmal, direkt nach dem Anlegen. Damit die Person später zu ihrer App
zurückfindet, merkt sich das Portal hier je App das Projekt im GitLab und wer sie angelegt hat. Ältere Anlagen aus dem
Protokoll ``app_creation.audit_file`` übernimmt :meth:`CreatedApps.import_log` beim Start.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from loguru import logger

from .db import _iso, connect
from .registration import SLUG_RE


@dataclass(frozen=True, slots=True)
class CreatedApp:
    """Eine im Portal angelegte App.

    :ivar slug: Kurzname
    :ivar repo: Projekt im GitLab, ``gruppe/name``
    :ivar creator: Subject der Person, die sie angelegt hat
    :ivar gitlab_login: Benutzername im GitLab, der Developer wurde; leer, falls unbekannt
    :ivar template: Projekt des Golden Master
    :ivar url: Adresse des Projekts, leer, falls unbekannt
    :ivar clone_url: SSH-Adresse zum Klonen, leer, falls unbekannt
    :ivar created_at: Zeitpunkt des Anlegens, ISO-8601 in UTC
    :ivar failed_step: Schritt, an dem das Anlegen nach dem Fork abbrach; ``None``, falls alles geklappt hat
    """
    slug: str
    repo: str
    creator: str
    gitlab_login: str = ""
    template: str = ""
    url: str = ""
    clone_url: str = ""
    created_at: str = ""
    failed_step: str | None = None

    @property
    def language(self) -> str:
        """``js`` oder ``python``, aus dem Namen des Golden Master.

        :return: Die Sprache, ``python`` falls nicht erkennbar
        :rtype: str
        """
        return "js" if self.template.endswith("-js") else "python"


class CreatedApps:
    """Liest und schreibt die Tabelle ``created_apps``; jede Anfrage öffnet eine kurze Verbindung."""

    def __init__(self, db_path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        """Konstruktor; legt die Tabelle bei Bedarf an (Migration).

        :param db_path: ``registry.db``
        :param now: Uhr mit Zeitzone, für Tests
        :raises sqlite3.Error: Falls die Datei nicht geöffnet werden kann
        """
        self._path = db_path
        self._now = now
        with self._conn():
            pass

    def add(self, app: CreatedApp) -> None:
        """Eine App eintragen oder ihren Eintrag ersetzen (etwa nach einem zweiten Versuch).

        :param app: Die App; ohne ``created_at`` gilt jetzt
        :raises sqlite3.Error: Falls nicht geschrieben werden kann
        """
        created_at = app.created_at or _iso(self._now())
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO created_apps (slug, repo, creator, gitlab_login, template, url, clone_url, "
                "created_at, failed_step) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (app.slug, app.repo, app.creator, app.gitlab_login, app.template, app.url, app.clone_url, created_at,
                 app.failed_step))

    def get(self, slug: str) -> CreatedApp | None:
        """Eine App über ihren Kurznamen.

        :param slug: Kurzname
        :return: Die App oder ``None``
        :rtype: CreatedApp | None
        """
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM created_apps WHERE slug = ?", (slug,)).fetchone()
        return _app(row) if row is not None else None

    def by_creator(self, creator: str) -> list[CreatedApp]:
        """Die Apps einer Person, die neuesten zuerst.

        :param creator: Subject der Person
        :return: Die Apps
        :rtype: list[CreatedApp]
        """
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM created_apps WHERE creator = ? ORDER BY created_at DESC, slug",
                                (creator,)).fetchall()
        return [_app(row) for row in rows]

    def all(self) -> list[CreatedApp]:
        """Alle Apps, die neuesten zuerst.

        :return: Die Apps
        :rtype: list[CreatedApp]
        """
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM created_apps ORDER BY created_at DESC, slug").fetchall()
        return [_app(row) for row in rows]

    def import_log(self, log_file: Path | None) -> int:
        """Anlagen aus dem Protokoll übernehmen, die hier noch fehlen (vor „Meine Apps“ angelegte Apps).

        Zählt nur ``app_created``; vorhandene Einträge bleiben unverändert. Kaputte Zeilen werden übersprungen.

        :param log_file: JSON-Lines-Datei aus ``app_creation.audit_file``, ``None`` ohne Protokoll
        :return: Anzahl neu übernommener Apps
        :rtype: int
        """
        if log_file is None or not log_file.is_file():
            return 0
        found: dict[str, tuple] = {}
        try:
            lines = log_file.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("created_apps_import_failed reason={}", type(exc).__name__)
            return 0
        for line in lines:
            try:
                entry = json.loads(line)
                if entry.get("action") != "app_created":
                    continue
                slug, repo, actor, ts = (str(entry[key]) for key in ("slug", "repo", "actor", "ts"))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if SLUG_RE.fullmatch(slug) and repo and actor:
                found[slug] = (slug, repo, actor, str(entry.get("template") or ""), ts)
        if not found:
            return 0
        with self._conn() as conn:
            before = conn.total_changes
            conn.executemany("INSERT OR IGNORE INTO created_apps (slug, repo, creator, template, created_at) "
                             "VALUES (?, ?, ?, ?, ?)", found.values())
            added = conn.total_changes - before
        if added:
            logger.info("created_apps_imported count={}", added)
        return added

    @contextlib.contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self._path)
        try:
            yield conn
        finally:
            conn.close()


def _app(row: sqlite3.Row) -> CreatedApp:
    return CreatedApp(slug=row["slug"], repo=row["repo"], creator=row["creator"], gitlab_login=row["gitlab_login"],
                      template=row["template"], url=row["url"], clone_url=row["clone_url"],
                      created_at=row["created_at"], failed_step=row["failed_step"])
