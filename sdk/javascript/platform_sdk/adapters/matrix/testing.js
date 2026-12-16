"use strict";

/**
 * Matrix für Tests der App: Räume und Nachrichten je Person im Speicher, ohne Adapter.
 *
 * Verhält sich wie der Matrix-Adapter (gleiche Antworten, gleiche Fehlertypen), auch beim Senden. Ohne Angaben gelten
 * die Testdaten aus `fixtures/testdaten.json`; dieselben nutzt `make dev` ohne Adapter.
 *
 *   const { errors } = require("../platform_sdk/adapters/matrix");
 *   const { FakeMatrix } = require("../platform_sdk/adapters/matrix/testing");
 *   const fake = new FakeMatrix().install(portal);     // Testdaten aus fixtures/testdaten.json
 *   fake.fail = [404, errors.NO_ACCOUNT];              // nächster Aufruf scheitert so
 *   fake.sent                                          // gesendete Nachrichten: [[raumId, text]]
 */

const fs = require("node:fs");
const path = require("node:path");
const { AdapterError } = require("../../errors");
const { BACKEND_UNAVAILABLE, NO_USER_CONTEXT } = require("../transport");
const { MatrixClient } = require("./client");
const { ENCRYPTED, INVALID, NO_ACCOUNT, NOT_FOUND } = require("./errors");
const { MAX_TEXT } = require("./models");

const TESTDATEN = path.join(__dirname, "fixtures", "testdaten.json");
const ROOMS = "/matrix/raeume";
let dev = null;

/** Ein Fake für `make dev` (FixtureTransport): Gesendetes bleibt bis zum Neustart sichtbar. */
function devFake() {
  dev ??= new FakeMatrix();
  return dev;
}

/** Nur für Tests: den Fake für `make dev` verwerfen (wie ein Neustart). */
function resetDevFake() {
  dev = null;
}

function summary(room) {
  return { id: room.id, name: room.name, ungelesen: room.ungelesen, verschluesselt: room.verschluesselt };
}

function newest(room) {
  return Math.max(0, ...room.nachrichten.map((m) => Date.parse(m.zeit)));
}

/** Zeit jetzt in Europe/Berlin als ISO 8601 mit Offset, auf Sekunden (wie der Adapter). */
function berlinNow() {
  const now = new Date();
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Berlin", hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).formatToParts(now).map((p) => [p.type, p.value]));
  const local = `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}`;
  const offset = Math.round((Date.parse(`${local}Z`) - Math.floor(now.getTime() / 1000) * 1000) / 60000);
  const sign = offset < 0 ? "-" : "+";
  const abs = Math.abs(offset);
  return `${local}${sign}${String(Math.floor(abs / 60)).padStart(2, "0")}:${String(abs % 60).padStart(2, "0")}`;
}

/**
 * `daten` wie `fixtures/testdaten.json`: `personen` (`sub` → `name`, `raeume` und optional `spaces`). Ein Raum hat
 * `id`, `name`, `ungelesen`, `verschluesselt` und `nachrichten` (neueste zuerst, je mit `eigene`). Neu sind die
 * fremden unter den ersten `ungelesen` Nachrichten. Ein Space hat `id`, `name` und `raeume` (Raum-IDs); ein Space ist
 * kein Raum (`room`/`send` auf seine ID: 404). Eine Person, die fehlt, hat kein Matrix-Konto (404 `matrix-no-account`).
 * `fail = [status, type]` wie bei FakeBwSync: dann scheitert jeder Aufruf so.
 */
class FakeMatrix {
  constructor(daten = null) {
    this.daten = daten ?? JSON.parse(fs.readFileSync(TESTDATEN, "utf-8"));
    this.calls = [];
    this.sent = [];
    this.fail = null;
    this._installed = null;
  }

  client() {
    return new MatrixClient(this);
  }

  install(portal) {
    this._installed = [portal, portal.adapters.matrix];
    portal.adapters.matrix = this.client();
    return this;
  }

  uninstall() {
    if (!this._installed) return;
    const [portal, original] = this._installed;
    portal.adapters.matrix = original;
    this._installed = null;
  }

  _person(req, method, pathName, data) {
    const user = req?.portal?.user;
    if (!user) throw new AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.");
    this.calls.push([method, pathName, data]);
    if (this.fail) throw new AdapterError(this.fail[0], this.fail[1] || BACKEND_UNAVAILABLE, "Fake");
    const person = Object.hasOwn(this.daten.personen, user.sub) ? this.daten.personen[user.sub] : null;
    if (!person) throw new AdapterError(404, NO_ACCOUNT, "Fake");
    return person;
  }

  static _room(person, pathName) {
    const raumId = decodeURIComponent(pathName.slice(ROOMS.length + 1).split("/")[0]);
    const room = person.raeume.find((r) => r.id === raumId);
    if (!room) throw new AdapterError(404, NOT_FOUND, "Fake");
    return room;
  }

  async get(req, pathName, params) {
    const person = this._person(req, "GET", pathName, params);
    const rooms = [...person.raeume].sort((a, b) => newest(b) - newest(a));
    if (pathName === "/matrix/nachrichten") {
      const limit = Number.parseInt(params?.limit ?? "20", 10);
      return {
        raeume: rooms.filter((room) => room.ungelesen).map((room) => ({
          ...summary(room),
          nachrichten: room.nachrichten.slice(0, room.ungelesen).filter((m) => !m.eigene)
            .map(({ absender, zeit, text }) => ({ absender, zeit, text })).slice(0, limit),
        })),
      };
    }
    if (pathName === ROOMS) {
      const withSpaces = (room) => ({
        ...summary(room),
        spaces: (person.spaces ?? []).filter((s) => s.raeume.includes(room.id))
          .sort((a, b) => (a.name ?? "").localeCompare(b.name ?? "") || a.id.localeCompare(b.id))
          .map((s) => ({ id: s.id, name: s.name })),
      });
      return { raeume: rooms.map(withSpaces) };
    }
    if (pathName.startsWith(`${ROOMS}/`) && pathName.split("/").length === 4) {
      const room = FakeMatrix._room(person, pathName);
      const limit = Number.parseInt(params?.limit ?? "30", 10);
      return { ...summary(room), nachrichten: room.nachrichten.slice(0, limit) };
    }
    throw new Error(`unerwarteter Aufruf GET ${pathName}`);
  }

  async send(req, method, pathName, body = null) {
    const person = this._person(req, method, pathName, body);
    if (method !== "POST" || !pathName.startsWith(`${ROOMS}/`) || !pathName.endsWith("/nachrichten")) {
      throw new Error(`unerwarteter Aufruf ${method} ${pathName}`);
    }
    const room = FakeMatrix._room(person, pathName);
    const text = body?.text;
    if (typeof text !== "string" || !text.trim() || [...text].length > MAX_TEXT) {
      throw new AdapterError(422, INVALID, "Fake");
    }
    if (room.verschluesselt) throw new AdapterError(409, ENCRYPTED, "Fake");
    room.nachrichten.unshift({ absender: person.name || "Ich", zeit: berlinNow(), text, eigene: true });
    room.ungelesen = 0; // wer schreibt, hat den Raum gelesen (wie die Simulation)
    this.sent.push([room.id, text]);
  }
}

module.exports = { FakeMatrix, devFake, resetDevFake };
