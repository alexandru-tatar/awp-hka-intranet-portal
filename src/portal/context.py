"""Portal-Kontext: alles, was ein Handler braucht, einmal pro Anwendung aus der Konfiguration gebaut."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from typing import Callable, Mapping

import httpx

from .auth.avatars import AvatarStore
from .auth.dev_users import DevUser, load_dev_users
from .auth.grants import GrantStore
from .auth.sessions import MemorySessionStore, SessionStore
from .core.config import Config
from .core.i18n import Messages
from .core.kit import Kit
from .docs import DocStore
from loguru import logger

from .registry import AuditLog, ManifestDirectorySource, ManifestValidator, Prober, ProbeHistory, Registry, \
    StatusWriter
from .registry.created_apps import CreatedApps
from .registry.db import DbRegistrar, SqliteSource
from .registry.registration import Registrar
from .registry.sources import RegistrySource
from .service import AdminService, AppService, AuditService, DocService, DocWriteService, MonitorService, SessionService, \
    SessionWriteService
from .gitlab import GitLabClient
from .service import AppCreationService, CreationLog, MyAppsService, PeopleService, ProfileService, ReviewService
from .web.docs_page import DocsPage
from .web.views import Views

PACKAGE_DIR = Path(__file__).resolve().parent
LOCALES_DIR = PACKAGE_DIR / "locales"
TEMPLATES_DIR = PACKAGE_DIR / "templates"


@dataclass(frozen=True)
class Portal:
    """Unveränderlicher Kontext der Anwendung, erreichbar über ``request.app.state.portal``.

    :ivar cfg: Konfiguration
    :ivar kit: Asset-URLs des Design-Kits
    :ivar t: UI-Texte
    :ivar registry: Registry mit dem aktuellen Snapshot der Apps
    :ivar app_service: Service für Apps
    :ivar admin_service: Service der Verwaltungsseite für platform-admin
    :ivar audit_service: Liest das Änderungsprotokoll der Verwaltungsseite (HKA-141)
    :ivar session_service: Lesender Service für Sessions
    :ivar session_write_service: Schreibender Service für Sessions
    :ivar session_store: Session-Store im Speicher, nur bei ``auth_mode: dev``
    :ivar views: Rendert Seiten aus Templates
    :ivar dev_users: Testpersonen, leer bei ``auth_mode: gateway``
    :ivar doc_service: Lesender Service der Dokumentation
    :ivar doc_write_service: Schreibender Service der Dokumentation
    :ivar people_service: Personen und ihre Rechte auf der Verwaltungsseite
    :ivar profile_service: Profilbilder, gespeichert unter ``docs.dir/avatars``
    :ivar docs_page: Rendert die Docs-Seite
    :ivar prober: Prüft ``/healthz`` der Apps und setzt den Status, ``None`` ohne ``registry.probe``
    :ivar monitor_service: Betriebsstatus mit Verlauf und Datensicherung (HKA-85)
    :ivar history: Verlauf der Prüfungen in SQLite, ``None`` ohne ``registry.history_db``
    :ivar audit: Änderungsprotokoll der Verwaltungsseite (HKA-141), ``None`` ohne ``registry.audit_db``
    :ivar app_creation_service: Legt neue Apps im GitLab an (HKA-177), ``None`` ohne Abschnitt ``app_creation``
    :ivar review_service: Offene Reviews der App-Projekte, ``None`` ohne Abschnitt ``app_creation``
    :ivar my_apps_service: Meine Apps mit Stand und Live-Vorschau, ``None`` ohne ``app_creation`` oder ``registry.db``
    :ivar gitlab: Client der GitLab-API, gehört dem Kontext und wird beim Beenden geschlossen
    """
    cfg: Config
    kit: Kit
    t: Messages
    registry: Registry
    app_service: AppService
    admin_service: AdminService
    audit_service: AuditService
    session_service: SessionService | None
    session_write_service: SessionWriteService | None
    session_store: SessionStore | None
    views: Views
    dev_users: Mapping[str, DevUser]
    doc_service: DocService
    doc_write_service: DocWriteService
    people_service: PeopleService
    profile_service: ProfileService
    docs_page: DocsPage
    prober: Prober | None = None
    monitor_service: MonitorService | None = None
    history: ProbeHistory | None = None
    audit: AuditLog | None = None
    app_creation_service: AppCreationService | None = None
    review_service: ReviewService | None = None
    my_apps_service: MyAppsService | None = None
    gitlab: GitLabClient | None = None


def build_portal(
    cfg: Config,
    *,
    http_client: httpx.Client | None = None,
    app_transport: httpx.AsyncBaseTransport | None = None,
    gitlab_http_client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Portal:
    """Den Kontext aus der Konfiguration bauen.

    Bei ``auth_mode: dev`` gibt es einen Session-Store im Speicher, bei ``auth_mode: gateway`` keine
    eigenen Sessions: die Identität kommt vom separaten Security-Gateway.

    :param cfg: Konfiguration
    :param http_client: nicht mehr verwendet, bleibt für bestehende Aufrufer
    :param app_transport: Transport zu den App-Containern statt des Netzwerks (Prober), für Tests
    :param gitlab_http_client: HTTP-Client für die GitLab-API statt des Netzwerks, für Tests
    :param sleep: Wartefunktion beim Anlegen einer App, für Tests
    :return: Der fertige Kontext
    :rtype: Portal
    """
    kit = Kit.load(cfg.kit_dist)
    t = Messages(LOCALES_DIR, defaults={"kontakt": {"de": cfg.kontakt, "en": cfg.kontakt_en or cfg.kontakt}})
    registry = _build_registry(cfg)
    registry.reload()
    sessions: SessionStore | None = MemorySessionStore() if cfg.auth_mode == "dev" else None
    dev_users = load_dev_users(cfg.dev_users_file) if cfg.auth_mode == "dev" else {}
    app_service = AppService(registry)
    grants = GrantStore(cfg.grants_file) if cfg.grants_file is not None else None
    registrar = build_registrar(cfg)
    audit = _build_audit(cfg)
    admin_service = AdminService(registry, registrar, grants, cfg.role_vocabulary, writable=cfg.registry.admin_write,
                                 audit=audit)
    session_write_service = SessionWriteService(sessions, dev_users) if sessions is not None else None
    docs = DocStore(cfg.docs.dir)
    history = _build_history(cfg)
    gitlab = GitLabClient(cfg.app_creation, gitlab_http_client) if cfg.app_creation is not None else None
    created_apps = _build_created_apps(cfg) if gitlab is not None else None
    app_creation_service = (
        AppCreationService(cfg.app_creation, gitlab, registrar, CreationLog(cfg.app_creation.audit_file),
                           grants=grants, created_apps=created_apps, sleep=sleep)
        if gitlab is not None and registrar is not None else None
    )
    my_apps_service = (MyAppsService(cfg.app_creation, created_apps, gitlab, registry)
                       if created_apps is not None and app_creation_service is not None else None)
    review_service = ReviewService(cfg.app_creation, gitlab, registry, t) if gitlab is not None else None
    doc_service = DocService(docs)
    # Neben people.json: der Ordner ist schon überall dauerhaft eingebunden.
    profiles = ProfileService(AvatarStore(cfg.docs.dir / "avatars") if cfg.docs.dir is not None else None)
    doc_write_service = DocWriteService(docs, max_upload_bytes=cfg.docs.max_upload_bytes, audit=audit)
    creator_roles = cfg.app_creation.creator_roles if cfg.app_creation is not None else ("app-creator", "platform-admin")
    return Portal(
        cfg=cfg,
        kit=kit,
        t=t,
        registry=registry,
        app_service=app_service,
        admin_service=admin_service,
        audit_service=AuditService(audit),
        session_service=SessionService(sessions) if sessions is not None else None,
        session_write_service=session_write_service,
        session_store=sessions,
        views=Views(TEMPLATES_DIR, apps=app_service, t=t, kit=kit, cfg=cfg,
                    may_create_apps=app_creation_service.may_create if app_creation_service else lambda _: False,
                    reviews=review_service, profiles=profiles,
                    has_own_apps=my_apps_service.has_apps if my_apps_service else lambda _: False),
        dev_users=dev_users,
        doc_service=doc_service,
        doc_write_service=doc_write_service,
        people_service=PeopleService(admin_service, doc_service, doc_write_service, creator_roles=creator_roles,
                                     edit_roles=cfg.docs.edit_roles, extra_roles=cfg.registry.extra_roles,
                                     profiles=profiles),
        profile_service=profiles,
        docs_page=DocsPage(),
        prober=(
            Prober(registry, cfg.apps, app_transport,
                   status_writer=StatusWriter(cfg.registry.status_file) if cfg.registry.status_file else None,
                   history=history)
            if cfg.registry.probe and cfg.apps is not None else None
        ),
        monitor_service=MonitorService(
            registry, t, history=history, backup=cfg.backup,
            owners=(lambda: {e.slug: e.owner for e in registrar.entries() if e.owner}) if registrar else dict),
        history=history,
        audit=audit,
        app_creation_service=app_creation_service,
        review_service=review_service,
        my_apps_service=my_apps_service,
        gitlab=gitlab,
    )


def _build_created_apps(cfg: Config) -> CreatedApps | None:
    """Tabelle „Meine Apps“ in ``registry.db`` öffnen und ältere Anlagen aus dem Protokoll übernehmen.

    Klappt das nicht, läuft das Portal ohne „Meine Apps“; das Anlegen selbst bleibt möglich.

    :param cfg: Konfiguration
    :return: Die Tabelle oder ``None`` ohne ``registry.db``
    :rtype: CreatedApps | None
    """
    if cfg.registry.db is None or cfg.app_creation is None:
        return None
    try:
        store = CreatedApps(cfg.registry.db)
        store.import_log(cfg.app_creation.audit_file)
    except Exception as exc:  # sqlite3.Error, OSError: das Portal muss trotzdem starten
        logger.warning("created_apps_unavailable path={} reason={}", cfg.registry.db, exc)
        return None
    return store


def _build_history(cfg: Config) -> ProbeHistory | None:
    """Verlauf der Prüfungen öffnen. Klappt das nicht (Ordner fehlt, keine Rechte), läuft das Portal ohne Verlauf.

    :param cfg: Konfiguration
    :return: Verlauf oder ``None``
    :rtype: ProbeHistory | None
    """
    if cfg.registry.history_db is None:
        return None
    try:
        return ProbeHistory(cfg.registry.history_db, keep_days=cfg.registry.history_days)
    except Exception as exc:  # sqlite3.Error, OSError: das Portal muss trotzdem starten
        logger.warning("monitor_db_unavailable path={} reason={}", cfg.registry.history_db, exc)
        return None


def build_registrar(cfg: Config) -> Registrar | DbRegistrar | None:
    """Schreibzugriff auf die Registry: SQLite mit ``registry.db`` (HKA-74), sonst Manifest-Ordner mit ``owners_file``.

    :param cfg: Konfiguration
    :return: Registrar oder ``None`` ohne beides
    :rtype: Registrar | DbRegistrar | None
    """
    validator = ManifestValidator(cfg.schema_path, cfg.role_vocabulary, cfg.adapter_scopes)
    if cfg.registry.db is not None:
        return DbRegistrar(cfg.registry.db, validator, cfg.role_vocabulary)
    if cfg.registry.owners_file is not None:
        return Registrar(cfg.manifests_dir, cfg.registry.owners_file, validator, cfg.role_vocabulary)
    return None


def _build_audit(cfg: Config) -> AuditLog | None:
    """Änderungsprotokoll öffnen. Klappt das nicht (Ordner fehlt, keine Rechte), läuft das Portal ohne Protokoll.

    Die Seite ``/_portal/admin/protokoll`` sagt dann, dass das Protokoll nicht eingerichtet ist; jede Änderung steht
    weiterhin als ``admin_action`` im Log.

    :param cfg: Konfiguration
    :return: Protokoll oder ``None``
    :rtype: AuditLog | None
    """
    if cfg.registry.audit_db is None:
        return None
    try:
        return AuditLog(cfg.registry.audit_db)
    except Exception as exc:  # sqlite3.Error, OSError: das Portal muss trotzdem starten
        logger.error("audit_db_unavailable path={} reason={}", cfg.registry.audit_db, exc)
        return None


def _build_registry(cfg: Config) -> Registry:
    """Registry bauen: Quelle ist die SQLite-Datenbank (``registry.db``, HKA-74) oder der Manifest-Ordner.

    Mit ``registry.probe`` setzt der Prober den Status, die Registry behält ihn dann beim Neuladen.

    :param cfg: Konfiguration
    :return: Noch nicht geladene Registry
    :rtype: Registry
    """
    validator = ManifestValidator(cfg.schema_path, cfg.role_vocabulary, cfg.adapter_scopes)
    if cfg.registry.db is not None:
        source: RegistrySource = SqliteSource(cfg.registry.db, validator, probe=cfg.registry.probe)
    else:
        source = ManifestDirectorySource(cfg.manifests_dir, validator, cfg.state_file, probe=cfg.registry.probe)
    return Registry(source, keep_status=cfg.registry.probe)
