"""Statusdatei der Datensicherung (HKA-85): Das Backup schreibt sie, das Portal liest sie nur.

Die Datei liegt auf der VM in ``/srv/portal/backup/status.json`` und im Portal-Container unter
``/var/lib/portal/backup/status.json``. Sie enthält nur Metadaten (Zeitpunkte, Größen, Ergebnis der Prüfung), keine
Inhalte und keine Pfade außerhalb des Backup-Ordners. Das Portal braucht so weder Docker noch Zugriff auf die Archive.

Format (``version`` 1)::

    {"version": 1, "written_at": "2026-12-01T02:30:12+00:00", "keep_days": 14,
     "running": null,
     "last_run": {"started_at": "…", "finished_at": "…", "ok": true, "trigger": "timer",
                  "volumes_ok": 3, "volumes_failed": 0},
     "volumes": {"app-noten-data": {"slug": "noten", "last_attempt_at": "…", "ok": true, "error": null,
                                    "last_ok_at": "…", "run": "20261201T023012Z", "size_bytes": 81234,
                                    "files": 3, "databases": 1, "integrity": "ok"}}}

``running`` ist während eines Laufs ``{"started_at": "…", "slugs": ["noten"]}``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from ..registry.models import SLUG_PATTERN

STATUS_VERSION: Final = 1
#: Name eines App-Volumes: ``app-<slug>-data`` (tools/deploy.sh) oder ``app-<slug>_<name>`` (compose.yml der App).
VOLUME_RE: Final = re.compile(r"^app-(?P<slug>[a-z][a-z0-9-]{2,30}?)(?:-data|_[A-Za-z0-9][A-Za-z0-9_.-]{0,63})$")
#: Kurzname einer App wie ``slug`` in schemas/manifest.schema.json.
SLUG_RE: Final = re.compile(SLUG_PATTERN)


def slug_of_volume(volume: str) -> str | None:
    """Kurzname der App zu einem Volume.

    :param volume: Name des Docker-Volumes
    :return: Kurzname, ``None`` falls das Volume keiner App gehört
    :rtype: str | None
    """
    match = VOLUME_RE.match(volume)
    return match.group("slug") if match else None


def now_utc() -> datetime:
    """Aktueller Zeitpunkt in UTC, auf Sekunden gekürzt.

    :return: Zeitpunkt
    :rtype: datetime
    """
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime | None) -> str | None:
    """Zeitpunkt als ISO-Text.

    :param moment: Zeitpunkt mit Zeitzone oder ``None``
    :return: ISO-Text oder ``None``
    :rtype: str | None
    """
    return moment.isoformat(timespec="seconds") if moment else None


def parse_iso(value: object) -> datetime | None:
    """ISO-Text mit Zeitzone lesen.

    :param value: Wert aus der Datei
    :return: Zeitpunkt, ``None`` bei fehlendem oder ungültigem Wert
    :rtype: datetime | None
    """
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else None


@dataclass
class VolumeStatus:
    """Stand der Sicherung eines Volumes.

    :ivar slug: Kurzname der App
    :ivar last_attempt_at: Letzter Versuch
    :ivar ok: Ob der letzte Versuch geklappt hat
    :ivar error: Fehlertext des letzten Versuchs (ohne Inhalte), sonst ``None``
    :ivar last_ok_at: Letzte erfolgreiche Sicherung
    :ivar run: Lauf (Ordnername) der letzten erfolgreichen Sicherung
    :ivar size_bytes: Größe des Archivs der letzten erfolgreichen Sicherung
    :ivar files: Anzahl Dateien im Archiv
    :ivar databases: Anzahl SQLite-Datenbanken im Archiv
    :ivar integrity: ``ok``, ``failed`` oder ``none`` (keine Datenbank)
    """
    slug: str
    last_attempt_at: datetime | None = None
    ok: bool = False
    error: str | None = None
    last_ok_at: datetime | None = None
    run: str | None = None
    size_bytes: int = 0
    files: int = 0
    databases: int = 0
    integrity: str = "none"


@dataclass
class RunInfo:
    """Ein Lauf der Sicherung.

    :ivar started_at: Beginn
    :ivar finished_at: Ende, ``None`` solange er läuft
    :ivar ok: Ob alle Volumes gesichert wurden
    :ivar trigger: ``timer``, ``request`` (Portal) oder ``manual`` (Kommandozeile)
    :ivar volumes_ok: Gesicherte Volumes
    :ivar volumes_failed: Fehlgeschlagene Volumes
    """
    started_at: datetime
    finished_at: datetime | None = None
    ok: bool = True
    trigger: str = "manual"
    volumes_ok: int = 0
    volumes_failed: int = 0


@dataclass
class BackupStatus:
    """Inhalt der Statusdatei.

    :ivar written_at: Zeitpunkt des Schreibens, ``None`` ohne lesbare Datei
    :ivar keep_days: Aufbewahrung in Tagen
    :ivar running: Laufender Lauf (Beginn und Kurznamen), sonst ``None``
    :ivar last_run: Letzter abgeschlossener Lauf
    :ivar volumes: Stand je Volume
    """
    written_at: datetime | None = None
    keep_days: int | None = None
    running: dict | None = None
    last_run: RunInfo | None = None
    volumes: dict[str, VolumeStatus] = field(default_factory=dict)

    @property
    def running_since(self) -> datetime | None:
        """Beginn des laufenden Laufs.

        :return: Zeitpunkt oder ``None``
        :rtype: datetime | None
        """
        return parse_iso((self.running or {}).get("started_at"))

    @property
    def running_slugs(self) -> frozenset[str]:
        """Kurznamen, die gerade gesichert werden; leer heißt bei laufendem Lauf: alle.

        :return: Kurznamen
        :rtype: frozenset[str]
        """
        slugs = (self.running or {}).get("slugs") or []
        return frozenset(s for s in slugs if isinstance(s, str))


def _volume_to_json(status: VolumeStatus) -> dict:
    data = asdict(status)
    data["last_attempt_at"] = iso(status.last_attempt_at)
    data["last_ok_at"] = iso(status.last_ok_at)
    return data


def _volume_from_json(raw: dict) -> VolumeStatus | None:
    slug = raw.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        return None

    def number(key: str) -> int:
        value = raw.get(key)
        return value if isinstance(value, int) and value >= 0 else 0

    integrity = raw.get("integrity")
    error = raw.get("error")
    run = raw.get("run")
    return VolumeStatus(
        slug=slug, last_attempt_at=parse_iso(raw.get("last_attempt_at")), ok=raw.get("ok") is True,
        error=error[:300] if isinstance(error, str) else None, last_ok_at=parse_iso(raw.get("last_ok_at")),
        run=run if isinstance(run, str) else None, size_bytes=number("size_bytes"), files=number("files"),
        databases=number("databases"), integrity=integrity if integrity in ("ok", "failed", "none") else "none",
    )


def _run_from_json(raw: object) -> RunInfo | None:
    if not isinstance(raw, dict):
        return None
    started = parse_iso(raw.get("started_at"))
    if started is None:
        return None
    trigger = raw.get("trigger")
    return RunInfo(
        started_at=started, finished_at=parse_iso(raw.get("finished_at")), ok=raw.get("ok") is True,
        trigger=trigger if trigger in ("timer", "request", "manual") else "manual",
        volumes_ok=raw.get("volumes_ok") if isinstance(raw.get("volumes_ok"), int) else 0,
        volumes_failed=raw.get("volumes_failed") if isinstance(raw.get("volumes_failed"), int) else 0,
    )


def read_backup_status(path: Path | None) -> BackupStatus:
    """Die Statusdatei lesen. Fehlt sie oder ist sie kaputt, ist der Stand leer.

    :param path: Statusdatei oder ``None``
    :return: Der Stand
    :rtype: BackupStatus
    """
    if path is None:
        return BackupStatus()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return BackupStatus()
    if not isinstance(data, dict) or data.get("version") != STATUS_VERSION:
        return BackupStatus()
    volumes: dict[str, VolumeStatus] = {}
    raw_volumes = data.get("volumes")
    if isinstance(raw_volumes, dict):
        for name, raw in raw_volumes.items():
            if isinstance(name, str) and isinstance(raw, dict) and slug_of_volume(name):
                status = _volume_from_json(raw)
                if status is not None:
                    volumes[name] = status
    keep_days = data.get("keep_days")
    running = data.get("running")
    return BackupStatus(
        written_at=parse_iso(data.get("written_at")),
        keep_days=keep_days if isinstance(keep_days, int) else None,
        running=running if isinstance(running, dict) else None,
        last_run=_run_from_json(data.get("last_run")),
        volumes=volumes,
    )


def write_backup_status(path: Path, status: BackupStatus) -> None:
    """Die Statusdatei atomar schreiben (lesbar für alle, das Portal läuft als eigene UID).

    :param path: Statusdatei
    :param status: Der Stand
    :raises OSError: Falls nicht geschrieben werden kann
    """
    status.written_at = now_utc()
    last_run = None
    if status.last_run is not None:
        last_run = asdict(status.last_run)
        last_run["started_at"] = iso(status.last_run.started_at)
        last_run["finished_at"] = iso(status.last_run.finished_at)
    document = {
        "version": STATUS_VERSION,
        "written_at": iso(status.written_at),
        "keep_days": status.keep_days,
        "running": status.running,
        "last_run": last_run,
        "volumes": {name: _volume_to_json(v) for name, v in sorted(status.volumes.items())},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".status-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
