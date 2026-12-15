"use strict";

/**
 * P16: App auf eigenem Host (`<slug>.<app-domain>`): `PORTAL_BASE_PATH` leer, `PORTAL_PUBLIC_URL` für Links auf das
 * Portal. Gleiche Fälle wie `python/tests/test_app_host.py`.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { Portal } = require("../platform_sdk");
const { Config, DEV_REFUSED, PUBLIC_URL_INVALID } = require("../platform_sdk/config");
const { ISSUER, KEYS, MANIFEST, makeApp, makeToken, serve } = require("./helpers");

const PUBLIC = "https://portal.example.org";
const ENV_KEYS = ["PORTAL_DEV", "PORTAL_ENV", "PORTAL_BASE_PATH", "PORTAL_PUBLIC_URL"];
let appHost;

before(async () => {
  const config = new Config({
    env: "test",
    slug: "noten",
    basePath: "",
    apiUrl: "http://127.0.0.1:9",
    adaptersUrl: null,
    issuer: ISSUER,
    dev: false,
    manifest: MANIFEST,
    publicUrl: PUBLIC,
  });
  const portal = new Portal(config);
  portal.jwks = KEYS;
  appHost = await serve(makeApp(portal));
});

after(async () => {
  await appHost.close();
});

/** `Config.fromEnv` mit genau diesen PORTAL_-Werten. */
function fromEnv(values) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sdk-"));
  fs.writeFileSync(path.join(dir, "manifest.json"), '{"slug": "noten"}');
  const saved = { ...process.env };
  for (const key of ENV_KEYS) delete process.env[key];
  Object.assign(process.env, values);
  try {
    return Config.fromEnv(path.join(dir, "manifest.json"));
  } finally {
    process.env = saved;
  }
}

const student = () => ({ "X-Portal-Assertion": makeToken() });

test("PORTAL_PUBLIC_URL aus der Umgebung", () => {
  const config = fromEnv({ PORTAL_PUBLIC_URL: " https://portal.example.org:8443/ " });
  assert.equal(config.publicUrl, "https://portal.example.org:8443");
  assert.equal(config.basePath, "");
});

test("ohne PORTAL_PUBLIC_URL leer", () => {
  assert.equal(fromEnv({}).publicUrl, "");
});

test("ungültige PORTAL_PUBLIC_URL abgelehnt", () => {
  for (const value of ["portal.example.org", "https://portal.example.org/pfad", "ftp://portal.example.org",
    "https://portal.example.org?x=1", "https://u@portal.example.org", "https://portal.example.org:",
    "javascript:alert(1)"]) {
    assert.throws(() => fromEnv({ PORTAL_PUBLIC_URL: value }), { message: PUBLIC_URL_INVALID }, value);
  }
});

test("Entwicklungsmodus mit PORTAL_PUBLIC_URL abgelehnt", () => {
  assert.throws(() => fromEnv({ PORTAL_DEV: "1", PORTAL_PUBLIC_URL: PUBLIC }), { message: DEV_REFUSED });
});

test("Rahmen verlinkt Startseite und Abmelden auf das Portal", async () => {
  const html = await (await fetch(`${appHost.base}/`, { headers: student() })).text();
  assert.ok(html.includes(`<a class="brand" href="${PUBLIC}/">`));
  // Ein POST vom App-Host wäre für das Gateway fremde Herkunft: GET auf die Abmelde-Seite des Portals
  assert.ok(html.includes(`<form id="logout-form" method="get" action="${PUBLIC}/logout" hidden></form>`));
  assert.ok(html.split("<noscript>")[1].split("</noscript>")[0].includes(`<a href="${PUBLIC}/logout">`));
  // Eigene Inhalte der App bleiben relativ zum App-Host
  assert.ok(html.includes('href="/static/app.css"'));
});

test("Fehlerseite im Rahmen führt zur Startseite des Portals", async () => {
  const response = await fetch(`${appHost.base}/nur-professor`, { headers: { ...student(), Accept: "text/html" } });
  assert.equal(response.status, 403);
  assert.ok((await response.text()).includes(`<a class="cta" href="${PUBLIC}/">zur Startseite</a>`));
});
