"""AppCreationService: eine App im lokalen GitLab anlegen (HKA-177, vorher GitHub in HKA-82).

Alle Prüfungen laufen vor dem ersten Schreiben. Danach: Name reservieren, den Golden Master in die Gruppe der Apps forken,
auf den Fork warten, Slug im Manifest setzen, Zweig ``develop``, Topic und Ziel der Merge Requests (eigenes Projekt), Person
als Developer aufnehmen, zuletzt ``main`` schützen (danach pusht niemand mehr direkt auf ``main``). Scheitert ein Schritt nach dem
Anlegen, wird nichts gelöscht.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Callable, Final, Mapping
from urllib.parse import quote

from loguru import logger

from ..core.config import AppCreationConfig
from ..gitlab import GitLabClient, GitLabError
from ..registry import RESERVED_SLUGS
from ..registry.created_apps import CreatedApp, CreatedApps
from ..registry.db import DbRegistrar
from ..registry.registration import SLUG_RE, Registrar, RegistryError, Rejected
from .creation_log import CreationLog
from .exceptions import AppCreationFailedError, InvalidAppRequestError, NotAllowedError, SlugTakenError
from .session_dto import SessionDTO

PLACEHOLDER_SLUGS: Final = frozenset({"meine-app", "andere-app"})  # Platzhalter der Golden Master
LOGIN_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")  # Benutzername in GitLab (HKA-Name beim LDAP-Login)
# Link der Erweiterung „Dev Containers“: klont in ein Docker-Volume und startet den Dev Container gleich mit (HKA-129).
VSCODE_LINK: Final = "vscode://ms-vscode-remote.remote-containers/cloneInVolume?url="
_SLUG_VALUE_RE: Final = re.compile(r'("slug"\s*:\s*")[^"]*(")')


@dataclass(frozen=True, slots=True)
class CreateAppRequest:
    """Eingabe zum Anlegen einer App.

    :ivar slug: Kurzname der App
    :ivar language: ``python`` oder ``js``
    :ivar gitlab_login: Benutzername der Person in GitLab; sie wird als Developer aufgenommen
    """
    slug: str
    language: str
    gitlab_login: str


@dataclass(frozen=True, slots=True)
class CreatedAppDTO:
    """Eine angelegte App.

    :ivar slug: Kurzname
    :ivar repo: ``gruppe/name``
    :ivar url: Adresse des Projekts
    :ivar template: Projekt des Golden Master
    :ivar clone_url: SSH-Adresse zum Klonen, leer, falls GitLab keine nennt
    """
    slug: str
    repo: str
    url: str
    template: str
    clone_url: str = ""

    @property
    def vscode_url(self) -> str:
        """Link, der das Projekt in VS Code im Dev Container öffnet.

        :return: Der Link, leer ohne ``clone_url``
        :rtype: str
        """
        return VSCODE_LINK + quote(self.clone_url, safe="") if self.clone_url else ""


def grantable_creator_role(creator_roles: tuple[str, ...]) -> str | None:
    """Die Rolle, die auf der Verwaltungsseite für „Apps anlegen“ vergeben wird.

    ``platform-admin`` zählt nicht: Als zusätzliche Rolle darf sie im Portal nichts freischalten.

    :param creator_roles: Rollen, die Apps anlegen dürfen
    :return: Die erste passende Rolle, ``None`` falls es keine gibt
    :rtype: str | None
    """
    return next((role for role in creator_roles if role != "platform-admin"), None)


class AppCreationService:
    """Legt App-Projekte an. Prüft die Rolle, die Eingabe und den Namen vor jedem Schreiben."""

    def __init__(self, cfg: AppCreationConfig, gitlab: GitLabClient, registrar: Registrar | DbRegistrar,
                 audit: CreationLog, *, grants: Mapping[str, frozenset[str]] | None = None,
                 created_apps: CreatedApps | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        """Konstruktor.

        :param cfg: Einstellungen des Abschnitts ``app_creation``
        :param gitlab: Client der GitLab-API
        :param registrar: Reserviert den Namen in der Registry
        :param audit: Protokoll der Anlagen
        :param grants: Zusätzliche Rollen je Subject, ``None`` ohne ``grants_file``
        :param created_apps: Merkt sich je App, wer sie angelegt hat (Meine Apps), ``None`` ohne ``registry.db``
        :param sleep: Wartefunktion, für Tests
        """
        self._cfg = cfg
        self._gitlab = gitlab
        self._registrar = registrar
        self._audit = audit
        self._grants = grants if grants is not None else {}
        self._created_apps = created_apps
        self._sleep = sleep

    def may_create(self, session: SessionDTO) -> bool:
        """Ob die Person Apps anlegen darf: Rolle aus der Anmeldung oder Freigabe auf der Verwaltungsseite.

        Die Freigabe liest das Portal bei jeder Anfrage selbst. Sie gilt damit sofort, auch wenn das Anmeldesystem die
        zusätzlichen Rollen nicht kennt.

        :param session: Session der Person
        :return: ``True``, falls sie Apps anlegen darf
        :rtype: bool
        """
        if session.roles & set(self._cfg.creator_roles):
            return True
        return grantable_creator_role(self._cfg.creator_roles) in self._grants.get(session.sub, ())

    def check_allowed(self, session: SessionDTO) -> None:
        """Die Rolle prüfen und einen Verstoß festhalten.

        :param session: Session der Person
        :raises NotAllowedError: Falls keine Rolle aus ``creator_roles`` vorliegt
        """
        if not self.may_create(session):
            self._audit_safely("app_creation_rejected", session.sub, reason="role")
            raise NotAllowedError

    def create(self, request: CreateAppRequest, session: SessionDTO) -> CreatedAppDTO:
        """Eine App anlegen.

        :param request: Eingabe
        :param session: Session der Person
        :return: Die angelegte App
        :rtype: CreatedAppDTO
        :raises NotAllowedError: Falls die Rolle fehlt (403)
        :raises InvalidAppRequestError: Bei ungültigem Slug, ungültiger Sprache, ungültigem oder unbekanntem GitLab-Namen (422)
        :raises SlugTakenError: Falls der Name oder das Projekt vergeben ist (409); es wurde nichts angelegt
        :raises AppCreationFailedError: Falls ein Schritt scheitert (502); ``created`` sagt, ob das Projekt existiert
        """
        self.check_allowed(session)
        actor, slug = session.sub, request.slug
        try:
            self._validate(request)
        except InvalidAppRequestError as exc:
            self._audit_safely("app_creation_rejected", actor, slug=slug[:40], reason=exc.key)
            raise
        template = self._cfg.templates[request.language]
        name = f"app-{slug}"
        repo = f"{self._cfg.namespace}/{name}"
        owner_ref = repo  # Besitzer der Reservierung: das Projekt, das entstehen soll

        # Teil A: nur lesen. Hier darf nichts entstehen.
        step = "pruefen"
        try:
            step = "vorlage"
            if self._gitlab.project(template) is None:
                raise AppCreationFailedError("vorlage")
            step = "konto"
            user_id = self._gitlab.active_user_id(request.gitlab_login)
            if user_id is None:
                self._audit_safely("app_creation_rejected", actor, slug=slug, reason="gitlab_login_unknown")
                raise InvalidAppRequestError("gitlab_login_unknown", "gitlab_login")
            step = "repository"
            if self._gitlab.project(repo) is not None:
                self._audit_safely("app_creation_rejected", actor, slug=slug, reason="repo_exists")
                raise SlugTakenError(slug)
        except GitLabError as exc:
            self._audit_safely("app_creation_failed", actor, slug=slug, step=exc.op)
            raise AppCreationFailedError(step) from None
        except AppCreationFailedError:
            self._audit_safely("app_creation_failed", actor, slug=slug, step=step)
            raise

        try:
            reserved = self._registrar.reserve(slug, owner_ref)
        except Rejected as exc:
            if exc.code != "PF-202":  # PF-204: eine andere Registrierung läuft gerade
                self._audit_safely("app_creation_failed", actor, slug=slug, step="reservieren")
                raise AppCreationFailedError("reservieren") from None
            self._audit_safely("app_creation_rejected", actor, slug=slug, reason="slug_taken")
            raise SlugTakenError(slug) from None
        except (RegistryError, ValueError):
            self._audit_safely("app_creation_failed", actor, slug=slug, step="reservieren")
            raise AppCreationFailedError("reservieren") from None

        try:
            self._audit.record("app_creation_started", actor, slug=slug, repo=repo, template=template)
        except OSError:
            self._release(slug, owner_ref, reserved)
            logger.error("audit_write_failed slug={}", slug)
            raise AppCreationFailedError("protokollieren") from None

        # Teil B: anlegen.
        created, url, clone_url = False, "", ""
        try:
            step = "anlegen"
            project = self._gitlab.fork(template, self._cfg.namespace, name,
                                        description=f"HKA-Portal-App {slug} (aus dem Golden Master)",
                                        visibility=self._cfg.visibility)
            created = True
            project_id = int(project["id"])
            url = str(project.get("web_url") or f"{self._cfg.gitlab_url}/{repo}")
            clone_url = str(project.get("ssh_url_to_repo") or "")
            step = "warten"
            topics = self._wait_for_fork(project_id)
            step = "slug"
            found = self._gitlab.file(project_id, "manifest.json")
            if found is None:
                raise _StepError("manifest.json fehlt")
            text, last_commit = found
            self._gitlab.put_file(project_id, "manifest.json", self._with_slug(text, slug), last_commit,
                                  f"Slug auf {slug} gesetzt (Portal)")
            step = "develop"
            self._gitlab.create_branch(project_id, "develop", "main")
            step = "einstellungen"
            self._gitlab.configure(project_id, topics, self._cfg.topic)
            step = "mitglied"
            self._gitlab.add_member(project_id, user_id)
            step = "schutz"
            self._gitlab.protect_main(project_id)
        except (GitLabError, _StepError) as exc:
            if not created:
                self._release(slug, owner_ref, reserved)
            else:
                self._remember(CreatedApp(slug=slug, repo=repo, creator=actor, gitlab_login=request.gitlab_login,
                                          template=template, url=url, clone_url=clone_url, failed_step=step))
            self._audit_safely("app_creation_failed", actor, slug=slug, repo=repo, template=template, step=step)
            logger.warning("app_creation_failed slug={} step={} cause={}", slug, step, exc)
            raise AppCreationFailedError(step, repo=repo if created else None, url=url if created else None,
                                         created=created) from None

        self._audit_safely("app_created", actor, slug=slug, repo=repo, template=template)
        self._remember(CreatedApp(slug=slug, repo=repo, creator=actor, gitlab_login=request.gitlab_login,
                                  template=template, url=url, clone_url=clone_url))
        return CreatedAppDTO(slug=slug, repo=repo, url=url, template=template, clone_url=clone_url)

    # ── Hilfen ─────────────────────────────────────────────────────────────────────────────────

    def _validate(self, request: CreateAppRequest) -> None:
        if request.language not in self._cfg.templates:
            raise InvalidAppRequestError("language", "language")
        slug = request.slug
        if SLUG_RE.fullmatch(slug) is None:
            raise InvalidAppRequestError("slug_form", "slug")
        if slug in RESERVED_SLUGS or slug in PLACEHOLDER_SLUGS:
            raise InvalidAppRequestError("slug_reserved", "slug")
        if LOGIN_RE.fullmatch(request.gitlab_login) is None:
            raise InvalidAppRequestError("gitlab_login", "gitlab_login")

    def _wait_for_fork(self, project_id: int) -> list[str]:
        """Warten, bis GitLab den Fork fertig kopiert hat.

        :param project_id: Nummer des neuen Projekts
        :return: Topics des Projekts
        :rtype: list[str]
        :raises _StepError: Falls der Fork scheitert oder nicht rechtzeitig fertig wird
        """
        for attempt in range(1, self._cfg.wait_tries + 1):
            project = self._gitlab.project(project_id) or {}
            status = project.get("import_status")
            if status in ("finished", "none", None) and project:
                topics = project.get("topics")
                return [t for t in topics if isinstance(t, str)] if isinstance(topics, list) else []
            if status == "failed":
                raise _StepError("Fork gescheitert")
            if attempt < self._cfg.wait_tries:
                self._sleep(self._cfg.wait_seconds)
        raise _StepError("Fork wird nicht fertig")

    @staticmethod
    def _with_slug(text: str, slug: str) -> str:
        new = _SLUG_VALUE_RE.sub(lambda m: m.group(1) + slug + m.group(2), text, count=1)
        try:
            ok = json.loads(new).get("slug") == slug
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            raise _StepError("Slug nicht ersetzbar")
        return new

    def _release(self, slug: str, owner: str, reserved: bool) -> None:
        if not reserved:
            return
        try:
            self._registrar.release(slug, owner)
        except (Rejected, RegistryError):
            logger.warning("reservation_release_failed slug={}", slug)

    def _remember(self, app: CreatedApp) -> None:
        """Die App für „Meine Apps“ merken. Scheitert das, ist die App trotzdem angelegt; es fehlt nur der Eintrag."""
        if self._created_apps is None:
            return
        try:
            self._created_apps.add(app)
        except sqlite3.Error as exc:
            logger.error("created_app_write_failed slug={} cause={}", app.slug, type(exc).__name__)

    def _audit_safely(self, action: str, actor: str, **details: str | None) -> None:
        try:
            self._audit.record(action, actor, **details)
        except OSError:
            logger.error("audit_write_failed action={}", action)


class _StepError(Exception):
    """Ein Schritt hat sein Ergebnis nicht geliefert (kein GitLab-Fehler). Nur für den Ablauf in ``create``."""
