"use strict";

/** Raumzeit (HKA-121): Client über HTTP gegen einen kleinen Adapter, Fake, Testdaten für make dev (wie test_raumzeit.py). */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const { after, before, test } = require("node:test");
const { AdapterError } = require("../platform_sdk");
const { RaumzeitClient, errors } = require("../platform_sdk/adapters/raumzeit");
const { FakeRaumzeit } = require("../platform_sdk/adapters/raumzeit/testing");
const transport = require("../platform_sdk/adapters/transport");

const MONTAG = "2026-11-30";
const DIENSTAG = "2026-12-01";
const RAUM = { name: "E-103", bezeichnung: "Seminarraum E-103", kapazitaet: 40, art: "Seminarraum" };
const req = { portal: { assertion: "tok", requestId: "rid-1", user: { sub: "test-person" } } };

let server;
let base;
let handler;
const seen = [];

before(async () => {
  server = http.createServer((request, response) => {
    const url = new URL(request.url, "http://x");
    seen.push([url.pathname, Object.fromEntries(url.searchParams)]);
    handler(url, response, request);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});

after(() => new Promise((resolve) => server.close(resolve)));

function client(fn) {
  seen.length = 0;
  handler = fn;
  return new RaumzeitClient(new transport.HttpTransport(base));
}

function json(response, status, body) {
  response.writeHead(status, { "Content-Type": "application/json" });
  response.end(JSON.stringify(body));
}

async function rejectsWith(promise, status, type) {
  await assert.rejects(promise, (err) => {
    assert.ok(err instanceof AdapterError, String(err));
    assert.deepEqual([err.status, err.type], [status, type]);
    return true;
  });
}

// --- AK1 ----------------------------------------------------------------------------------------------------

test("Räume, Belegung und freie Räume über HTTP", async () => {
  const raumzeit = client((url, response, request) => {
    assert.equal(request.headers.authorization, "Bearer tok");
    if (url.pathname === "/raumzeit/gebaeude/E/raeume") return json(response, 200, { gebaeude: "E", raeume: [RAUM] });
    if (url.pathname === "/raumzeit/raeume/E-103/belegung") {
      return json(response, 200, { raum: "E-103", datum: MONTAG, belegungen: [
        { beginn: "10:00", ende: "11:30", veranstaltung: "Seminar Datenbanken (Beispiel)" }] });
    }
    if (url.pathname === "/raumzeit/raeume/frei") {
      return json(response, 200, { gebaeude: "E", datum: MONTAG, von: "10:00", bis: "12:00",
        raeume: [{ ...RAUM, bezeichnung: null, kapazitaet: null, art: null }] });
    }
    return json(response, 500, {});
  });
  const raeume = await raumzeit.rooms(req, "E");
  assert.equal(raeume.raeume[0].kapazitaet, 40);
  const plan = await raumzeit.bookings(req, "E-103", MONTAG);
  assert.deepEqual(plan.belegungen.map((b) => [b.beginn, b.ende]), [["10:00", "11:30"]]);
  const frei = await raumzeit.freeRooms(req, "E", MONTAG, "10:00", "12:00");
  assert.equal(frei.raeume[0].bezeichnung, null);
  assert.deepEqual(seen, [
    ["/raumzeit/gebaeude/E/raeume", {}],
    ["/raumzeit/raeume/E-103/belegung", { datum: MONTAG }],
    ["/raumzeit/raeume/frei", { gebaeude: "E", datum: MONTAG, von: "10:00", bis: "12:00" }],
  ]);
});

test("Antwort außerhalb der Beschreibung ist contract-violation", async () => {
  const { art, ...ohneArt } = RAUM;
  void art;
  for (const body of [
    { gebaeude: "E", raeume: [{ ...RAUM, lehrende: "x" }] },
    { gebaeude: "E", raeume: [ohneArt] },
    { gebaeude: "E", raeume: [{ ...RAUM, kapazitaet: -1 }] },
    { gebaeude: "E", raeume: "E-103" },
  ]) {
    await rejectsWith(client((url, response) => json(response, 200, body)).rooms(req, "E"), 502,
      transport.CONTRACT_VIOLATION);
  }
});

// --- AK2, AK4, AK5 ------------------------------------------------------------------------------------------

test("Fehler des Adapters kommen mit type", async () => {
  for (const [status, kind] of [[404, errors.NOT_FOUND], [422, errors.INVALID], [423, errors.NOT_RELEASED],
    [403, transport.SCOPE_NOT_GRANTED]]) {
    const raumzeit = client((url, response) => json(response, status, { type: `urn:hka:problem:${kind}`, detail: "x" }));
    await rejectsWith(raumzeit.bookings(req, "X-999", MONTAG), status, kind);
  }
});

test("Fehlertypen als Konstanten, fachlich", () => {
  assert.deepEqual([errors.NOT_FOUND, errors.INVALID, errors.NOT_RELEASED],
    ["raumzeit-not-found", "raumzeit-invalid", "raumzeit-not-released"]);
  for (const kind of Object.values(errors)) assert.equal(transport.category(new AdapterError(400, kind, "")), "domain");
});

test("falsche Eingaben werden nicht gesendet", async () => {
  const raumzeit = client(() => assert.fail("unerwarteter Aufruf"));
  for (const [call, args] of [
    ["rooms", ["E/../x"]], ["rooms", [""]], ["bookings", ["E103", MONTAG]], ["bookings", ["E-103/..", MONTAG]],
    ["bookings", ["E-103", "2026-02-30"]], ["bookings", ["E-103", new Date()]],
    ["freeRooms", ["E", MONTAG, "8:00", "10:00"]], ["freeRooms", ["E", MONTAG, "10:00", "24:00"]],
  ]) {
    await assert.rejects(raumzeit[call](req, ...args), TypeError, `${call} ${args}`);
  }
});

// --- Fake ---------------------------------------------------------------------------------------------------

test("Fake mit Testdaten", async () => {
  const raumzeit = new FakeRaumzeit().client();
  assert.deepEqual((await raumzeit.rooms(req, "e")).raeume.map((r) => r.name), ["E-101", "E-102", "E-103", "E-201"]);
  assert.deepEqual((await raumzeit.bookings(req, "E-102", DIENSTAG)).belegungen.map((b) => b.veranstaltung),
    ["Betriebswirtschaft (Beispiel)", "Sprechstunde"]);
  assert.deepEqual((await raumzeit.bookings(req, "E-102", MONTAG)).belegungen, []);
  assert.deepEqual((await raumzeit.freeRooms(req, "E", MONTAG, "10:00", "12:00")).raeume.map((r) => r.name), ["E-102"]);
  assert.deepEqual((await raumzeit.freeRooms(req, "E", MONTAG, "09:30", "10:00")).raeume.map((r) => r.name),
    ["E-101", "E-102", "E-103"]);
});

test("Fake meldet dieselben Typen wie der Adapter", async () => {
  const raumzeit = new FakeRaumzeit().client();
  await rejectsWith(raumzeit.bookings(req, "X-999", MONTAG), 404, errors.NOT_FOUND);
  await rejectsWith(raumzeit.rooms(req, "Q"), 404, errors.NOT_FOUND);
  await rejectsWith(raumzeit.bookings(req, "M-U11", MONTAG), 423, errors.NOT_RELEASED);
  await rejectsWith(raumzeit.freeRooms(req, "M", MONTAG, "08:00", "10:00"), 423, errors.NOT_RELEASED);
  await rejectsWith(raumzeit.freeRooms(req, "E", MONTAG, "12:00", "10:00"), 422, errors.INVALID);
});

test("Fake: fail, install und ohne Anmeldung", async () => {
  const portal = { adapters: { raumzeit: "original" } };
  const fake = new FakeRaumzeit([RAUM], []).install(portal);
  assert.deepEqual((await portal.adapters.raumzeit.rooms(req, "E")).raeume.map((r) => r.name), ["E-103"]);
  fake.fail = [403, transport.SCOPE_NOT_GRANTED];
  await rejectsWith(portal.adapters.raumzeit.rooms(req, "E"), 403, transport.SCOPE_NOT_GRANTED);
  assert.deepEqual(fake.calls[0], ["GET", "/raumzeit/gebaeude/E/raeume", null]);
  fake.uninstall();
  assert.equal(portal.adapters.raumzeit, "original");
  await rejectsWith(new FakeRaumzeit().client().rooms({}, "E"), 500, transport.NO_USER_CONTEXT);
});

// --- make dev -----------------------------------------------------------------------------------------------

test("make dev liefert Testdaten", async () => {
  const raumzeit = new RaumzeitClient(new transport.FixtureTransport());
  assert.equal((await raumzeit.rooms(req, "E")).raeume.length, 4);
  await rejectsWith(raumzeit.bookings(req, "M-U11", MONTAG), 423, errors.NOT_RELEASED);
});

test("Testdaten ohne Personen", () => {
  const data = JSON.parse(fs.readFileSync(`${__dirname}/../platform_sdk/adapters/raumzeit/fixtures/testdaten.json`, "utf-8"));
  assert.deepEqual(Object.keys(data).sort(), ["belegung", "nicht_freigegeben", "raeume"]);
  const namen = new Set(data.raeume.map((r) => r.name));
  assert.ok(data.belegung.every((b) => namen.has(b.raum)));
  assert.ok(!data.belegung.some((b) => b.veranstaltung.toLowerCase().includes("person")));
});
