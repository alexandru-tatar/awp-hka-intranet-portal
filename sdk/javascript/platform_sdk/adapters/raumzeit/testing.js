"use strict";

/**
 * Raumzeit für Tests der App: Studiengänge, Fachsemester und wöchentliche Termine im Speicher, ohne Adapter.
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
const { NOT_FOUND, NOT_RELEASED } = require("./errors");

const TESTDATEN = path.join(__dirname, "fixtures", "testdaten.json");
const SEMESTERS = /^\/raumzeit\/studiengaenge\/([^/]+)\/fachsemester$/;
const PLAN = /^\/raumzeit\/plaene\/(fachsemester|raum)\/([^/]+)$/;

const iso = (d) => d.toISOString().slice(0, 10);
const byKeys = (...keys) => (a, b) => {
  for (const key of keys) if (a[key] !== b[key]) return a[key] < b[key] ? -1 : 1;
  return 0;
};

/**
 * `daten` wie `fixtures/testdaten.json`: `fakultaeten`, `studiengaenge`, `fachsemester` (Studiengang → Namen), `raeume`,
 * `nicht_freigegeben` (Fachsemester und Räume, deren Plan mit 423 scheitert) und `termine` (mit `wochentag`,
 * 0 = Montag; sie gelten jede Woche). `heute` ("JJJJ-MM-TT") gilt, wenn kein Datum übergeben wird.
 * `fail = [status, type]` wie bei FakeBwSync: dann scheitert jeder Aufruf so.
 */
class FakeRaumzeit {
  constructor(daten = null, { heute = null } = {}) {
    this.daten = daten ?? JSON.parse(fs.readFileSync(TESTDATEN, "utf-8"));
    this.heute = heute;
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
    if (pathName === "/raumzeit/studiengaenge") {
      const studiengaenge = [...this.daten.studiengaenge].sort(byKeys("fakultaet", "kuerzel"));
      const used = new Set(studiengaenge.map((c) => c.fakultaet));
      const fakultaeten = this.daten.fakultaeten.filter((f) => used.has(f.kuerzel)).sort(byKeys("kuerzel"));
      return { fakultaeten, studiengaenge };
    }
    let match = SEMESTERS.exec(pathName);
    if (match) {
      const names = this.daten.fachsemester[match[1]];
      if (!names || names.length === 0) throw new AdapterError(404, NOT_FOUND, "Fake");
      return { studiengang: match[1], fachsemester: [...names].sort() };
    }
    match = PLAN.exec(pathName);
    if (match) return this._plan(match[1], match[2], params?.datum);
    throw new Error(`unerwarteter Aufruf GET ${pathName}`);
  }

  _plan(kind, name, day) {
    const known = kind === "raum"
      ? this.daten.raeume.includes(name)
      : Object.values(this.daten.fachsemester).some((names) => names.includes(name));
    if (!known) throw new AdapterError(404, NOT_FOUND, "Fake");
    if ((this.daten.nicht_freigegeben ?? []).includes(name)) throw new AdapterError(423, NOT_RELEASED, "Fake");
    const start = new Date(`${day ?? this.heute ?? iso(new Date())}T00:00:00Z`);
    const monday = new Date(start.getTime() - ((start.getUTCDay() + 6) % 7) * 86400000); // 0 = Montag wie in Python
    const field = kind === "raum" ? "raeume" : "fachsemester";
    const tage = [0, 1, 2, 3, 4].map((i) => ({
      datum: iso(new Date(monday.getTime() + i * 86400000)),
      termine: this.daten.termine
        .filter((t) => t.wochentag === i && t[field].includes(name))
        .sort(byKeys("beginn", "ende", "veranstaltung"))
        .map(({ beginn, ende, veranstaltung, kuerzel, raeume }) => ({ beginn, ende, veranstaltung, kuerzel, raeume })),
    }));
    return { art: kind, name, montag: iso(monday), tage };
  }
}

module.exports = { FakeRaumzeit };
