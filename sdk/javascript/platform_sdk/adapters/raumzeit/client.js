"use strict";

/** Raumzeit: alle Aufrufe des Raumzeit-Adapters (Beschreibung: README.md in diesem Ordner). */

const { AdapterError } = require("../../errors");
const { CONTRACT_VIOLATION } = require("../transport");
const { ContractError, bookingList, freeRooms, roomList } = require("./models");

const ROOM = /^[A-Za-z]{1,4}-[A-Za-z0-9.]{1,10}$/;
const BUILDING = /^[A-Za-z]{1,4}$/;
const TIME = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;

/**
 * Räume, Belegung und freie Räume aus Raumzeit (über den Raumzeit-Adapter), nur lesend, Recht `raumzeit:read`.
 *
 * Gebäude wie "E", Räume wie "E-103", Zeiten wie "10:00", Datum als "JJJJ-MM-TT". Falsch geformte Eingaben sind ein
 * TypeError, bevor etwas gesendet wird (die App prüft Eingaben der Person vorher selbst). Fehler des Adapters kommen
 * als AdapterError, z. B. `raumzeit-not-found` oder `raumzeit-not-released`.
 */
class RaumzeitClient {
  constructor(transport) {
    this._t = transport;
  }

  static _check(re, value, what) {
    if (typeof value !== "string" || !re.test(value)) throw new TypeError(`${what} hat nicht das erwartete Format.`);
    return value;
  }

  static _day(value) {
    RaumzeitClient._check(DATE, value, "Datum");
    const parsed = new Date(`${value}T00:00:00Z`);
    if (Number.isNaN(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== value) {
      throw new TypeError("Datum hat nicht das erwartete Format.");
    }
    return value;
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

  /** Alle Räume eines Gebäudes mit Bezeichnung und Kapazität. Gebäude ohne Räume: 404 `raumzeit-not-found`. */
  async rooms(req, gebaeude) {
    const building = RaumzeitClient._check(BUILDING, gebaeude, "Gebäude");
    return this._read(req, roomList, `/raumzeit/gebaeude/${building}/raeume`);
  }

  /** Belegung eines Raums an einem Tag ("JJJJ-MM-TT"). Unbekannter Raum: 404, Plan nicht freigegeben: 423. */
  async bookings(req, raum, datum) {
    const room = RaumzeitClient._check(ROOM, raum, "Raum");
    return this._read(req, bookingList, `/raumzeit/raeume/${room}/belegung`, { datum: RaumzeitClient._day(datum) });
  }

  /** Räume des Gebäudes ohne Termin zwischen `von` und `bis`. `von` nicht vor `bis`: 422 `raumzeit-invalid`. */
  async freeRooms(req, gebaeude, datum, von, bis) {
    const params = {
      gebaeude: RaumzeitClient._check(BUILDING, gebaeude, "Gebäude"),
      datum: RaumzeitClient._day(datum),
      von: RaumzeitClient._check(TIME, von, "Beginn"),
      bis: RaumzeitClient._check(TIME, bis, "Ende"),
    };
    return this._read(req, freeRooms, "/raumzeit/raeume/frei", params);
  }
}

module.exports = { RaumzeitClient };
