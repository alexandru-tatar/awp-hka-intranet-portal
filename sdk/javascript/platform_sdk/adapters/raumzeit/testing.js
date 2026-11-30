"use strict";

/**
 * Raumzeit für Tests der App: Räume und wöchentliche Belegung im Speicher, ohne Adapter.
 *
 * Verhält sich wie der Raumzeit-Adapter (gleiche Antworten, gleiche Fehlertypen). Ohne Angaben gelten die Testdaten
 * aus `fixtures/testdaten.json`; dieselben nutzt `make dev` ohne Adapter.
 *
 *   const { errors } = require("../platform_sdk/adapters/raumzeit");
 *   const { FakeRaumzeit } = require("../platform_sdk/adapters/raumzeit/testing");
 *   const fake = new FakeRaumzeit().install(portal);   // Testdaten aus fixtures/testdaten.json
 *   fake.fail = [423, errors.NOT_RELEASED];            // nächster Aufruf scheitert so
 */

const fs = require("node:fs");
const path = require("node:path");
const { AdapterError } = require("../../errors");
const { BACKEND_UNAVAILABLE, NO_USER_CONTEXT } = require("../transport");
const { RaumzeitClient } = require("./client");
const { INVALID, NOT_FOUND, NOT_RELEASED } = require("./errors");

const TESTDATEN = path.join(__dirname, "fixtures", "testdaten.json");
const ROOMS = /^\/raumzeit\/gebaeude\/([^/]+)\/raeume$/;
const BOOKINGS = /^\/raumzeit\/raeume\/([^/]+)\/belegung$/;

const buildingOf = (room) => room.split("-", 1)[0].toUpperCase();
const byKey = (...keys) => (a, b) => {
  for (const key of keys) if (a[key] !== b[key]) return a[key] < b[key] ? -1 : 1;
  return 0;
};

/**
 * `raeume`: Liste von Räumen (wie `room`). `belegung`: Liste von Terminen mit `wochentag` (0 = Montag), `raum`,
 * `beginn`, `ende`, `veranstaltung`; sie gelten jede Woche. `nichtFreigegeben`: Räume, deren Plan mit 423 scheitert.
 * `fail = [status, type]` wie bei FakeBwSync: dann scheitert jeder Aufruf so.
 */
class FakeRaumzeit {
  constructor(raeume = null, belegung = null, nichtFreigegeben = null) {
    const data = raeume === null ? JSON.parse(fs.readFileSync(TESTDATEN, "utf-8")) : {};
    this.raeume = raeume ?? data.raeume;
    this.belegung = belegung ?? data.belegung ?? [];
    this.nichtFreigegeben = new Set(nichtFreigegeben ?? data.nicht_freigegeben ?? []);
    this.calls = [];
    this.fail = null;
    this._installed = null;
  }

  client() {
    return new RaumzeitClient(this);
  }

  install(portal) {
    this._installed = [portal, portal.adapters.raumzeit];
    portal.adapters.raumzeit = this.client();
    return this;
  }

  uninstall() {
    if (!this._installed) return;
    const [portal, original] = this._installed;
    portal.adapters.raumzeit = original;
    this._installed = null;
  }

  async get(req, pathName, params) {
    if (!req?.portal?.user) {
      throw new AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.");
    }
    this.calls.push(["GET", pathName, params]);
    if (this.fail) throw new AdapterError(this.fail[0], this.fail[1] || BACKEND_UNAVAILABLE, "Fake");
    const p = params ?? {};
    let match = ROOMS.exec(pathName);
    if (match) {
      const building = match[1].toUpperCase();
      return { gebaeude: building, raeume: this._roomsOf(building) };
    }
    match = BOOKINGS.exec(pathName);
    if (match) return { raum: match[1], datum: p.datum, belegungen: this._bookings(match[1], p.datum) };
    if (pathName === "/raumzeit/raeume/frei") {
      const { von, bis } = p;
      if (von >= bis) throw new AdapterError(422, INVALID, "Fake");
      const building = p.gebaeude.toUpperCase();
      const free = this._roomsOf(building).filter((room) =>
        this._bookings(room.name, p.datum).every((b) => b.ende <= von || b.beginn >= bis));
      return { gebaeude: building, datum: p.datum, von, bis, raeume: free };
    }
    throw new Error(`unerwarteter Aufruf GET ${pathName}`);
  }

  _roomsOf(building) {
    const rooms = this.raeume.filter((r) => buildingOf(r.name) === building).sort(byKey("name"));
    if (rooms.length === 0) throw new AdapterError(404, NOT_FOUND, "Fake");
    return rooms;
  }

  _bookings(room, day) {
    if (!this.raeume.some((r) => r.name === room)) throw new AdapterError(404, NOT_FOUND, "Fake");
    if (this.nichtFreigegeben.has(room)) throw new AdapterError(423, NOT_RELEASED, "Fake");
    const weekday = (new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7; // 0 = Montag wie in Python
    return this.belegung
      .filter((b) => b.raum === room && b.wochentag === weekday)
      .sort(byKey("beginn", "ende"))
      .map(({ beginn, ende, veranstaltung }) => ({ beginn, ende, veranstaltung }));
  }
}

module.exports = { FakeRaumzeit };
