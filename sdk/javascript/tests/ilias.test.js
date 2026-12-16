"use strict";

/** ILIAS im SDK (lokaler Prototyp, Branch ilias-lokal): Client, Modelle, Fake und Gleichheit mit Python. */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const { Adapters } = require("../platform_sdk/adapters");
const { IliasClient, errors } = require("../platform_sdk/adapters/ilias");
const { FakeIlias } = require("../platform_sdk/adapters/ilias/testing");
const { BACKEND_UNAVAILABLE, CONTRACT_VIOLATION, NO_USER_CONTEXT } = require("../platform_sdk/adapters/transport");
const { AdapterError } = require("../platform_sdk/errors");

const JS = path.join(__dirname, "..", "platform_sdk", "adapters", "ilias");
const PY = path.join(__dirname, "..", "..", "python", "platform_sdk", "adapters", "ilias");
const LINK = "https://ilias.example.test/goto.php?target=crs_101&client_id=HSKA";
const FILE = {
  ref_id: 201, title: "Blatt 1.pdf", folder: ["Übungen"], created: "2026-12-07T10:00:00+01:00",
  updated: "2026-12-07T10:00:00+01:00", size: 2048, extension: "pdf",
  link: "https://ilias.example.test/goto.php?target=file_201&client_id=HSKA",
};
const REQ = { portal: { user: { sub: "student-test" } } };

function recorder(answer) {
  const calls = [];
  return { calls, get: async (req, pathName, params) => { calls.push([pathName, params]); return answer; } };
}

async function rejectsWith(promise, status, type) {
  await assert.rejects(promise, (err) => err instanceof AdapterError && err.status === status && err.type === type);
}

test("Aufrufe mit Adressen wie im Adapter", async () => {
  const courses = recorder({ items: [{ ref_id: 101, title: "Mathe", link: LINK }] });
  const list = await new IliasClient(courses).courses(REQ);
  assert.deepEqual(courses.calls, [["/ilias/kurse", null]]);
  assert.equal(list.items[0].link, LINK);

  const files = recorder({ course_ref_id: 101, days: 14, items: [FILE] });
  const result = await new IliasClient(files).newFiles(REQ, 101, { days: 14 });
  assert.deepEqual(files.calls, [["/ilias/kurse/101/neue-dateien", { tage: "14" }]]);
  assert.ok(result.items[0].created instanceof Date);
  assert.deepEqual([...result.items[0].folder], ["Übungen"]);
});

test("Vertragsverletzung bei Kursen", async () => {
  for (const answer of [
    { items: [{ ref_id: 101, title: "Mathe", link: LINK, neu: 1 }] },
    { items: [{ ref_id: 101, title: "Mathe", link: "http://ilias.example.test/" }] },
    { items: [{ ref_id: 0, title: "Mathe", link: LINK }] },
    [],
  ]) {
    await rejectsWith(new IliasClient(recorder(answer)).courses(REQ), 502, CONTRACT_VIOLATION);
  }
});

test("Vertragsverletzung bei Dateien", async () => {
  const { link, ...withoutLink } = FILE;
  for (const item of [{ ...FILE, created: "2026-12-07T10:00:00" }, { ...FILE, size: -1 }, withoutLink,
    { ...FILE, extra: true }]) {
    const client = new IliasClient(recorder({ course_ref_id: 101, days: 7, items: [item] }));
    await rejectsWith(client.newFiles(REQ, 101), 502, CONTRACT_VIOLATION);
  }
  assert.ok(link);
});

test("falsche Eingabe ohne Aufruf", async () => {
  for (const [refId, days] of [[0, 7], [-1, 7], ["101", 7], [true, 7], [101, 0], [101, 91], [101, 7.5]]) {
    const rec = recorder({});
    await assert.rejects(new IliasClient(rec).newFiles(REQ, refId, { days }), (err) => !(err instanceof AdapterError));
    assert.deepEqual(rec.calls, []);
  }
});

test("Entwicklungsmodus ohne Testdaten", async () => {
  const adapters = new Adapters({ adaptersUrl: null });
  await rejectsWith(adapters.ilias.courses(REQ), 501, "not-implemented");
});

// --- Fake ---------------------------------------------------------------------------------------------------------

