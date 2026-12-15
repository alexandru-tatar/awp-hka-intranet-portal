"""AdminService: Geschäftslogik der Verwaltungsseite für Plattform-Admins (Apps, Rollen der Apps, Grants).

Jede erfolgreiche Änderung kommt ins Änderungsprotokoll (HKA-141), sofern ``registry.audit_db`` eingerichtet ist.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

from loguru import logger

from ..auth.grants import GrantStore
from ..registry import AuditLog, Registry
from ..registry.db import DbRegistrar
from ..registry.registration import InvalidRoles, NotRegistered, Registrar, RegistryError
from .exceptions import AdminReadOnlyError, InvalidInputError, NotFoundError
from .session_dto import SessionDTO


@dataclass(frozen=True, slots=True)
class AdminAppDTO:
    """Eine App, wie die Verwaltungsseite sie zeigt.

    :ivar slug: Name der App
    :ivar name: Anzeigename, bei einer stillgelegten App der Name
    :ivar owner: Repository des Besitzers, ``None`` bei von Hand eingerichteten Apps oder ohne ``owners_file``
    :ivar version: Version aus dem Manifest, ``None`` bei einer stillgelegten App
    :ivar status: Status oder ``retired``
    :ivar category: Menükategorie, ``None`` bei einer stillgelegten App
    :ivar roles: Rollen, die die App sehen dürfen
    :ivar retired_at: Zeitpunkt der Stilllegung, sonst ``None``
    :ivar icon: Icon aus dem Manifest
    """
    slug: str
    name: str
    owner: str | None
    version: str | None
    status: str
    category: str | None
    roles: tuple[str, ...]
    retired_at: str | None = None
    icon: str = "info"


@dataclass(frozen=True, slots=True)
class AdminAppListDTO:
    """Die Übersicht der Apps nach Filter und Suche.

    :ivar apps: Gefundene Apps, nach Namen sortiert, stillgelegte zuletzt
    :ivar counts: Anzahl je Filter, ohne die Suche
    :ivar filter: Aktiver Filter
    :ivar q: Suchtext
    """
    apps: list[AdminAppDTO]
    counts: dict[str, int]
    filter: str
    q: str


@dataclass(frozen=True, slots=True)
class GrantDTO:
    """Zusätzliche Rollen eines Subjects.

    :ivar sub: Subject des IdP
    :ivar roles: Zusätzliche Rollen, sortiert
    """
    sub: str
    roles: tuple[str, ...]


class AdminService:
    """Liest alles für die Verwaltungsseite und ändert Apps, Rollen und Grants, wenn ``registry.admin_write`` gilt."""

    def __init__(self, registry: Registry, registrar: Registrar | DbRegistrar | None, grants: GrantStore | None,
                 role_vocabulary: tuple[str, ...], *, writable: bool, audit: AuditLog | None = None) -> None:
        """Konstruktor.

        :param registry: Registry mit dem Snapshot der aktiven Apps
        :param registrar: Zugriff auf Manifest-Ordner und Besitzer, ``None`` ohne ``registry.owners_file``
        :param grants: Grants je Subject, ``None`` ohne ``grants_file``
        :param role_vocabulary: Rollen, die vergeben werden dürfen
        :param writable: ``True``, wenn geschrieben werden darf (``registry.admin_write``)
        :param audit: Änderungsprotokoll, ``None`` ohne ``registry.audit_db``
        """
        self._registry = registry
        self._registrar = registrar
        self._grants = grants
        self._audit = audit
        self.role_vocabulary: Final = role_vocabulary
        self.writable: Final = writable

    @property
    def can_manage_apps(self) -> bool:
        """Ob Apps entfernt und ihre Rollen geändert werden dürfen.

        :return: ``True``, falls ein Registrar da ist und ``admin_write`` gilt
        :rtype: bool
        """
        return self.writable and self._registrar is not None

    @property
    def can_manage_grants(self) -> bool:
        """Ob Grants geändert werden dürfen.

        :return: ``True``, falls ``grants_file`` konfiguriert ist und ``admin_write`` gilt
        :rtype: bool
        """
        return self.writable and self._grants is not None

    @property
    def has_grants(self) -> bool:
        """Ob die Grants angezeigt werden können (``grants_file`` konfiguriert).

        :return: ``True``, falls konfiguriert
        :rtype: bool
        """
        return self._grants is not None

    def find_apps(self) -> list[AdminAppDTO]:
        """Alle aktiven und stillgelegten Apps mit Besitzer, Status und Rollen, nach Slug sortiert.

        :return: Die Apps
        :rtype: list[AdminAppDTO]
        :raises RegistryError: Falls Besitzerdatei oder ``retired.json`` kaputt sind
        """
        entries = {entry.slug: entry for entry in self._registrar.entries()} if self._registrar else {}
        snapshot = self._registry.snapshot().apps
        result = [
            AdminAppDTO(
                slug=app.slug, name=app.name, owner=entries[app.slug].owner if app.slug in entries else None,
                version=app.version, status=app.status, category=app.category, roles=tuple(sorted(app.roles)),
                icon=app.menu_icon,
            )
            for app in snapshot.values()
        ]
        result += [
            AdminAppDTO(
                slug=entry.slug, name=entry.slug, owner=entry.owner, version=None, status="retired", category=None,
                roles=(), retired_at=f"{entry.retired_at:%d.%m.%Y}",
            )
            for entry in entries.values() if entry.retired_at is not None and entry.slug not in snapshot
        ]
        return sorted(result, key=lambda app: app.slug)

    def find_app(self, slug: str) -> AdminAppDTO:
        """Eine aktive oder stillgelegte App.

        :param slug: Name der App
        :return: Die App
        :rtype: AdminAppDTO
        :raises NotFoundError: Falls es die App nicht gibt
        """
        for app in self.find_apps():
            if app.slug == slug:
                return app
        raise NotFoundError(slug)

    def search_apps(self, status_filter: str = "all", q: str = "") -> AdminAppListDTO:
        """Apps für die Übersicht: nach Status gefiltert, Suche in Name, Kurzname und Besitzer.

        :param status_filter: ``all``, ``healthy``, ``attention`` (aktiv, aber nicht in Betrieb) oder ``retired``;
            Unbekanntes gilt als ``all``
        :param q: Suchtext
        :return: Gefundene Apps und die Anzahl je Filter
        :rtype: AdminAppListDTO
        """
        groups = {"all": self.find_apps()}
        groups["healthy"] = [app for app in groups["all"] if app.status == "healthy"]
        groups["attention"] = [app for app in groups["all"] if app.status not in ("healthy", "retired")]
        groups["retired"] = [app for app in groups["all"] if app.status == "retired"]
        status_filter = status_filter if status_filter in groups else "all"
        q = q.strip()[:100]
        needle = q.casefold()
        found = [app for app in groups[status_filter]
                 if needle in f"{app.name} {app.slug} {app.owner or ''}".casefold()]
        return AdminAppListDTO(
            apps=sorted(found, key=lambda app: (app.status == "retired", app.name.casefold())),
            counts={key: len(apps) for key, apps in groups.items()}, filter=status_filter, q=q)

    def find_grants(self) -> list[GrantDTO]:
        """Alle Grants, nach Subject sortiert.

        :return: Die Grants, leer ohne ``grants_file``
        :rtype: list[GrantDTO]
        """
        if self._grants is None:
            return []
        return [GrantDTO(sub, tuple(sorted(roles))) for sub, roles in sorted(self._grants.items())]

    def remove_app(self, slug: str, admin: SessionDTO) -> None:
        """Eine App stilllegen; das Portal nimmt sie sofort aus dem Menü.

        :param slug: Name der App
        :param admin: Plattform-Admin, für Log und Änderungsprotokoll
        :raises AdminReadOnlyError: Falls nicht geschrieben werden darf
        :raises NotFoundError: Falls es keine aktive App mit diesem Namen gibt
        :raises Rejected: PF-204 bei laufender Registrierung
        :raises RegistryError: Falls Dateien nicht geschrieben werden können
        """
        registrar = self._app_registrar()
        app = self._registry.snapshot().apps.get(slug)
        try:
            registrar.remove_as_admin(slug)
        except NotRegistered:
            raise NotFoundError(slug) from None
        self._registry.reload()
        logger.info("admin_action action=remove_app slug={} admin={}", slug, admin.sub)
        self._record(admin, "app_remove", slug, sorted(app.roles) if app else [], None,
                     label=app.name if app else None)

    def set_app_roles(self, slug: str, roles: list[str], admin: SessionDTO) -> None:
        """Die Rollen einer App ändern; das Portal zeigt sie sofort.

        :param slug: Name der App
        :param roles: Neue Rollen, mindestens eine, alle aus dem Vokabular
        :param admin: Plattform-Admin, für Log und Änderungsprotokoll
        :raises AdminReadOnlyError: Falls nicht geschrieben werden darf
        :raises InvalidInputError: Falls keine oder eine unbekannte Rolle übergeben wird
        :raises NotFoundError: Falls es keine aktive App mit diesem Namen gibt
        :raises Rejected: PF-204 bei laufender Registrierung
        :raises RegistryError: Falls Dateien nicht geschrieben werden können
        """
        registrar = self._app_registrar()
        try:
            before = registrar.set_roles(slug, roles)
        except InvalidRoles as exc:
            raise InvalidInputError("app_roles_unknown" if exc.unknown != ["(keine Rolle)"] else "app_roles_empty") from exc
        except NotRegistered:
            raise NotFoundError(slug) from None
        self._registry.reload()
        logger.info("admin_action action=set_app_roles slug={} roles={} admin={}", slug, sorted(roles), admin.sub)
        app = self._registry.snapshot().apps.get(slug)
        self._record(admin, "app_roles", slug, before, sorted(set(roles)), label=app.name if app else None)

    def set_grant(self, sub: str, roles: list[str], admin: SessionDTO, *, label: str | None = None) -> None:
        """Die zusätzlichen Rollen eines Subjects setzen; ohne Rollen entfällt der Eintrag.

        Das Anmeldesystem wertet die Rollen bei der nächsten Anmeldung aus, sofern es die Datei liest. Das Recht,
        Apps anzulegen, prüft das Portal selbst und sofort (``AppCreationService.may_create``).

        :param sub: Subject des IdP
        :param roles: Zusätzliche Rollen, alle aus dem Vokabular
        :param admin: Plattform-Admin, für Log und Änderungsprotokoll
        :param label: Anzeigename der Person für das Änderungsprotokoll
        :raises AdminReadOnlyError: Falls nicht geschrieben werden darf
        :raises InvalidInputError: Falls das Subject leer ist oder eine Rolle unbekannt
        :raises RegistryError: Falls die Datei nicht geschrieben werden kann
        """
        grants = self._grant_store()
        sub = sub.strip()
        if not sub or len(sub) > 200:
            raise InvalidInputError("grant_sub")
        if any(role not in self.role_vocabulary for role in roles):
            raise InvalidInputError("grant_roles_unknown")
        try:
            before = grants.set(sub, frozenset(roles))
        except OSError as exc:
            raise RegistryError(f"Schreiben nicht möglich: {exc}") from exc
        logger.info("admin_action action=set_grant sub={} roles={} admin={}", sub, sorted(roles), admin.sub)
        if roles:
            self._record(admin, "grant_set", sub, before, roles, label=label)
        elif before is not None:  # ohne Rollen entfällt der Eintrag: wie Löschen
            self._record(admin, "grant_delete", sub, before, None, label=label)

    def _record(self, admin: SessionDTO, action: str, obj: str, old: Collection[str] | None,
                new: Collection[str] | None, *, label: str | None = None) -> None:
        """Eine Änderung ins Protokoll schreiben; unveränderte Werte nicht.

        :param admin: Plattform-Admin, der geändert hat
        :param action: Art der Änderung (``AuditLog.ACTIONS``)
        :param obj: Slug der App oder Subject der Person
        :param old: Wert vorher, ``None`` falls es ihn nicht gab
        :param new: Wert nachher, ``None`` falls es ihn nicht mehr gibt
        :param label: Anzeigename des Objekts
        """
        if self._audit is None:
            return
        if old is not None and new is not None and sorted(old) == sorted(new):
            return
        self._audit.record(actor_sub=admin.sub, actor_name=admin.name, action=action, object=obj,
                           object_label=label, old=None if old is None else sorted(old),
                           new=None if new is None else sorted(new))

    def _app_registrar(self) -> Registrar | DbRegistrar:
        """Registrar, falls Apps geändert werden dürfen.

        :return: Der Registrar
        :rtype: Registrar
        :raises AdminReadOnlyError: Falls nicht
        """
        if not self.can_manage_apps:
            raise AdminReadOnlyError
        assert self._registrar is not None
        return self._registrar

    def _grant_store(self) -> GrantStore:
        """Grant-Speicher, falls Grants geändert werden dürfen.

        :return: Der Speicher
        :rtype: GrantStore
        :raises AdminReadOnlyError: Falls nicht
        """
        if not self.can_manage_grants:
            raise AdminReadOnlyError
        assert self._grants is not None
        return self._grants
