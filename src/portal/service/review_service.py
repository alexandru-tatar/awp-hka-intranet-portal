"""ReviewService: offene Merge Requests der App-Projekte für die Personen, die sie prüfen.

Das Portal fragt GitLab jeden Morgen um 8 Uhr ab und merkt sich den Stand. Menü und Startseite lesen nur diesen Stand und
warten nie auf GitLab; die Seite „Offene Reviews“ fragt beim Öffnen neu. Fällt GitLab aus, bleibt der letzte Stand sichtbar, und die Seite sagt, von wann er ist.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Final
from zoneinfo import ZoneInfo

from loguru import logger

from ..core.config import AppCreationConfig
from ..core.i18n import Messages, current_language
from ..gitlab import GitLabClient, GitLabError
from ..registry import Registry
from .session_dto import SessionDTO

BERLIN: Final = ZoneInfo("Europe/Berlin")
#: Uhrzeit der täglichen Abfrage (deutsche Zeit).
REFRESH_HOUR: Final = 8
#: Sekunden bis zum nächsten Versuch, falls GitLab nicht antwortet.
RETRY_SECONDS: Final = 15 * 60
#: So lange darf ein Review warten, bevor die Seite es hervorhebt.
OVERDUE_AFTER: Final = timedelta(days=3)


@dataclass(frozen=True, slots=True)
class _MergeRequest:
    """Ein offener Merge Request, geprüft und ohne Bezug zur Sprache der Anfrage."""
    slug: str
    number: int
    title: str
    author: str
    url: str
    created: datetime
    draft: bool
    conflict: bool
    reviewers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _State:
    """Letzter Stand aus GitLab."""
    items: tuple[_MergeRequest, ...] = ()
    loaded: datetime | None = None
    ok: bool = True


@dataclass(frozen=True, slots=True)
class ReviewDTO:
    """Ein offener Merge Request für die Anzeige.

    :ivar app: Name der App im Portal, sonst ihr Kurzname
    :ivar number: Nummer des Merge Requests im Projekt
    :ivar title: Titel
    :ivar author: Name der Person, die ihn angelegt hat
    :ivar url: Adresse im GitLab
    :ivar since: Wartezeit, zum Beispiel ``seit 5 Std.``
    :ivar created_iso: Zeitpunkt des Anlegens für ``<time datetime>``
    :ivar created_text: Zeitpunkt des Anlegens, lesbar
    :ivar conflict: Ob er sich wegen eines Konflikts nicht zusammenführen lässt
    :ivar overdue: Ob er schon länger als ``OVERDUE_AFTER`` wartet
    :ivar reviewers: Eingetragene Prüfende
    """
    app: str
    number: int
    title: str
    author: str
    url: str
    since: str
    created_iso: str
    created_text: str
    conflict: bool
    overdue: bool
    reviewers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewsDTO:
    """Alle offenen Reviews, die ältesten zuerst.

    :ivar waiting: Bereit zum Prüfen
    :ivar drafts: Entwürfe, die noch niemand prüfen muss
    :ivar available: Ob die letzte Abfrage geklappt hat
    :ivar loaded: Zeitpunkt der letzten gelungenen Abfrage, lesbar; leer, falls noch keine gelungen ist
    """
    waiting: list[ReviewDTO]
    drafts: list[ReviewDTO]
    available: bool
    loaded: str


class ReviewService:
    """Hält die offenen Merge Requests nach ``main`` bereit."""

    def __init__(self, cfg: AppCreationConfig, gitlab: GitLabClient, registry: Registry, t: Messages, *,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        """Konstruktor.

        :param cfg: Einstellungen des Abschnitts ``app_creation``
        :param gitlab: Client der GitLab-API
        :param registry: Kennt die Namen der Apps, die schon im Portal sind
        :param t: UI-Texte
        :param now: Uhr, für Tests
        """
        self._cfg = cfg
        self._gitlab = gitlab
        self._registry = registry
        self._t = t
        self._now = now
        self._lock = threading.Lock()
        self._state = _State()
        self._tried: float | None = None

    def may_review(self, roles: frozenset[str]) -> bool:
        """Ob diese Rollen offene Reviews sehen dürfen.

        :param roles: Rollen der Person
        :return: ``True`` mit einer Rolle aus ``reviewer_roles``
        :rtype: bool
        """
        return bool(roles & set(self._cfg.reviewer_roles))

    def open_count(self) -> int:
        """Anzahl der wartenden Reviews nach dem letzten Stand, ohne Abfrage bei GitLab.

        :return: Anzahl ohne Entwürfe
        :rtype: int
        """
        return sum(not item.draft for item in self._state.items)

    def find_for(self, session: SessionDTO, max_age: float | None = None) -> ReviewsDTO | None:
        """Offene Reviews, falls die Person sie sehen darf.

        :param session: Session der Person
        :param max_age: Höchstalter des Standes in Sekunden; ist er älter, fragt der Aufruf GitLab selbst. Ohne Angabe gilt
            der letzte Stand
        :return: Die Reviews oder ``None`` ohne passende Rolle
        :rtype: ReviewsDTO | None
        """
        return self.find_open(max_age) if self.may_review(session.roles) else None

    def find_open(self, max_age: float | None = None) -> ReviewsDTO:
        """Alle offenen Reviews in der Sprache der Anfrage.

        :param max_age: Höchstalter des Standes in Sekunden, ohne Angabe gilt der letzte Stand
        :return: Die Reviews
        :rtype: ReviewsDTO
        """
        if max_age is not None:
            self._refresh_if_older(max_age)
        state = self._state
        now = self._now()
        return ReviewsDTO(
            waiting=[self._dto(item, now) for item in state.items if not item.draft],
            drafts=[self._dto(item, now) for item in state.items if item.draft],
            available=state.ok,
            loaded=self._time(state.loaded) if state.loaded else "",
        )

    async def watch(self) -> None:
        """GitLab beim Start und dann jeden Tag um 8 Uhr abfragen, bis die Aufgabe abgebrochen wird."""
        while True:
            pause = float(RETRY_SECONDS)
            try:
                await asyncio.to_thread(self._refresh_if_older, 0)
                pause = self._pause()
            except Exception as exc:  # die Schleife darf nie enden, sonst veraltet der Zähler unbemerkt
                logger.error("reviews_refresh_crashed cause={}", type(exc).__name__)
            await asyncio.sleep(pause)

    # ── Hilfen ─────────────────────────────────────────────────────────────────────────────────

    def _pause(self) -> float:
        """Sekunden bis zur nächsten Abfrage: bis 8 Uhr, nach einem Fehler nur ``RETRY_SECONDS``."""
        now = self._now()
        local = now.astimezone(BERLIN)
        due = local.replace(hour=REFRESH_HOUR, minute=0, second=0, microsecond=0)
        if due <= local:
            due += timedelta(days=1)
        # In UTC rechnen, sonst stimmt der Abstand an den Tagen der Zeitumstellung nicht.
        wait = (due.astimezone(timezone.utc) - now).total_seconds()
        return wait if self._state.ok else min(wait, RETRY_SECONDS)

    def _refresh_if_older(self, max_age: float) -> None:
        with self._lock:
            if self._tried is not None and time.monotonic() - self._tried < max_age:
                return
            try:
                raw = self._gitlab.open_merge_requests(self._cfg.namespace, "main")
            except GitLabError as exc:
                if self._state.ok:   # nur beim Wechsel, nicht bei jedem Versuch
                    logger.warning("reviews_unavailable cause={}", exc)
                self._state = _State(self._state.items, self._state.loaded, ok=False)
            else:
                items = sorted(filter(None, map(self._parse, raw)), key=lambda item: item.created)
                self._state = _State(tuple(items), self._now())
            self._tried = time.monotonic()

    def _parse(self, raw: dict) -> _MergeRequest | None:
        """Einen Merge Request aus der Antwort lesen; ``None``, falls Angaben fehlen oder der Link nicht ins GitLab zeigt."""
        try:
            project = raw["references"]["full"].rsplit("!", 1)[0]
            created = datetime.fromisoformat(raw["created_at"])
            item = _MergeRequest(
                slug=project.rsplit("/", 1)[-1].removeprefix("app-"),
                number=int(raw["iid"]),
                title=str(raw["title"]).removeprefix("Draft: "),   # das zeigt schon die Marke „Entwurf“
                author=str(raw["author"]["name"]),
                url=str(raw["web_url"]),
                created=created if created.tzinfo else created.replace(tzinfo=timezone.utc),
                draft=bool(raw.get("draft")),
                conflict=bool(raw.get("has_conflicts")),
                reviewers=tuple(str(person["name"]) for person in raw.get("reviewers") or ()),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            logger.warning("review_skipped reason=incomplete")
            return None
        if not item.url.startswith(f"{self._cfg.gitlab_url}/"):
            logger.warning("review_skipped reason=foreign_url")
            return None
        return item

    def _dto(self, item: _MergeRequest, now: datetime) -> ReviewDTO:
        app = self._registry.snapshot().apps.get(item.slug)
        waited = max(now - item.created, timedelta())
        return ReviewDTO(
            app=app.display_name(current_language.get()) if app is not None else item.slug,
            number=item.number, title=item.title, author=item.author, url=item.url, since=self._since(waited),
            created_iso=item.created.isoformat(timespec="seconds"), created_text=self._time(item.created),
            conflict=item.conflict, overdue=not item.draft and waited >= OVERDUE_AFTER, reviewers=item.reviewers,
        )

    def _since(self, waited: timedelta) -> str:
        minutes = int(waited.total_seconds()) // 60
        if minutes < 1:
            return self._t("reviews.since.now")
        if minutes < 60:
            return self._t("reviews.since.minutes", n=minutes)
        if minutes < 2 * 24 * 60:
            return self._t("reviews.since.hours", n=minutes // 60)
        return self._t("reviews.since.days", n=minutes // (24 * 60))

    @staticmethod
    def _time(moment: datetime) -> str:
        local = moment.astimezone(BERLIN)
        return f"{local:%d.%m.%Y, %H:%M}" if current_language.get() == "de" else f"{local:%Y-%m-%d %H:%M}"
