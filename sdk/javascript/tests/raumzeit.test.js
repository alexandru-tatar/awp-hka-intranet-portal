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
const MITTWOCH = "2026-12-02";
const TERMIN = { beginn: "08:00", ende: "09:30", veranstaltung: "Grundlagen", kuerzel: "T1", raeume: ["E-101"] };
const PLAN = { art: "fachsemester", name: "INFB.1.A", montag: MONTAG, tage: ["11-30", "12-01", "12-02", "12-03", "12-04"]
  .map((d, i) => ({ datum: `2026-${d}`, termine: i === 0 ? [TERMIN] : [] })) };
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

const termine = (plan) => plan.tage.flatMap((tag) => tag.termine.map((t) => [tag.datum, t.beginn, t.veranstaltung]));

// --- AK1 ----------------------------------------------------------------------------------------------------

test("Aufrufe über HTTP", async () => {
  const raumzeit = client((url, response, request) => {
    assert.equal(request.headers.authorization, "Bearer tok");
    if (url.pathname === "/raumzeit/studiengaenge") {
      return json(response, 200, { fakultaeten: [{ kuerzel: "IWI", name: "Informatik" }], studiengaenge: [{ kuerzel: "INFB", name: "Informatik (B)", fakultaet: "IWI" }] });
    }
    if (url.pathname === "/raumzeit/studiengaenge/INFB/fachsemester") {
      return json(response, 200, { studiengang: "INFB", fachsemester: ["INFB.1.A"] });
    }
    if (url.pathname === "/raumzeit/plaene/raum/E-101") return json(response, 200, { ...PLAN, art: "raum", name: "E-101" });
    return json(response, 200, PLAN);
  });
  assert.equal((await raumzeit.courses(req)).studiengaenge[0].fakultaet, "IWI");
  assert.deepEqual((await raumzeit.courseSemesters(req, "INFB")).fachsemester, ["INFB.1.A"]);
  const plan = await raumzeit.semesterPlan(req, "INFB.1.A", MITTWOCH);
  assert.deepEqual(plan.tage[0].termine[0].raeume, ["E-101"]);
  assert.equal((await raumzeit.roomPlan(req, "E-101")).art, "raum");
  assert.deepEqual(seen, [
    ["/raumzeit/studiengaenge", {}],
    ["/raumzeit/studiengaenge/INFB/fachsemester", {}],
    ["/raumzeit/plaene/fachsemester/INFB.1.A", { datum: MITTWOCH }],
    ["/raumzeit/plaene/raum/E-101", {}],
  ]);
});

test("Antwort außerhalb der Beschreibung ist contract-violation", async () => {
  const { kuerzel, ...ohneKuerzel } = TERMIN;
  void kuerzel;
  const mitTermin = (t) => ({ ...PLAN, tage: [{ datum: MONTAG, termine: [t] }, ...PLAN.tage.slice(1)] });
  for (const body of [
    { ...PLAN, lehrende: ["x"] }, { ...PLAN, tage: PLAN.tage.slice(0, 4) }, { ...PLAN, art: "lehrende" },
    mitTermin({ ...TERMIN, lehrende: ["x"] }), mitTermin(ohneKuerzel),
  ]) {
    await rejectsWith(client((url, response) => json(response, 200, body)).semesterPlan(req, "INFB.1.A"), 502,
      transport.CONTRACT_VIOLATION);
  }
});

// --- AK2, AK4, AK5 ------------------------------------------------------------------------------------------

test("Fehler des Adapters kommen mit type", async () => {
  for (const [status, kind] of [[404, errors.NOT_FOUND], [423, errors.NOT_RELEASED], [403, transport.SCOPE_NOT_GRANTED]]) {
    const raumzeit = client((url, response) => json(response, status, { type: `urn:hka:problem:${kind}`, detail: "x" }));
    await rejectsWith(raumzeit.roomPlan(req, "X-999", MONTAG), status, kind);
  }
});

test("Fehlertypen als Konstanten, fachlich", () => {
  assert.deepEqual([errors.NOT_FOUND, errors.NOT_RELEASED], ["raumzeit-not-found", "raumzeit-not-released"]);
  for (const kind of Object.values(errors)) assert.equal(transport.category(new AdapterError(400, kind, "")), "domain");
});

