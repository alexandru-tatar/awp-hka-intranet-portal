"""Matrix: alle Aufrufe des Matrix-Adapters (Beschreibung: README.md in diesem Ordner)."""

from __future__ import annotations

import re
from urllib.parse import quote

from pydantic import BaseModel, ValidationError

from ...errors import AdapterError
from ..transport import CONTRACT_VIOLATION, Transport
from .models import MAX_LIMIT, MAX_TEXT, MessageList, RoomList, RoomView

ROOM_ID = re.compile(r"![A-Za-z0-9._=+-]{1,200}:[A-Za-z0-9.-]{1,255}(:[0-9]{1,5})?")


class MatrixClient:
    """Matrix-Nachrichten der angemeldeten Person (über den Matrix-Adapter): lesen mit Recht ``matrix:read``, Text
    senden mit ``matrix:send``.

    Die Person ist immer die angemeldete; eine andere lässt sich nicht wählen. Falsche Eingaben (``limit``, Raum-ID,
    Text) sind ein :class:`ValueError`, bevor etwas gesendet wird. Fehler des Adapters kommen als
    :class:`AdapterError`, z. B. ``matrix-no-account`` oder ``matrix-encrypted``.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    @staticmethod
    def _limit(limit: int) -> str:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit muss eine ganze Zahl von 1 bis {MAX_LIMIT} sein.")
        return str(limit)

    @staticmethod
    def _room(raum_id: str) -> str:
        if not isinstance(raum_id, str) or not ROOM_ID.fullmatch(raum_id):
            raise ValueError("Raum-ID hat nicht das erwartete Format.")
        return "/matrix/raeume/" + quote(raum_id, safe="")

    async def _read(self, model: type[BaseModel], path: str, params: dict[str, str] | None = None):
        data = await self._t.get(path, params)
        try:
            return model.model_validate(data)
        except ValidationError:
            raise AdapterError(502, CONTRACT_VIOLATION, "") from None

    async def new_messages(self, limit: int = 20) -> MessageList:
        """Räume mit ungelesenen Nachrichten, je Raum bis zu ``limit`` neue Nachrichten. Kein Konto: 404."""
        return await self._read(MessageList, "/matrix/nachrichten", {"limit": self._limit(limit)})

    async def rooms(self) -> RoomList:
        """Alle Räume der Person, zuletzt aktive zuerst, ohne Nachrichten."""
        return await self._read(RoomList, "/matrix/raeume")

    async def room(self, raum_id: str, limit: int = 30) -> RoomView:
        """Ein Raum mit den letzten ``limit`` Nachrichten, auch eigenen. Unbekannt oder nicht Mitglied: 404."""
        return await self._read(RoomView, self._room(raum_id), {"limit": self._limit(limit)})

    async def send(self, raum_id: str, text: str) -> None:
        """Text in einen Raum senden (Recht ``matrix:send``). Verschlüsselter Raum: 409 ``matrix-encrypted``."""
        path = self._room(raum_id) + "/nachrichten"
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise ValueError(f"text muss 1 bis {MAX_TEXT} Zeichen haben.")
        await self._t.send("POST", path, {"text": text})
