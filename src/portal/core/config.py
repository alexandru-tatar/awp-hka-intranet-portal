"""Konfiguration des Portals (Teilmenge von gateway.yml, 02 §2).

Unbekannte Schlüssel sind ein Fehler, wie beim Manifest-Schema.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from pathlib import Path
from typing import Final, Mapping
from urllib.parse import urlsplit

import yaml

from .app_links import AppLinks


class ConfigError(Exception):
    """Die Konfigurationsdatei ist ungültig oder unvollständig."""
    pass


@dataclass(frozen=True)
class LoggingConfig:
    """Einstellungen des Loggings (Abschnitt ``logging``).

    :ivar console_level: Mindestlevel der Konsole (``TRACE`` bis ``CRITICAL``)
    :ivar color: Farben in der Konsole: ``auto`` (nur auf einem Terminal), ``always`` oder ``never``
    :ivar file: Pfad der Logdatei; ohne Wert wird nur auf die Konsole geschrieben
    :ivar file_level: Mindestlevel der Logdatei
    :ivar rotation: Wann eine neue Logdatei beginnt, z. B. ``10 MB``
    :ivar retention: Anzahl aufbewahrter, rotierter Logdateien
    :ivar levels: Mindestlevel je Logger (Modulname und alles darunter), überschreibt die Mindestlevel oben
    """

    console_level: str = "INFO"
    color: str = "auto"
    file: Path | None = None
    file_level: str = "INFO"
    rotation: str = "10 MB"
    retention: int = 3
    levels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AppsConfig:
    """Weiterleitung an die App-Container (Abschnitt ``apps``).

    :ivar upstream: Adresse eines App-Containers mit ``{slug}`` als Platzhalter, z. B. ``http://app-{slug}:8080``
    :ivar connect_timeout_seconds: Zeitlimit für den Verbindungsaufbau
    :ivar read_timeout_seconds: Zeitlimit für die Antwort der App
    :ivar max_body_bytes: Größte erlaubte Anfrage an eine App
    """
    upstream: str
    connect_timeout_seconds: float = 2.0
    read_timeout_seconds: float = 30.0
    max_body_bytes: int = 10 * 1024 * 1024

    def upstream_for(self, slug: str) -> str:
        """Adresse des Containers einer App.

        :param slug: Slug der App
        :return: Basisadresse ohne abschließenden Slash
        :rtype: str
        """
        return self.upstream.replace("{slug}", slug).rstrip("/")


@dataclass(frozen=True)
class RegistryConfig:
    """Einstellungen der Registry (Abschnitt ``registry``).

    :ivar refresh_seconds: Abstand, in dem das Portal den Manifest-Ordner auf Änderungen prüft
    :ivar probe: ``True``, wenn das Portal ``/healthz`` jeder App prüft und den Status selbst setzt
    :ivar owners_file: JSON-Datei ``{slug: owner}``, die nur der Befehl ``python -m portal.registry`` schreibt
    :ivar status_file: JSON-Datei, in die der Prober den Status schreibt und die ``list`` liest (HKA-56)
    :ivar admin_write: ``True``, wenn die Verwaltungsseite Apps entfernen, Rollen ändern und Grants schreiben darf.
        Braucht ``owners_file`` und beschreibbare Ordner für Manifeste und Grants; sonst zeigt die Seite nur an.
    :ivar history_db: SQLite-Datei mit dem Verlauf der Prüfungen für den Monitor (HKA-85); braucht ``probe``
    :ivar history_days: Wie viele Tage der Verlauf aufbewahrt wird
    :ivar db: SQLite-Datei der Registry (HKA-74). Gesetzt: Apps, Besitzer und Stilllegungen kommen aus der Datenbank,
        ``owners_file`` dient nur noch als Quelle für ``migrate``. Nicht gesetzt: Manifest-Ordner wie bisher (Entwicklung)
    :ivar audit_db: SQLite-Datei mit dem Änderungsprotokoll der Verwaltungsseite (HKA-141), ``None`` ohne Protokoll
    :ivar extra_roles: ``True``, wenn das Anmeldesystem ``grants_file`` liest. Erst dann wirken weitere Rollen je Person,
        und die Verwaltungsseite bietet sie an
    """
    refresh_seconds: float = 5.0
    probe: bool = False
    owners_file: Path | None = None
    status_file: Path | None = None
    admin_write: bool = False
    history_db: Path | None = None
    history_days: int = 30
    db: Path | None = None
    audit_db: Path | None = None
    extra_roles: bool = False


@dataclass(frozen=True)
class BackupConfig:
    """Datensicherung der App-Volumes im Monitor (Abschnitt ``backup``, HKA-85).

    :ivar dir: Gemeinsamer Ordner mit ``status.json`` (schreibt ``hka-app-backup``) und ``requests/`` (schreibt das
        Portal); ``None`` blendet die Sicherung im Monitor aus
    :ivar stale_hours: Ab diesem Alter gilt die letzte Sicherung einer App als veraltet
    """
    dir: Path | None = None
    stale_hours: int = 26

    @property
    def status_file(self) -> Path | None:
        """Statusdatei der Sicherung.

        :return: ``<dir>/status.json`` oder ``None``
        :rtype: Path | None
        """
        return self.dir / "status.json" if self.dir else None

    @property
    def requests_dir(self) -> Path | None:
        """Ordner für Anforderungen aus dem Portal.

        :return: ``<dir>/requests`` oder ``None``
        :rtype: Path | None
        """
        return self.dir / "requests" if self.dir else None


#: Wert von ``docs.read_roles`` für „alle angemeldeten Personen“ (in der YAML-Datei ``read_roles: all``).
DOCS_ALL = "*"
#: Rollen, die die Dokumentation ohne Abschnitt ``docs`` bearbeiten dürfen.
DOCS_EDIT_ROLES = ("maintainer",)


@dataclass(frozen=True)
class DocsConfig:
    """Dokumentation unter ``/_portal/docs`` (Abschnitt ``docs``).

    :ivar dir: Speicherordner für Seiten, Versionen und hochgeladene Dateien; ohne Wert nur lesend aus dem
        Ausgangsstand (``portal/docs/seed.html``)
    :ivar read_roles: Rollen, die die Dokumentation lesen dürfen; ``("*",)`` (YAML ``all``) für alle Angemeldeten
    :ivar edit_roles: Rollen, die Seiten anlegen, bearbeiten, wiederherstellen und löschen dürfen; dazu kommen
        Personen, die die Verwaltungsseite als Maintainer freigibt
    :ivar max_upload_bytes: Größte erlaubte Datei beim Hochladen
    """
    dir: Path | None = None
    read_roles: tuple[str, ...] = (DOCS_ALL,)
    edit_roles: tuple[str, ...] = DOCS_EDIT_ROLES
    max_upload_bytes: int = 10 * 1024 * 1024


@dataclass(frozen=True)
class AppCreationConfig:
    """Neue Apps im lokalen GitLab anlegen (Abschnitt ``app_creation``, HKA-177, vorher GitHub in HKA-82).

    :ivar gitlab_url: Adresse des GitLab, zum Beispiel ``https://iwi-hean-06.hs-karlsruhe.de``
    :ivar token_file: Datei mit dem Access Token des Dienstkontos (Scope ``api``); das Token bleibt auf dem Server
    :ivar namespace: Gruppe der obersten Ebene, in der die App-Projekte entstehen (ohne ``/``)
    :ivar templates: Projektpfad des Golden Master je Sprache (``python``, ``js``), zum Beispiel ``vorlagen/awp-hka-gold-js``
    :ivar ca_file: Zertifikat, dem der Client beim GitLab vertraut (selbst signiert); ohne Wert die Systemzertifikate
    :ivar visibility: Sichtbarkeit neuer Projekte: ``private`` oder ``internal``
    :ivar topic: Topic, das jedes App-Projekt bekommt
    :ivar creator_roles: Rollen, die Apps anlegen dürfen
    :ivar reviewer_roles: Rollen, die offene Reviews der App-Projekte sehen (Startseite, Menü, ``/_portal/reviews``)
    :ivar audit_file: JSON-Lines-Datei, in die jede Anlage geschrieben wird; ohne Wert nur ins Log
    :ivar wait_seconds: Sekunden zwischen den Abfragen, ob der Fork fertig ist
    :ivar wait_tries: Höchstzahl dieser Abfragen
    """
    gitlab_url: str
    token_file: Path
    namespace: str
    templates: Mapping[str, str]
    ca_file: Path | None = None
    visibility: str = "private"
    topic: str = "hka-app"
    creator_roles: tuple[str, ...] = ("app-creator", "platform-admin")
    reviewer_roles: tuple[str, ...] = ("platform-admin",)
    audit_file: Path | None = None
    wait_seconds: float = 2.0
    wait_tries: int = 30


#: Domain der App-Hosts (P16), gleiche Regel wie ``GW_APP_DOMAIN`` im Gateway: Kleinbuchstaben, ohne Schema und Port.
APP_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True)
class GatewayConfig:
    """Anbindung an das Security-Gateway.

    :ivar app_domain: P16: gleicher Wert wie ``GW_APP_DOMAIN``; leer = Apps unter ``/apps/<slug>/`` (wie bisher)
    """

    issuer: str
    jwks_url: str
    public_url: str
    audience: str = "hka-portal-ui"
    app_domain: str = ""


@dataclass(frozen=True)
class Config:
    """Geprüfte Konfiguration des Portals.

    :ivar env: ``dev`` oder ``prod``
    :ivar kontakt: Kontaktangabe für Fehlerseiten
    :ivar manifests_dir: Ordner mit den App-Manifesten
    :ivar schema_path: JSON-Schema der Manifeste
    :ivar kit_dist: Ordner mit dem gebauten Design-Kit
    :ivar role_vocabulary: Rollen, die Manifeste verwenden dürfen
    :ivar adapter_scopes: Adapter-Scopes, die Manifeste verwenden dürfen
    :ivar state_file: Status je App (Platzhalter für den Prober)
    :ivar dev_users_file: Testpersonen (nur ``auth_mode: dev``)
    :ivar session_cookie: Name des Session-Cookies
    :ivar cookie_secure: Cookies nur über HTTPS senden
    :ivar auth_mode: ``dev`` (Testpersonen, Sessions im Speicher) oder ``gateway`` (Identität vom separaten Security-Gateway)
    :ivar logging: Einstellungen des Loggings
    :ivar grants_file: Zusätzliche Rollen je Subject
    :ivar apps: Adressen der App-Container für den Prober, ``None`` ohne Abschnitt
    :ivar registry: Nachladen der Manifeste, Prober und Besitzerdatei
    :ivar language_switch: Umschalter Deutsch/Englisch im Kopf auch im Gateway-Modus zeigen (braucht ``/sprache/<code>`` im Gateway)
    :ivar kontakt_en: Kontaktangabe für Fehlerseiten auf Englisch; leer heißt: ``kontakt`` gilt in beiden Sprachen
    :ivar docs: Dokumentation: Speicherordner und Rollen
    :ivar backup: Datensicherung der App-Volumes im Monitor
    :ivar app_creation: Neue Apps im lokalen GitLab anlegen, ``None`` ohne Abschnitt (Funktion aus)
    """
    env: str
    kontakt: str
    manifests_dir: Path
    schema_path: Path
    kit_dist: Path
    role_vocabulary: tuple[str, ...]
    adapter_scopes: tuple[str, ...]
    state_file: Path | None = None
    dev_users_file: Path | None = None
    session_cookie: str = "portal_sid"
    cookie_secure: bool = False
    auth_mode: str = "dev"
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    grants_file: Path | None = None
    apps: AppsConfig | None = None
    registry: RegistryConfig = field(default_factory=RegistryConfig)
    gateway: GatewayConfig | None = None
    docs: DocsConfig = field(default_factory=DocsConfig)
    language_switch: bool = False
    kontakt_en: str = ""
    backup: BackupConfig = field(default_factory=BackupConfig)
    app_creation: AppCreationConfig | None = None

    @property
    def show_language_switch(self) -> bool:
        """Ob der Umschalter Deutsch/Englisch im Kopf erscheint.

        :return: ``True`` bei ``auth_mode: dev`` (das Portal setzt das Cookie selbst) oder mit ``language_switch: true``
        :rtype: bool
        """
        return self.auth_mode == "dev" or self.language_switch

    @property
    def app_links(self) -> AppLinks:
        """Links auf Apps und Portal (P16): mit ``gateway.app_domain`` absolut auf ``<slug>.<app-domain>``.

        :return: Links; ohne Gateway oder ohne App-Domain relativ wie bisher
        :rtype: AppLinks
        """
        if self.gateway is None:
            return AppLinks()
        return AppLinks(self.gateway.public_url.rstrip("/"), self.gateway.app_domain)

    @property
    def dev(self) -> bool:
        """Ob die Umgebung ``dev`` ist.

        :return: ``True`` bei ``env: dev``
        :rtype: bool
        """
        return self.env == "dev"


_KEYS = {
    "env", "kontakt", "manifests_dir", "schema_path", "kit_dist", "role_vocabulary",
    "adapter_scopes", "state_file", "dev_users_file", "session_cookie",
    "cookie_secure", "auth_mode", "logging", "grants_file",
    "apps", "registry", "gateway", "docs", "language_switch", "kontakt_en", "backup", "app_creation",
}
_DOCS_KEYS = {"dir", "read_roles", "edit_roles", "max_upload_mb"}
_REGISTRY_KEYS = {"refresh_seconds", "probe", "owners_file", "status_file", "admin_write", "history_db", "history_days",
                  "audit_db", "db", "extra_roles"}
_BACKUP_KEYS = {"dir", "stale_hours"}
_APP_CREATION_KEYS = {
    "gitlab_url", "token_file", "namespace", "templates", "ca_file", "visibility", "topic", "creator_roles",
    "reviewer_roles",
    "audit_file", "wait_seconds", "wait_tries",
}
_GITLAB_NAME_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_GITLAB_PROJECT_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)+$")
_APPS_KEYS = {"upstream", "connect_timeout_seconds", "read_timeout_seconds", "max_body_bytes"}


def load_config(path: Path) -> Config:
    """Konfiguration aus einer YAML-Datei laden und prüfen.

    Relative Pfade gelten relativ zur Datei. ``auth_mode: dev`` ist nur mit ``env: dev`` erlaubt und
    braucht eine existierende ``dev_users_file``; ``auth_mode: gateway`` braucht den Abschnitt ``gateway``.

    :param path: Pfad zur YAML-Datei
    :return: Die geprüfte Konfiguration
    :rtype: Config
    :raises ConfigError: Bei unbekannten oder fehlenden Schlüsseln, ungültigen Werten oder fehlenden Dateien
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    unknown = set(raw) - _KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown key(s) {', '.join(sorted(unknown))}")
    base = path.parent

    def p(key: str) -> Path | None:
        return (base / raw[key]).resolve() if raw.get(key) else None

    env = raw.get("env", "prod")
    if env not in ("dev", "prod"):
        raise ConfigError(f"{path}: env must be dev or prod")
    auth_mode = raw.get("auth_mode", "dev")
    if auth_mode not in ("dev", "gateway"):
        raise ConfigError(f"{path}: auth_mode must be dev or gateway")
    for key in ("kontakt", "manifests_dir", "schema_path", "kit_dist", "role_vocabulary"):
        if not raw.get(key):
            raise ConfigError(f"{path}: missing key {key}")

    cfg = Config(
        env=env,
        kontakt=raw["kontakt"],
        manifests_dir=p("manifests_dir"),
        schema_path=p("schema_path"),
        kit_dist=p("kit_dist"),
        role_vocabulary=tuple(raw["role_vocabulary"]),
        adapter_scopes=tuple(raw.get("adapter_scopes") or ()),
        state_file=p("state_file"),
        dev_users_file=p("dev_users_file"),
        session_cookie=raw.get("session_cookie", "portal_sid"),
        cookie_secure=bool(raw.get("cookie_secure", False)),
        auth_mode=auth_mode,
        logging=_load_logging(path, base, raw.get("logging"), env),
        grants_file=p("grants_file"),
        apps=_load_apps(path, raw.get("apps")),
        registry=_load_registry(path, base, raw.get("registry")),
        gateway=GatewayConfig(**raw["gateway"]) if raw.get("gateway") else None,
        docs=_load_docs(path, base, raw.get("docs"), tuple(raw["role_vocabulary"])),
        language_switch=_load_flag(path, raw, "language_switch"),
        kontakt_en=str(raw.get("kontakt_en") or ""),
        backup=_load_backup(path, base, raw.get("backup")),
        app_creation=_load_app_creation(path, base, raw.get("app_creation"), tuple(raw.get("role_vocabulary") or ())),
    )
    if cfg.registry.history_db is not None and not cfg.registry.probe:
        raise ConfigError(f"{path}: registry history_db needs probe: true")
    if cfg.registry.probe:
        if cfg.apps is None:
            raise ConfigError(f"{path}: registry probe needs an apps section")
        if cfg.state_file is not None:
            raise ConfigError(f"{path}: registry probe sets the status itself, remove state_file")
    for key in ("manifests_dir", "schema_path", "kit_dist"):
        if not getattr(cfg, key).exists():
            raise ConfigError(f"{path}: {key} does not exist: {getattr(cfg, key)}")
    if cfg.auth_mode == "dev":
        if not cfg.dev:
            raise ConfigError(f"{path}: auth_mode dev is only allowed with env dev")
        if not (cfg.dev_users_file and cfg.dev_users_file.exists()):
            raise ConfigError(f"{path}: auth_mode dev needs an existing dev_users_file")
    elif cfg.auth_mode == "gateway":
        if cfg.gateway is None:
            raise ConfigError("auth_mode gateway requires gateway settings")
        for value in (cfg.gateway.issuer, cfg.gateway.jwks_url, cfg.gateway.public_url):
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise ConfigError("Invalid gateway URL")
        if cfg.gateway.audience in ("portal", "adapters") or not cfg.gateway.audience:
            raise ConfigError("Dedicated portal audience required")
    domain = cfg.gateway.app_domain if cfg.gateway is not None else ""
    if domain:
        if len(domain) > 253 or not APP_DOMAIN.fullmatch(domain):
            raise ConfigError("gateway app_domain must be a lower-case host name without scheme, port or path")
        if (urlsplit(cfg.gateway.public_url).hostname or "").endswith("." + domain):
            raise ConfigError("gateway public_url must not lie under app_domain (apps need their own origins)")
    if cfg.app_creation is not None and cfg.registry.owners_file is None and cfg.registry.db is None:
        raise ConfigError(f"{path}: app_creation needs registry db or owners_file (the slug is reserved there)")
    if cfg.grants_file and not cfg.grants_file.exists():
        # Mit admin_write legt die Verwaltungsseite die Datei bei der ersten Änderung an; dann genügt der Ordner.
        if not (cfg.registry.admin_write and cfg.grants_file.parent.is_dir()):
            raise ConfigError(f"{path}: grants_file does not exist: {cfg.grants_file}")
    return cfg


