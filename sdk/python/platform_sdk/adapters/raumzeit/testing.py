"""Raumzeit für Tests der App: Räume und wöchentliche Belegung im Speicher, ohne Adapter.

Verhält sich wie der Raumzeit-Adapter (gleiche Antworten, gleiche Fehlertypen). Ohne Angaben gelten die Testdaten
aus ``fixtures/testdaten.json``; dieselben nutzt ``make dev`` ohne Adapter.

Beispiel (pytest)::

    from platform_sdk.adapters.raumzeit import errors
    from platform_sdk.adapters.raumzeit.testing import FakeRaumzeit

    fake = FakeRaumzeit().install(portal)            # Testdaten aus fixtures/testdaten.json
    fake.fail = (423, errors.NOT_RELEASED)           # nächster Aufruf scheitert so
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from ...context import current_user
from ...errors import AdapterError
from ..transport import BACKEND_UNAVAILABLE, NO_USER_CONTEXT
from .client import RaumzeitClient
from .errors import INVALID, NOT_FOUND, NOT_RELEASED

TESTDATEN = Path(__file__).parent / "fixtures" / "testdaten.json"
_ROOMS = re.compile(r"/raumzeit/gebaeude/([^/]+)/raeume")
_BOOKINGS = re.compile(r"/raumzeit/raeume/([^/]+)/belegung")


def _building(room: str) -> str:
    return room.split("-", 1)[0].upper()


class FakeRaumzeit:
    """``raeume``: Liste von Räumen (wie ``Room``). ``belegung``: Liste von Terminen mit ``wochentag`` (0 = Montag),
    ``raum``, ``beginn``, ``ende``, ``veranstaltung``; sie gelten jede Woche. ``nicht_freigegeben``: Räume, deren Plan
    mit 423 scheitert. ``fail = (status, type)`` wie bei FakeBwSync: dann scheitert jeder Aufruf so.
    """

    def __init__(self, raeume: list[dict[str, Any]] | None = None, belegung: list[dict[str, Any]] | None = None,
                 nicht_freigegeben: list[str] | None = None) -> None:
        data = json.loads(TESTDATEN.read_text(encoding="utf-8")) if raeume is None else {}
        self.raeume = raeume if raeume is not None else data["raeume"]
        self.belegung = belegung if belegung is not None else data.get("belegung", [])
        self.nicht_freigegeben = set(nicht_freigegeben if nicht_freigegeben is not None
                                     else data.get("nicht_freigegeben", []))
        self.calls: list[tuple[str, str, Any]] = []
        self.fail: tuple[int, str | None] | None = None
        self._installed: tuple[Any, Any] | None = None

    def client(self) -> RaumzeitClient:
        return RaumzeitClient(self)

    def install(self, portal: Any) -> FakeRaumzeit:
        self._installed = (portal, portal.adapters.raumzeit)
        portal.adapters.raumzeit = self.client()
        return self

    def uninstall(self) -> None:
        if self._installed:
            portal, original = self._installed
            portal.adapters.raumzeit = original
            self._installed = None

    async def get(self, path: str, params: dict[str, str] | None) -> Any:
        if current_user.get() is None:
            raise AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.")
        self.calls.append(("GET", path, params))
        if self.fail:
            status, kind = self.fail
            raise AdapterError(status, kind or BACKEND_UNAVAILABLE, "Fake")
        params = params or {}
        if match := _ROOMS.fullmatch(path):
            building = match.group(1).upper()
            return {"gebaeude": building, "raeume": self._rooms_of(building)}
        if match := _BOOKINGS.fullmatch(path):
            room = match.group(1)
            return {"raum": room, "datum": params["datum"], "belegungen": self._bookings(room, params["datum"])}
        if path == "/raumzeit/raeume/frei":
            start, end = params["von"], params["bis"]
            if start >= end:
                raise AdapterError(422, INVALID, "Fake")
            building = params["gebaeude"].upper()
            rooms = self._rooms_of(building)
            free = [room for room in rooms
                    if all(b["ende"] <= start or b["beginn"] >= end
                           for b in self._bookings(room["name"], params["datum"]))]
            return {"gebaeude": building, "datum": params["datum"], "von": start, "bis": end, "raeume": free}
        raise AssertionError(f"unerwarteter Aufruf GET {path}")

    def _rooms_of(self, building: str) -> list[dict[str, Any]]:
        rooms = sorted((r for r in self.raeume if _building(r["name"]) == building), key=lambda r: r["name"])
        if not rooms:
            raise AdapterError(404, NOT_FOUND, "Fake")
        return rooms

    def _bookings(self, room: str, day: str) -> list[dict[str, str]]:
        if not any(r["name"] == room for r in self.raeume):
            raise AdapterError(404, NOT_FOUND, "Fake")
        if room in self.nicht_freigegeben:
            raise AdapterError(423, NOT_RELEASED, "Fake")
        weekday = date.fromisoformat(day).weekday()
        found = [b for b in self.belegung if b["raum"] == room and b["wochentag"] == weekday]
        return [{"beginn": b["beginn"], "ende": b["ende"], "veranstaltung": b["veranstaltung"]}
                for b in sorted(found, key=lambda b: (b["beginn"], b["ende"]))]
