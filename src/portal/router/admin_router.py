"""AdminRouter: Verwaltungsseite für platform-admin: Apps (ansehen, entfernen, Rollen) und Personen (Rechte, Rollen).

Dazu das Änderungsprotokoll ``/_portal/admin/protokoll`` (HKA-141): nur lesen, es gibt keine Route zum Ändern.
"""

from typing import Final
from urllib.parse import quote

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from loguru import logger

from portal.service import DocsReadOnlyError, InvalidInputError
from portal.web.deps import AdminServiceDep, AdminSession, AuditServiceDep, PortalDep, check_csrf

router: Final = APIRouter(prefix="/_portal/admin", tags=["Verwaltung"])

# Meldungen nach einer Änderung (Post/Redirect/Get); nur diese Schlüssel erscheinen auf der Seite.
NOTICES: Final = frozenset({"app_removed", "app_roles", "person_saved", "person_removed"})


def _page(request: Request, portal: PortalDep, service: AdminServiceDep, session: AdminSession, *,
          notice: str | None = None, status_filter: str = "all", q: str = "") -> Response:
    """Die Verwaltungsseite rendern.

    :param request: Anfrage
    :param portal: Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session des Admins
    :param notice: Schlüssel einer Erfolgsmeldung
    :param status_filter: Filter der App-Übersicht
    :param q: Suchtext der App-Übersicht
    :return: Die Seite
    :rtype: Response
    """
    return portal.views.page(
        request, "pages/admin.html", title=portal.t("admin.title"), session=session,
        app_list=service.search_apps(status_filter, q), can_manage_apps=service.can_manage_apps,
        notice=notice if notice in NOTICES else None,
    )


def _app_page(request: Request, portal: PortalDep, service: AdminServiceDep, session: AdminSession, slug: str, *,
              notice: str | None = None, error: str | None = None, selected: list[str] | None = None,
              status_code: int = 200) -> Response:
    """Die Seite einer App rendern.

    :param request: Anfrage
    :param portal: Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session des Admins
    :param slug: Name der App
    :param notice: Schlüssel einer Erfolgsmeldung
    :param error: Schlüssel eines Fehlertexts
    :param selected: Gewählte Rollen nach einer ungültigen Eingabe, sonst gelten die gespeicherten
    :param status_code: HTTP-Status der Antwort
    :return: Die Seite
    :rtype: Response
    :raises NotFoundError: Falls es die App nicht gibt
    """
    app = service.find_app(slug)
    return portal.views.page(
        request, "pages/admin_app.html", title=app.name, session=session, status_code=status_code, app=app,
        roles=service.role_vocabulary, selected=app.roles if selected is None else selected,
        can_manage_apps=service.can_manage_apps, notice=notice if notice in NOTICES else None, error=error,
    )


@router.get("", response_class=HTMLResponse)
def admin(request: Request, portal: PortalDep, service: AdminServiceDep, session: AdminSession,
          notice: str | None = None, status_filter: str = Query("all", alias="filter"), q: str = "") -> Response:
    """Verwaltungsseite: alle Apps als Karten mit Filter und Suche.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session mit Rolle platform-admin
    :param notice: Schlüssel der Meldung nach einer Änderung
    :param status_filter: Filter der App-Übersicht (``?filter=``)
    :param q: Suchtext der App-Übersicht
    :return: Die Seite
    :rtype: Response
    """
    logger.debug("sub={}", session.sub)
    return _page(request, portal, service, session, notice=notice, status_filter=status_filter, q=q)


@router.get("/protokoll", response_class=HTMLResponse)
def audit_log(request: Request, portal: PortalDep, service: AuditServiceDep, session: AdminSession,
              vor: int | None = None) -> Response:
    """Änderungsprotokoll: wer hat wann eine App, Rolle oder Freigabe geändert, neueste zuerst (HKA-141).

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service des Protokolls
    :param session: Session mit Rolle platform-admin
    :param vor: Nur Einträge vor dieser laufenden Nummer (Link „Ältere Einträge“)
    :return: Die Seite
    :rtype: Response
    """
    logger.debug("sub={}", session.sub)
    response = portal.views.page(request, "pages/audit.html", title=portal.t("audit.title"), session=session,
                                 log=service.find_page(vor), first_page=vor is None)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/apps/{slug}", response_class=HTMLResponse)
