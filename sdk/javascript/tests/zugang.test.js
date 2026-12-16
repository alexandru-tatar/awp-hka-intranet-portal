"use strict";

/** Zugang (Branch zugang-lokal): Client über HTTP gegen einen kleinen Adapter, wie test_zugang.py; Parität zu Python. */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { AdapterError } = require("../platform_sdk");
const { Adapters } = require("../platform_sdk/adapters");
const { ZugangClient, errors } = require("../platform_sdk/adapters/zugang");
const transport = require("../platform_sdk/adapters/transport");

const DATEN = { daten: { mails: [{ betreff: "Erfunden" }] }, fehler: { kalender: "technisch" } };
const req = { portal: { assertion: "tok", requestId: "rid-1", user: { sub: "test-person" } } };
const PY = path.join(__dirname, "..", "..", "python", "platform_sdk", "adapters");

let server;
let base;
let handler;
const seen = [];

before(async () => {
  server = http.createServer((request, response) => {
    let body = "";
    request.on("data", (chunk) => { body += chunk; });
    request.on("end", () => {
      seen.push([request.method, request.url, request.headers.authorization, body ? JSON.parse(body) : null]);
      handler(response);
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});

after(() => new Promise((resolve) => server.close(resolve)));

function client(fn) {
  seen.length = 0;
  handler = fn;
  return new ZugangClient(new transport.HttpTransport(base));
}

const json = (status, body) => (response) => {
  response.writeHead(status, { "Content-Type": "application/json" });
  response.end(JSON.stringify(body));
};

test("holen schickt nur die Arten und gibt Daten und Fehler", async () => {
  assert.deepEqual(await client(json(200, DATEN)).holen(req, ["mails", "kalender"]), DATEN);
  assert.deepEqual(seen, [["POST", "/zugang/daten", "Bearer tok", { arten: ["mails", "kalender"] }]]);
});

test("falsche Arten vor dem Senden", async () => {
  const c = client(() => assert.fail("darf nicht senden"));
  for (const arten of [[], ["mails", "mails"], ["noten"], "mails", ["Mails"], [1], null]) {
    await assert.rejects(c.holen(req, arten), TypeError);
  }
  assert.equal(seen.length, 0);
});

test("fremde Antwortform ist contract-violation", async () => {
  for (const antwort of [{ daten: { kurse: [] }, fehler: {} }, { daten: { mails: ["x"] }, fehler: {} },
    { daten: { mails: [] }, fehler: { mails: "technisch" } }, { daten: {}, fehler: { mails: "Text" } },
    { daten: {}, fehler: {}, mehr: 1 }, []]) {
    await assert.rejects(client(json(200, antwort)).holen(req, ["mails"]),
      (err) => err instanceof AdapterError && err.status === 502 && err.type === transport.CONTRACT_VIOLATION);
  }
});

test("Fehlertypen des Adapters", async () => {
  for (const [status, kind] of [[404, errors.NOT_CONNECTED], [401, errors.TOKEN_USED], [401, errors.TOKEN_INVALID],
    [401, errors.TOKEN_MISSING], [403, errors.FORBIDDEN], [423, errors.LOCKED], [423, errors.REJECTED]]) {
    await assert.rejects(client(json(status, { type: `urn:hka:problem:${kind}`, detail: "x" })).holen(req, ["mails"]),
      (err) => err instanceof AdapterError && err.status === status && err.type === kind);
  }
});

test("ohne Adapter nicht verfügbar und in Adapters eingehängt", async () => {
  await assert.rejects(new ZugangClient(new transport.FixtureTransport()).holen(req, ["mails"]),
    (err) => err.type === transport.NOT_IMPLEMENTED);
  assert.ok(new Adapters({}).zugang instanceof ZugangClient);
});

test("Parität zu Python: Fehlertypen, Aufrufe, Transport", () => {
  const py = fs.readFileSync(path.join(PY, "zugang", "errors.py"), "utf-8");
  const pyConsts = Object.fromEntries([...py.matchAll(/^([A-Z][A-Z_]+) = "([^"]*)"/gm)].map((m) => [m[1], m[2]]));
  assert.deepEqual({ ...errors }, pyConsts);
  const pyClient = fs.readFileSync(path.join(PY, "zugang", "client.py"), "utf-8");
  const pyMethods = [...pyClient.split("class ZugangClient")[1].matchAll(/^    (?:async )?def ([a-z][a-z0-9_]*)\(/gm)]
    .map((m) => m[1]);
  const jsMethods = Object.getOwnPropertyNames(ZugangClient.prototype).filter((n) => n !== "constructor");
  assert.deepEqual(jsMethods, pyMethods);
  const pyTransport = fs.readFileSync(path.join(PY, "transport.py"), "utf-8");
  assert.equal((pyTransport.match(/async def post_json\(/g) || []).length, 3); // Protocol, Http, Fixture
  assert.equal(typeof transport.HttpTransport.prototype.postJson, "function");
  assert.equal(typeof transport.FixtureTransport.prototype.postJson, "function");
});
