"use strict";

/**
 * Matrix: Fehlertypen (`AdapterError.type`).
 *
 * Nur Konstanten. Bedeutung und typische Reaktion stehen in `README.md` (Abschnitt „Fehler“); allgemeine Typen
 * (`backend-unavailable` usw.) in `adapters/transport`.
 */

const NO_ACCOUNT = "matrix-no-account"; // 404: für die angemeldete Person gibt es kein Matrix-Konto
const NOT_FOUND = "matrix-not-found"; // 404: Raum unbekannt oder die Person ist dort nicht Mitglied
const ENCRYPTED = "matrix-encrypted"; // 409: Raum ist verschlüsselt, Senden geht dort nicht
const INVALID = "matrix-invalid"; // 422: Text fehlt oder ist zu lang

module.exports = { NO_ACCOUNT, NOT_FOUND, ENCRYPTED, INVALID };
