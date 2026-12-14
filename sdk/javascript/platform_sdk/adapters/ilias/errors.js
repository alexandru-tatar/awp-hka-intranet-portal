"use strict";

/**
 * ILIAS: Fehlertypen (`AdapterError.type`).
 *
 * Nur Konstanten. Bedeutung und typische Reaktion stehen in `README.md` (Abschnitt „Fehler“); allgemeine Typen
 * (`backend-unavailable` usw.) in `adapters/transport`.
 */

const NO_ACCOUNT = "ilias-no-account"; // 404: für diese Person ist kein ILIAS-Konto verbunden
const NOT_FOUND = "ilias-not-found"; // 404: Kurs, Objekt oder Datei gibt es nicht (mehr), oder keine Datei
const FORBIDDEN = "ilias-forbidden"; // 403: ILIAS verweigert den Zugriff auf den Kurs, das Objekt oder die Datei
const TOO_LARGE = "ilias-too-large"; // 413: Datei größer als 10 MB (Grenze des Adapters)
const TOO_MANY_VERSIONS = "ilias-too-many-versions"; // 413: Datei klein genug, aber alle Versionen zusammen zu groß
// Kein AdapterError.type, nur in der Übersicht (CourseNews.problem): dieser eine Kurs war technisch nicht abrufbar.
const TECHNICAL = "technical";

module.exports = { NO_ACCOUNT, NOT_FOUND, FORBIDDEN, TOO_LARGE, TOO_MANY_VERSIONS, TECHNICAL };
