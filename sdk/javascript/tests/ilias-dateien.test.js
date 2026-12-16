"use strict";

/** ILIAS im SDK (lokaler Prototyp, Branch ilias-lokal): Inhalt, neue Dateien unter einem Objekt, Datei-Infos, Download. */

const assert = require("node:assert/strict");
const { test } = require("node:test");

const { IliasClient, errors } = require("../platform_sdk/adapters/ilias");
const { MAX_DOWNLOAD } = require("../platform_sdk/adapters/ilias/client");
const { FakeIlias } = require("../platform_sdk/adapters/ilias/testing");
const { CONTRACT_VIOLATION, DOWNLOAD_TOO_LARGE } = require("../platform_sdk/adapters/transport");
const { AdapterError } = require("../platform_sdk/errors");

const REQ = { portal: { user: { sub: "student-test" } } };
const LINK = "https://ilias.example.test/goto.php?target=file_201&client_id=HSKA";
const OBJECT = {
  ref_id: 150, type: "fold", title: "Übungen", description: "", created: null, updated: null, size: null,
  extension: null, link: "https://ilias.example.test/goto.php?target=fold_150&client_id=HSKA",
};
const INFO = {
  ref_id: 201, title: "Blatt 1.pdf", filename: "Blatt 1.pdf", size: 2048, media_type: "application/pdf",
  extension: "pdf", version: 1, updated: "2026-12-07T10:00:00+01:00", link: LINK,
};

function recorder(answer) {
  const calls = [];
  return {
    calls,
    get: async (req, pathName, params) => { calls.push([pathName, params]); return answer; },
    getBytes: async (req, pathName, { maxBytes }) => { calls.push([pathName, maxBytes]); return answer; },
  };
}

async function rejectsWith(promise, status, type) {
  await assert.rejects(promise, (err) => err instanceof AdapterError && err.status === status && err.type === type);
}

test("Adressen wie im Adapter", async () => {
  const a = recorder({ ref_id: 101, items: [OBJECT] });
  assert.equal((await new IliasClient(a).contents(REQ, 101)).items[0].type, "fold");
  const b = recorder({ ref_id: 150, days: 14, items: [] });
  await new IliasClient(b).recentFiles(REQ, 150, { days: 14 });
  const c = recorder(INFO);
  const info = await new IliasClient(c).fileInfo(REQ, 201);
  assert.ok(info.updated instanceof Date);
  const d = recorder(Buffer.from("%PDF"));
  assert.equal((await new IliasClient(d).download(REQ, 201)).toString(), "%PDF");
  assert.deepEqual([...a.calls, ...b.calls, ...c.calls, ...d.calls], [
    ["/ilias/objekte/101/inhalt", null], ["/ilias/objekte/150/neue-dateien", { tage: "14" }],
    ["/ilias/dateien/201", null], ["/ilias/dateien/201/inhalt", MAX_DOWNLOAD]]);
});

test("Vertragsverletzung bei Datei-Infos und Inhalt", async () => {
  for (const answer of [{ ...INFO, neu: 1 }, { ...INFO, filename: "" }, { ...INFO, media_type: "PDF" },
    { ...INFO, version: 0 }, { ...INFO, updated: "2026-12-07T10:00:00" }]) {
    await rejectsWith(new IliasClient(recorder(answer)).fileInfo(REQ, 201), 502, CONTRACT_VIOLATION);
  }
  for (const item of [{ ...OBJECT, type: "Fold" }, { ...OBJECT, owner: 9 }, { ...OBJECT, size: -1 }]) {
    await rejectsWith(new IliasClient(recorder({ ref_id: 101, items: [item] })).contents(REQ, 101), 502, CONTRACT_VIOLATION);
  }
});

test("falsche Eingabe ohne Aufruf", async () => {
  const rec = recorder({});
  const client = new IliasClient(rec);
  for (const call of [() => client.contents(REQ, 0), () => client.fileInfo(REQ, "201"),
    () => client.download(REQ, 201, { maxBytes: -1 }), () => client.recentFiles(REQ, 101, { days: 91 })]) {
    await assert.rejects(call(), (err) => !(err instanceof AdapterError));
  }
  assert.deepEqual(rec.calls, []);
});

