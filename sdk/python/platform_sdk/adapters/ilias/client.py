"""ILIAS: alle Aufrufe des ILIAS-Adapters (Beschreibung: README.md in diesem Ordner)."""

from __future__ import annotations

from pydantic import ValidationError

from ...errors import AdapterError
from ..transport import CONTRACT_VIOLATION, Transport
from .models import CourseList, FileInfo, NewFiles, ObjectList, Overview, RecentFiles

MAX_DOWNLOAD = 10 * 1024 * 1024  # Grenze des Adapters; mehr liefert er nie (ilias-too-large)


def _ref(ref_id: int) -> None:
    if isinstance(ref_id, bool) or not isinstance(ref_id, int) or ref_id < 1:
        raise ValueError("ref_id muss eine positive ganze Zahl sein.")


def _days(days: int) -> None:
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
        raise ValueError("days muss zwischen 1 und 90 liegen.")


def _checked(model, data):
    try:
        return model.model_validate(data)
    except ValidationError:
        raise AdapterError(502, CONTRACT_VIOLATION, "") from None


class IliasClient:
    """ILIAS der angemeldeten Person (über den ILIAS-Adapter, Recht ``ilias:read``): Kurse, Übersicht mit neuen
    Dateien, Inhalt von Kursen, Gruppen und Ordnern, neue Dateien, Datei-Infos und Download.

    Die Person bestimmt der Adapter aus dem Ausweis, nie die App. Grenze ist ihr Leserecht in ILIAS. Fehler kommen als
    :class:`AdapterError`; ``type`` nennt den Fall, z. B. ``ilias-no-account``, ``ilias-not-found``,
    ``ilias-forbidden``, ``ilias-too-large``.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    async def courses(self) -> CourseList:
        """Eigene Kurse, nach Titel sortiert."""
        data = await self._t.get("/ilias/kurse", None)
        try:
            return CourseList.model_validate(data)
        except ValidationError:
            raise AdapterError(502, CONTRACT_VIOLATION, "") from None

    async def overview(self, days: int = 7) -> Overview:
        """Alle eigenen Kurse mit ihren neuen Dateien der letzten ``days`` Tage (1–90) in einem Aufruf, Kurse nach Titel.
        Statt ``courses()`` und je Kurs ``new_files()``. Scheitert nur ein Kurs, gelingt der Aufruf trotzdem: Der Kurs
        hat dann ``problem`` und keine Dateien."""
        _days(days)
        return _checked(Overview, await self._t.get("/ilias/uebersicht", {"tage": str(days)}))

    async def new_files(self, ref_id: int, *, days: int = 7) -> NewFiles:
        """Dateien eines eigenen Kurses, in den letzten ``days`` Tagen (1–90) angelegt oder geändert, neueste zuerst."""
        if isinstance(ref_id, bool) or not isinstance(ref_id, int) or ref_id < 1:
            raise ValueError("ref_id muss eine positive ganze Zahl sein.")
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
            raise ValueError("days muss zwischen 1 und 90 liegen.")
        data = await self._t.get(f"/ilias/kurse/{ref_id}/neue-dateien", {"tage": str(days)})
        try:
            return NewFiles.model_validate(data)
        except ValidationError:
            raise AdapterError(502, CONTRACT_VIOLATION, "") from None

    async def contents(self, ref_id: int) -> ObjectList:
        """Direkter Inhalt eines Kurses, einer Gruppe oder eines Ordners (eine Ebene), nach Titel sortiert."""
        _ref(ref_id)
        return _checked(ObjectList, await self._t.get(f"/ilias/objekte/{ref_id}/inhalt", None))

    async def recent_files(self, ref_id: int, *, days: int = 7) -> RecentFiles:
        """Dateien unterhalb eines Kurses, einer Gruppe oder eines Ordners, in den letzten ``days`` Tagen (1–90)
        angelegt oder geändert, neueste zuerst."""
        _ref(ref_id)
        _days(days)
        return _checked(RecentFiles, await self._t.get(f"/ilias/objekte/{ref_id}/neue-dateien", {"tage": str(days)}))

    async def file_info(self, ref_id: int) -> FileInfo:
        """Name, Größe, Typ und Version einer Datei, ohne Inhalt (z. B. für den Dateinamen beim Download)."""
        _ref(ref_id)
        return _checked(FileInfo, await self._t.get(f"/ilias/dateien/{ref_id}", None))

    async def download(self, ref_id: int, *, max_bytes: int = MAX_DOWNLOAD) -> bytes:
        """Inhalt der veröffentlichten Version als Bytes; größer als 10 MB → ``ilias-too-large`` (Adapter), größer als
        ``max_bytes`` → ``download-too-large`` (SDK). Dateiname und Typ: :meth:`file_info`."""
        _ref(ref_id)
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError("max_bytes muss eine nichtnegative ganze Zahl sein.")
        return await self._t.get_bytes(f"/ilias/dateien/{ref_id}/inhalt", max_bytes=max_bytes)