test("falsche Eingaben werden nicht gesendet", async () => {
  const raumzeit = client(() => assert.fail("unerwarteter Aufruf"));
  for (const [call, args] of [
    ["courseSemesters", ["IN/../x"]], ["courseSemesters", [""]], ["semesterPlan", ["INFB"]],
    ["semesterPlan", ["INFB.1.A/.."]], ["roomPlan", ["E103"]], ["roomPlan", ["E-103", "2026-02-30"]],
    ["roomPlan", ["E-103", new Date()]],
  ]) {
    await assert.rejects(raumzeit[call](req, ...args), TypeError, `${call} ${args}`);
  }
});

// --- Fake ---------------------------------------------------------------------------------------------------

test("Fake mit Testdaten", async () => {
  const raumzeit = new FakeRaumzeit().client();
  assert.deepEqual((await raumzeit.courses(req)).studiengaenge.map((c) => [c.fakultaet, c.kuerzel]),
    [["IWI", "INFB"], ["IWI", "WIIB"], ["MMT", "MABB"]]);
  assert.deepEqual((await raumzeit.courseSemesters(req, "INFB")).fachsemester, ["INFB.1.A", "INFB.1.B", "INFB.3"]);
  const plan = await raumzeit.semesterPlan(req, "INFB.1.A", MITTWOCH);
  assert.equal(plan.montag, MONTAG);
  assert.deepEqual(termine(plan), [[MONTAG, "08:00", "Grundlagen der Programmierung"],
    [MONTAG, "11:30", "Mathematik für Testzwecke"], [MITTWOCH, "10:00", "Algorithmen (Beispiel)"]]);
  const raum = await raumzeit.roomPlan(req, "E-102", MONTAG);
  assert.deepEqual(raum.tage[1].termine.map((t) => [t.veranstaltung, t.kuerzel]),
    [["Betriebswirtschaft (Beispiel)", "TEST106"], ["Sprechstunde", null]]);
  assert.equal((await new FakeRaumzeit(null, { heute: MITTWOCH }).client().roomPlan(req, "E-101")).montag, MONTAG);
});

test("Fake meldet dieselben Typen wie der Adapter", async () => {
  const raumzeit = new FakeRaumzeit().client();
  await rejectsWith(raumzeit.roomPlan(req, "X-999"), 404, errors.NOT_FOUND);
  await rejectsWith(raumzeit.semesterPlan(req, "INFB.9"), 404, errors.NOT_FOUND);
  await rejectsWith(raumzeit.courseSemesters(req, "XXXB"), 404, errors.NOT_FOUND);
  await rejectsWith(raumzeit.roomPlan(req, "M-U11"), 423, errors.NOT_RELEASED);
  await rejectsWith(raumzeit.semesterPlan(req, "MABB.1"), 423, errors.NOT_RELEASED);
});

test("Fake: fail, install und ohne Anmeldung", async () => {
  const portal = { adapters: { raumzeit: "original" } };
  const fake = new FakeRaumzeit().install(portal);
  assert.ok((await portal.adapters.raumzeit.courses(req)).studiengaenge.length > 0);
  fake.fail = [403, transport.SCOPE_NOT_GRANTED];
  await rejectsWith(portal.adapters.raumzeit.courses(req), 403, transport.SCOPE_NOT_GRANTED);
  assert.deepEqual(fake.calls[0], ["GET", "/raumzeit/studiengaenge", null]);
  fake.uninstall();
  assert.equal(portal.adapters.raumzeit, "original");
  await rejectsWith(new FakeRaumzeit().client().courses({}), 500, transport.NO_USER_CONTEXT);
});

// --- make dev -----------------------------------------------------------------------------------------------

test("make dev liefert Testdaten", async () => {
  const raumzeit = new RaumzeitClient(new transport.FixtureTransport());
  assert.equal((await raumzeit.courses(req)).studiengaenge.length, 3);
  await rejectsWith(raumzeit.roomPlan(req, "M-U11", MONTAG), 423, errors.NOT_RELEASED);
});

test("Testdaten ohne Personen", () => {
  const data = JSON.parse(fs.readFileSync(`${__dirname}/../platform_sdk/adapters/raumzeit/fixtures/testdaten.json`, "utf-8"));
  assert.deepEqual(Object.keys(data).sort(), ["fachsemester", "fakultaeten", "nicht_freigegeben", "raeume", "studiengaenge", "termine"]);
  const semester = new Set(Object.values(data.fachsemester).flat());
  assert.ok(data.termine.every((t) => t.raeume.every((r) => data.raeume.includes(r)) && t.fachsemester.every((s) => semester.has(s))));
  assert.ok(!data.termine.some((t) => t.veranstaltung.toLowerCase().includes("person")));
});