def app_detail(request: Request, slug: str, portal: PortalDep, service: AdminServiceDep, session: AdminSession,
               notice: str | None = None) -> Response:
    """Eine App verwalten: Rollen wählen, Angaben ansehen, entfernen.

    :param request: Injiziertes Request-Objekt
    :param slug: Name der App
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session mit Rolle platform-admin
    :param notice: Schlüssel der Meldung nach einer Änderung
    :return: Die Seite
    :rtype: Response
    :raises NotFoundError: Falls es die App nicht gibt
    """
    return _app_page(request, portal, service, session, slug, notice=notice)


@router.post("/apps/{slug}/remove")
def remove_app(slug: str, service: AdminServiceDep, session: AdminSession, csrf: str = Form("")) -> Response:
    """Eine App stilllegen.

    :param slug: Name der App
    :param service: Service der Verwaltungsseite
    :param session: Session mit Rolle platform-admin
    :param csrf: CSRF-Token aus dem Formular
    :return: Redirect auf die Verwaltungsseite
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    :raises NotFoundError: Falls es die App nicht gibt
    """
    check_csrf(session, csrf)
    service.remove_app(slug, session)
    return RedirectResponse("/_portal/admin?notice=app_removed", status_code=303)


@router.post("/apps/{slug}/roles")
def set_app_roles(request: Request, slug: str, portal: PortalDep, service: AdminServiceDep, session: AdminSession,
                  csrf: str = Form(""), roles: list[str] = Form(default_factory=list)) -> Response:
    """Die Rollen einer App ändern.

    :param request: Injiziertes Request-Objekt
    :param slug: Name der App
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session mit Rolle platform-admin
    :param csrf: CSRF-Token aus dem Formular
    :param roles: Gewählte Rollen
    :return: Redirect auf die Seite der App, bei ungültiger Eingabe dieselbe Seite mit Fehler (422)
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    :raises NotFoundError: Falls es die App nicht gibt
    """
    check_csrf(session, csrf)
    try:
        service.set_app_roles(slug, roles, session)
    except InvalidInputError as exc:
        return _app_page(request, portal, service, session, slug, error=exc.key, selected=roles, status_code=422)
    return RedirectResponse(f"/_portal/admin/apps/{slug}?notice=app_roles", status_code=303)


def _person_page(request: Request, portal: PortalDep, service: AdminServiceDep, session: AdminSession, sub: str, *,
                 notice: str | None = None, error: str | None = None, rights: list[str] | None = None,
                 roles: list[str] | None = None, status_code: int = 200) -> Response:
    """Die Seite einer Person rendern.

    :param request: Anfrage
    :param portal: Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session des Admins
    :param sub: Subject der Person im IdP
    :param notice: Schlüssel einer Erfolgsmeldung
    :param error: Schlüssel eines Fehlertexts
    :param rights: Gewählte Rechte nach einer ungültigen Eingabe, sonst gelten die gespeicherten
    :param roles: Gewählte weitere Rollen nach einer ungültigen Eingabe, sonst gelten die gespeicherten
    :param status_code: HTTP-Status der Antwort
    :return: Die Seite
    :rtype: Response
    :raises InvalidInputError: Falls das Subject leer oder zu lang ist
    """
    people = portal.people_service
    person = people.find(sub)
    saved = [key for key, right in (("apps", person.create_apps), ("docs", person.edit_docs)) if right.granted]
    return portal.views.page(
        request, "pages/person.html", title=person.name, session=session, status_code=status_code, person=person,
        rights=saved if rights is None else rights, extra=person.extra_roles if roles is None else roles,
        roles=people.extra_role_choices(person), can_grant_apps=people.can_grant_apps,
        can_grant_docs=people.can_grant_docs, has_extra_roles=people.has_extra_roles,
        can_remove=people.tracks_visits and (service.can_manage_grants or not service.has_grants),
        can_manage_grants=service.can_manage_grants, notice=notice if notice in NOTICES else None, error=error,
    )


