"""Zugang: Fehlertypen (``AdapterError.type``).

Nur Konstanten. Bedeutung und typische Reaktion stehen in ``README.md`` (Abschnitt „Fehler“); allgemeine Typen
(``backend-unavailable`` usw.) in ``platform_sdk.adapters.transport``.
"""

from __future__ import annotations

NOT_CONNECTED = "zugang-not-connected"  # 404: ohne Häkchen angemeldet (oder Daten abgelaufen)
TOKEN_MISSING = "zugang-token-missing"  # 401: Assertion ohne zug
TOKEN_INVALID = "zugang-token-invalid"  # 401: zug ungültig oder abgelaufen
TOKEN_USED = "zugang-token-used"  # 401: zug schon benutzt (gilt genau einmal)
FORBIDDEN = "zugang-forbidden"  # 403: zug gehört einer anderen Person
LOCKED = "zugang-locked"  # 423: Zugang für diese Person gesperrt
REJECTED = "zugang-rejected"  # 423: Fachsystem lehnt das gespeicherte Passwort ab
