"use strict";

/** ILIAS: alle Aufrufe des ILIAS-Adapters (Beschreibung: README.md in diesem Ordner). */

const { AdapterError } = require("../../errors");
const { CONTRACT_VIOLATION } = require("../transport");
const { ContractError, courseList, fileInfo, newFiles, objectList, overview, recentFiles } = require("./models");

const MAX_DOWNLOAD = 10 * 1024 * 1024; // Grenze des Adapters; mehr liefert er nie (ilias-too-large)

function checkRef(refId) {
  if (!Number.isInteger(refId) || refId < 1) throw new TypeError("refId muss eine positive ganze Zahl sein.");
}

function checkDays(days) {
  if (!Number.isInteger(days) || days < 1 || days > 90) throw new RangeError("days muss zwischen 1 und 90 liegen.");
}

function checked(parse, data) {
  try {
    return parse(data);
  } catch (err) {
    if (err instanceof ContractError) throw new AdapterError(502, CONTRACT_VIOLATION, "");
    throw err;
  }
}

/**
 * ILIAS der angemeldeten Person (über den ILIAS-Adapter, Recht `ilias:read`): Kurse, Übersicht mit neuen Dateien,
 * Inhalt von Kursen, Gruppen und Ordnern, neue Dateien, Datei-Infos und Download.
 *
 * Die Person bestimmt der Adapter aus dem Ausweis, nie die App. Grenze ist ihr Leserecht in ILIAS. Fehler kommen als
 * `AdapterError`; `type` nennt den Fall, z. B. `ilias-no-account`, `ilias-not-found`, `ilias-forbidden`,
 * `ilias-too-large`.
 */
class IliasClient {
  constructor(transport) {
    this._t = transport;
  }

  /** Eigene Kurse, nach Titel sortiert. */
  async courses(req) {
    return checked(courseList, await this._t.get(req, "/ilias/kurse", null));
  }

  /**
   * Alle eigenen Kurse mit ihren neuen Dateien der letzten `days` Tage (1–90) in einem Aufruf, Kurse nach Titel. Statt
   * `courses()` und je Kurs `newFiles()`. Scheitert nur ein Kurs, gelingt der Aufruf trotzdem: Der Kurs hat dann
   * `problem` und keine Dateien.
   */
  async overview(req, { days = 7 } = {}) {
    checkDays(days);
    return checked(overview, await this._t.get(req, "/ilias/uebersicht", { tage: String(days) }));
  }

  /** Dateien eines eigenen Kurses, in den letzten `days` Tagen (1–90) angelegt oder geändert, neueste zuerst. */
  async newFiles(req, refId, { days = 7 } = {}) {
    if (!Number.isInteger(refId) || refId < 1) throw new TypeError("refId muss eine positive ganze Zahl sein.");
    if (!Number.isInteger(days) || days < 1 || days > 90) throw new RangeError("days muss zwischen 1 und 90 liegen.");
    return checked(newFiles, await this._t.get(req, `/ilias/kurse/${refId}/neue-dateien`, { tage: String(days) }));
  }

  /** Direkter Inhalt eines Kurses, einer Gruppe oder eines Ordners (eine Ebene), nach Titel sortiert. */
  async contents(req, refId) {
    checkRef(refId);
    return checked(objectList, await this._t.get(req, `/ilias/objekte/${refId}/inhalt`, null));
  }

  /** Dateien unterhalb eines Kurses, einer Gruppe oder eines Ordners, in den letzten `days` Tagen, neueste zuerst. */
  async recentFiles(req, refId, { days = 7 } = {}) {
    checkRef(refId);
    checkDays(days);
    return checked(recentFiles, await this._t.get(req, `/ilias/objekte/${refId}/neue-dateien`, { tage: String(days) }));
  }

  /** Name, Größe, Typ und Version einer Datei, ohne Inhalt (z. B. für den Dateinamen beim Download). */
  async fileInfo(req, refId) {
    checkRef(refId);
    return checked(fileInfo, await this._t.get(req, `/ilias/dateien/${refId}`, null));
  }

  /**
   * Inhalt der veröffentlichten Version als Buffer; größer als 10 MB → `ilias-too-large` (Adapter), größer als
   * `maxBytes` → `download-too-large` (SDK). Dateiname und Typ: `fileInfo`.
   */
  async download(req, refId, { maxBytes = MAX_DOWNLOAD } = {}) {
    checkRef(refId);
    if (!Number.isInteger(maxBytes) || maxBytes < 0) throw new RangeError("maxBytes muss eine nichtnegative ganze Zahl sein.");
    return this._t.getBytes(req, `/ilias/dateien/${refId}/inhalt`, { maxBytes });
  }
}

module.exports = { IliasClient, MAX_DOWNLOAD };
