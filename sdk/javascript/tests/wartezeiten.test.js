// Wartezeiten des SDK auf den Adapter (HKA-172): lesen 8 s, Dateien 28 s, auch der ZIP-Download (openStream).
// Paritätstest: dieselben Werte wie im Python-SDK (READ_TIMEOUT_SECONDS, FILE_TIMEOUT_SECONDS).
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { AdapterError } = require("../platform_sdk");
const transport = require("../platform_sdk/adapters/transport");

const PY = path.join(__dirname, "..", "..", "python", "platform_sdk", "adapters", "transport.py");

function pySeconds(name) {
  const match = fs.readFileSync(PY, "utf-8").match(new RegExp(`^${name} = ([0-9.]+)`, "m"));
  assert.ok(match, `${name} fehlt in transport.py`);
  return Number(match[1]);
}

test("gleiche Wartezeiten wie im Python-SDK", () => {
  assert.equal(transport.READ_TIMEOUT_MS, pySeconds("READ_TIMEOUT_SECONDS") * 1000);
  assert.equal(transport.FILE_TIMEOUT_MS, pySeconds("FILE_TIMEOUT_SECONDS") * 1000);
  assert.equal(transport.READ_TIMEOUT_MS, 8000);
  assert.equal(transport.FILE_TIMEOUT_MS, 28000);
});

test("jeder Aufruf nutzt seine Wartezeit, ZIP 28 s statt 60 s", async () => {
  const req = { portal: { assertion: "tok", requestId: "rid-1", user: { sub: "p" } } };
  const calls = {
    get: (t) => t.get(req, "/liste"),
    send: (t) => t.send(req, "POST", "/aktion", {}),
    putBytes: (t) => t.putBytes(req, "/datei", Buffer.from("x")),
    getBytes: (t) => t.getBytes(req, "/datei", { maxBytes: 10 }),
    openStream: (t) => t.openStream(req, "/ordner.zip"),
  };
  const expected = { get: 8000, send: 28000, putBytes: 28000, getBytes: 28000, openStream: 28000 };
  for (const [name, call] of Object.entries(calls)) {
    const http = new transport.HttpTransport("http://adapter.test");
    let seen = null;
    http._fetch = async (url, init, ms, requestId) => {
      seen = ms;
      throw new AdapterError(503, transport.BACKEND_UNAVAILABLE, "", requestId);
    };
    await assert.rejects(call(http), AdapterError);
    assert.equal(seen, expected[name], name);
  }
});

test("keine festen Zahlen mehr in den Aufrufen", () => {
  const js = fs.readFileSync(path.join(__dirname, "..", "platform_sdk", "adapters", "transport.js"), "utf-8");
  assert.doesNotMatch(js, /_fetch\([^)]*\b\d{4,}\b/);
});
