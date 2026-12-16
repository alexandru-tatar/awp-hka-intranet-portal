"""ReviewRouter: offene Reviews der App-Projekte, nur für Rollen aus ``app_creation.reviewer_roles``."""

from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from loguru import logger

from portal.service import NotAllowedError
from portal.web.deps import CurrentSession, PortalDep, ReviewServiceDep

router: Final = APIRouter(prefix="/_portal/reviews", tags=["Reviews"])

#: Wer die Seite öffnet oder neu lädt, will den aktuellen Stand; so viele Sekunden alt darf er höchstens sein.
MAX_AGE: Final = 5


@router.get("", response_class=HTMLResponse)
def reviews(request: Request, portal: PortalDep, service: ReviewServiceDep, session: CurrentSession,
            geprueft: bool = False) -> Response:
    """Alle offenen Merge Requests nach ``main``, die ältesten zuerst.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Reviews
    :param session: Angemeldete Session
    :param geprueft: Aufruf über „Jetzt prüfen“; die Seite nennt dann das Ergebnis
    :return: Die Seite
    :rtype: Response
    :raises NotAllowedError: Falls keine Rolle aus ``reviewer_roles`` vorliegt (403)
    """
    logger.debug("sub={}", session.sub)
    found = service.find_for(session, MAX_AGE)
    if found is None:
        raise NotAllowedError
    return portal.views.page(request, "pages/reviews.html", title=portal.t("reviews.title"), session=session, r=found,
                             checked=geprueft)
