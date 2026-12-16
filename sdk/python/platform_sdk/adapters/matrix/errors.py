"""Matrix: Fehlertypen (``AdapterError.type``).

Nur Konstanten. Bedeutung und typische Reaktion stehen in ``README.md`` (Abschnitt „Fehler“); allgemeine Typen
(``backend-unavailable`` usw.) in ``platform_sdk.adapters.transport``.
"""

from __future__ import annotations

NO_ACCOUNT = "matrix-no-account"  # 404: für die angemeldete Person gibt es kein Matrix-Konto
NOT_FOUND = "matrix-not-found"  # 404: Raum unbekannt oder die Person ist dort nicht Mitglied
ENCRYPTED = "matrix-encrypted"  # 409: Raum ist verschlüsselt, Senden geht dort nicht
INVALID = "matrix-invalid"  # 422: Text fehlt oder ist zu lang
