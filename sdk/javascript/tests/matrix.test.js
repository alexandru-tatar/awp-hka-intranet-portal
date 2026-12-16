"use strict";

/**
 * Matrix (HKA-134): Client über HTTP gegen einen kleinen Adapter, Fake, Testdaten für make dev (wie test_matrix.py);
 * dazu Räume, ein Raum und Senden für die Matrix-App.
 *
 * AK1: Raum, Absender, Zeit und Text kommen so an, wie der Adapter sie liefert. AK2: Person ohne Matrix-Konto ergibt
 * den Fehlertyp `matrix-no-account` mit 404.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { AdapterError } = require("../platform_sdk");
const { MatrixClient, errors } = require("../platform_sdk/adapters/matrix");
const { FakeMatrix } = require("../platform_sdk/adapters/matrix/testing");
const transport = require("../platform_sdk/adapters/transport");

const NACHRICHT = { absender: "IT-Service", zeit: "2026-12-14T10:15:00+01:00", text: "Die Wartung ist verschoben." };
const VERSCHLUESSELT = { absender: "Verwaltung (Beispiel)", zeit: "2026-12-14T09:30:00+01:00", text: null };
const ANTWORT = { raeume: [
  { id: "!it-info:hka.example", name: "Info IT-Service", ungelesen: 2, verschluesselt: false, nachrichten: [NACHRICHT] },
  { id: "!vertraulich:hka.example", name: null, ungelesen: 1, verschluesselt: true, nachrichten: [VERSCHLUESSELT] },
] };
const requestAs = (sub) => ({ portal: { assertion: "tok", requestId: "rid-1", user: { sub } } });
const req = requestAs("student-test");

let server;
let base;
let handler;
const seen = [];

before(async () => {
  server = http.createServer((request, response) => {
    const url = new URL(request.url, "http://x");
    seen.push([url.pathname, Object.fromEntries(url.searchParams), request.headers.authorization]);
    handler(url, response, request);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});

after(() => new Promise((resolve) => server.close(resolve)));

function client(fn) {
  seen.length = 0;
  handler = fn;
  return new MatrixClient(new transport.HttpTransport(base));
}

function json(response, status, body, type = "application/json") {
  response.writeHead(status, { "Content-Type": type });
  response.end(JSON.stringify(body));
}

async function rejectsWith(promise, status, type) {
  await assert.rejects(promise, (err) => {
    assert.ok(err instanceof AdapterError, String(err));
    assert.deepEqual([err.status, err.type], [status, type]);
    return true;
  });
}

// --- AK1: Raum, Absender, Zeit und Text über HTTP -----------------------------------------------------------------

test("AK1: neue Nachrichten über HTTP", async () => {
  const result = await client((url, res) => json(res, 200, ANTWORT)).newMessages(req, 5);
  assert.deepEqual(seen, [["/matrix/nachrichten", { limit: "5" }, "Bearer tok"]]);
  const [it, vertraulich] = result.raeume;
  assert.deepEqual([it.id, it.name, it.ungelesen, it.verschluesselt], ["!it-info:hka.example", "Info IT-Service", 2, false]);
  assert.deepEqual({ ...it.nachrichten[0] }, NACHRICHT);
  assert.deepEqual([vertraulich.name, vertraulich.verschluesselt, vertraulich.nachrichten[0].text], [null, true, null]);
});

test("AK1: Standardlimit 20", async () => {
  assert.deepEqual((await client((url, res) => json(res, 200, { raeume: [] })).newMessages(req)).raeume, []);
  assert.deepEqual(seen[0][1], { limit: "20" });
});

test("Antwort außerhalb der Beschreibung ist contract-violation", async () => {
  const room = ANTWORT.raeume[0];
  for (const body of [
    { raeume: [{ ...room, extra: 1 }] },
    { raeume: [{ ...room, ungelesen: 0 }] },
    { raeume: [{ ...room, id: "it-info" }] },
    { raeume: [{ ...room, nachrichten: [{ ...NACHRICHT, zeit: "gestern" }] }] },
    { raeume: [{ ...room, nachrichten: [{ absender: "A", zeit: NACHRICHT.zeit }] }] },
    { items: [] },
  ]) {
    await rejectsWith(client((url, res) => json(res, 200, body)).newMessages(req), 502, transport.CONTRACT_VIOLATION);
  }
});

// --- AK2: Person ohne Matrix-Konto und weitere Fehler -------------------------------------------------------------

test("AK2: Fehler des Adapters kommen mit type", async () => {
  const problem = (kind) => ({ type: `urn:hka:problem:${kind}`, detail: "Adaptertext" });
  for (const [status, body, type, kind] of [
    [404, problem("matrix-no-account"), "application/problem+json", errors.NO_ACCOUNT],
    [403, problem("scope-not-granted"), "application/problem+json", transport.SCOPE_NOT_GRANTED],
    [501, { detail: "Matrix is not connected" }, "application/json", transport.BACKEND_UNAVAILABLE],
    [502, { detail: "Matrix rejected the adapter" }, "application/json", transport.BACKEND_UNAVAILABLE],
    [504, { detail: "timeout" }, "application/json", transport.BACKEND_TIMEOUT],
  ]) {
    await rejectsWith(client((url, res) => json(res, status, body, type)).newMessages(req), status, kind);
  }
});

test("Fehlertypen als Konstanten", () => {
  assert.equal(errors.NO_ACCOUNT, "matrix-no-account");
});

test("falsches limit wird nicht gesendet", async () => {
  const c = client(() => assert.fail("darf nicht gesendet werden"));
  for (const limit of [0, 51, -1, 2.5, "5", true, null]) {
    await assert.rejects(c.newMessages(req, limit), TypeError, String(limit));
  }
  assert.deepEqual(seen, []);
});

// --- Fake ---------------------------------------------------------------------------------------------------------

test("Fake mit Testdaten und limit", async () => {
  const result = await new FakeMatrix().client().newMessages(req, 1);
  assert.deepEqual(result.raeume.map((r) => r.name),
    ["Info IT-Service", "Verwaltung intern (Beispiel)", "Fachschaft INFB (Beispiel)"]);
  assert.deepEqual([result.raeume[0].ungelesen, result.raeume[0].nachrichten.length], [2, 1]);
  assert.deepEqual(result.raeume[1].nachrichten.map((m) => m.text), [null]);
});

test("AK2: Fake, Person ohne Konto 404", async () => {
  await rejectsWith(new FakeMatrix().client().newMessages(requestAs("student-empty")), 404, errors.NO_ACCOUNT);
});

test("Fake: fail, install und ohne Anmeldung", async () => {
  const portal = { adapters: { matrix: "original" } };
  const fake = new FakeMatrix({ personen: { "student-test": { raeume: [] } } }).install(portal);
  assert.deepEqual((await portal.adapters.matrix.newMessages(req)).raeume, []);
  fake.fail = [503, null];
  await rejectsWith(portal.adapters.matrix.newMessages(req), 503, transport.BACKEND_UNAVAILABLE);
  assert.deepEqual(fake.calls, [["GET", "/matrix/nachrichten", { limit: "20" }], ["GET", "/matrix/nachrichten", { limit: "20" }]]);
  fake.uninstall();
  assert.equal(portal.adapters.matrix, "original");
  await rejectsWith(new FakeMatrix().client().newMessages({}), 500, "no-user-context");
});

// --- Testdaten für make dev (FixtureTransport) --------------------------------------------------------------------

test("make dev liefert Testdaten", async () => {
  const matrix = new MatrixClient(new transport.FixtureTransport());
  assert.equal((await matrix.newMessages(req)).raeume.length, 3);
  await rejectsWith(matrix.newMessages(requestAs("student-empty")), 404, errors.NO_ACCOUNT);
});

test("Testdaten ohne Personenbezug", () => {
  const file = path.join(__dirname, "..", "platform_sdk", "adapters", "matrix", "fixtures", "testdaten.json");
  const data = JSON.parse(fs.readFileSync(file, "utf-8"));
  assert.deepEqual(Object.keys(data.personen), ["student-test"]);
  const rooms = data.personen["student-test"].raeume;
  assert.ok(rooms.every((room) => room.id.endsWith(":hka.example")));
  const messages = rooms.flatMap((room) => room.nachrichten);
  const senders = new Set(messages.filter((m) => !m.eigene).map((m) => m.absender));
  assert.deepEqual([...senders].sort(), ["Fachschaft (Beispiel)", "IT-Service", "Projekt-Bot (Beispiel)",
    "Verwaltung (Beispiel)"]);
  // eigene Nachrichten: erfundener Name der Testperson aus dem Entwicklungsmodus
  assert.deepEqual([...new Set(messages.filter((m) => m.eigene).map((m) => m.absender))], ["Erika Musterfrau"]);
});

// --- Räume, ein Raum, Senden (Matrix-App) ---------------------------------------------------------------------------

const { devFake, resetDevFake } = require("../platform_sdk/adapters/matrix/testing");

const RAUM = { id: "!fachschaft:hka.example", name: "Fachschaft INFB (Beispiel)", ungelesen: 0, verschluesselt: false,
  nachrichten: [{ ...NACHRICHT, eigene: true }] };

test("Räume und ein Raum über HTTP", async () => {
  const matrix = client((url, response) => {
    if (url.pathname === "/matrix/raeume") {
      const { nachrichten, ...summary } = RAUM;
      return json(response, 200, { raeume: [{ ...summary, spaces: [{ id: "!infb:hka.example", name: "Fakultät" }] }] });
    }
    return json(response, 200, RAUM);
  });
  const room = (await matrix.rooms(req)).raeume[0];
  assert.equal(room.ungelesen, 0);
  assert.deepEqual(room.spaces.map((s) => s.name), ["Fakultät"]);
  const view = await matrix.room(req, "!fachschaft:hka.example", 5);
  assert.equal(view.nachrichten[0].eigene, true);
  assert.deepEqual(seen[1].slice(0, 2), ["/matrix/raeume/!fachschaft%3Ahka.example", { limit: "5" }]);
});

test("Senden über HTTP", async () => {
  let body;
  let method;
  const matrix = client((url, response, request) => {
    method = request.method;
    let raw = "";
    request.on("data", (chunk) => { raw += chunk; });
    request.on("end", () => { body = JSON.parse(raw); json(response, 201, { id: "$neu" }); });
  });
  assert.equal(await matrix.send(req, "!fachschaft:hka.example", "Hallo"), undefined);
  assert.equal(method, "POST");
  assert.equal(seen[0][0], "/matrix/raeume/!fachschaft%3Ahka.example/nachrichten");
  assert.deepEqual(body, { text: "Hallo" });
});

test("falsche Raum-ID oder falscher Text wird nicht gesendet", async () => {
  const matrix = client((url, response) => json(response, 500, {}));
  for (const raumId of ["fachschaft", "!a b:hka.example", "!x:hka.example/../y", 7, ""]) {
    await assert.rejects(matrix.room(req, raumId), TypeError);
    await assert.rejects(matrix.send(req, raumId, "Hallo"), TypeError);
  }
  for (const text of ["", "   ", "x".repeat(2001), null]) {
    await assert.rejects(matrix.send(req, "!fachschaft:hka.example", text), TypeError);
  }
  assert.equal(seen.length, 0);
});

test("Fehler beim Senden kommen mit type", async () => {
  for (const [status, kind] of [[404, errors.NOT_FOUND], [409, errors.ENCRYPTED], [422, errors.INVALID]]) {
    const matrix = client((url, response) => json(response, status, { type: `urn:hka:problem:${kind}`, detail: "x" },
      "application/problem+json"));
    await rejectsWith(matrix.send(req, "!fachschaft:hka.example", "Hallo"), status, kind);
  }
});

test("Fake: Räume, ein Raum und Senden", async () => {
  const fake = new FakeMatrix();
  const matrix = fake.client();
  assert.deepEqual((await matrix.rooms(req)).raeume.map((r) => r.name), ["Info IT-Service",
    "Verwaltung intern (Beispiel)", "Fachschaft INFB (Beispiel)", "Projektgruppe (Beispiel)"]);
  await matrix.send(req, "!projekt:hka.example", "Bis Montag.");
  assert.deepEqual(fake.sent, [["!projekt:hka.example", "Bis Montag."]]);
  assert.equal((await matrix.rooms(req)).raeume[0].name, "Projektgruppe (Beispiel)");
  const view = await matrix.room(req, "!projekt:hka.example", 2);
  assert.deepEqual(view.nachrichten.map((m) => [m.text, m.eigene, m.absender]), [
    ["Bis Montag.", true, "Erika Musterfrau"], ["Danke, ich schaue es mir am Montag an.", true, "Erika Musterfrau"]]);
  assert.match(view.nachrichten[0].zeit, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+0[12]:00$/);
  assert.ok(!(await matrix.newMessages(req)).raeume.some((r) => r.name === "Projektgruppe (Beispiel)"));
});

test("Fake: Fehler wie der Adapter", async () => {
  const matrix = new FakeMatrix().client();
  await rejectsWith(matrix.room(req, "!gibtsnicht:hka.example"), 404, errors.NOT_FOUND);
  await rejectsWith(matrix.send(req, "!gibtsnicht:hka.example", "Hallo"), 404, errors.NOT_FOUND);
  await rejectsWith(matrix.send(req, "!vertraulich:hka.example", "Hallo"), 409, errors.ENCRYPTED);
});

test("make dev: Gesendetes bleibt bis zum Neustart", async () => {
  resetDevFake();
  const matrix = new MatrixClient(new transport.FixtureTransport());
  await matrix.send(req, "!fachschaft:hka.example", "Ich komme.");
  assert.equal((await matrix.room(req, "!fachschaft:hka.example")).nachrichten[0].text, "Ich komme.");
  assert.equal(devFake().sent.length, 1);
  resetDevFake();
  assert.notEqual((await matrix.room(req, "!fachschaft:hka.example")).nachrichten[0].text, "Ich komme.");
});

// --- Spaces --------------------------------------------------------------------------------------------------------

test("Räume ohne gültige spaces sind contract-violation", async () => {
  for (const spaces of [undefined, [{ id: "kein-raum", name: "X" }], [{ id: "!s:hka.example" }]]) {
    const room = { id: "!r:hka.example", name: null, ungelesen: 0, verschluesselt: false };
    if (spaces !== undefined) room.spaces = spaces;
    const matrix = client((url, response) => json(response, 200, { raeume: [room] }));
    await rejectsWith(matrix.rooms(req), 502, transport.CONTRACT_VIOLATION);
  }
});

test("Fake: Räume mit Spaces, ein Space ist kein Raum", async () => {
  const matrix = new FakeMatrix().client();
  const spaces = Object.fromEntries((await matrix.rooms(req)).raeume.map((r) => [r.id, r.spaces.map((s) => s.id)]));
  assert.deepEqual(spaces["!fachschaft:hka.example"], ["!infb:hka.example"]);
  assert.deepEqual(spaces["!projekt:hka.example"], ["!infb:hka.example"]);
  assert.deepEqual(spaces["!it-info:hka.example"], []);
  assert.ok(!("!infb:hka.example" in spaces));
  await rejectsWith(matrix.room(req, "!infb:hka.example"), 404, errors.NOT_FOUND);
  await rejectsWith(matrix.send(req, "!infb:hka.example", "Hallo"), 404, errors.NOT_FOUND);
});
