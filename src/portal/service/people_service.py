"""PeopleService: Personen und ihre Rechte für die Verwaltungsseite (nur platform-admin).

Bekannt ist, wer das Portal schon genutzt hat, wer eine Freigabe hat oder wer zusätzliche Rollen hat. Zwei Rechte prüft
das Portal selbst, sie gelten deshalb sofort: Apps anlegen (``grants_file``) und Dokumentation bearbeiten
(``editors.json``). Alle anderen zusätzlichen Rollen wertet erst das Anmeldesystem aus.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Final

from loguru import logger

from .admin_service import AdminService
from .app_creation_service import grantable_creator_role
from .doc_service import DocService
from .doc_write_service import DocWriteService
from .exceptions import AdminReadOnlyError, DocsReadOnlyError, InvalidInputError
from .person_names import LDAP_PREFIX, account_name, initials
from .profile_service import ProfileService
from .session_dto import SessionDTO

#: So viele Personen zeigt eine Seite der Liste.
PAGE_SIZE: Final = 10


@dataclass(frozen=True, slots=True)
class RightDTO:
    """Ein Recht einer Person.

    :ivar granted: Auf der Verwaltungsseite freigegeben
    :ivar via_login: Kommt aus einer Rolle der Anmeldung (Stand des letzten Besuchs), hier nicht änderbar
    """
    granted: bool
    via_login: bool

    @property
    def active(self) -> bool:
        """Ob die Person das Recht hat.

        :return: ``True`` bei einer Freigabe oder einer Rolle aus der Anmeldung
        :rtype: bool
        """
        return self.granted or self.via_login


@dataclass(frozen=True, slots=True)
class AdminPersonDTO:
    """Eine Person auf der Verwaltungsseite.

    :ivar sub: Subject des IdP
    :ivar name: Anzeigename, ohne Besuch das Subject
    :ivar last_seen: Letzter Besuch (ISO 8601), ``None`` ohne Besuch
    :ivar login_roles: Rollen aus der Anmeldung beim letzten Besuch
    :ivar extra_roles: Zusätzliche Rollen ohne die Rolle zum Anlegen von Apps
    :ivar create_apps: Recht, Apps anzulegen
    :ivar edit_docs: Recht, die Dokumentation zu bearbeiten
    :ivar newest_of_name: Mehrere Konten haben diesen Namen, und dieses wurde zuletzt benutzt
    """
    sub: str
    name: str
    last_seen: str | None
    login_roles: tuple[str, ...]
    extra_roles: tuple[str, ...]
    create_apps: RightDTO
    edit_docs: RightDTO
    newest_of_name: bool = False

    @property
    def account(self) -> str | None:
        """Woher das Konto kommt.

        :return: ``hka`` für das LDAP der Hochschule, ``local`` für ein Konto direkt im Anmeldesystem, ``None`` ohne Besuch
        :rtype: str | None
        """
        if self.last_seen is None:
            return None
        return "hka" if self.sub.startswith(LDAP_PREFIX) else "local"

    @property
    def initials(self) -> str:
        """Ein bis zwei Anfangsbuchstaben für das Namensfeld.

        :return: Anfangsbuchstaben des ersten und letzten Namens, ohne Titel wie ``Prof.``
        :rtype: str
        """
        return initials(self.name)

    @property
    def login(self) -> str | None:
        """RZ-Kürzel der Person.

        :return: Das Kürzel, ``None`` bei lokalen Konten
        :rtype: str | None
        """
        return account_name(self.sub)

    def matches(self, q: str) -> bool:
        """Ob der Suchtext zu Name oder Kürzel passt, ohne Kürzel zur Kennung.

        Die Kennung eines HKA-Kontos enthält eine lange Nummer. Sie zählt nur ganz, sonst träfe ein kurzer Suchtext alle.

        :param q: Suchtext
        :return: ``True`` bei einem Treffer
        :rtype: bool
        """
        account = self.login if self.sub.startswith(LDAP_PREFIX) else self.sub
        return q.casefold() in f"{self.name} {account or ''}".casefold() or q == self.sub


@dataclass(frozen=True, slots=True)
class PeoplePageDTO:
    """Eine Seite der Personenliste.

    :ivar people: Personen dieser Seite, nach Namen sortiert
    :ivar counts: Anzahl je Filter, ohne die Suche
    :ivar filter: Aktiver Filter
    :ivar q: Suchtext
    :ivar found: Anzahl der Treffer auf allen Seiten
    :ivar page: Nummer der Seite, ab 1
    :ivar pages: Anzahl der Seiten, mindestens 1
    """
    people: list[AdminPersonDTO]
    counts: dict[str, int]
    filter: str
    q: str
    found: int
    page: int
    pages: int

    @property
    def first(self) -> int:
        """Nummer des ersten Treffers dieser Seite.

        :return: Nummer ab 1, ``0`` ohne Treffer
        :rtype: int
        """
        return (self.page - 1) * PAGE_SIZE + 1 if self.found else 0

    @property
    def last(self) -> int:
        """Nummer des letzten Treffers dieser Seite.

        :return: Nummer ab 1, ``0`` ohne Treffer
        :rtype: int
        """
        return min(self.page * PAGE_SIZE, self.found)

    @property
    def numbers(self) -> list[int | None]:
        """Seitenzahlen zum Blättern: die erste, die letzte und die Nachbarn der aktuellen Seite.

        :return: Seitenzahlen, ``None`` steht für ausgelassene Seiten
        :rtype: list[int | None]
        """
        result: list[int | None] = []
        for number in range(1, self.pages + 1):
            if number in (1, self.pages) or abs(number - self.page) <= 1:
                result.append(number)
            elif result[-1] is not None:
                result.append(None)
        return result


class PeopleService:
    """Liest Personen und ändert ihre Rechte."""

    def __init__(self, admin: AdminService, docs: DocService, docs_write: DocWriteService, *,
                 creator_roles: tuple[str, ...], edit_roles: tuple[str, ...], extra_roles: bool = False,
                 profiles: ProfileService | None = None) -> None:
        """Konstruktor.

        :param admin: Service der Verwaltungsseite, hält die zusätzlichen Rollen
        :param docs: Lesender Service der Dokumentation, kennt Personen und Freigaben
        :param docs_write: Schreibender Service der Dokumentation
        :param creator_roles: Rollen, die Apps anlegen dürfen
        :param edit_roles: Rollen, die die Dokumentation bearbeiten dürfen
        :param extra_roles: Ob das Anmeldesystem weitere Rollen liest; sonst bietet die Seite sie nicht an
        :param profiles: Profilbilder; wer aus der Liste entfernt wird, verliert auch sein Bild
        """
        self._admin = admin
        self._docs = docs
        self._docs_write = docs_write
        self._profiles = profiles
        self._creator_roles = frozenset(creator_roles)
        self._edit_roles = frozenset(edit_roles)
        self.has_extra_roles: Final = extra_roles and admin.has_grants
        role = grantable_creator_role(creator_roles)
        self.creator_role: Final = role if role in admin.role_vocabulary else None

    @property
    def can_grant_apps(self) -> bool:
        """Ob das Recht, Apps anzulegen, hier vergeben werden kann.

        :return: ``True`` mit ``grants_file``, ``admin_write`` und einer passenden Rolle
        :rtype: bool
        """
        return self._admin.can_manage_grants and self.creator_role is not None

    @property
    def can_grant_docs(self) -> bool:
        """Ob das Recht, die Dokumentation zu bearbeiten, hier vergeben werden kann.

        :return: ``True`` mit Speicherordner der Dokumentation
        :rtype: bool
        """
        return self._docs.writable

    @property
    def tracks_visits(self) -> bool:
        """Ob das Portal sich merkt, wer schon da war.

        :return: ``True`` mit Speicherordner der Dokumentation
        :rtype: bool
        """
        return self._docs.writable

    def extra_role_choices(self, person: AdminPersonDTO) -> list[str]:
        """Weitere Rollen zur Auswahl: ohne die, für die es einen eigenen Schalter gibt.

        Eine Doku-Rolle, die die Person schon als zusätzliche Rolle hat, bleibt sichtbar, sonst ginge sie beim
        Speichern verloren.

        :param person: Die Person
        :return: Rollen aus dem Vokabular
        :rtype: list[str]
        """
        return [r for r in self._admin.role_vocabulary
                if r != self.creator_role and (r not in self._edit_roles or r in person.extra_roles)]

    def find_all(self) -> list[AdminPersonDTO]:
        """Alle bekannten Personen, nach Namen sortiert.

        :return: Die Personen
        :rtype: list[AdminPersonDTO]
        """
        seen = {p.sub: p for p in self._docs.find_people()}
        editors = {m.sub: m.name for m in self._docs.find_maintainers(tuple(self._edit_roles)) if m.added}
        grants = {g.sub: g.roles for g in self._admin.find_grants()}
        names = Counter(p.name.casefold() for p in seen.values())
        newest: dict[str, str] = {}
        for p in sorted(seen.values(), key=lambda p: p.last_seen):
            newest[p.name.casefold()] = p.sub
        result = []
        for sub in {**seen, **editors, **grants}:
            person = seen.get(sub)
            roles = frozenset(person.roles if person else ())
            extra = grants.get(sub, ())
            result.append(AdminPersonDTO(
                sub=sub, name=(person.name if person else editors.get(sub)) or sub,
                last_seen=person.last_seen if person else None, login_roles=tuple(sorted(roles)),
                extra_roles=tuple(r for r in extra if r != self.creator_role),
                create_apps=RightDTO(self.creator_role in extra, bool(self._creator_roles & roles)),
                edit_docs=RightDTO(sub in editors, bool(self._edit_roles & roles)),
                newest_of_name=bool(person) and names[person.name.casefold()] > 1 and newest[person.name.casefold()] == sub,
            ))
        return sorted(result, key=lambda p: (p.name.casefold(), p.sub))

    def find(self, sub: str) -> AdminPersonDTO:
        """Eine bekannte Person. Merkt sich das Portal keine Besuche (ohne ``docs.dir``), geht jedes Subject.

        :param sub: Subject des IdP
        :return: Die Person
        :rtype: AdminPersonDTO
        :raises InvalidInputError: Falls das Subject leer, zu lang oder unbekannt ist
        """
        sub = sub.strip()
        if not sub or len(sub) > 200:
            raise InvalidInputError("grant_sub")
        person = next((p for p in self.find_all() if p.sub == sub), None)
        if person is None and self.tracks_visits:
            raise InvalidInputError("person_unknown")
        no = RightDTO(False, False)
        return person or AdminPersonDTO(sub, sub, None, (), (), no, no)

    def search(self, right_filter: str = "all", q: str = "", page: int = 1) -> PeoplePageDTO:
        """Personenliste: nach Recht gefiltert, Suche in Name und Kürzel, seitenweise.

        :param right_filter: ``all``, ``apps``, ``docs`` oder ``extra`` (weitere Rollen); Unbekanntes gilt als ``all``
        :param q: Suchtext
        :param page: Nummer der Seite; zu große oder kleine Werte landen auf der nächsten gültigen
        :return: Die Seite
        :rtype: PeoplePageDTO
        """
        everyone = self.find_all()
        groups = {
            "all": everyone,
            "apps": [p for p in everyone if p.create_apps.active],
            "docs": [p for p in everyone if p.edit_docs.active],
        }
        if self.has_extra_roles:
            groups["extra"] = [p for p in everyone if p.extra_roles]
        right_filter = right_filter if right_filter in groups else "all"
        q = q.strip()[:100]
        found = [p for p in groups[right_filter] if p.matches(q)]
        pages = max(1, -(-len(found) // PAGE_SIZE))
        page = min(max(page, 1), pages)
        return PeoplePageDTO(
            people=found[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], counts={k: len(v) for k, v in groups.items()},
            filter=right_filter, q=q, found=len(found), page=page, pages=pages)

    def save(self, sub: str, rights: list[str], roles: list[str], admin: SessionDTO) -> None:
        """Rechte und weitere Rollen einer Person setzen. Nur was sich ändert, wird geschrieben und protokolliert.

        :param sub: Subject des IdP
        :param rights: Eingeschaltete Rechte: ``apps`` und ``docs``
        :param roles: Weitere zusätzliche Rollen
        :param admin: Plattform-Admin, für Log und Änderungsprotokoll
        :raises InvalidInputError: Bei ungültigem Subject oder unbekannter Rolle; dann ist nichts geändert
        :raises AdminReadOnlyError: Falls zusätzliche Rollen hier nicht geändert werden dürfen
        :raises DocsReadOnlyError: Falls die Dokumentation keinen Speicherordner hat
        """
        person = self.find(sub)
        sub = person.sub
        before = next((set(g.roles) for g in self._admin.find_grants() if g.sub == sub), set())
        # Ohne Auswahl auf der Seite bleiben weitere Rollen, wie sie sind.
        wanted = set(roles) if self.has_extra_roles else before - {self.creator_role}
        if "apps" in rights and not (person.create_apps.via_login and not person.create_apps.granted):
            if self.creator_role is None:
                raise AdminReadOnlyError
            wanted.add(self.creator_role)
        if not self._admin.can_manage_grants:  # gesperrte Schalter schickt der Browser nicht mit
            if wanted - before:
                raise AdminReadOnlyError
            wanted = before
        change_docs = ("docs" in rights) != person.edit_docs.granted and \
            not (person.edit_docs.via_login and not person.edit_docs.granted)
        # Erst alles prüfen, dann schreiben: ein Fehler soll keine halbe Änderung hinterlassen.
        if any(role not in self._admin.role_vocabulary for role in wanted):
            raise InvalidInputError("grant_roles_unknown")
        if change_docs and not self.can_grant_docs:
            raise DocsReadOnlyError
        if wanted != before:
            self._admin.set_grant(sub, sorted(wanted), admin, label=person.name if person.name != sub else None)
        if change_docs and "docs" in rights:
            self._docs_write.add_editor(admin, sub)
        elif change_docs:
            self._docs_write.remove_editor(admin, sub)

    def remove(self, sub: str, admin: SessionDTO) -> None:
        """Person aus der Liste nehmen und alle hier vergebenen Rechte löschen. Das Konto im Anmeldesystem bleibt.

        :param sub: Subject des IdP
        :param admin: Plattform-Admin, für Log und Änderungsprotokoll
        :raises InvalidInputError: Falls es die Person nicht gibt
        :raises AdminReadOnlyError: Falls die Person Rollen hat, die hier nicht geändert werden dürfen
        """
        person = self.find(sub)
        if any(g.sub == person.sub for g in self._admin.find_grants()):  # zuerst: scheitert es, bleibt alles wie es war
            self._admin.set_grant(person.sub, [], admin, label=person.name if person.name != person.sub else None)
        if person.edit_docs.granted:
            self._docs_write.remove_editor(admin, person.sub)
        self._docs_write.forget_person(person.sub)
        if self._profiles is not None:
            self._profiles.remove_avatar(person.sub)
        logger.info("admin_action action=remove_person sub={} admin={}", person.sub, admin.sub)
