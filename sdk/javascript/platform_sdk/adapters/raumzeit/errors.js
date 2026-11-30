"use strict";

/**
 * Raumzeit: Fehlertypen (`AdapterError.type`).
 *
 * Nur Konstanten. Bedeutung und typische Reaktion stehen in `README.md` (Abschnitt „Fehler“); allgemeine Typen
 * (`backend-unavailable` usw.) in `adapters/transport`.
 */

const NOT_FOUND = "raumzeit-not-found"; // 404: Studiengang, Fachsemester oder Raum unbekannt
const NOT_RELEASED = "raumzeit-not-released"; // 423: Stundenplan in Raumzeit noch nicht freigegeben

module.exports = { NOT_FOUND, NOT_RELEASED };