def _load_flag(path: Path, raw: dict, key: str) -> bool:
    """Einen Schalter lesen: nur ``true``/``false`` (YAML-Boolean), ohne Angabe ``False``.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param raw: Rohwerte der Datei
    :param key: Name des Schalters
    :return: Wert des Schalters
    :raises ConfigError: Falls der Wert kein Boolean ist (etwa ``"false"`` in Anführungszeichen)
    """
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise ConfigError(f"{path}: {key} must be true or false")
    return value


_LOG_LEVELS = ("TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL")
_LOGGING_KEYS = {"console_level", "color", "file", "file_level", "rotation", "retention", "levels"}


def _load_logging(path: Path, base: Path, raw: dict | None, env: str) -> LoggingConfig:
    """Den Abschnitt ``logging`` lesen und prüfen.

    Ohne Angabe ist die Konsole in dev auf ``DEBUG`` und in prod auf ``INFO`` gestellt.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param base: Ordner der Konfigurationsdatei, Basis für einen relativen ``file``
    :param raw: Rohwerte des Abschnitts, ``None`` ohne Abschnitt
    :param env: ``dev`` oder ``prod``
    :return: Die Logging-Einstellungen
    :rtype: LoggingConfig
    :raises ConfigError: Bei unbekannten Schlüsseln oder unbekannten Leveln
    """
    raw = raw or {}
    unknown = set(raw) - _LOGGING_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown logging key(s) {', '.join(sorted(unknown))}")
    default_level = "DEBUG" if env == "dev" else "INFO"
    levels = {str(k): str(v).upper() for k, v in (raw.get("levels") or {}).items()}
    console = str(raw.get("console_level", default_level)).upper()
    file_level = str(raw.get("file_level", default_level)).upper()
    color = str(raw.get("color", "auto")).lower()
    if color not in ("auto", "always", "never"):
        raise ConfigError(f"{path}: logging color must be auto, always or never")
    for level in (console, file_level, *levels.values()):
        if level not in _LOG_LEVELS:
            raise ConfigError(f"{path}: unknown log level '{level}'")
    return LoggingConfig(
        console_level=console,
        color=color,
        file=(base / raw["file"]).resolve() if raw.get("file") else None,
        file_level=file_level,
        rotation=str(raw.get("rotation", "10 MB")),
        retention=int(raw.get("retention", 3)),
        levels=levels,
    )