function fakeWithTree() {
  const fake = new FakeIlias();
  fake.addCourse(101, "Mathematik 1");
  fake.addFolder(101, 150, "Übungen");
  fake.addFolder(150, 151, "Lösungen");
  fake.addFile(101, 201, "Blatt 1.pdf", { folder: ["Übungen"], daysAgo: 1, content: Buffer.from("%PDF-1.4 Blatt") });
  fake.addFile(101, 202, "Lösung 1.pdf", { folder: ["Übungen", "Lösungen"], daysAgo: 2 });
  fake.addFile(101, 203, "Skript.pdf", { daysAgo: 40 });
  fake.addFile(101, 204, "Video.mp4", { daysAgo: 3, size: MAX_DOWNLOAD + 1, extension: "mp4" });
  return fake;
}

test("Fake: Inhalt eine Ebene, sortiert wie Python", async () => {
  const fake = fakeWithTree();
  const course = await fake.client().contents(REQ, 101);
  assert.deepEqual(course.items.map((o) => [o.type, o.title]),
    [["file", "Skript.pdf"], ["file", "Video.mp4"], ["fold", "Übungen"]]);
  const folder = await fake.client().contents(REQ, 150);
  assert.deepEqual(folder.items.map((o) => [o.type, o.title]), [["file", "Blatt 1.pdf"], ["fold", "Lösungen"]]);
});

test("Fake: neue Dateien unter einem Ordner, Pfad relativ", async () => {
  const result = await fakeWithTree().client().recentFiles(REQ, 150, { days: 7 });
  assert.deepEqual(result.items.map((f) => [f.title, [...f.folder]]), [["Blatt 1.pdf", []], ["Lösung 1.pdf", ["Lösungen"]]]);
});

test("Fake: Datei-Infos und Download", async () => {
  const fake = fakeWithTree();
  const info = await fake.client().fileInfo(REQ, 201);
  assert.deepEqual([info.filename, info.media_type, info.size, info.version], ["Blatt 1.pdf", "application/pdf", 1024, 1]);
  assert.equal((await fake.client().download(REQ, 201)).toString(), "%PDF-1.4 Blatt");
  assert.deepEqual(fake.calls.at(-1), ["GET", "/ilias/dateien/201/inhalt", null]);
});

test("Fake: Fehler wie der Adapter", async () => {
  const cases = [
    [() => {}, (c) => c.download(REQ, 204), 413, errors.TOO_LARGE],
    [() => {}, (c) => c.download(REQ, 201, { maxBytes: 3 }), 413, DOWNLOAD_TOO_LARGE],
    [() => {}, (c) => c.fileInfo(REQ, 150), 404, errors.NOT_FOUND],
    [() => {}, (c) => c.contents(REQ, 999), 404, errors.NOT_FOUND],
    [(f) => f.forbidden.add(202), (c) => c.download(REQ, 202), 403, errors.FORBIDDEN],
    [(f) => f.forbidden.add(150), (c) => c.recentFiles(REQ, 150), 403, errors.FORBIDDEN],
    [(f) => { f.accounts = new Set(["jemand-anderes"]); }, (c) => c.download(REQ, 201), 404, errors.NO_ACCOUNT],
  ];
  for (const [setup, call, status, type] of cases) {
    const fake = fakeWithTree();
    setup(fake);
    await rejectsWith(call(fake.client()), status, type);
  }
});

test("Fake: Download nur während einer Anfrage", async () => {
  await rejectsWith(fakeWithTree().client().download({}, 201), 500, "no-user-context");
});

test("Fake: zu viele Versionen", async () => {
  const fake = fakeWithTree();
  fake.addFile(101, 205, "Folien.pdf", { size: 3 * 1024 * 1024, versions: 9 });
  fake.addFile(101, 206, "Kurz.pdf", { size: 3 * 1024 * 1024, versions: 2 });
  await rejectsWith(fake.client().download(REQ, 205), 413, errors.TOO_MANY_VERSIONS);
  assert.equal((await fake.client().fileInfo(REQ, 205)).version, 9);
  assert.equal((await fake.client().download(REQ, 206)).toString(), "Inhalt von Kurz.pdf");
  assert.equal(errors.TOO_MANY_VERSIONS, "ilias-too-many-versions");
});

test("Fake: forbidden nur das Objekt selbst", async () => {
  const fake = fakeWithTree();
  fake.forbidden.add(101);
  fake.forbidden.add(150);
  assert.equal((await fake.client().download(REQ, 201)).toString(), "%PDF-1.4 Blatt");
  assert.equal((await fake.client().fileInfo(REQ, 202)).ref_id, 202);
  assert.deepEqual((await fake.client().contents(REQ, 151)).items.map((o) => o.title), ["Lösung 1.pdf"]);
  await rejectsWith(fake.client().contents(REQ, 150), 403, errors.FORBIDDEN);
});
