"""ILIAS: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder sind ein Fehler."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

LINK = r"^https://[^\s]+$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Course(_Strict):
    """Ein Kurs der Person (Mitglied, Tutor, Admin oder Besitzer). ``link`` führt nach ILIAS (baut der Adapter)."""
    ref_id: int = Field(ge=1)
    title: str = Field(max_length=255)
    link: str = Field(max_length=2048, pattern=LINK)


class CourseList(_Strict):
    """Kurse der Person, nach Titel sortiert (sortiert der Adapter)."""
    items: list[Course] = Field(max_length=500)


class NewFile(_Strict):
    """Eine Datei im Kurs. ``folder``: Ordner unterhalb des Kurses, von oben nach unten (leer: direkt im Kurs)."""
    ref_id: int = Field(ge=1)
    title: str = Field(max_length=255)
    folder: list[str] = Field(max_length=50)
    created: AwareDatetime
    updated: AwareDatetime
    size: int | None = Field(ge=0)
    extension: str | None = Field(max_length=20)
    link: str = Field(max_length=2048, pattern=LINK)


class NewFiles(_Strict):
    """Dateien eines Kurses, die in den letzten ``days`` Tagen angelegt oder geändert wurden, neueste zuerst."""
    course_ref_id: int = Field(ge=1)
    days: int = Field(ge=1, le=90)
    items: list[NewFile] = Field(max_length=2000)


PROBLEM = r"^[a-z][a-z0-9-]{0,63}$"


class CourseNews(_Strict):
    """Ein Kurs der Übersicht mit seinen neuen Dateien. ``problem``: warum es für diesen Kurs keine Liste gibt, sonst
    ``None``. Bekannt: ``ilias-forbidden``, ``ilias-not-found``, ``technical`` (Konstanten in ``errors``); einen
    anderen Wert wie ``technical`` behandeln. Ein Problem betrifft nur diesen Kurs."""
    course: Course
    files: list[NewFile] = Field(max_length=2000)
    problem: str | None = Field(pattern=PROBLEM)


class Overview(_Strict):
    """Alle eigenen Kurse mit ihren neuen Dateien der letzten ``days`` Tage, in einem Aufruf, Kurse nach Titel."""
    days: int = Field(ge=1, le=90)
    items: list[CourseNews] = Field(max_length=500)


TYPE = r"^[a-z]{2,10}$"
MEDIA = r"^[a-z]+/[a-z0-9.+-]+$"


class RecentFiles(_Strict):
    """Dateien unterhalb eines Objekts (Kurs, Gruppe, Ordner), in den letzten ``days`` Tagen angelegt oder geändert,
    neueste zuerst. ``folder`` der Dateien: Ordner unterhalb dieses Objekts."""
    ref_id: int = Field(ge=1)
    days: int = Field(ge=1, le=90)
    items: list[NewFile] = Field(max_length=2000)


class IliasObject(_Strict):
    """Ein Objekt in einem Kurs, einer Gruppe oder einem Ordner. ``type``: ILIAS-Typ, z. B. ``fold``, ``file``,
    ``grp``, ``exc``, ``webr``; ``size`` und ``extension`` nur bei Dateien."""
    ref_id: int = Field(ge=1)
    type: str = Field(pattern=TYPE)
    title: str = Field(max_length=255)
    description: str = Field(max_length=4000)
    created: AwareDatetime | None
    updated: AwareDatetime | None
    size: int | None = Field(ge=0)
    extension: str | None = Field(max_length=20)
    link: str = Field(max_length=2048, pattern=LINK)


class ObjectList(_Strict):
    """Direkter Inhalt eines Objekts (eine Ebene), nach Titel sortiert; nur, was die Person lesen darf."""
    ref_id: int = Field(ge=1)
    items: list[IliasObject] = Field(max_length=2000)


class FileInfo(_Strict):
    """Angaben zur veröffentlichten Version einer Datei, ohne Inhalt. ``filename`` ohne Pfad, ``media_type`` aus der
    festen Liste des Adapters (sonst ``application/octet-stream``)."""
    ref_id: int = Field(ge=1)
    title: str = Field(max_length=255)
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=0)
    media_type: str = Field(max_length=255, pattern=MEDIA)
    extension: str | None = Field(max_length=20)
    version: int = Field(ge=1)
    updated: AwareDatetime | None
    link: str = Field(max_length=2048, pattern=LINK)
