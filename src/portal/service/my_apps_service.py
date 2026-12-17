"""MyAppsService: die im Portal angelegten Apps einer Person, mit Stand und Live-Vorschau.

Die Liste liest nur die Datenbank und die Registry und wartet nie auf GitLab. Die Seite einer App fragt GitLab beim Öffnen
(letzter Commit auf ``develop`` und ``main``, Merge Requests nach ``main``); fällt GitLab aus, zeigt sie den Rest.

Der Stand hat vier Schritte: angelegt, entwickelt (Commits auf ``develop``), Review (Merge Request nach ``main``) und im
Portal (Manifest registriert, Status vom Prober). Die Live-Vorschau zeigt ``make dev`` aus dem Dev Container der Person
(``http://localhost:8080``); sie läuft im Browser der Person, das Portal sieht sie nie.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Final
from urllib.parse import quote
from zoneinfo import ZoneInfo

from loguru import logger

from ..core.config import AppCreationConfig
from ..core.i18n import current_language
from ..gitlab import GitLabClient, GitLabError
from ..registry import Registry
from ..registry.created_apps import CreatedApp, CreatedApps
from .app_creation_service import VSCODE_LINK
from .exceptions import NotFoundError
from .session_dto import SessionDTO

BERLIN: Final = ZoneInfo("Europe/Berlin")
#: Adresse von ``make dev`` im Dev Container (Golden Master, ``forwardPorts``).
PREVIEW_URL: Final = "http://localhost:8080/"
#: So lange gilt der Stand aus GitLab für die Seite einer App, in Sekunden.
GITLAB_MAX_AGE: Final = 30
STEPS: Final = ("created", "code", "review", "live")


@dataclass(frozen=True, slots=True)
class StepDTO:
    """Ein Schritt im Stand der App.

    :ivar key: Einer aus ``STEPS``
    :ivar state: ``done``, ``current``, ``todo`` oder ``failed``
    :ivar detail: Angabe zum Schritt, etwa der letzte Commit; leer ohne Angabe
    """
    key: str
    state: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MergeRequestDTO:
    """Ein Merge Request nach ``main``.

    :ivar number: Nummer im Projekt
    :ivar title: Titel
    :ivar state: ``opened``, ``merged``, ``closed`` oder ``draft``
    :ivar url: Adresse im GitLab
    :ivar updated_text: Letzte Änderung, lesbar
    """
    number: int
    title: str
    state: str
    url: str
    updated_text: str


@dataclass(frozen=True, slots=True)
class MyAppRowDTO:
    """Eine Zeile der Liste „Meine Apps“.

    :ivar slug: Kurzname
    :ivar name: Name im Portal, sonst der Kurzname
    :ivar repo: Projekt im GitLab
    :ivar language: ``python`` oder ``js``
    :ivar created_text: Datum des Anlegens, lesbar
    :ivar created_iso: Zeitpunkt des Anlegens für ``<time datetime>``
    :ivar stage: ``failed``, ``development`` oder ``live``
    :ivar status: Status im Portal (``healthy`` …), leer, falls die App dort noch nicht ist
    """
    slug: str
    name: str
    repo: str
    language: str
    created_text: str
    created_iso: str
    stage: str
    status: str


@dataclass(frozen=True, slots=True)
class MyAppDTO:
    """Die Seite einer App.

    :ivar slug: Kurzname
    :ivar name: Name im Portal, sonst der Kurzname
    :ivar repo: Projekt im GitLab
    :ivar url: Adresse des Projekts
    :ivar clone_url: SSH-Adresse zum Klonen, leer, falls unbekannt
    :ivar vscode_url: Link, der das Projekt in VS Code im Dev Container öffnet; leer ohne ``clone_url``
    :ivar language: ``python`` oder ``js``
    :ivar gitlab_login: Benutzername im GitLab, der Developer wurde
    :ivar created_text: Zeitpunkt des Anlegens, lesbar
    :ivar failed_step: Schritt, an dem das Anlegen abbrach, sonst ``None``
    :ivar steps: Stand in vier Schritten
    :ivar merge_requests: Die letzten Merge Requests nach ``main``
    :ivar gitlab_ok: Ob GitLab geantwortet hat
    :ivar portal_path: Adresse der App im Portal, leer, falls sie dort noch nicht ist
    :ivar status: Status im Portal, leer, falls sie dort noch nicht ist
    :ivar preview_url: Adresse von ``make dev`` im Dev Container
    :ivar own: Ob die Person die App selbst angelegt hat (sonst sieht sie sie als platform-admin)
    """
    slug: str
    name: str
    repo: str
    url: str
    clone_url: str
    vscode_url: str
    language: str
    gitlab_login: str
    created_text: str
    failed_step: str | None
    steps: tuple[StepDTO, ...]
    merge_requests: tuple[MergeRequestDTO, ...]
    gitlab_ok: bool
    portal_path: str
    status: str
    preview_url: str
    own: bool


@dataclass(frozen=True, slots=True)
class _GitLabState:
    """Was GitLab über ein Projekt weiß."""
    url: str = ""
    clone_url: str = ""
    develop: dict | None = None
    main: dict | None = None
    merge_requests: tuple[dict, ...] = ()
    ok: bool = True


class MyAppsService:
    """Liefert die angelegten Apps einer Person und den Stand je App."""

    def __init__(self, cfg: AppCreationConfig, store: CreatedApps, gitlab: GitLabClient, registry: Registry, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        """Konstruktor.

        :param cfg: Einstellungen des Abschnitts ``app_creation``
        :param store: Tabelle ``created_apps``
        :param gitlab: Client der GitLab-API
        :param registry: Kennt Namen und Status der Apps, die schon im Portal sind
        :param clock: Monotone Uhr für den Zwischenspeicher, für Tests
        """
        self._cfg = cfg
        self._store = store
        self._gitlab = gitlab
        self._registry = registry
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, _GitLabState]] = {}

    def has_apps(self, session: SessionDTO) -> bool:
        """Ob die Person schon eine App angelegt hat; für den Link auf der Startseite.

        :param session: Session der Person
        :return: ``True`` mit mindestens einer App
        :rtype: bool
        """
        try:
            return bool(self._store.by_creator(session.sub))
        except sqlite3.Error:
            return False

    def list_for(self, session: SessionDTO) -> list[MyAppRowDTO]:
        """Die Apps der Person, die neuesten zuerst. Fragt GitLab nicht.

        :param session: Session der Person
        :return: Die Apps
        :rtype: list[MyAppRowDTO]
        """
        snapshot = self._registry.snapshot()
        rows = []
        for app in self._store.by_creator(session.sub):
            view = snapshot.get(app.slug)
            stage = "failed" if app.failed_step else "live" if view is not None else "development"
            rows.append(MyAppRowDTO(
                slug=app.slug, name=self._name(app.slug), repo=app.repo, language=app.language,
                created_text=self._time(app.created_at, with_time=False), created_iso=app.created_at, stage=stage,
                status=view.status if view is not None else ""))
        return rows

    def find(self, session: SessionDTO, slug: str) -> MyAppDTO:
        """Die Seite einer App mit dem Stand aus GitLab.

        :param session: Session der Person
        :param slug: Kurzname
        :return: Die App
        :rtype: MyAppDTO
        :raises NotFoundError: Falls es die App nicht gibt oder sie einer anderen Person gehört (außer für platform-admin)
        """
        app = self._store.get(slug)
        own = app is not None and app.creator == session.sub
        if app is None or not (own or "platform-admin" in session.roles):
            raise NotFoundError(slug)
        state = self._gitlab_state(app)
        view = self._registry.snapshot().get(slug)
        url = state.url or app.url or f"{self._cfg.gitlab_url}/{app.repo}"
        clone_url = state.clone_url or app.clone_url
        return MyAppDTO(
            slug=app.slug, name=self._name(app.slug), repo=app.repo, url=url, clone_url=clone_url,
            vscode_url=VSCODE_LINK + quote(clone_url, safe="") if clone_url else "", language=app.language,
            gitlab_login=app.gitlab_login, created_text=self._time(app.created_at), failed_step=app.failed_step,
            steps=self._steps(app, state, view.status if view is not None else ""),
            merge_requests=tuple(self._merge_request(mr) for mr in state.merge_requests[:5]),
            gitlab_ok=state.ok, portal_path=f"/apps/{slug}/" if view is not None else "",
            status=view.status if view is not None else "", preview_url=PREVIEW_URL, own=own,
        )

    # ── Hilfen ─────────────────────────────────────────────────────────────────────────────────

    def _steps(self, app: CreatedApp, state: _GitLabState, status: str) -> tuple[StepDTO, ...]:
        if app.failed_step:
            return (StepDTO("created", "failed", app.failed_step), *(StepDTO(key, "todo") for key in STEPS[1:]))
        develop, main = state.develop, state.main
        opened = [mr for mr in state.merge_requests if mr.get("state") == "opened"]
        merged = any(mr.get("state") == "merged" for mr in state.merge_requests)
        pushed = bool(develop and main and develop.get("id") != main.get("id")) or bool(opened) or merged
        done = {"created": True, "code": pushed, "review": merged, "live": status == "healthy"}
        detail = {
            "created": self._time(app.created_at),
            "code": self._commit(develop) if pushed and develop else "",
            "review": f"!{opened[0].get('iid')} {opened[0].get('title', '')}".strip() if opened else "",
            "live": status,
        }
        steps, current_seen = [], False
        for key in STEPS:
            if done[key]:
                steps.append(StepDTO(key, "done", detail[key]))
            elif not current_seen:
                current_seen = True
                steps.append(StepDTO(key, "current", detail[key]))
            else:
                steps.append(StepDTO(key, "todo", detail[key]))
        return tuple(steps)

    def _gitlab_state(self, app: CreatedApp) -> _GitLabState:
        with self._lock:
            cached = self._cache.get(app.slug)
            if cached is not None and self._clock() - cached[0] < GITLAB_MAX_AGE:
                return cached[1]
        try:
            project = self._gitlab.project(app.repo)
            if project is None:
                state = _GitLabState(ok=False)
            else:
                project_id = int(project["id"])
                state = _GitLabState(
                    url=str(project.get("web_url") or ""), clone_url=str(project.get("ssh_url_to_repo") or ""),
                    develop=self._gitlab.branch_commit(project_id, "develop"),
                    main=self._gitlab.branch_commit(project_id, "main"),
                    merge_requests=tuple(self._gitlab.project_merge_requests(project_id, "main")))
        except (GitLabError, KeyError, TypeError, ValueError) as exc:
            logger.warning("my_app_gitlab_unavailable slug={} cause={}", app.slug, exc)
            state = _GitLabState(ok=False)
        with self._lock:
            self._cache[app.slug] = (self._clock(), state)
        return state

    def _merge_request(self, raw: dict) -> MergeRequestDTO:
        state = str(raw.get("state") or "")
        if state == "opened" and raw.get("draft"):
            state = "draft"
        return MergeRequestDTO(number=int(raw.get("iid") or 0), title=str(raw.get("title") or "").removeprefix("Draft: "),
                               state=state, url=self._safe_url(str(raw.get("web_url") or "")),
                               updated_text=self._time(str(raw.get("updated_at") or "")))

    def _commit(self, commit: dict) -> str:
        title = str(commit.get("title") or "")
        author = str(commit.get("author_name") or "")
        when = self._time(str(commit.get("committed_date") or ""))
        return " · ".join(part for part in (title, author, when) if part)

    def _safe_url(self, url: str) -> str:
        """Nur Links ins eigene GitLab, sonst leer."""
        return url if url.startswith(f"{self._cfg.gitlab_url}/") else ""

    def _name(self, slug: str) -> str:
        view = self._registry.snapshot().get(slug)
        return view.display_name(current_language.get()) if view is not None else slug

    @staticmethod
    def _time(value: str, *, with_time: bool = True) -> str:
        try:
            moment = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return ""
        local = (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(BERLIN)
        if current_language.get() == "de":
            return f"{local:%d.%m.%Y, %H:%M}" if with_time else f"{local:%d.%m.%Y}"
        return f"{local:%Y-%m-%d %H:%M}" if with_time else f"{local:%Y-%m-%d}"

