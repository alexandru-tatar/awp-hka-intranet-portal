"use strict";

/** Raumzeit: alle Aufrufe des Raumzeit-Adapters (Beschreibung: README.md in diesem Ordner). */

const { AdapterError } = require("../../errors");
const { CONTRACT_VIOLATION } = require("../transport");
const { ContractError, courseList, semesterList, weekPlan } = require("./models");

const COURSE = /^[A-Za-z]{2,8}$/;
const SEMESTER = /^[A-Za-z]{2,8}\.[0-9]{1,2}(\.[A-Za-z0-9]{1,8})?$/;
const ROOM = /^[A-Za-z]{1,4}-[A-Za-z0-9.]{1,10}$/;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;

/**
 * Stundenpläne aus Raumzeit (über den Raumzeit-Adapter), nur lesend, Recht `raumzeit:read`.
 *
 * Wie die Seite „Stundenpläne“ von Raumzeit: Studiengänge (mit Fakultät) → Fachsemester → Wochenplan, dazu der
 * Wochenplan eines Raums. Datum als "JJJJ-MM-TT". Falsch geformte Namen sind ein TypeError, bevor etwas gesendet
 * wird. Fehler des Adapters kommen als AdapterError, z. B. `raumzeit-not-found` oder `raumzeit-not-released`.
 */
class RaumzeitClient {
  constructor(transport) {
    this._t = transport;
  }

  static _check(re, value, what) {
    if (typeof value !== "string" || !re.test(value)) throw new TypeError(`${what} hat nicht das erwartete Format.`);
    return value;
  }

  static _week(datum) {
    if (datum === undefined || datum === null) return null;
    RaumzeitClient._check(DATE, datum, "Datum");
    const parsed = new Date(`${datum}T00:00:00Z`);
    if (Number.isNaN(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== datum) {
      throw new TypeError("Datum hat nicht das erwartete Format.");
    }
    return { datum };
  }

  async _read(req, model, pathName, params = null) {
    const data = await this._t.get(req, pathName, params);
    try {
      return model(data);
    } catch (err) {
      if (err instanceof ContractError) throw new AdapterError(502, CONTRACT_VIOLATION, "");
      throw err;
    }
  }

  /** Alle Studiengänge mit Fakultät (für die Auswahl Fakultät → Studiengang). */
  async courses(req) {
    return this._read(req, courseList, "/raumzeit/studiengaenge");
  }

  /** Fachsemester eines Studiengangs, z. B. "WIIB" → WIIB.1.A … Unbekannt: 404 `raumzeit-not-found`. */
  async courseSemesters(req, studiengang) {
    const course = RaumzeitClient._check(COURSE, studiengang, "Studiengang");
    return this._read(req, semesterList, `/raumzeit/studiengaenge/${course}/fachsemester`);
  }

  /** Wochenplan eines Fachsemesters (Woche von `datum`, sonst diese Woche). Nicht freigegeben: 423. */
  async semesterPlan(req, fachsemester, datum = null) {
    const semester = RaumzeitClient._check(SEMESTER, fachsemester, "Fachsemester");
    return this._read(req, weekPlan, `/raumzeit/plaene/fachsemester/${semester}`, RaumzeitClient._week(datum));
  }

  /** Wochenplan eines Raums (Woche von `datum`, sonst diese Woche). Unbekannt: 404, nicht freigegeben: 423. */
  async roomPlan(req, raum, datum = null) {
    const room = RaumzeitClient._check(ROOM, raum, "Raum");
    return this._read(req, weekPlan, `/raumzeit/plaene/raum/${room}`, RaumzeitClient._week(datum));
  }
}

module.exports = { RaumzeitClient };
