"""Matrix für Tests der App: Räume und Nachrichten je Person im Speicher, ohne Adapter.

Verhält sich wie der Matrix-Adapter (gleiche Antworten, gleiche Fehlertypen), auch beim Senden. Ohne Angaben gelten
die Testdaten aus ``fixtures/testdaten.json``; dieselben nutzt ``make dev`` ohne Adapter.

Beispiel (pytest)::

    from platform_sdk.adapters.matrix import errors
    from platform_sdk.adapters.matrix.testing import FakeMatrix

    fake = FakeMatrix().install(portal)              # Testdaten aus fixtures/testdaten.json
    fake.fail = (404, errors.NO_ACCOUNT)             # nächster Aufruf scheitert so
    fake.sent                                        # gesendete Nachrichten: [(raum_id, text)]
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from ...context import current_user
from ...errors import AdapterError
from ..transport import BACKEND_UNAVAILABLE, NO_USER_CONTEXT
from .client import MatrixClient
from .errors import ENCRYPTED, INVALID, NO_ACCOUNT, NOT_FOUND
from .models import MAX_TEXT

TESTDATEN = Path(__file__).parent / "fixtures" / "testdaten.json"
ROOMS = "/matrix/raeume"
_dev: FakeMatrix | None = None


def dev_fake() -> FakeMatrix:
    """Ein Fake für ``make dev`` (FixtureTransport): Gesendetes bleibt bis zum Neustart sichtbar."""
    global _dev
    if _dev is None:
        _dev = FakeMatrix()
    return _dev


class FakeMatrix:
    """``daten`` wie ``fixtures/testdaten.json``: ``personen`` (``sub`` → ``name``, ``raeume`` und optional
    ``spaces``). Ein Raum hat ``id``, ``name``, ``ungelesen``, ``verschluesselt`` und ``nachrichten`` (neueste zuerst,
    je mit ``eigene``). Neu sind die fremden unter den ersten ``ungelesen`` Nachrichten. Ein Space hat ``id``,
    ``name`` und ``raeume`` (Raum-IDs); ein Space ist kein Raum (``room``/``send`` auf seine ID: 404). Eine Person, die fehlt, hat kein Matrix-Konto (404
    ``matrix-no-account``). ``fail = (status, type)`` wie bei FakeBwSync: dann scheitert jeder Aufruf so.
    """

    def __init__(self, daten: dict[str, Any] | None = None) -> None:
        self.daten = daten if daten is not None else json.loads(TESTDATEN.read_text(encoding="utf-8"))
        self.calls: list[tuple[str, str, Any]] = []
        self.sent: list[tuple[str, str]] = []
        self.fail: tuple[int, str | None] | None = None
        self._installed: tuple[Any, Any] | None = None

    def client(self) -> MatrixClient:
        return MatrixClient(self)

    def install(self, portal: Any) -> FakeMatrix:
        self._installed = (portal, portal.adapters.matrix)
        portal.adapters.matrix = self.client()
        return self

    def uninstall(self) -> None:
        if self._installed:
            portal, original = self._installed
            portal.adapters.matrix = original
            self._installed = None

    def _person(self, method: str, path: str, data: Any) -> dict:
        user = current_user.get()
        if user is None:
            raise AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.")
        self.calls.append((method, path, data))
        if self.fail:
            status, kind = self.fail
            raise AdapterError(status, kind or BACKEND_UNAVAILABLE, "Fake")
        person = self.daten["personen"].get(user.sub)
        if person is None:
            raise AdapterError(404, NO_ACCOUNT, "Fake")
        return person

    @staticmethod
    def _sorted(person: dict) -> list[dict]:
        def newest(room: dict) -> float:
            return max((datetime.fromisoformat(m["zeit"]).timestamp() for m in room["nachrichten"]), default=0)
        return sorted(person["raeume"], key=newest, reverse=True)

    @staticmethod
    def _room(person: dict, path: str) -> dict:
        raum_id = unquote(path.removeprefix(ROOMS + "/").split("/")[0])
        for room in person["raeume"]:
            if room["id"] == raum_id:
                return room
        raise AdapterError(404, NOT_FOUND, "Fake")

    @staticmethod
    def _summary(room: dict) -> dict:
        return {key: room[key] for key in ("id", "name", "ungelesen", "verschluesselt")}

    def _with_spaces(self, person: dict, room: dict) -> dict:
        spaces = [s for s in person.get("spaces", []) if room["id"] in s["raeume"]]
        ordered = sorted(spaces, key=lambda s: (s["name"] or "", s["id"]))
        return {**self._summary(room), "spaces": [{"id": s["id"], "name": s["name"]} for s in ordered]}

    async def get(self, path: str, params: dict[str, str] | None) -> Any:
        person = self._person("GET", path, params)
        rooms = self._sorted(person)
        if path == "/matrix/nachrichten":
            limit = int((params or {}).get("limit", "20"))
            result = []
            for room in rooms:
                if room["ungelesen"]:
                    new = [{k: m[k] for k in ("absender", "zeit", "text")}
                           for m in room["nachrichten"][:room["ungelesen"]] if not m["eigene"]]
                    result.append({**self._summary(room), "nachrichten": new[:limit]})
            return {"raeume": result}
        if path == ROOMS:
            return {"raeume": [self._with_spaces(person, room) for room in rooms]}
        if path.startswith(ROOMS + "/") and path.count("/") == 3:
            room = self._room(person, path)
            limit = int((params or {}).get("limit", "30"))
            return {**self._summary(room), "nachrichten": room["nachrichten"][:limit]}
        raise AssertionError(f"unerwarteter Aufruf GET {path}")

    async def send(self, method: str, path: str, body: Any | None = None) -> None:
        person = self._person(method, path, body)
        if method != "POST" or not path.startswith(ROOMS + "/") or not path.endswith("/nachrichten"):
            raise AssertionError(f"unerwarteter Aufruf {method} {path}")
        room = self._room(person, path)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise AdapterError(422, INVALID, "Fake")
        if room["verschluesselt"]:
            raise AdapterError(409, ENCRYPTED, "Fake")
        zeit = datetime.now(ZoneInfo("Europe/Berlin")).isoformat(timespec="seconds")
        room["nachrichten"].insert(0, {"absender": person.get("name") or "Ich", "zeit": zeit, "text": text,
                                       "eigene": True})
        room["ungelesen"] = 0  # wer schreibt, hat den Raum gelesen (wie die Simulation)
        self.sent.append((room["id"], text))
