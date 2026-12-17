"""Seiten, Fehlerseiten und das Menü-Fragment aus Templates rendern."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from ..core.config import Config
from ..core.i18n import Messages
from ..core.kit import Kit
from ..service import AppService, ProfileService, ReviewService, SessionDTO
from ..service.person_names import account_name, initials
from .menu import current_slug

# Statuses mit eigenem Text in messages.de.yml; alle anderen fallen auf 4xx bzw. 5xx zurück.
_ERRORS_WITH_TEXT = {
    400, 401, 403, 404, 405, 408, 409, 410, 413, 414, 415, 422, 429, 501, 502, 503, 504,
}


def error_message_key(status: int) -> str:
    """Schlüssel der Fehlertexte zu einem Status.

    :param status: HTTP-Status
    :return: der Status selbst, wenn es dafür einen eigenen Text gibt; sonst ``5xx`` ab 500 und ``4xx`` darunter
    :rtype: str
    """
    if status in _ERRORS_WITH_TEXT:
        return str(status)
    return "5xx" if status >= 500 else "4xx"


class Views:
    """Rendert Seiten im Rahmen des Portals."""
    def __init__(self, templates_dir: Path, *, apps: AppService, t: Messages, kit: Kit, cfg: Config,
                 may_create_apps: Callable[[SessionDTO], bool] = lambda _: False,
                 reviews: ReviewService | None = None, profiles: ProfileService | None = None,
                 has_own_apps: Callable[[SessionDTO], bool] = lambda _: False):
        """Konstruktor mit Templates und globalen Werten.

        :param templates_dir: Ordner mit den Jinja2-Templates
        :param apps: Service für das Menü
        :param t: UI-Texte
        :param kit: Asset-URLs des Design-Kits
        :param cfg: Konfiguration
        :param may_create_apps: Ob eine Person Apps anlegen darf (Knopf auf der Startseite)
        :param profiles: Profilbilder, ``None`` zeigt nur Anfangsbuchstaben
        :param reviews: Offene Reviews für den Zähler im Menü, ``None`` ohne GitLab
        :param has_own_apps: Ob eine Person schon Apps angelegt hat (Link „Meine Apps“ im Profilmenü und auf der Startseite)
        """
        self._templates = Jinja2Templates(directory=str(templates_dir))
        docs_all = "*" in cfg.docs.read_roles
        docs_roles = frozenset(cfg.docs.read_roles) | frozenset(cfg.docs.edit_roles)
        self._templates.env.globals.update(
            t=t, kit=kit, cfg=cfg, may_create_apps=may_create_apps, has_own_apps=has_own_apps, initials=initials, account_name=account_name,
            avatar_url=profiles.avatar_url if profiles else lambda _: None,
            can_read_docs=lambda user: bool(user and (docs_all or user.roles & docs_roles)))
        self._templates.env.filters["datum"] = _german_date
        self._apps = apps
        self._reviews = reviews
        self._t = t

    def page(self, request: Request, template: str, *, title: str, session: SessionDTO | None,
             current: str | None = None, show_nav: bool = True, status_code: int = 200,
             **context) -> HTMLResponse:
        """Eine ganze Seite im Rahmen des Portals rendern; das Menü erscheint nur für angemeldete Benutzer.

        :param request: Anfrage
        :param template: Pfad des Templates, z. B. ``pages/home.html``
        :param title: Titel der Seite
        :param session: Angemeldete Session oder ``None``
        :param current: Pfad der aktuellen Seite, markiert den Menüeintrag
        :param show_nav: ``False`` blendet das Menü aus
        :param status_code: HTTP-Status der Antwort
        :param context: Weitere Werte für das Template
        :return: Die Seite
        :rtype: HTMLResponse
        """
        return self._templates.TemplateResponse(
            request,
            template,
            {
                "page_title": title,
                "user": session,
                "nav_html": self.nav_html(session, current or request.url.path) if (session and show_nav) else None,
                "request_id": request.state.request_id,
                **context,
            },
            status_code=status_code,
        )

    def error(self, request: Request, status: int, session: SessionDTO | None) -> HTMLResponse:
        """Fehlerseite mit verständlichem Text und Fehlernummer rendern.

        :param request: Anfrage
        :param status: HTTP-Status
        :param session: Angemeldete Session oder ``None``
        :return: Die Fehlerseite mit diesem Status
        :rtype: HTMLResponse
        """
        key = error_message_key(status)
        title = self._t(f"error.{key}.title")
        body = self._t(f"error.{key}.body", request_id=request.state.request_id)
        return self.page(request, "pages/error.html", title=title, session=session, status_code=status,
                         error_title=title, error_body=body, status=status)

    def nav_html(self, session: SessionDTO | None, current: str | None) -> Markup:
        """Menü-Fragment für die Rollen der Session rendern.

        :param session: Angemeldete Session oder ``None`` (leeres Menü)
        :param current: Pfad der aktuellen Seite, markiert den Menüeintrag
        :return: Das HTML-Fragment
        :rtype: Markup
        """
        return self.nav_html_for_roles(session.roles if session else frozenset(), current)

    def nav_html_for_roles(self, roles: frozenset[str], current: str | None) -> Markup:
        """Menü-Fragment für Rollen rendern, etwa aus dem Token einer App.

        :param roles: Rollen der Person
        :param current: Pfad der aktuellen Seite, markiert den Menüeintrag
        :return: Das HTML-Fragment
        :rtype: Markup
        """
        groups = self._apps.find_nav_groups(roles)
        html = self._templates.get_template("partials/nav.html").render(
            groups=groups, current_slug=current_slug(current), current_path=current or "",
            platform_admin="platform-admin" in roles,
            # Nur der letzte Stand: Das Menü steht auf jeder Seite und wartet nie auf GitLab.
            open_reviews=self._reviews.open_count() if self._reviews and self._reviews.may_review(roles) else None,
        )
        return Markup(html)


def _german_date(value: str | None) -> str:
    """ISO-Datum (``2026-11-27…``) als deutsches Datum (``27.11.2026``).

    :param value: Zeitpunkt in ISO 8601 oder ``None``
    :return: Datum, leer ohne Wert
    :rtype: str
    """
    if not value or len(value) < 10:
        return value or ""
    return f"{value[8:10]}.{value[5:7]}.{value[:4]}"
