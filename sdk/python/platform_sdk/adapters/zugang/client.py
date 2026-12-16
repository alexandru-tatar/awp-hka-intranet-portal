"""Zugang: Daten aus Exchange und ILIAS über den Zugangsdienst (Beschreibung: README.md in diesem Ordner)."""

from __future__ import annotations

from typing import Any

from ...errors import AdapterError
from ..transport import CONTRACT_VIOLATION, Transport

ARTEN = ("mails", "kalender", "kurse")
MAX_EINTRAEGE = 200


def _gueltig(data: Any, arten: list[str]) -> bool:
    if not isinstance(data, dict) or set(data) != {"daten", "fehler"}:
        return False
    daten, fehler = data["daten"], data["fehler"]
    return (isinstance(daten, dict) and isinstance(fehler, dict)
            and set(daten) <= set(arten) and set(fehler) <= set(arten) and not set(daten) & set(fehler)
            and all(isinstance(liste, list) and len(liste) <= MAX_EINTRAEGE
                    and all(isinstance(eintrag, dict) for eintrag in liste) for liste in daten.values())
            and all(wert == "technisch" for wert in fehler.values()))


class ZugangClient:
    """Mails, Kalender (Exchange) und Kurse (ILIAS) der angemeldeten Person, Recht ``zugang:exchange`` bzw.
    ``zugang:ilias``.

    Die Person setzt bei der Anmeldung das Häkchen; das Passwort sieht die App nie. Jeder Aufruf verbraucht den
    ``zug`` der Anfrage (gilt genau einmal). Falsche Arten sind ein :class:`ValueError`, bevor etwas gesendet wird.
    Fehler des Adapters kommen als :class:`AdapterError`, z. B. ``zugang-not-connected``.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    async def holen(self, arten: list[str]) -> dict[str, Any]:
        """Daten je Art, z. B. ``["mails", "kalender"]`` → ``{"daten": {"mails": [...]}, "fehler": {"kalender":
        "technisch"}}``. ``fehler`` nennt Arten, deren Fachsystem gerade nicht erreichbar war."""
        if (not isinstance(arten, list) or not arten or len(set(arten)) != len(arten)
                or not all(isinstance(art, str) and art in ARTEN for art in arten)):
            raise ValueError("Arten: Liste aus mails, kalender, kurse, jede höchstens einmal.")
        data = await self._t.post_json("/zugang/daten", {"arten": list(arten)})
        if not _gueltig(data, arten):
            raise AdapterError(502, CONTRACT_VIOLATION, "")
        return {"daten": data["daten"], "fehler": data["fehler"]}
