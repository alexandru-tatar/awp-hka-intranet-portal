"""MonitorRouter: Betriebsstatus aller Apps mit Verlauf und Datensicherung, nur für platform-admin (HKA-85).

Die Seite funktioniert ohne JavaScript (Filter und Suche per GET, „Jetzt sichern“ per POST mit Redirect).
``monitor.js`` lädt nur den Inhalt alle 30 Sekunden neu; die Content-Security-Policy des Gateways erlaubt keine
Inline-Skripte, deshalb ist es eine eigene Datei.
"""

from pathlib import Path
from typing import Final

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from loguru import logger

from portal.backup import ALL
from portal.service import InvalidInputError
from portal.web.deps import AdminSession, MonitorServiceDep, PortalDep, check_csrf

router: Final = APIRouter(prefix="/_portal/status", tags=["Monitor"])

SCRIPT: Final = Path(__file__).resolve().parent.parent / "web" / "monitor.js"
NOTICES: Final = frozenset({"backup_requested", "backup_already_requested"})
ERRORS: Final = frozenset({"backup_unavailable"})


def _page(request: Request, portal: PortalDep, service: MonitorServiceDep, session: AdminSession, *,
          filter_: str = "all", q: str = "", notice: str | None = None, error: str | None = None,
          status_code: int = 200) -> Response:
    overview = service.overview(filter_, q)
    return portal.views.page(
        request, "pages/status.html", title=portal.t("status.title"), session=session, status_code=status_code,
        m=overview, notice=notice if notice in NOTICES else None, error=error if error in ERRORS else None,
    )


@router.get("", response_class=HTMLResponse)
def status(request: Request, portal: PortalDep, service: MonitorServiceDep, session: AdminSession,
           filter: str = "all", q: str = "", notice: str | None = None) -> Response:
    """Betriebsstatus: Kennzahlen, Apps mit Verfügbarkeit, Antwortzeit und Sicherung, letzte Ereignisse.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service des Monitors
    :param session: Session mit Rolle platform-admin
    :param filter: ``all``, ``problems`` oder ``backup``
    :param q: Suchtext
    :param notice: Schlüssel der Meldung nach einer Anforderung
    :return: Die Seite
    :rtype: Response
    """
    logger.debug("sub={}", session.sub)
    response = _page(request, portal, service, session, filter_=filter, q=q, notice=notice)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/backup")
def request_backup(request: Request, portal: PortalDep, service: MonitorServiceDep, session: AdminSession,
                   csrf: str = Form(""), slug: str = Form(""), back: str = Form("")) -> Response:
    """Eine Sicherung anfordern (eine App oder ``_all``); ``hka-app-backup`` auf der VM führt sie aus.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service des Monitors
    :param session: Session mit Rolle platform-admin
    :param csrf: CSRF-Token aus dem Formular
    :param slug: Kurzname der App oder ``_all``
    :param back: ``detail`` führt zurück auf die Detailseite der App
    :return: Redirect auf die Statusseite, ohne beschreibbaren Ordner die Seite mit Fehler (503)
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    :raises NotFoundError: Falls es die App nicht gibt
    """
    check_csrf(session, csrf)
    try:
        created = service.request_backup(slug if slug == ALL else slug.strip(), session)
    except InvalidInputError as exc:
        return _page(request, portal, service, session, error=exc.key, status_code=503)
    notice = "backup_requested" if created else "backup_already_requested"
    target = f"/_portal/status/{slug}" if back == "detail" and slug != ALL else "/_portal/status"
    return RedirectResponse(f"{target}?notice={notice}", status_code=303)


@router.get("/monitor.js")
def monitor_script(session: AdminSession) -> Response:
    """Skript für das automatische Neuladen der Statusseite.

    :param session: Session mit Rolle platform-admin
    :return: Das Skript
    :rtype: Response
    """
    return FileResponse(SCRIPT, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/{slug}", response_class=HTMLResponse)
def app_detail(request: Request, slug: str, portal: PortalDep, service: MonitorServiceDep,
               session: AdminSession, notice: str | None = None) -> Response:
    """Detailseite einer App: laufender Stand (HKA-71), Verfügbarkeit über 24 Stunden und 7 Tage, Antwortzeiten,
    Sicherung je Volume und Ereignisse.

    :param request: Injiziertes Request-Objekt
    :param slug: Kurzname der App
    :param portal: Injizierter Portal-Kontext
    :param service: Service des Monitors
    :param session: Session mit Rolle platform-admin
    :param notice: Schlüssel der Meldung nach einer Anforderung
    :return: Die Seite
    :rtype: Response
    :raises NotFoundError: Falls die App nicht registriert ist
    """
    logger.debug("sub={} slug={}", session.sub, slug)
    detail = service.detail(slug)
    response = portal.views.page(request, "pages/status_app.html", title=detail.row.name, session=session, d=detail,
                                 notice=notice if notice in NOTICES else None)
    response.headers["Cache-Control"] = "no-store"
    return response
