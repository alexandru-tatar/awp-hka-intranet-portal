"""ProfileRouter: „Mein Profil“ mit Angaben zum Konto und Profilbild."""

from typing import Final

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from loguru import logger
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from portal.service import InvalidInputError
from portal.service.profile_service import MAX_UPLOAD_BYTES
from portal.web.deps import CurrentSession, PortalDep, ProfileServiceDep, check_csrf

router: Final = APIRouter(prefix="/_portal/profil", tags=["Profil"])

NOTICES: Final = frozenset({"avatar_saved", "avatar_removed"})
#: So viel darf die Anfrage außer dem Bild enthalten (Formularfelder und Trennzeilen).
FORM_OVERHEAD: Final = 16 * 1024
# Die Adresse ändert sich mit jedem neuen Bild, deshalb darf der Browser es behalten.
AVATAR_HEADERS: Final = {"Cache-Control": "private, max-age=86400", "Content-Security-Policy": "default-src 'none'; sandbox"}


def _page(request: Request, portal: PortalDep, service: ProfileServiceDep, session: CurrentSession, *,
          notice: str | None = None, error: str | None = None, status_code: int = 200) -> Response:
    """Die Profilseite rendern.

    :param request: Anfrage
    :param portal: Portal-Kontext
    :param service: Service der Profile
    :param session: Angemeldete Session
    :param notice: Schlüssel der Meldung nach einer Änderung
    :param error: Schlüssel des Fehlers beim Hochladen
    :param status_code: HTTP-Status
    :return: Die Seite
    :rtype: Response
    """
    return portal.views.page(
        request, "pages/profile.html", title=portal.t("profile.title"), session=session, status_code=status_code,
        can_change=service.can_change, notice=notice if notice in NOTICES else None, error=error,
        max_mb=MAX_UPLOAD_BYTES // (1024 * 1024))


@router.get("", response_class=HTMLResponse)
def profile(request: Request, portal: PortalDep, service: ProfileServiceDep, session: CurrentSession,
            notice: str | None = None) -> Response:
    """Das eigene Profil.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Profile
    :param session: Angemeldete Session
    :param notice: Schlüssel der Meldung nach einer Änderung
    :return: Die Seite
    :rtype: Response
    """
    logger.debug("sub={}", session.sub)
    return _page(request, portal, service, session, notice=notice)


@router.post("/bild")
async def save_avatar(request: Request, portal: PortalDep, service: ProfileServiceDep, session: CurrentSession) -> Response:
    """Das eigene Profilbild hochladen. Die Größe wird geprüft, bevor das Portal die Datei liest.

    :param request: Anfrage mit den Feldern ``csrf`` und ``bild``
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Profile
    :param session: Angemeldete Session
    :return: Redirect auf das Profil, bei einem Fehler das Profil mit Meldung (422)
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    """
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > MAX_UPLOAD_BYTES + FORM_OVERHEAD:
        return _page(request, portal, service, session, error="avatar_too_big", status_code=422)
    async with request.form(max_files=1, max_fields=2) as form:
        check_csrf(session, str(form.get("csrf", "")))
        upload = form.get("bild")
        data = await upload.read() if isinstance(upload, UploadFile) else b""
    try:
        await run_in_threadpool(service.save_avatar, data, session)
    except InvalidInputError as exc:
        return _page(request, portal, service, session, error=exc.key, status_code=422)
    return RedirectResponse("/_portal/profil?notice=avatar_saved", status_code=303)


@router.post("/bild/entfernen")
def remove_avatar(service: ProfileServiceDep, session: CurrentSession, csrf: str = Form("")) -> Response:
    """Das eigene Profilbild löschen; danach erscheinen wieder die Anfangsbuchstaben.

    :param service: Service der Profile
    :param session: Angemeldete Session
    :param csrf: CSRF-Token aus dem Formular
    :return: Redirect auf das Profil
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    """
    check_csrf(session, csrf)
    service.remove_avatar(session.sub)
    return RedirectResponse("/_portal/profil?notice=avatar_removed", status_code=303)


@router.get("/bild/{key}")
def avatar(key: str, service: ProfileServiceDep, session: CurrentSession) -> Response:
    """Ein Profilbild: das eigene, für ``platform-admin`` auch die der anderen.

    :param key: Schlüssel der Person aus der Adresse
    :param service: Service der Profile
    :param session: Angemeldete Session
    :return: Das Bild
    :rtype: Response
    :raises NotFoundError: Falls es das Bild nicht gibt oder die Person es nicht sehen darf (404)
    """
    return FileResponse(service.find_avatar(key, session), media_type="image/webp", headers=AVATAR_HEADERS)
