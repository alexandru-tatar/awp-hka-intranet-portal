"""AuditService: Änderungsprotokoll der Verwaltungsseite lesen (HKA-141), nur für platform-admin.

Der Service liest nur. Geschrieben wird das Protokoll von :class:`AdminService` und :class:`DocWriteService` bei jeder
erfolgreichen Änderung; ändern oder löschen lässt sich ein Eintrag nicht.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Final

from ..core.i18n import current_language
from ..registry import AuditEntry, AuditLog
from .monitor_service import BERLIN

#: So viele Einträge zeigt die Seite auf einmal; ältere über „Ältere Einträge“.
PAGE_SIZE: Final = 100


@dataclass(frozen=True, slots=True)
class AuditEntryDTO:
    """Ein Eintrag, wie die Protokollseite ihn zeigt.

    :ivar id: Laufende Nummer
    :ivar iso: Zeitpunkt als ISO 8601 (für ``<time datetime>``)
    :ivar when: Zeitpunkt in deutscher Zeit, in der Sprache der Person formatiert
    :ivar actor_name: Name der Person, die geändert hat
    :ivar actor_sub: Subject dieser Person
    :ivar action: Art der Änderung (``app_remove``, ``app_roles``, ``grant_set``, ``grant_delete``,
        ``maintainer_add``, ``maintainer_remove``)
    :ivar kind: Art des Objekts: ``app`` oder ``person``
    :ivar object: Slug der App oder Subject der Person
    :ivar object_label: Anzeigename des Objekts, ``None`` falls unbekannt
    :ivar old: Wert vorher, ``None`` falls es ihn nicht gab
    :ivar new: Wert nachher, ``None`` falls es ihn nicht mehr gibt
    """
    id: int
    iso: str
    when: str
    actor_name: str
    actor_sub: str
    action: str
    kind: str
    object: str
    object_label: str | None
    old: tuple[str, ...] | None
    new: tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class AuditPageDTO:
    """Eine Seite des Protokolls.

    :ivar enabled: ``False``, wenn kein Protokoll eingerichtet ist (``registry.audit_db``)
    :ivar entries: Einträge, neueste zuerst
    :ivar older: Laufende Nummer für den Link „Ältere Einträge“, ``None`` wenn es keine älteren gibt
    """
    enabled: bool
    entries: tuple[AuditEntryDTO, ...] = ()
    older: int | None = None


class AuditService:
    """Liest das Änderungsprotokoll seitenweise."""

    def __init__(self, audit: AuditLog | None, *, page_size: int = PAGE_SIZE) -> None:
        """Konstruktor.

        :param audit: Änderungsprotokoll, ``None`` ohne ``registry.audit_db``
        :param page_size: Einträge je Seite
        """
        self._audit = audit
        self._page_size = page_size

    def find_page(self, before: int | None = None) -> AuditPageDTO:
        """Die neuesten Einträge, auf Wunsch nur ältere als ``before``.

        :param before: Nur Einträge mit kleinerer laufender Nummer
        :return: Die Seite
        :rtype: AuditPageDTO
        """
        if self._audit is None:
            return AuditPageDTO(enabled=False)
        rows = self._audit.entries(limit=self._page_size + 1, before=before)
        more = len(rows) > self._page_size
        rows = rows[:self._page_size]
        return AuditPageDTO(enabled=True, entries=tuple(_dto(row) for row in rows),
                            older=rows[-1].id if more and rows else None)


def _dto(entry: AuditEntry) -> AuditEntryDTO:
    moment = datetime.fromtimestamp(entry.at, timezone.utc)
    local = moment.astimezone(BERLIN)
    when = f"{local:%d.%m.%Y, %H:%M:%S}" if current_language.get() == "de" else f"{local:%Y-%m-%d %H:%M:%S}"
    return AuditEntryDTO(
        id=entry.id, iso=moment.isoformat(timespec="seconds"), when=when, actor_name=entry.actor_name,
        actor_sub=entry.actor_sub, action=entry.action, kind="app" if entry.action.startswith("app_") else "person",
        object=entry.object, object_label=entry.object_label, old=entry.old_value, new=entry.new_value,
    )
