"""Raumzeit: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder sind ein Fehler.

Die Feldnamen sind die des Adapters (``bezeichnung``, ``kapazitaet`` …). Zeiten sind ``"HH:MM"``, Daten
``"JJJJ-MM-TT"``.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

ROOM = r"^[A-Za-z]{1,4}-[A-Za-z0-9.]{1,10}$"
BUILDING = r"^[A-Z]{1,4}$"
TIME = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Room(_Strict):
    """Ein Raum: Name wie ``"E-103"``, Bezeichnung, Plätze und Raumart (jeweils ``None``, wenn Raumzeit sie nicht kennt)."""
    name: str = Field(pattern=ROOM)
    bezeichnung: str | None = Field(max_length=200)
    kapazitaet: int | None = Field(ge=0)
    art: str | None = Field(max_length=200)


class RoomList(_Strict):
    """Räume eines Gebäudes, nach Namen sortiert."""
    gebaeude: str = Field(pattern=BUILDING)
    raeume: list[Room] = Field(max_length=2000)


class Booking(_Strict):
    """Ein Termin: Beginn und Ende (``"HH:MM"``) und Veranstaltung (nie eine Person)."""
    beginn: str = Field(pattern=TIME)
    ende: str = Field(pattern=TIME)
    veranstaltung: str = Field(min_length=1, max_length=200)


class BookingList(_Strict):
    """Belegung eines Raums an einem Tag, nach Beginn sortiert."""
    raum: str = Field(pattern=ROOM)
    datum: str = Field(pattern=DATE)
    belegungen: list[Booking] = Field(max_length=500)


class FreeRooms(_Strict):
    """Räume eines Gebäudes ohne Termin im Zeitraum ``von``–``bis`` am ``datum``, nach Namen sortiert."""
    gebaeude: str = Field(pattern=BUILDING)
    datum: str = Field(pattern=DATE)
    von: str = Field(pattern=TIME)
    bis: str = Field(pattern=TIME)
    raeume: list[Room] = Field(max_length=2000)
