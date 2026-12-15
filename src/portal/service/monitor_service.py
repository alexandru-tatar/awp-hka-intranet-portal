"""MonitorService: Betriebsstatus aller Apps für platform-admin (HKA-85).

Führt drei Quellen zusammen, ohne selbst etwas zu prüfen:

- **Registry:** Status, Version, letzte Prüfung und Bereitstellung jeder App
- **Prüfverlauf** (:class:`~portal.registry.history.ProbeHistory`): Verfügbarkeit, Antwortzeit, Zeitleiste, Ereignisse
- **Datensicherung** (``backup.dir``): Statusdatei von ``hka-app-backup`` und offene Anforderungen aus dem Portal

Alle Zeiten erscheinen in deutscher Zeit (Europe/Berlin), dazu relativ („vor 5 Min.“).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Callable, Final, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from loguru import logger

from ..backup import ALL, BackupRequestError, BackupRequests, BackupStatus, VolumeStatus, read_backup_status
from ..core.config import BackupConfig
from ..core.i18n import Messages, current_language
from ..registry import AppView, Registry
from ..registry.history import AppHistory, Bucket, ProbeHistory
from .exceptions import InvalidInputError, NotFoundError
from .session_dto import SessionDTO

BERLIN: tzinfo
try:
    BERLIN = ZoneInfo("Europe/Berlin")
except ZoneInfoNotFoundError:  # Image ohne Zeitzonen-Daten: lieber UTC als ein Absturz
    BERLIN = timezone.utc

FILTERS: Final = ("all", "problems", "backup")
STATUS_ORDER: Final = {"failed": 0, "unhealthy": 1, "registering": 2, "healthy": 3}
BACKUP_PROBLEMS: Final = frozenset({"failed", "stale", "missing"})
#: Läuft eine Sicherung länger, ist sie vermutlich abgebrochen (VM-Neustart): nicht mehr als „läuft“ zeigen.
RUNNING_MAX: Final = timedelta(hours=3)
#: Portal und hka-app-backup laufen auf derselben VM; die Toleranz fängt nur Rundung auf Sekunden ab.
PROGRESS_TOLERANCE: Final = timedelta(seconds=2)


@dataclass(frozen=True)
class TimeDTO:
    """Ein Zeitpunkt für die Anzeige.

    :ivar iso: ISO 8601 mit Zeitzone, für ``<time datetime>``
    :ivar text: Deutsche Zeit, z. B. ``01.12.2026, 02:30``
    :ivar ago: Relativ, z. B. ``vor 5 Min.``
    """
    iso: str
    text: str
    ago: str


@dataclass(frozen=True)
class BucketDTO:
    """Eine Stunde der Zeitleiste.

    :ivar level: ``ok``, ``partial``, ``down`` oder ``none``
    :ivar label: Beschreibung für Tooltip und Screenreader
    """
    level: str
    label: str


@dataclass(frozen=True)
class BackupCellDTO:
    """Sicherung einer App.

    :ivar state: ``ok``, ``failed``, ``stale``, ``missing``, ``running`` oder ``requested``
    :ivar last_ok: Letzte erfolgreiche Sicherung
    :ivar size: Größe aller Archive der letzten Sicherung, lesbar
    :ivar error: Fehlertext des letzten Versuchs
    :ivar volumes: Anzahl gesicherter Volumes
    :ivar databases: Anzahl geprüfter Datenbanken
    """
    state: str
    last_ok: TimeDTO | None = None
    size: str | None = None
    error: str | None = None
    volumes: int = 0
    databases: int = 0


@dataclass(frozen=True)
class MonitorRowDTO:
    """Eine Zeile des Monitors.

    :ivar slug: Kurzname
    :ivar name: Anzeigename
    :ivar status: Status aus der Registry
    :ivar version: Version
    :ivar detail_url: Detailseite der App im Monitor
    :ivar status_url: Statusseite der App (SDK ab 1.4, HKA-71), nur für platform-admin
    :ivar last_probe: Letzte Prüfung
    :ivar last_deploy: Letzte Bereitstellung
    :ivar availability_24h: Verfügbarkeit in 24 Stunden, formatiert
    :ivar availability_7d: Verfügbarkeit in 7 Tagen, formatiert
    :ivar availability_level: ``good``, ``warn``, ``bad`` oder ``none``
    :ivar last_ms: Letzte Antwortzeit in ms
    :ivar avg_ms: Mittlere Antwortzeit in 24 Stunden
    :ivar p95_ms: 95-%-Wert der Antwortzeit in 24 Stunden
    :ivar buckets: Zeitleiste, 24 Stunden
    :ivar spark: SVG-Pfad der mittleren Antwortzeit je Stunde (96 × 24), ``None`` ohne Messung
    :ivar spark_area: Fläche unter der Linie
    :ivar peak_ms: Höchstes Stundenmittel, oberer Rand des Diagramms
    :ivar uptime_label: Zusammenfassung der Zeitleiste für Screenreader
    :ivar backup: Sicherung, ``None`` ohne ``backup.dir``
    :ivar problem: Ob die App Aufmerksamkeit braucht (Status oder Sicherung)
    """
    slug: str
    name: str
    status: str
    version: str
    detail_url: str
    status_url: str
    last_probe: TimeDTO | None
    last_deploy: TimeDTO | None
    availability_24h: str | None
    availability_7d: str | None
    availability_level: str
    last_ms: int | None
    avg_ms: int | None
    p95_ms: int | None
    buckets: tuple[BucketDTO, ...]
    spark: str | None
    spark_area: str | None
    peak_ms: int | None
    uptime_label: str
    backup: BackupCellDTO | None
    problem: bool


@dataclass(frozen=True)
class VolumeDTO:
    """Sicherung eines Volumes auf der Detailseite.

    :ivar name: Name des Volumes
    :ivar ok: Ob der letzte Versuch geklappt hat
    :ivar last_attempt: Letzter Versuch
    :ivar last_ok: Letzte erfolgreiche Sicherung
    :ivar size: Größe des Archivs
    :ivar files: Dateien im Archiv
    :ivar databases: Geprüfte Datenbanken
    :ivar error: Fehlertext
    """
    name: str
    ok: bool
    last_attempt: TimeDTO | None
    last_ok: TimeDTO | None
    size: str | None
    files: int
    databases: int
    error: str | None


@dataclass(frozen=True)
class DayDTO:
    """Ein Tag der 7-Tage-Ansicht.

    :ivar label: Wochentag und Datum, z. B. ``Mo 30.11.``
    :ivar level: ``ok``, ``partial``, ``down`` oder ``none``
    :ivar percent: Verfügbarkeit formatiert, ``None`` ohne Prüfung
    :ivar height: Balkenhöhe in Prozent (0–100)
    :ivar title: Beschreibung für Tooltip und Screenreader
    """
    label: str
    level: str
    percent: str | None
    height: int
    title: str


@dataclass(frozen=True)
class EventDTO:
    """Ein Statuswechsel.

    :ivar at: Zeitpunkt
    :ivar slug: Kurzname
    :ivar name: Anzeigename (Kurzname, falls die App nicht mehr registriert ist)
    :ivar from_state: Status vorher
    :ivar to_state: Status nachher
    :ivar kind: ``up`` (wieder in Betrieb), ``down`` (Störung) oder ``info``
    """
    at: TimeDTO
    slug: str
    name: str
    from_state: str
    to_state: str
    kind: str


@dataclass(frozen=True)
class BackupSummaryDTO:
    """Stand der Datensicherung insgesamt.

    :ivar last_run: Ende des letzten Laufs
    :ivar last_run_ok: Ob der letzte Lauf ohne Fehler war
    :ivar trigger: Auslöser des letzten Laufs
    :ivar running_since: Beginn eines laufenden Laufs
    :ivar ok: Apps mit aktueller Sicherung
    :ivar problems: Apps mit fehlgeschlagener, veralteter oder fehlender Sicherung
    :ivar keep_days: Aufbewahrung in Tagen
    :ivar can_request: Ob das Portal Sicherungen anfordern kann
    :ivar all_requested: Ob „Alle sichern“ schon angefordert ist
    :ivar stale_hours: Ab diesem Alter gilt eine Sicherung als veraltet
    """
    last_run: TimeDTO | None
    last_run_ok: bool
    trigger: str | None
    running_since: TimeDTO | None
    ok: int
    problems: int
    keep_days: int | None
    can_request: bool
    all_requested: bool
    stale_hours: int


@dataclass(frozen=True)
class AffectedDTO:
    """Eine gestörte App im Lagebanner.

    :ivar name: Anzeigename
    :ivar status: ``unhealthy`` oder ``failed``
    :ivar detail_url: Detailseite der App im Monitor
    :ivar since: Beginn der Störung, ``None`` falls nicht aufgezeichnet
    """
    name: str
    status: str
    detail_url: str
    since: TimeDTO | None


@dataclass(frozen=True)
class SlowestDTO:
    """Die App mit dem höchsten 95-%-Wert der Antwortzeit in 24 Stunden.

    :ivar name: Anzeigename
    :ivar p95_ms: 95-%-Wert in ms
    """
    name: str
    p95_ms: int


@dataclass(frozen=True)
class MonitorDTO:
    """Alles für die Seite.

    :ivar generated: Stand der Seite
    :ivar total: Registrierte Apps
    :ivar healthy: Davon in Betrieb
    :ivar problems: Gestört oder fehlgeschlagen
    :ivar registering: Werden geprüft
    :ivar availability_24h: Mittlere Verfügbarkeit aller Apps in 24 Stunden, formatiert
    :ivar rows: Zeilen nach Filter und Suche
    :ivar events: Letzte Statuswechsel
    :ivar history: Ob es einen Prüfverlauf gibt
    :ivar backup: Datensicherung, ``None`` ohne ``backup.dir``
    :ivar filter: Aktiver Filter
    :ivar q: Suchtext
    :ivar counts: Anzahl Apps je Filter
    :ivar level: Gesamtlage: ``bad`` (Störung), ``warn`` (Prüfung läuft oder Sicherung fehlt) oder ``ok``
    :ivar affected: Gestörte Apps, unabhängig von Filter und Suche
    :ivar fleet: Zeitleiste aller Apps zusammen, 24 Stunden
    :ivar hour_labels: Beschriftung der Zeitleisten (alle 6 Stunden)
    :ivar slowest: Langsamste App, ``None`` ohne Messung
    """
    generated: TimeDTO
    total: int
    healthy: int
    problems: int
    registering: int
    availability_24h: str | None
    rows: list[MonitorRowDTO]
    events: list[EventDTO]
    history: bool
    backup: BackupSummaryDTO | None
    filter: str
    q: str
    counts: dict[str, int] = field(default_factory=dict)
    level: str = "ok"
    affected: list[AffectedDTO] = field(default_factory=list)
    fleet: tuple[BucketDTO, ...] = ()
    hour_labels: list[str] = field(default_factory=list)
    slowest: SlowestDTO | None = None


@dataclass(frozen=True)
class AppDetailDTO:
    """Detailseite einer App.

    :ivar row: Kennzahlen wie in der Übersicht
    :ivar owner: Repository des Besitzers (``owner/repo``), ``None`` falls unbekannt
    :ivar repo_url: Link zum Repository
    :ivar days: Verfügbarkeit je Tag, 7 Tage
    :ivar hour_labels: Beschriftung der 24-Stunden-Leiste (alle 6 Stunden)
    :ivar volumes: Gesicherte Volumes
    :ivar events: Statuswechsel dieser App
    :ivar backup: Datensicherung insgesamt, ``None`` ohne ``backup.dir``
    :ivar history: Ob es einen Prüfverlauf gibt
    :ivar generated: Stand der Seite
    """
    row: MonitorRowDTO
    owner: str | None
    repo_url: str | None
    days: list[DayDTO]
    hour_labels: list[str]
    volumes: list[VolumeDTO]
    events: list[EventDTO]
    backup: BackupSummaryDTO | None
    history: bool
    generated: TimeDTO


@dataclass(frozen=True)
class BackupProgressDTO:
    """Fortschritt einer angeforderten Sicherung, für die Statusbox nach „Jetzt sichern“.

    :ivar state: ``waiting`` (angefordert, die VM hat noch nicht begonnen), ``running``, ``done`` oder ``failed``
    :ivar title: Überschrift der Box
    :ivar detail: Zweite Zeile: Zeitpunkt, Größe, geprüfte Datenbanken oder Fehlertext
    """
    state: str
    title: str
    detail: str


class MonitorService:
    """Liest den Betriebsstatus und fordert Sicherungen an."""

    def __init__(self, registry: Registry, t: Messages, *, history: ProbeHistory | None,
                 backup: BackupConfig, owners: Callable[[], dict[str, str]] = dict,
                 clock=lambda: datetime.now(timezone.utc)) -> None:
        """Konstruktor.

        :param registry: Registry mit dem Snapshot der Apps
        :param t: UI-Texte (relative Zeiten, Beschriftungen der Zeitleiste)
        :param history: Prüfverlauf oder ``None``
        :param backup: Einstellungen der Datensicherung
        :param owners: Liefert ``{slug: owner/repo}`` (Besitzerdatei der Registry)
        :param clock: Uhr, für Tests
        """
        self._registry = registry
        self._t = t
        self._history = history
        self._backup = backup
        self._requests = BackupRequests(backup.requests_dir) if backup.requests_dir else None
        self._owners = owners
        self._clock = clock

    # ── Lesen ──────────────────────────────────────────────────────────────────────────────────────────────

    def overview(self, filter_: str = "all", q: str = "") -> MonitorDTO:
        """Betriebsstatus aller Apps.

        :param filter_: ``all``, ``problems`` oder ``backup``; Unbekanntes gilt als ``all``
        :param q: Suchtext (Name oder Kurzname), höchstens 100 Zeichen
        :return: Alles für die Seite
        :rtype: MonitorDTO
        """
        now = self._clock()
        filter_ = filter_ if filter_ in FILTERS else "all"
        q = q.strip()[:100]
        lang = current_language.get()
        apps = list(self._registry.snapshot().apps.values())
        names = {app.slug: app.display_name(lang) for app in apps}
        histories = self._history.summary(names) if self._history else {}
        backup_status = read_backup_status(self._backup.status_file) if self._backup.dir else None
        pending = self._requests.pending() if self._requests else frozenset()

        rows = [self._row(app, names[app.slug], histories.get(app.slug), backup_status, pending, now) for app in apps]
        rows.sort(key=lambda r: (not r.problem, STATUS_ORDER.get(r.status, 9), r.name.casefold()))
        counts = {
            "all": len(rows),
            "problems": sum(r.problem for r in rows),
            "backup": sum(bool(r.backup and r.backup.state in BACKUP_PROBLEMS) for r in rows),
        }
        visible = [r for r in rows if self._matches(r, filter_, q)]
        known = [h.availability_24h for h in histories.values() if h.availability_24h is not None]
        affected = [AffectedDTO(r.name, r.status, r.detail_url, self._since(r.slug, r.status, now))
                    for r in rows if r.status in ("unhealthy", "failed")]
        slow = max((r for r in rows if r.p95_ms is not None), key=lambda r: r.p95_ms, default=None)
        fleet = [Bucket(hour[0].start, sum(b.checks for b in hour), sum(b.failures for b in hour))
                 for hour in zip(*(h.buckets for h in histories.values()))]
        return MonitorDTO(
            generated=self._time(now, now),
            total=len(rows),
            healthy=sum(r.status == "healthy" for r in rows),
            problems=sum(r.status in ("unhealthy", "failed") for r in rows),
            registering=sum(r.status == "registering" for r in rows),
            availability_24h=self._percent(sum(known) / len(known)) if known else None,
            rows=visible,
            events=self._events(names, now),
            history=self._history is not None,
            backup=self._backup_summary(backup_status, rows, pending, now) if backup_status is not None else None,
            filter=filter_,
            q=q,
            counts=counts,
            level="bad" if affected else "warn" if counts["problems"] else "ok",
            affected=affected,
            fleet=tuple(self._bucket(b) for b in fleet),
            hour_labels=self._hour_labels(fleet),
            slowest=SlowestDTO(slow.name, slow.p95_ms) if slow else None,
        )

    def detail(self, slug: str) -> AppDetailDTO:
        """Alles über eine App: Kennzahlen, Verlauf über 24 Stunden und 7 Tage, Sicherung je Volume, Ereignisse.

        :param slug: Kurzname
        :return: Detailseite
        :rtype: AppDetailDTO
        :raises NotFoundError: Falls die App nicht registriert ist
        """
        app = self._registry.snapshot().apps.get(slug)
        if app is None:
            raise NotFoundError(slug)
        now = self._clock()
        lang = current_language.get()
        name = app.display_name(lang)
        history = self._history.summary([slug]).get(slug) if self._history else None
        backup_status = read_backup_status(self._backup.status_file) if self._backup.dir else None
        pending = self._requests.pending() if self._requests else frozenset()
        row = self._row(app, name, history, backup_status, pending, now)
        try:
            owner = self._owners().get(slug)
        except Exception as exc:  # kaputte Besitzerdatei: Seite trotzdem zeigen
            logger.warning("monitor_owner_unavailable slug={} reason={}", slug, exc)
            owner = None
        days = []
        if self._history is not None:
            offset = lambda ts: int(datetime.fromtimestamp(ts, BERLIN).utcoffset().total_seconds())  # noqa: E731
            days = [self._day(b) for b in self._history.daily(slug, 7, utc_offset=offset)]
        hour_labels = self._hour_labels(history.buckets if history else ())
        volumes = []
        if backup_status is not None:
            for vol_name, v in sorted(backup_status.volumes.items()):
                if v.slug != slug:
                    continue
                volumes.append(VolumeDTO(
                    name=vol_name, ok=v.ok, last_attempt=self._time(v.last_attempt_at, now),
                    last_ok=self._time(v.last_ok_at, now), size=_size(v.size_bytes) if v.size_bytes else None,
                    files=v.files, databases=v.databases, error=v.error))
        events = [e for e in self._events({slug: name}, now, slug=slug)]
        return AppDetailDTO(
            row=row, owner=owner,
            repo_url=f"https://github.com/{owner}" if owner and _REPO_RE.match(owner) else None,
            days=days, hour_labels=hour_labels, volumes=volumes, events=events,
            backup=self._backup_summary(backup_status, [row], pending, now) if backup_status is not None else None,
            history=self._history is not None, generated=self._time(now, now),
        )

    def _hour_labels(self, buckets: Sequence[Bucket]) -> list[str]:
        """Uhrzeiten alle 6 Stunden und „jetzt“; leer ohne Zeitleiste."""
        if not buckets:
            return []
        labels = [f"{datetime.fromtimestamp(buckets[i].start, BERLIN):%H:%M}" for i in range(0, len(buckets), 6)]
        return [*labels, self._t("monitor.detail.now")]

    def _since(self, slug: str, status: str, now: datetime) -> TimeDTO | None:
        """Beginn des aktuellen Status, falls der letzte aufgezeichnete Wechsel dorthin führte."""
        last = self._history.events(1, slug=slug) if self._history else []
        if not last or last[0].to_state != status:
            return None
        return self._time(datetime.fromtimestamp(last[0].at, timezone.utc), now)

    def _day(self, bucket: Bucket) -> DayDTO:
        day = datetime.fromtimestamp(bucket.start, BERLIN)
        weekday = self._t(f"monitor.weekday.{day.weekday()}")
        label = f"{weekday} {day:%d.%m.}" if current_language.get() == "de" else f"{weekday} {day:%m/%d}"
        if bucket.checks == 0:
            return DayDTO(label, "none", None, 0, self._t("monitor.day.none", day=label))
        ratio = 1 - bucket.failures / bucket.checks
        percent = self._percent(ratio)
        return DayDTO(label, bucket.level, percent, max(4, round(ratio * 100)),
                      self._t("monitor.day.label", day=label, percent=percent, checks=bucket.checks,
                              failures=bucket.failures))

    @staticmethod
    def _matches(row: MonitorRowDTO, filter_: str, q: str) -> bool:
        if q and q.casefold() not in row.name.casefold() and q.casefold() not in row.slug:
            return False
        if filter_ == "problems":
            return row.problem
        if filter_ == "backup":
            return bool(row.backup and row.backup.state in BACKUP_PROBLEMS)
        return True

    def _row(self, app: AppView, name: str, history: AppHistory | None, backup: BackupStatus | None,
             pending: frozenset[str], now: datetime) -> MonitorRowDTO:
        history = history or AppHistory()
        cell = self._backup_cell(app.slug, backup, pending, now) if backup is not None else None
        availability = history.availability_24h
        level = "none" if availability is None else "good" if availability >= 0.995 else \
            "warn" if availability >= 0.95 else "bad"
        buckets = tuple(self._bucket(b) for b in history.buckets)
        hourly = [b.avg_ms for b in history.buckets]
        down_hours = sum(b.level in ("down", "partial") for b in history.buckets)
        if availability is None:
            uptime_label = self._t("monitor.uptime.none")
        else:
            uptime_label = self._t("monitor.uptime.label", percent=self._percent(availability), hours=down_hours)
        return MonitorRowDTO(
            slug=app.slug,
            name=name,
            status=app.status,
            version=app.version,
            detail_url=f"/_portal/status/{app.slug}",
            status_url=f"{app.path.rstrip('/')}/status",
            last_probe=self._time(_parse_registry_time(app.last_probe_at), now),
            last_deploy=self._time(_parse_registry_time(app.last_deployed_at), now),
            availability_24h=self._percent(availability) if availability is not None else None,
            availability_7d=self._percent(history.availability_7d) if history.availability_7d is not None else None,
            availability_level=level,
            last_ms=history.last_ms,
            avg_ms=history.avg_ms_24h,
            p95_ms=history.p95_ms_24h,
            buckets=buckets,
            spark=_spark(hourly),
            spark_area=_spark(hourly, area=True),
            peak_ms=max((ms for ms in hourly if ms is not None), default=None),
            uptime_label=uptime_label,
            backup=cell,
            problem=app.status != "healthy" or bool(cell and cell.state in BACKUP_PROBLEMS),
        )

    def _bucket(self, bucket: Bucket) -> BucketDTO:
        begin = datetime.fromtimestamp(bucket.start, BERLIN)
        span = f"{begin:%H:%M}–{begin + timedelta(hours=1):%H:%M}"
        if bucket.level == "none":
            return BucketDTO(bucket.level, self._t("monitor.bucket.none", span=span))
        label = self._t("monitor.bucket.label", span=span, checks=bucket.checks, failures=bucket.failures)
        if bucket.avg_ms is not None:
            label += self._t("monitor.bucket.response", ms=bucket.avg_ms)
        return BucketDTO(bucket.level, label)

    def _running(self, backup: BackupStatus, now: datetime) -> bool:
        since = backup.running_since
        return since is not None and now - since < RUNNING_MAX

    def _backup_cell(self, slug: str, backup: BackupStatus, pending: frozenset[str], now: datetime) -> BackupCellDTO:
        volumes = [v for v in backup.volumes.values() if v.slug == slug]
        last_ok = min((v.last_ok_at for v in volumes if v.last_ok_at), default=None) \
            if volumes and all(v.last_ok_at for v in volumes) else None
        size = sum(v.size_bytes for v in volumes if v.last_ok_at)
        failed = [v for v in volumes if not v.ok]
        if slug in pending or ALL in pending:
            state = "requested"
        elif self._running(backup, now) and (not backup.running_slugs or slug in backup.running_slugs):
            state = "running"
        elif failed:
            state = "failed"
        elif not volumes or last_ok is None:
            state = "missing"
        elif now - last_ok > timedelta(hours=self._backup.stale_hours):
            state = "stale"
        else:
            state = "ok"
        return BackupCellDTO(
            state=state,
            last_ok=self._time(last_ok, now),
            size=_size(size) if size else None,
            error=_first_error(failed),
            volumes=len(volumes),
            databases=sum(v.databases for v in volumes),
        )

    def _backup_summary(self, backup: BackupStatus, rows: list[MonitorRowDTO], pending: frozenset[str],
                        now: datetime) -> BackupSummaryDTO:
        last = backup.last_run
        return BackupSummaryDTO(
            last_run=self._time(last.finished_at or last.started_at, now) if last else None,
            last_run_ok=bool(last and last.ok),
            trigger=last.trigger if last else None,
            running_since=self._time(backup.running_since, now) if self._running(backup, now) else None,
            ok=sum(bool(r.backup and r.backup.state == "ok") for r in rows),
            problems=sum(bool(r.backup and r.backup.state in BACKUP_PROBLEMS) for r in rows),
            keep_days=backup.keep_days,
            can_request=self.can_request,
            all_requested=ALL in pending,
            stale_hours=self._backup.stale_hours,
        )

    def _events(self, names: dict[str, str], now: datetime, *, slug: str | None = None) -> list[EventDTO]:
        if self._history is None:
            return []
        result = []
        for event in self._history.events(30 if slug else 15, slug=slug):
            kind = "up" if event.to_state == "healthy" else \
                "down" if event.to_state in ("unhealthy", "failed") else "info"
            result.append(EventDTO(
                at=self._time(datetime.fromtimestamp(event.at, timezone.utc), now), slug=event.slug,
                name=names.get(event.slug, event.slug), from_state=event.from_state, to_state=event.to_state,
                kind=kind))
        return result

    # ── Formatieren ────────────────────────────────────────────────────────────────────────────────────────

    def _time(self, moment: datetime | None, now: datetime) -> TimeDTO | None:
        if moment is None:
            return None
        local = moment.astimezone(BERLIN)
        seconds = max(0, int((now - moment).total_seconds()))
        if seconds < 60:
            ago = self._t("monitor.ago.seconds", n=seconds)
        elif seconds < 3600:
            ago = self._t("monitor.ago.minutes", n=seconds // 60)
        elif seconds < 2 * 86400:
            ago = self._t("monitor.ago.hours", n=seconds // 3600)
        else:
            ago = self._t("monitor.ago.days", n=seconds // 86400)
        text = f"{local:%d.%m.%Y, %H:%M}" if current_language.get() == "de" else f"{local:%Y-%m-%d %H:%M}"
        return TimeDTO(iso=moment.isoformat(timespec="seconds"), text=text, ago=ago)

    @staticmethod
    def _percent(value: float) -> str:
        shown = f"{value * 100:.1f}" if value < 0.9995 else "100"
        return (shown.replace(".", ",") if current_language.get() == "de" else shown) + " %"

    # ── Fortschritt nach „Jetzt sichern“ ───────────────────────────────────────────────────────────────────

    def progress_name(self, target: str) -> str:
        """Name für die Statusbox: Anzeigename der App oder „alle Anwendungen“.

        :param target: Kurzname oder ``_all``
        :return: Name in der Sprache der Person
        :rtype: str
        :raises NotFoundError: Falls es die App nicht gibt
        """
        if target == ALL:
            return self._t("monitor.progress.all")
        app = self._registry.snapshot().apps.get(target)
        if app is None:
            raise NotFoundError(target)
        return app.display_name(current_language.get())

    def backup_progress(self, target: str, since: datetime) -> BackupProgressDTO:
        """Stand einer Sicherung, die um ``since`` angefordert wurde.

        Fertig ist sie erst, wenn die Statusdatei einen Versuch nach ``since`` zeigt; eine ältere, erfolgreiche
        Sicherung zählt nicht. Bis die VM die Anforderung abholt, heißt der Stand ``waiting``.

        :param target: Kurzname oder ``_all``
        :param since: Zeitpunkt der Anforderung (Uhr des Portals)
        :return: Stand mit Texten für die Statusbox
        :rtype: BackupProgressDTO
        :raises NotFoundError: Falls es die App nicht gibt
        :raises InvalidInputError: Falls die Datensicherung nicht eingerichtet ist
        """
        if self._backup.dir is None:
            raise InvalidInputError("backup_unavailable")
        name = self.progress_name(target)
        now = self._clock()
        backup = read_backup_status(self._backup.status_file)
        pending = self._requests.pending() if self._requests else frozenset()
        since = since - PROGRESS_TOLERANCE
        if target in pending or ALL in pending:
            return BackupProgressDTO("waiting", self._t("monitor.progress.waiting", name=name),
                                     self._t("monitor.progress.waiting_detail"))
        volumes = [v for v in backup.volumes.values() if target == ALL or v.slug == target]
        fresh = [v for v in volumes if v.last_attempt_at and v.last_attempt_at >= since]
        last = backup.last_run
        run_done = bool(last and last.finished_at and last.finished_at >= since)
        finished = run_done if target == ALL or not volumes else (len(fresh) == len(volumes))
        if not finished:
            state = "running" if self._running(backup, now) else "waiting"
            return BackupProgressDTO(state, self._t(f"monitor.progress.{state}", name=name),
                                     self._t(f"monitor.progress.{state}_detail"))
        failed = [v for v in fresh if not v.ok] if fresh else []
        ok = (last.ok if last else False) if target == ALL else not failed
        if not ok:
            error = _first_error(failed) or self._t("monitor.progress.failed_detail")
            return BackupProgressDTO("failed", self._t("monitor.progress.failed", name=name), error)
        when = self._time(max((v.last_attempt_at for v in fresh), default=last.finished_at if last else now), now)
        parts = [when.text if when else ""]
        size = sum(v.size_bytes for v in fresh)
        if fresh:
            parts.append(self._t("monitor.detail.files", n=sum(v.files for v in fresh)))
            parts.append(_size(size))
        databases = sum(v.databases for v in fresh)
        if databases:
            parts.append(self._t("monitor.backup.integrity", n=databases))
        return BackupProgressDTO("done", self._t("monitor.progress.done", name=name),
                                 " · ".join(p for p in parts if p))

    # ── Sicherung anfordern ────────────────────────────────────────────────────────────────────────────────

    @property
    def backup_enabled(self) -> bool:
        """Ob die Datensicherung im Monitor erscheint.

        :return: ``True`` mit ``backup.dir``
        :rtype: bool
        """
        return self._backup.dir is not None

    @property
    def can_request(self) -> bool:
        """Ob das Portal Sicherungen anfordern kann.

        :return: ``True``, falls der Ordner ``requests`` beschreibbar ist
        :rtype: bool
        """
        return self._requests is not None and self._requests.available

    def request_backup(self, target: str, admin: SessionDTO) -> bool:
        """Eine Sicherung anfordern; ``hka-app-backup`` auf der VM führt sie aus.

        :param target: Kurzname einer registrierten App oder ``_all``
        :param admin: Plattform-Admin, fürs Protokoll
        :return: ``True`` bei neuer Anforderung, ``False`` falls schon eine offen ist
        :rtype: bool
        :raises NotFoundError: Falls es die App nicht gibt
        :raises InvalidInputError: Falls das Portal keine Anforderung ablegen kann
        """
        if target != ALL and target not in self._registry.snapshot().apps:
            raise NotFoundError(target)
        if not self.can_request:
            raise InvalidInputError("backup_unavailable")
        try:
            created = self._requests.request(target)
        except (ValueError, BackupRequestError) as exc:
            logger.warning("backup_request_failed target={} reason={}", target, exc)
            raise InvalidInputError("backup_unavailable") from exc
        logger.info("admin_action action=backup_request target={} new={} admin={}", target, created, admin.sub)
        return created


_REPO_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")


def _parse_registry_time(value: str | None) -> datetime | None:
    """Zeit aus der Registry (``2026-11-04 09:14:02 UTC``, in dev auch ohne Sekunden oder Zone) als UTC lesen."""
    if not value:
        return None
    text = value.removesuffix(" UTC").strip()
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
        try:
            moment = datetime.strptime(text, pattern)
        except ValueError:
            continue
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _size(num: int) -> str:
    """Größe lesbar, z. B. ``1,2 MB``."""
    value = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            text = f"{value:.0f}" if unit == "B" else f"{value:.1f}"
            return (text.replace(".", ",") if current_language.get() == "de" else text) + f" {unit}"
        value /= 1024
    return f"{num} B"


def _spark(values: Sequence[int | None], *, area: bool = False, width: int = 96, height: int = 24) -> str | None:
    """SVG-Pfad einer Linie ab null; Stunden ohne Messung unterbrechen sie.

    Jeder Wert liegt in der Mitte seiner Stunde, damit Linie und Verfügbarkeitsleiste übereinander stehen.

    :param values: Werte, älteste zuerst
    :param area: Geschlossene Fläche bis zur Nulllinie statt der Linie
    :param width: Breite der Zeichenfläche
    :param height: Höhe der Zeichenfläche; oben bleiben 2 Einheiten frei
    :return: Wert für ``<path d>``, ``None`` ohne Messung
    """
    known = [v for v in values if v is not None]
    if not known:
        return None
    top = max(*known, 1)
    step = width / len(values)
    segments: list[list[tuple[float, float]]] = [[]]
    for i, value in enumerate(values):
        if value is None:
            segments.append([])
        else:
            segments[-1].append(((i + .5) * step, height - value / top * (height - 2)))
    parts = []
    for points in filter(None, segments):
        line = "L".join(f"{x:.1f} {y:.1f}" for x, y in points)
        if area:
            parts.append(f"M{points[0][0]:.1f} {height}L{line}V{height}Z")
        else:
            parts.append(f"M{line}h.01")   # h.01: ein einzelner Wert bleibt als Punkt sichtbar
    return "".join(parts)


def _first_error(failed: list[VolumeStatus]) -> str | None:
    for volume in failed:
        if volume.error:
            return volume.error
    return None