@router.get("/personen", response_class=HTMLResponse)
def people(request: Request, portal: PortalDep, session: AdminSession,
           right_filter: str = Query("all", alias="filter"), q: str = "", page: int = Query(1, alias="seite"),
           notice: str | None = None) -> Response:
    """Alle Personen, die das Portal kennt, mit ihren Rechten.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param session: Session mit Rolle platform-admin
    :param right_filter: Filter der Liste (``?filter=``)
    :param q: Suchtext
    :param page: Nummer der Seite (``?seite=``)
    :param notice: Schlüssel der Meldung nach einer Änderung
    :return: Die Seite
    :rtype: Response
    """
    return portal.views.page(request, "pages/people.html", title=portal.t("people.title"), session=session,
                             p=portal.people_service.search(right_filter, q, page), error=None,
                             notice=notice if notice in NOTICES else None, tracks_visits=portal.people_service.tracks_visits)


@router.get("/person", response_class=HTMLResponse)
def person_detail(request: Request, portal: PortalDep, service: AdminServiceDep, session: AdminSession, sub: str = "",
                  notice: str | None = None) -> Response:
    """Eine Person: Rechte und weitere Rollen. Das Subject steht in der Abfrage, weil es jedes Zeichen enthalten darf.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session mit Rolle platform-admin
    :param sub: Subject der Person im IdP
    :param notice: Schlüssel der Meldung nach einer Änderung
    :return: Die Seite, bei ungültigem oder unbekanntem Subject die Liste mit Fehler (422)
    :rtype: Response
    """
    try:
        return _person_page(request, portal, service, session, sub, notice=notice)
    except InvalidInputError as exc:
        return _people_error(request, portal, session, exc.key)


@router.post("/person")
def save_person(request: Request, portal: PortalDep, service: AdminServiceDep, session: AdminSession,
                csrf: str = Form(""), sub: str = Form(""), rights: list[str] = Form(default_factory=list),
                roles: list[str] = Form(default_factory=list)) -> Response:
    """Rechte und weitere Rollen einer Person speichern.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param service: Service der Verwaltungsseite
    :param session: Session mit Rolle platform-admin
    :param csrf: CSRF-Token aus dem Formular
    :param sub: Subject der Person im IdP
    :param rights: Eingeschaltete Rechte: ``apps`` und ``docs``
    :param roles: Weitere zusätzliche Rollen
    :return: Redirect auf die Seite der Person, bei ungültiger Eingabe die Seite mit Fehler (422, 403)
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    """
    logger.debug("sub={}", session.sub)
    check_csrf(session, csrf)
    try:
        portal.people_service.save(sub, rights, roles, session)
    except InvalidInputError as exc:
        if exc.key in ("grant_sub", "person_unknown"):
            return _people_error(request, portal, session, exc.key)
        return _person_page(request, portal, service, session, sub, error=exc.key, rights=rights, roles=roles,
                            status_code=422)
    except DocsReadOnlyError:
        return _person_page(request, portal, service, session, sub, error="maintainer_read_only", status_code=403)
    return RedirectResponse(f"/_portal/admin/person?sub={quote(sub.strip(), safe='')}&notice=person_saved", status_code=303)


@router.post("/person/remove")
def remove_person(request: Request, portal: PortalDep, session: AdminSession, csrf: str = Form(""),
                  sub: str = Form("")) -> Response:
    """Eine Person aus der Liste nehmen und ihre hier vergebenen Rechte löschen.

    :param request: Injiziertes Request-Objekt
    :param portal: Injizierter Portal-Kontext
    :param session: Session mit Rolle platform-admin
    :param csrf: CSRF-Token aus dem Formular
    :param sub: Subject der Person im IdP
    :return: Redirect auf die Liste, bei unbekannter Person die Liste mit Fehler (422)
    :rtype: Response
    :raises InvalidCsrfError: Falls das CSRF-Token nicht passt
    """
    check_csrf(session, csrf)
    try:
        portal.people_service.remove(sub, session)
    except InvalidInputError as exc:
        return _people_error(request, portal, session, exc.key)
    return RedirectResponse("/_portal/admin/personen?notice=person_removed", status_code=303)


def _people_error(request: Request, portal: PortalDep, session: AdminSession, error: str) -> Response:
    """Die Personenliste mit einer Fehlermeldung rendern.

    :param request: Anfrage
    :param portal: Portal-Kontext
    :param session: Session des Admins
    :param error: Schlüssel des Fehlertexts
    :return: Die Seite mit Status 422
    :rtype: Response
    """
    return portal.views.page(request, "pages/people.html", title=portal.t("people.title"), session=session,
                             p=portal.people_service.search(), error=error, notice=None,
                             tracks_visits=portal.people_service.tracks_visits, status_code=422)