def _load_apps(path: Path, raw: dict | None) -> AppsConfig | None:
    """Den Abschnitt ``apps`` lesen und prüfen.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param raw: Rohwerte des Abschnitts, ``None`` ohne Abschnitt
    :return: Die Einstellungen oder ``None``
    :rtype: AppsConfig | None
    :raises ConfigError: Bei unbekannten Schlüsseln, fehlendem ``upstream`` oder ungültigen Grenzen
    """
    if raw is None:
        return None
    unknown = set(raw) - _APPS_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown apps key(s) {', '.join(sorted(unknown))}")
    upstream = str(raw.get("upstream") or "")
    if not upstream.startswith(("http://", "https://")):
        raise ConfigError(f"{path}: apps upstream must start with http:// or https://")
    cfg = AppsConfig(
        upstream=upstream,
        connect_timeout_seconds=float(raw.get("connect_timeout_seconds", 2)),
        read_timeout_seconds=float(raw.get("read_timeout_seconds", 30)),
        max_body_bytes=int(raw.get("max_body_bytes", 10 * 1024 * 1024)),
    )
    if min(cfg.connect_timeout_seconds, cfg.read_timeout_seconds, cfg.max_body_bytes) <= 0:
        raise ConfigError(f"{path}: apps timeouts and max_body_bytes must be positive")
    return cfg


