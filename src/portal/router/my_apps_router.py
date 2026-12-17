"""MyAppsRouter: „Meine Apps“, die im Portal angelegten Apps einer Person, mit Stand und Live-Vorschau.

``/_portal/meine-apps`` listet die Apps, ``/_portal/meine-apps/<slug>`` zeigt eine App: Stand in vier Schritten, Links ins
GitLab und nach VS Code und die Live-Vorschau von ``make dev`` aus dem Dev Container. Die Vorschau ist ein ``<iframe>`` auf
``http://localhost:8080``; ``/_portal/meine-apps/<slug>/live`` zeigt sie auf der ganzen Fläche (Live-Ansicht). Nur diese
Seiten erlauben das in ihrer Content-Security-Policy. ``vorschau.js`` prüft, ob dort
etwas läuft (Inline-Skripte erlaubt die Policy nicht).
"""

from pathlib import Path
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from portal.web.deps import CurrentSession, MyAppsServiceDep, PortalDep

router: Final = APIRouter(prefix="/_portal/meine-apps", tags=["Meine Apps"])

SCRIPT: Final = Path(__file__).resolve().parent.parent / "web" / "vorschau.js"
#: Wie die Policy des Gateways für Portal-Seiten, dazu die Vorschau aus dem Dev Container (nur auf dieser Seite).
PREVIEW_ORIGINS: Final = "http://localhost:8080 http://127.0.0.1:8080"
DETAIL_CSP: Final = (
    "default-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
    f"frame-src {PREVIEW_ORIGINS}; connect-src 'self' {PREVIEW_ORIGINS}"
)


@router.get("", response_class=HTMLResponse)
def my_apps(request: Request, portal: PortalDep, service: MyAppsServiceDep, session: CurrentSession) -> Response:
    """Die Apps, die die Person angelegt hat, die neuesten zuerst.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service „Meine Apps“
    :param session: Angemeldete Session
    :return: Die Seite
    :rtype: Response
    """
    may_create = portal.app_creation_service is not None and portal.app_creation_service.may_create(session)
    return portal.views.page(request, "pages/meine_apps.html", title=portal.t("my_apps.title"), session=session,
                             apps=service.list_for(session), may_create=may_create)


@router.get("/vorschau.js")
def preview_script(session: CurrentSession) -> Response:
    """Skript der Live-Vorschau: prüft, ob ``make dev`` läuft, und lädt die Vorschau neu.

    :param session: Angemeldete Session
    :return: Das Skript
    :rtype: Response
    """
    return FileResponse(SCRIPT, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/{slug}", response_class=HTMLResponse)
def my_app(request: Request, portal: PortalDep, service: MyAppsServiceDep, session: CurrentSession,
           slug: str) -> Response:
    """Die Seite einer App: Stand, Links und Live-Vorschau.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service „Meine Apps“
    :param session: Angemeldete Session
    :param slug: Kurzname der App
    :return: Die Seite mit eigener Content-Security-Policy
    :rtype: Response
    :raises NotFoundError: Falls es die App nicht gibt oder sie einer anderen Person gehört (404)
    """
    app = service.find(session, slug)
    response = portal.views.page(request, "pages/meine_app.html", title=app.name, session=session, app=app,
                                 current="/_portal/meine-apps")
    response.headers["Content-Security-Policy"] = DETAIL_CSP
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/{slug}/live", response_class=HTMLResponse)
def live(request: Request, portal: PortalDep, service: MyAppsServiceDep, session: CurrentSession,
         slug: str) -> Response:
    """Live-Ansicht: ``make dev`` aus dem Dev Container auf der ganzen Fläche, mit Gerätegröße und Pfad.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service „Meine Apps“
    :param session: Angemeldete Session
    :param slug: Kurzname der App
    :return: Die Seite mit eigener Content-Security-Policy, ohne Menü
    :rtype: Response
    :raises NotFoundError: Falls es die App nicht gibt oder sie einer anderen Person gehört (404)
    """
    app = service.find(session, slug)
    response = portal.views.page(request, "pages/live.html", title=app.name, session=session, app=app,
                                 show_nav=False)
    response.headers["Content-Security-Policy"] = DETAIL_CSP
    response.headers["Cache-Control"] = "no-store"
    return response
