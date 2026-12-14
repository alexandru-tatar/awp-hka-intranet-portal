"use strict";

/**
 * ILIAS-Übersicht im SDK (lokaler Prototyp, Branch ilias-lokal): overview(), Modelle, FakeIlias.
 * Gleiche Fälle wie python/tests/test_ilias_uebersicht.py (ilias_uebersicht_faelle.json), dazu Parität mit Python.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const { AdapterError } = require("../platform_sdk/errors");
const { BACKEND_TIMEOUT, BACKEND_UNAVAILABLE, CONTRACT_VIOLATION } = require("../platform_sdk/adapters/transport");
const { IliasClient, errors } = require("../platform_sdk/adapters/ilias");
const { FakeIlias } = require("../platform_sdk/adapters/ilias/testing");

const PY = path.join(__dirname, "..", "..", "python");
const FAELLE = JSON.parse(fs.readFileSync(path.join(PY, "tests", "ilias_uebersicht_faelle.json"), "utf-8"));
const REQ = { portal: { user: { sub: "student-test" } } };

function recorder(answer) {
  const calls = [];
  return { calls, get: async (req, pathName, params) => { calls.push([pathName, params]); return answer; } };
}

async function rejectsWith(promise, status, type) {
  await assert.rejects(promise, (err) => err instanceof AdapterError && err.status === status && err.type === type);
}

/** Gleiche Testdaten wie in Python. */
function scenario() {
  const fake = new FakeIlias();
  fake.addCourse(101, "Mathematik 1");
  fake.addCourse(102, "Betriebssysteme");
  fake.addCourse(103, "Chemie");
  fake.addFile(101, 201, "Blatt 1.pdf", { folder: ["Übungen"], daysAgo: 3 });
  fake.addFile(101, 202, "Blatt 2.pdf", { daysAgo: 1 });
  fake.addFile(101, 203, "Alt.pdf", { daysAgo: 30 });
  fake.addFile(103, 301, "Versuch.pdf", { daysAgo: 1 });
  fake.forbidden = new Set([102]);
  fake.broken = new Set([103]);
  return fake;
}

test("ein Aufruf mit Adresse wie im Adapter", async () => {
  const rec = recorder(FAELLE.gueltig);
  const result = await new IliasClient(rec).overview(REQ, { days: 14 });
  assert.deepEqual(rec.calls, [["/ilias/uebersicht", { tage: "14" }]]);
  assert.equal(result.days, 14);
  assert.deepEqual(result.items.map((i) => [i.course.ref_id, i.problem]),
    [[102, errors.FORBIDDEN], [103, errors.TECHNICAL], [101, null], [104, "ilias-neuer-fall"]]);
  const files = result.items[2].files;
  assert.deepEqual(files.map((f) => f.ref_id), [201]);
  assert.deepEqual([...files[0].folder], ["Übungen"]);
  assert.ok(files[0].created instanceof Date);
});

test("Standard sind sieben Tage", async () => {
  const rec = recorder({ days: 7, items: [] });
  await new IliasClient(rec).overview(REQ);
  assert.deepEqual(rec.calls, [["/ilias/uebersicht", { tage: "7" }]]);
});

for (const fall of FAELLE.ungueltig) {
  test(`Vertragsverletzung: ${fall.warum}`, async () => {
    await rejectsWith(new IliasClient(recorder(fall.antwort)).overview(REQ, { days: 14 }), 502, CONTRACT_VIOLATION);
  });
}

test("Tage außerhalb 1–90: Fehler ohne Aufruf", async () => {
  for (const days of [0, 91, 7.5, "7", true]) {
    const rec = recorder({ days: 7, items: [] });
    await assert.rejects(new IliasClient(rec).overview(REQ, { days }), RangeError);
    assert.deepEqual(rec.calls, []);
  }
});

test("Fake wie der Adapter (gleiches Ergebnis wie in Python)", async () => {
  const fake = scenario();
  const result = await fake.client().overview(REQ, { days: FAELLE.fake.tage });
  const got = result.items.map((i) => ({
    ref_id: i.course.ref_id, title: i.course.title, problem: i.problem, dateien: i.files.map((f) => f.ref_id),
  }));
  assert.deepEqual(got, FAELLE.fake.erwartet);
  assert.deepEqual(fake.calls, [["GET", "/ilias/uebersicht", { tage: "14" }]]);
});

test("Fake: broken gilt auch für newFiles", async () => {
  await rejectsWith(scenario().client().newFiles(REQ, 103), 504, BACKEND_TIMEOUT);
});

test("Fake: ohne Konto und fail wie bei anderen Aufrufen", async () => {
  const fake = scenario();
  fake.accounts = new Set(["jemand-anderes"]);
  await rejectsWith(fake.client().overview(REQ), 404, errors.NO_ACCOUNT);
  fake.accounts = null;
  fake.fail = [503, null];
  await rejectsWith(fake.client().overview(REQ), 503, BACKEND_UNAVAILABLE);
});

test("Parität: TECHNICAL, Methode overview, Fake-Attribut broken und Grenzen wie in Python", () => {
  const ilias = path.join(PY, "platform_sdk", "adapters", "ilias");
  const pyErrors = fs.readFileSync(path.join(ilias, "errors.py"), "utf-8");
  assert.match(pyErrors, new RegExp(`^TECHNICAL = "${errors.TECHNICAL}"$`, "m"));
  assert.match(fs.readFileSync(path.join(ilias, "client.py"), "utf-8"), /async def overview\(self, days: int = 7\) -> Overview:/);
  assert.match(fs.readFileSync(path.join(ilias, "testing.py"), "utf-8"), /self\.broken: set\[int\] = set\(\)/);
  const models = fs.readFileSync(path.join(ilias, "models.py"), "utf-8");
  assert.match(models, /PROBLEM = r"\^\[a-z\]\[a-z0-9-\]\{0,63\}\$"/);
  assert.match(models, /class Overview\(_Strict\):[\s\S]*?days: int = Field\(ge=1, le=90\)\n {4}items: list\[CourseNews\] = Field\(max_length=500\)/);
  assert.match(models, /files: list\[NewFile\] = Field\(max_length=2000\)\n {4}problem: str \| None = Field\(pattern=PROBLEM\)/);
});
