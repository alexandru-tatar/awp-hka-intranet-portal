"""Matrix: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder sind ein Fehler.

Die Feldnamen sind die des Adapters (``raeume``, ``ungelesen`` …). ``zeit`` ist ISO 8601 mit Offset
(``"2026-12-14T10:15:00+01:00"``).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

ROOM_ID = r"^![^:\s]{1,200}:[^\s]{1,255}$"
TIME = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}$"
MAX_LIMIT = 50
MAX_TEXT = 2000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Message(_Strict):
    """Eine neue Nachricht: Anzeigename des Absenders (sonst Matrix-ID), Zeit und Text (``None``: verschlüsselt)."""
    absender: str = Field(min_length=1, max_length=255)
    zeit: str = Field(pattern=TIME)
    text: str | None = Field(min_length=1, max_length=MAX_TEXT)


class Room(_Strict):
    """Ein Raum mit ungelesenen Nachrichten. ``ungelesen`` zählt der Server; es kann mehr sein als ``nachrichten``."""
    id: str = Field(pattern=ROOM_ID)
    name: str | None = Field(min_length=1, max_length=255)
    ungelesen: int = Field(ge=1)
    verschluesselt: bool
    nachrichten: list[Message] = Field(max_length=MAX_LIMIT)


class MessageList(_Strict):
    """Räume mit ungelesenen Nachrichten, zuletzt aktive zuerst; Nachrichten je Raum neueste zuerst."""
    raeume: list[Room] = Field(max_length=500)


class Space(_Strict):
    """Ein Space der Person, der einen Raum führt (Space: Gruppe von Räumen in Matrix)."""
    id: str = Field(pattern=ROOM_ID)
    name: str | None = Field(min_length=1, max_length=255)


class RoomSummary(_Strict):
    """Ein Raum der Person ohne Nachrichten; ``ungelesen`` ist 0, wenn es nichts Neues gibt. ``spaces``: die Spaces,
    zu denen der Raum gehört (nach Name), sonst leer."""
    id: str = Field(pattern=ROOM_ID)
    name: str | None = Field(min_length=1, max_length=255)
    ungelesen: int = Field(ge=0)
    verschluesselt: bool
    spaces: list[Space] = Field(max_length=100)


class RoomList(_Strict):
    """Alle Räume der Person, zuletzt aktive zuerst."""
    raeume: list[RoomSummary] = Field(max_length=500)


class ChatMessage(_Strict):
    """Eine Nachricht im Raum, auch eine eigene (``eigene``); ``text`` ``None``: verschlüsselt."""
    absender: str = Field(min_length=1, max_length=255)
    zeit: str = Field(pattern=TIME)
    text: str | None = Field(min_length=1, max_length=MAX_TEXT)
    eigene: bool


class RoomView(_Strict):
    """Ein Raum mit den letzten Nachrichten, neueste zuerst."""
    id: str = Field(pattern=ROOM_ID)
    name: str | None = Field(min_length=1, max_length=255)
    ungelesen: int = Field(ge=0)
    verschluesselt: bool
    nachrichten: list[ChatMessage] = Field(max_length=MAX_LIMIT)