function fakeWithData() {
  const fake = new FakeIlias();
  fake.addCourse(102, "programmieren 2");
  fake.addCourse(101, "Mathematik 1");
  fake.addFile(101, 201, "Blatt 1.pdf", { folder: ["Übungen"], daysAgo: 1 });
  fake.addFile(101, 202, "Alt.pdf", { daysAgo: 40, updatedDaysAgo: 2 });
  fake.addFile(101, 203, "Sehr alt.pdf", { daysAgo: 60 });
  return fake;
}

test("Fake: Kurse sortiert mit Links", async () => {
  const result = await fakeWithData().client().courses(REQ);
  assert.deepEqual(result.items.map((c) => c.title), ["Mathematik 1", "programmieren 2"]);
  assert.equal(result.items[0].link, LINK);
});

test("Fake: neue Dateien nach Tagen, neueste zuerst", async () => {
  const fake = fakeWithData();
  const result = await fake.client().newFiles(REQ, 101);
  assert.deepEqual(result.items.map((f) => f.title), ["Blatt 1.pdf", "Alt.pdf"]);
  const all = await fake.client().newFiles(REQ, 101, { days: 90 });
  assert.equal(all.items.at(-1).title, "Sehr alt.pdf");
  assert.deepEqual(fake.calls[0], ["GET", "/ilias/kurse/101/neue-dateien", { tage: "7" }]);
});

test("Fake: Fehler wie der Adapter", async () => {
  const cases = [
    [() => {}, 999, 404, errors.NOT_FOUND],
    [(f) => f.forbidden.add(101), 101, 403, errors.FORBIDDEN],
    [(f) => { f.accounts = new Set(["jemand-anderes"]); }, 101, 404, errors.NO_ACCOUNT],
    [(f) => { f.fail = [503, null]; }, 101, 503, BACKEND_UNAVAILABLE],
  ];
  for (const [setup, refId, status, type] of cases) {
    const fake = fakeWithData();
    setup(fake);
    await rejectsWith(fake.client().newFiles(REQ, refId), status, type);
  }
});

test("Fake: nur während einer Anfrage", async () => {
  await rejectsWith(fakeWithData().client().courses({}), 500, NO_USER_CONTEXT);
});

test("Fake: install und uninstall", () => {
  const portal = { adapters: new Adapters({ adaptersUrl: null }) };
  const original = portal.adapters.ilias;
  const fake = new FakeIlias().install(portal);
  assert.notEqual(portal.adapters.ilias, original);
  fake.uninstall();
  assert.equal(portal.adapters.ilias, original);
});

// --- gleich wie Python (sdk/README.md, Regel 6) ------------------------------------------------------------------

const camel = (name) => name.replace(/_([a-z])/g, (_, c) => c.toUpperCase());

function pyMethods(file, cls) {
  const body = fs.readFileSync(file, "utf-8").split(`class ${cls}`)[1].split(/^class /m)[0];
  return [...body.matchAll(/^    (?:async )?def ([a-z][a-z0-9_]*)\(/gm)].map((m) => camel(m[1])).sort();
}

function constants(file, lang) {
  const text = fs.readFileSync(file, "utf-8");
  const re = lang === "py" ? /^([A-Z][A-Z_]+) = "([^"]*)"/gm : /^const ([A-Z][A-Z_]+) = "([^"]*)"/gm;
  return Object.fromEntries([...text.matchAll(re)].map((m) => [m[1], m[2]]));
}

test("gleich wie Python: Fehlertypen, Aufrufe, Fake, README", () => {
  assert.deepEqual(constants(path.join(JS, "errors.js"), "js"), constants(path.join(PY, "errors.py"), "py"));
  for (const [file, cls] of [["client", "IliasClient"], ["testing", "FakeIlias"]]) {
    const jsCls = require(path.join(JS, file))[cls];
    const js = Object.getOwnPropertyNames(jsCls.prototype).filter((n) => n !== "constructor" && !n.startsWith("_"));
    assert.deepEqual(js.sort(), pyMethods(path.join(PY, `${file}.py`), cls), cls);
  }
  assert.ok(fs.readFileSync(path.join(JS, "README.md")).equals(fs.readFileSync(path.join(PY, "README.md"))));
});
