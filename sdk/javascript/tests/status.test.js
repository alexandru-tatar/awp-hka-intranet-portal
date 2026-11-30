"use strict";

/** Statusseite <base>/status: welcher Stand läuft (HKA-71). Gleiche Fälle wie python/tests/test_status.py. */

const assert = require("node:assert/strict");
const { afterEach, test } = require("node:test");
const { makeApp, makePortal, makeToken, serve } = require("./helpers");

const GUELTIG = {
  PORTAL_IMAGE_TAG: "test-20261125-1430",
  PORTAL_IMAGE_CREATED: "2026-11-25T14:30:00+01:00",
  PORTAL_IMAGE_REVISION: "a1b2c3d",
};

afterEach(() => {
  for (const name of [...Object.keys(GUELTIG), "PORTAL_GEHEIM_TEST"]) delete process.env[name];
});

async function holeStatus(pfad = "/status", portal = makePortal(), headers = { "X-Portal-Assertion": makeToken() }) {
  const app = await serve(makeApp(portal));
  try {
    const response = await fetch(`${app.base}${pfad}`, { headers });
    return { status: response.status, headers: response.headers, text: await response.text() };
  } finally {
    await app.close();
  }
}

test("ohne Build-Daten: unbekannt", async () => {
  const response = await holeStatus();
  assert.equal(response.status, 200);
  assert.deepEqual(JSON.parse(response.text), { app: "noten", tag: "unbekannt", gebaut: "unbekannt", commit: "unbekannt" });
  assert.equal(response.headers.get("cache-control"), "no-store");
});

test("mit Build-Daten", async () => {
  Object.assign(process.env, GUELTIG);
  assert.deepEqual(JSON.parse((await holeStatus()).text), {
    app: "noten", tag: "test-20261125-1430", gebaut: "2026-11-25T14:30:00+01:00", commit: "a1b2c3d",
  });
});

for (const [name, value] of [
  ["PORTAL_IMAGE_TAG", "latest"],
  ["PORTAL_IMAGE_TAG", "test-20261125-1430\nGEHEIM=1"],
  ["PORTAL_IMAGE_CREATED", "gestern"],
  ["PORTAL_IMAGE_REVISION", "$(cat /run/secrets/key)"],
  ["PORTAL_IMAGE_REVISION", "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3"],
]) {
  test(`ungültiger Wert wird nie ausgegeben: ${name}`, async () => {
    process.env[name] = value;
    const { text } = await holeStatus();
    assert.ok(!text.includes(value));
    assert.ok(text.includes("unbekannt"));
  });
}

test("prod-Tag mit Zähler und -dirty", async () => {
  process.env.PORTAL_IMAGE_TAG = "prod-20261125-1430-2";
  process.env.PORTAL_IMAGE_REVISION = "a1b2c3d-dirty";
  const data = JSON.parse((await holeStatus()).text);
  assert.deepEqual([data.tag, data.commit], ["prod-20261125-1430-2", "a1b2c3d-dirty"]);
});

test("keine Secrets und keine Umgebung", async () => {
  process.env.PORTAL_GEHEIM_TEST = "nicht-ausgeben";
  const { text } = await holeStatus();
  assert.deepEqual(Object.keys(JSON.parse(text)).sort(), ["app", "commit", "gebaut", "tag"]);
  assert.ok(!text.includes("nicht-ausgeben"));
});

test("unter dem Basis-Pfad der App", async () => {
  const portal = () => makePortal({ basePath: "/apps/noten" });
  assert.equal((await holeStatus("/apps/noten/status", portal())).status, 200);
  assert.notEqual((await holeStatus("/status", portal())).status, 200);
});

test("Statusseite verlangt Anmeldung (R-PORT-2, offen ist nur /healthz)", async () => {
  assert.equal((await holeStatus("/status", makePortal(), {})).status, 401);
  assert.equal((await holeStatus("/status", makePortal(), { "X-Portal-Assertion": makeToken({ aud: ["andere-app"] }) })).status, 401);
});