def _load_app_creation(path: Path, base: Path, raw: dict | None, role_vocabulary: tuple[str, ...]) -> AppCreationConfig | None:
    """Den Abschnitt ``app_creation`` lesen und prüfen.

    Das Token wird hier nur als Pfad geprüft, nie gelesen oder ausgegeben.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param base: Ordner der Konfigurationsdatei, Basis für relative Pfade
    :param raw: Rohwerte des Abschnitts, ``None`` ohne Abschnitt
    :param role_vocabulary: Erlaubte Rollen, ``creator_roles`` und ``reviewer_roles`` müssen darin liegen
    :return: Die Einstellungen oder ``None``
    :rtype: AppCreationConfig | None
    :raises ConfigError: Bei unbekannten oder fehlenden Schlüsseln, ungültigen Werten oder fehlender Token-Datei
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: app_creation must be a mapping")
    unknown = set(raw) - _APP_CREATION_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown app_creation key(s) {', '.join(sorted(unknown))}")
    for key in ("gitlab_url", "token_file", "namespace", "templates"):
        if not raw.get(key):
            raise ConfigError(f"{path}: app_creation missing key {key}")
    url = str(raw["gitlab_url"]).rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"{path}: app_creation gitlab_url must start with http:// or https://")
    namespace = str(raw["namespace"])
    if _GITLAB_NAME_RE.fullmatch(namespace) is None:
        raise ConfigError(f"{path}: app_creation namespace must be a top-level group path without /")
    templates = raw["templates"]
    if not isinstance(templates, dict) or set(templates) != {"python", "js"} or not all(
            isinstance(v, str) and _GITLAB_PROJECT_RE.fullmatch(v) for v in templates.values()):
        raise ConfigError(f"{path}: app_creation templates needs python and js, each a project path like group/name")
    visibility = str(raw.get("visibility", "private"))
    if visibility not in ("private", "internal"):
        raise ConfigError(f"{path}: app_creation visibility must be private or internal")
    roles = tuple(raw.get("creator_roles", ("app-creator", "platform-admin")))
    unknown_roles = [role for role in roles if role not in role_vocabulary]
    if unknown_roles:
        raise ConfigError(f"{path}: app_creation creator_roles not in role_vocabulary: {', '.join(unknown_roles)}")
    reviewer_roles = raw.get("reviewer_roles", ["platform-admin"])
    if not isinstance(reviewer_roles, list) or any(role not in role_vocabulary for role in reviewer_roles):
        raise ConfigError(f"{path}: app_creation reviewer_roles must be a list of roles from role_vocabulary")
    token_file = (base / raw["token_file"]).resolve()
    if not token_file.is_file():
        raise ConfigError(f"{path}: app_creation token_file does not exist: {token_file}")
    ca_file = (base / raw["ca_file"]).resolve() if raw.get("ca_file") else None
    if ca_file is not None and not ca_file.is_file():
        raise ConfigError(f"{path}: app_creation ca_file does not exist: {ca_file}")
    cfg = AppCreationConfig(
        gitlab_url=url,
        token_file=token_file,
        namespace=namespace,
        templates=dict(templates),
        ca_file=ca_file,
        visibility=visibility,
        topic=str(raw.get("topic", "hka-app")),
        creator_roles=roles,
        reviewer_roles=tuple(reviewer_roles),
        audit_file=(base / raw["audit_file"]).resolve() if raw.get("audit_file") else None,
        wait_seconds=float(raw.get("wait_seconds", 2)),
        wait_tries=int(raw.get("wait_tries", 30)),
    )
    if cfg.wait_seconds < 0 or cfg.wait_tries < 1:
        raise ConfigError(f"{path}: app_creation wait_seconds must not be negative and wait_tries must be at least 1")
    return cfg


def _load_registry(path: Path, base: Path, raw: dict | None) -> RegistryConfig:
    """Den Abschnitt ``registry`` lesen und prüfen.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param base: Ordner der Konfigurationsdatei, Basis für relative ``owners_file`` und ``status_file``
    :param raw: Rohwerte des Abschnitts, ``None`` ohne Abschnitt
    :return: Die Einstellungen, ohne Abschnitt die Voreinstellung
    :rtype: RegistryConfig
    :raises ConfigError: Bei unbekannten Schlüsseln, falschen Typen oder einem Abstand unter einer Sekunde
    """
    if raw is None:
        return RegistryConfig()
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: registry must be a mapping")
    unknown = set(raw) - _REGISTRY_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown registry key(s) {', '.join(sorted(unknown))}")
    if not isinstance(raw.get("probe", False), bool):
        raise ConfigError(f"{path}: registry probe must be true or false")
    for key in ("admin_write", "extra_roles"):
        if not isinstance(raw.get(key, False), bool):
            raise ConfigError(f"{path}: registry {key} must be true or false")
    if raw.get("admin_write") and not (raw.get("owners_file") or raw.get("db")):
        raise ConfigError(f"{path}: registry admin_write needs owners_file or db")
    refresh = float(raw.get("refresh_seconds", 5))
    if refresh < 1:
        raise ConfigError(f"{path}: registry refresh_seconds must be at least 1")
    history_days = raw.get("history_days", 30)
    if not isinstance(history_days, int) or isinstance(history_days, bool) or not 1 <= history_days <= 366:
        raise ConfigError(f"{path}: registry history_days must be a whole number from 1 to 366")
    return RegistryConfig(
        refresh_seconds=refresh,
        probe=raw.get("probe", False),
        owners_file=(base / raw["owners_file"]).resolve() if raw.get("owners_file") else None,
        status_file=(base / raw["status_file"]).resolve() if raw.get("status_file") else None,
        admin_write=bool(raw.get("admin_write", False)),
        extra_roles=bool(raw.get("extra_roles", False)),
        history_db=(base / raw["history_db"]).resolve() if raw.get("history_db") else None,
        history_days=history_days,
        db=(base / raw["db"]).resolve() if raw.get("db") else None,
        audit_db=(base / raw["audit_db"]).resolve() if raw.get("audit_db") else None,
    )


def _load_backup(path: Path, base: Path, raw: dict | None) -> BackupConfig:
    """Den Abschnitt ``backup`` lesen und prüfen.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param base: Ordner der Konfigurationsdatei, Basis für einen relativen ``dir``
    :param raw: Rohwerte des Abschnitts, ``None`` ohne Abschnitt
    :return: Die Einstellungen, ohne Abschnitt ausgeschaltet
    :rtype: BackupConfig
    :raises ConfigError: Bei unbekannten Schlüsseln oder falschen Werten
    """
    if raw is None:
        return BackupConfig()
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: backup must be a mapping")
    unknown = set(raw) - _BACKUP_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown backup key(s) {', '.join(sorted(unknown))}")
    stale = raw.get("stale_hours", 26)
    if not isinstance(stale, int) or isinstance(stale, bool) or stale < 1:
        raise ConfigError(f"{path}: backup stale_hours must be a whole number of at least 1")
    return BackupConfig(dir=(base / raw["dir"]).resolve() if raw.get("dir") else None, stale_hours=stale)


def _load_docs(path: Path, base: Path, raw: dict | None, vocabulary: tuple[str, ...]) -> DocsConfig:
    """Den Abschnitt ``docs`` lesen und prüfen.

    :param path: Pfad der Konfigurationsdatei, für Fehlermeldungen
    :param base: Ordner der Konfigurationsdatei, Basis für einen relativen ``dir``
    :param raw: Rohwerte des Abschnitts, ``None`` ohne Abschnitt
    :param vocabulary: Erlaubte Rollen (``role_vocabulary``)
    :return: Die Einstellungen, ohne Abschnitt die Voreinstellung (nur lesend)
    :rtype: DocsConfig
    :raises ConfigError: Bei unbekannten Schlüsseln, Rollen außerhalb von ``role_vocabulary`` oder ungültiger Größe
    """
    if raw is None:
        return DocsConfig()
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: docs must be a mapping")
    unknown = set(raw) - _DOCS_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown docs key(s) {', '.join(sorted(unknown))}")
    roles = {}
    for key, default in (("read_roles", "all"), ("edit_roles", list(DOCS_EDIT_ROLES))):
        value = raw.get(key, default)
        if key == "read_roles" and value == "all":
            roles[key] = (DOCS_ALL,)
            continue
        if not isinstance(value, list) or not value or not all(isinstance(r, str) for r in value):
            raise ConfigError(f"{path}: docs {key} must be a non-empty list of roles")
        outside = set(value) - set(vocabulary)
        if outside:
            raise ConfigError(f"{path}: docs {key} not in role_vocabulary: {', '.join(sorted(outside))}")
        roles[key] = tuple(value)
    size = float(raw.get("max_upload_mb", 10))
    if not 0 < size <= 100:
        raise ConfigError(f"{path}: docs max_upload_mb must be between 0 and 100")
    return DocsConfig(
        dir=(base / raw["dir"]).resolve() if raw.get("dir") else None,
        read_roles=roles["read_roles"],
        edit_roles=tuple(dict.fromkeys(roles["edit_roles"])),
        max_upload_bytes=int(size * 1024 * 1024),
    )
