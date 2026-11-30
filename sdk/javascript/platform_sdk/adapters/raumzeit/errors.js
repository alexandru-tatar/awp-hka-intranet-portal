"use strict";

/**
 * Raumzeit: Fehlertypen (`AdapterError.type`).
 *
 * Nur Konstanten. Bedeutung und typische Reaktion stehen in `README.md` (Abschnitt „Fehler“); allgemeine Typen
 * (`backend-unavailable` usw.) in `adapters/transport`.
 */

const NOT_FOUND = "raumzeit-not-found"; // 404: Raum unbekannt oder Gebäude ohne Räume
const INVALID = "raumzeit-invalid"; // 422: Zeitraum ungültig (Beginn nicht vor dem Ende)
const NOT_RELEASED = "raumzeit-not-released"; // 423: Belegungsplan in Raumzeit noch nicht freigegeben

module.exports = { NOT_FOUND, INVALID, NOT_RELEASED };
