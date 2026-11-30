"""Raumzeit: alle Aufrufe des Raumzeit-Adapters (Beschreibung: README.md in diesem Ordner)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from pydantic import BaseModel, ValidationError

from ...errors import AdapterError
from ..transport import CONTRACT_VIOLATION, Transport
from .models import BookingList, FreeRooms, RoomList

_ROOM = re.compile(r"[A-Za-z]{1,4}-[A-Za-z0-9.]{1,10}")
_BUILDING = re.compile(r"[A-Za-z]{1,4}")
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


class RaumzeitClient:
    """Räume, Belegung und freie Räume aus Raumzeit (über den Raumzeit-Adapter), nur lesend, Recht ``raumzeit:read``.

    Gebäude wie ``"E"``, Räume wie ``"E-103"``, Zeiten wie ``"10:00"``. Falsch geformte Eingaben sind ein
    :class:`ValueError`, bevor etwas gesendet wird (die App prüft Eingaben der Person vorher selbst). Fehler des
    Adapters kommen als :class:`AdapterError`, z. B. ``raumzeit-not-found`` oder ``raumzeit-not-released``.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    @staticmethod
    def _check(pattern: re.Pattern[str], value: object, what: str) -> str:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError(f"{what} hat nicht das erwartete Format.")
        return value

    @staticmethod
    def _day(value: object) -> str:
        if not isinstance(value, date):
            raise ValueError("Datum als datetime.date erwartet.")
        return value.isoformat()

    async def _read(self, model: type[BaseModel], path: str, params: dict[str, str] | None = None) -> Any:
        data = await self._t.get(path, params)
        try:
            return model.model_validate(data)
        except ValidationError:
            raise AdapterError(502, CONTRACT_VIOLATION, "") from None

    async def rooms(self, gebaeude: str) -> RoomList:
        """Alle Räume eines Gebäudes mit Bezeichnung und Kapazität. Gebäude ohne Räume: 404 ``raumzeit-not-found``."""
        building = self._check(_BUILDING, gebaeude, "Gebäude")
        return await self._read(RoomList, f"/raumzeit/gebaeude/{building}/raeume")

    async def bookings(self, raum: str, datum: date) -> BookingList:
        """Belegung eines Raums an einem Tag. Unbekannter Raum: 404, Plan nicht freigegeben: 423."""
        room = self._check(_ROOM, raum, "Raum")
        return await self._read(BookingList, f"/raumzeit/raeume/{room}/belegung", {"datum": self._day(datum)})

    async def free_rooms(self, gebaeude: str, datum: date, von: str, bis: str) -> FreeRooms:
        """Räume des Gebäudes ohne Termin zwischen ``von`` und ``bis``. ``von`` nicht vor ``bis``: 422 ``raumzeit-invalid``."""
        params = {
            "gebaeude": self._check(_BUILDING, gebaeude, "Gebäude"),
            "datum": self._day(datum),
            "von": self._check(_TIME, von, "Beginn"),
            "bis": self._check(_TIME, bis, "Ende"),
        }
        return await self._read(FreeRooms, "/raumzeit/raeume/frei", params)
