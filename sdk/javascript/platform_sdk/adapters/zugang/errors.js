"use strict";

/**
 * Zugang: Fehlertypen (`AdapterError.type`).
 *
 * Nur Konstanten. Bedeutung und typische Reaktion stehen in `README.md` (Abschnitt „Fehler“); allgemeine Typen
 * (`backend-unavailable` usw.) in `platform_sdk/adapters/transport`.
 */

const NOT_CONNECTED = "zugang-not-connected"; // 404: ohne Häkchen angemeldet (oder Daten abgelaufen)
const TOKEN_MISSING = "zugang-token-missing"; // 401: Assertion ohne zug
const TOKEN_INVALID = "zugang-token-invalid"; // 401: zug ungültig oder abgelaufen
const TOKEN_USED = "zugang-token-used"; // 401: zug schon benutzt (gilt genau einmal)
const FORBIDDEN = "zugang-forbidden"; // 403: zug gehört einer anderen Person
const LOCKED = "zugang-locked"; // 423: Zugang für diese Person gesperrt
const REJECTED = "zugang-rejected"; // 423: Fachsystem lehnt das gespeicherte Passwort ab

module.exports = { NOT_CONNECTED, TOKEN_MISSING, TOKEN_INVALID, TOKEN_USED, FORBIDDEN, LOCKED, REJECTED };
