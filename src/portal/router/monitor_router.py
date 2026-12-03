"""MonitorRouter: Betriebsstatus aller Apps mit Verlauf und Datensicherung, nur für platform-admin (HKA-85).

Die Seite funktioniert ohne JavaScript (Filter und Suche per GET, „Jetzt sichern“ per POST mit Redirect).
``monitor.js`` lädt nur den Inhalt alle 30 Sekunden neu; die Content-Security-Policy des Gateways erlaubt keine
Inline-Skripte, deshalb ist es eine eigene Datei.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from loguru import logger

from portal.backup import ALL
from portal.service import InvalidInputError, NotFoundError
from portal.web.deps import AdminSession, MonitorServiceDep, PortalDep, check_csrf

router: Final = APIRouter(prefix="/_portal/status", tags=["Monitor"])

SCRIPT: Final = Path(__file__).resolve().parent.parent / "web" / "monitor.js"
NOTICES: Final = frozenset({"backup_requested", "backup_already_requested"})
ERRORS: Final = frozenset({"backup_unavailable"})
#: So lange nach der Anforderung zeigt die Seite noch die Statusbox (danach gilt der Link als alt).
PROGRESS_MAX_AGE: Final = 30 * 60


def _progress(service, target: str | None, since: int | None) -> dict | None:
    """Daten für die Statusbox nach „Jetzt sichern“, sonst ``None`` (alter Link, unbekannte App)."""
    if not target or since is None or not service.backup_enabled:
        return None
    age = datetime.now(timezone.utc).timestamp() - since
    if not -60 <= age <= PROGRESS_MAX_AGE:
        return None
    try:
        name = service.progress_name(target)
    except NotFoundError:
        return None
    return {"target": target, "since": since, "name": name}


def _page(request: Request, portal: PortalDep, service: MonitorServiceDep, session: AdminSession, *,
          filter_: str = "all", q: str = "", notice: str | None = None, error: str | None = None,
          progress: dict | None = None, status_code: int = 200) -> Response:
    overview = service.overview(filter_, q)
    return portal.views.page(
        request, "pages/status.html", title=portal.t("status.title"), session=session, status_code=status_code,
        m=overview, notice=notice if notice in NOTICES and not progress else None,
        error=error if error in ERRORS else None, progress=progress,
    )


@router.get("", response_class=HTMLResponse)
def status(request: Request, portal: PortalDep, service: MonitorServiceDep, session: AdminSession,
           filter: str = "all", q: str = "", notice: str | None = None, target: str | None = None,
           since: int | None = None) -> Response:
    """Betriebsstatus: Kennzahlen, Apps mit Verfügbarkeit, Antwortzeit und Sicherung, letzte Ereignisse.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service des Monitors
    :param session: Session mit Rolle platform-admin
    :param filter: ``all``, ``problems`` oder ``backup``
    :param q: Suchtext
    :param notice: Schlüssel der Meldung nach einer Anforderung
    :param target: Angeforderte Sicherung (Kurzname oder ``_all``), für die Statusbox
    :param since: Zeitpunkt der Anforderung (Unix-Sekunden), für die Statusbox
    :return: Die Seite
    :rtype: Response
    """
    logger.debug("sub={}", session.sub)
    response = _page(request, portal, service, session, filter_=filter, q=q, notice=notice,
                     progress=_progress(service, target, since))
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
    target = slug if slug == ALL else slug.strip()
    page = f"/_portal/status/{target}" if back == "detail" and target != ALL else "/_portal/status"
    since = int(datetime.now(timezone.utc).timestamp())
    return RedirectResponse(f"{page}?notice={notice}&target={target}&since={since}", status_code=303)


@router.get("/backup/progress")
def backup_progress(service: MonitorServiceDep, session: AdminSession, target: str = "", since: int = 0) -> Response:
    """Stand einer angeforderten Sicherung als JSON, für die Statusbox (``monitor.js`` fragt alle 2 Sekunden).

    :param service: Service des Monitors
    :param session: Session mit Rolle platform-admin
    :param target: Kurzname oder ``_all``
    :param since: Zeitpunkt der Anforderung (Unix-Sekunden)
    :return: ``{"state", "title", "detail"}``; 404 bei unbekannter App, 503 ohne Datensicherung
    :rtype: Response
    """
    logger.debug("sub={} target={}", session.sub, target)
    try:
        progress = service.backup_progress(target, datetime.fromtimestamp(since, timezone.utc))
    except NotFoundError:
        return JSONResponse({"state": "unknown"}, status_code=404, headers={"Cache-Control": "no-store"})
    except InvalidInputError:
        return JSONResponse({"state": "unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})
    return JSONResponse({"state": progress.state, "title": progress.title, "detail": progress.detail},
                        headers={"Cache-Control": "no-store"})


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
               session: AdminSession, notice: str | None = None, target: str | None = None,
               since: int | None = None) -> Response:
    """Detailseite einer App: laufender Stand (HKA-71), Verfügbarkeit über 24 Stunden und 7 Tage, Antwortzeiten,
    Sicherung je Volume und Ereignisse.

    :param request: Injiziertes Request-Objekt
    :param slug: Kurzname der App
    :param portal: Injizierter Portal-Kontext
    :param service: Service des Monitors
    :param session: Session mit Rolle platform-admin
    :param notice: Schlüssel der Meldung nach einer Anforderung
    :param target: Angeforderte Sicherung, für die Statusbox (muss ``slug`` sein)
    :param since: Zeitpunkt der Anforderung (Unix-Sekunden), für die Statusbox
    :return: Die Seite
    :rtype: Response
    :raises NotFoundError: Falls die App nicht registriert ist
    """
    logger.debug("sub={} slug={}", session.sub, slug)
    detail = service.detail(slug)
    progress = _progress(service, target, since) if target == slug else None
    response = portal.views.page(request, "pages/status_app.html", title=detail.row.name, session=session, d=detail,
                                 notice=notice if notice in NOTICES and not progress else None, progress=progress)
    response.headers["Cache-Control"] = "no-store"
    return response
