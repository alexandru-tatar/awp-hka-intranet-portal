"use strict";

/**
 * ILIAS für Tests der App: Kurse und Dateien im Speicher, die sich wie der Adapter verhalten (gleiche Fehlertypen).
 *
 *   const { FakeIlias } = require("../platform_sdk/adapters/ilias/testing");
 *   const fake = new FakeIlias();
 *   fake.addCourse(101, "Mathematik 1");
 *   fake.addFolder(101, 150, "Übungen");
 *   fake.addFile(101, 201, "Blatt 1.pdf", { folder: ["Übungen"], daysAgo: 1, content: Buffer.from("%PDF-1.4 ...") });
 *   fake.install(portal);          // portal.adapters.ilias arbeitet jetzt mit dem Fake
 */

const { AdapterError } = require("../../errors");
const { BACKEND_TIMEOUT, BACKEND_UNAVAILABLE, DOWNLOAD_TOO_LARGE, NO_USER_CONTEXT } = require("../transport");
const errors = require("./errors");
const { IliasClient, MAX_DOWNLOAD } = require("./client");

const ALL_VERSIONS_MAX = 32 * 1024 * 1024; // wie der Adapter: Inhalt aller Versionen in einer Antwort von ILIAS

const BASE_URL = "https://ilias.example.test/";
const NOW = new Date("2026-12-08T12:00:00Z");
const DAY = 24 * 60 * 60 * 1000;

const link = (target) => `${BASE_URL}goto.php?${new URLSearchParams({ target, client_id: "HSKA" })}`;
const newest = (f) => Math.max(f.created.getTime(), f.updated.getTime());
const startsWith = (list, prefix) => prefix.every((name, i) => list[i] === name);
const sameList = (a, b) => a.length === b.length && startsWith(a, b);
const caseKey = (value) => value.toLowerCase();
// Typ nach Endung, wie die feste Liste des Adapters (Auszug); sonst application/octet-stream.
const MEDIA_TYPES = {
  pdf: "application/pdf", txt: "text/plain", zip: "application/zip", png: "image/png",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
};

/**
 * Kurse und Dateien im Speicher. Die Person kommt wie im Adapter nur aus der Anmeldung (`sub`).
 *
 * - `addCourse`, `addFolder` und `addFile` legen Testdaten an; Zeiten relativ zu `now` (fest, Standard `NOW`).
 *   Ordner erscheinen in `contents` nur, wenn sie mit `addFolder` angelegt sind; Dateien gehören über `folder`
 *   (Namen von oben nach unten) zu ihnen.
 * - `accounts`: Personen (`sub`) mit verbundenem Konto; `null` (Standard): jede Person. Sonst `ilias-no-account`.
 * - `forbidden`: Kurse, Ordner oder Dateien (ref_id), die ILIAS verweigert (`ilias-forbidden`). Wie im Adapter (und in
 *   ILIAS 9) nur genau diese Objekte, nicht, was darunter liegt; in Listen fehlen sie.
 * - `broken`: Kurse (ref_id), deren neue Dateien technisch scheitern (`backend-timeout`); in der Übersicht steht bei
 *   ihnen `problem = "technical"`, die anderen Kurse bleiben.
 * - `calls`: jeder Aufruf als `[methode, pfad, params]`.
 * - `fail = [status, type]`: jeder folgende Aufruf scheitert so (`type` null → `backend-unavailable`).
 */
class FakeIlias {
  constructor() {
    this.now = NOW;
    this.courses = new Map();
    this.files = new Map();
    this.folders = new Map();
    this.accounts = null;
    this.forbidden = new Set();
    this.broken = new Set();
    this.calls = [];
    this.fail = null;
    this._installed = null;
  }

  // --- Einbau ---------------------------------------------------------------------------------------------------

  client() {
    return new IliasClient(this);
  }

  /** `portal.adapters.ilias` durch einen Client mit diesem Fake ersetzen (`uninstall` stellt zurück). */
  install(portal) {
    this._installed = [portal, portal.adapters.ilias];
    portal.adapters.ilias = this.client();
    return this;
  }

  uninstall() {
    if (!this._installed) return;
    const [portal, original] = this._installed;
    portal.adapters.ilias = original;
    this._installed = null;
  }

  // --- Testdaten ------------------------------------------------------------------------------------------------

  addCourse(refId, title) {
    this.courses.set(refId, title);
    if (!this.files.has(refId)) this.files.set(refId, []);
  }

  /**
   * Datei im Kurs `course` (muss es geben), angelegt vor `daysAgo` Tagen, geändert vor `updatedDaysAgo` Tagen.
   * `content`: Inhalt für `download` (ohne Angabe: ein kurzer Text); `size` über 10 MB → `ilias-too-large`.
   * `versions`: Zahl der Versionen; zusammen zu groß (wie im Adapter geschätzt) → `ilias-too-many-versions`.
   */
  addFile(course, refId, title, { folder = [], daysAgo = 0, updatedDaysAgo = null, size = 1024, extension = "pdf", content = null, versions = 1 } = {}) {
    if (!this.courses.has(course)) throw new Error(`Kurs ${course} fehlt: zuerst addCourse`);
    const created = new Date(this.now.getTime() - daysAgo * DAY);
    const updated = new Date(this.now.getTime() - (updatedDaysAgo ?? daysAgo) * DAY);
    this.files.get(course).push({
      ref_id: refId, title, folder: [...folder], created, updated, size, extension,
      content: content ?? Buffer.from(`Inhalt von ${title}`), versions,
    });
  }

  /** Ordner in einem Kurs oder Ordner `parent` (muss es geben). */
  addFolder(parent, refId, title) {
    let course;
    let path;
    if (this.courses.has(parent)) {
      [course, path] = [parent, [title]];
    } else if (this.folders.has(parent)) {
      const up = this.folders.get(parent);
      [course, path] = [up.course, [...up.path, title]];
    } else {
      throw new Error(`Kurs oder Ordner ${parent} fehlt: zuerst addCourse oder addFolder`);
    }
    this.folders.set(refId, { parent, course, path, title });
  }

  // --- wie der Adapter ------------------------------------------------------------------------------------------

  async get(req, pathName, params) {
    const user = req?.portal?.user;
    if (!user) throw new AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.");
    this.calls.push(["GET", pathName, params]);
    if (this.fail) throw new AdapterError(this.fail[0], this.fail[1] || BACKEND_UNAVAILABLE, "Fake");
    if (this.accounts !== null && !this.accounts.has(user.sub)) throw new AdapterError(404, errors.NO_ACCOUNT, "Fake");
    if (pathName === "/ilias/kurse") {
      const items = [...this.courses].sort((a, b) => a[1].toLowerCase().localeCompare(b[1].toLowerCase()));
      return { items: items.map(([refId, title]) => ({ ref_id: refId, title, link: link(`crs_${refId}`) })) };
    }
    if (pathName === "/ilias/uebersicht") return this._overview(Number(params?.tage ?? "7"));
    const match = /^\/ilias\/kurse\/(\d+)\/neue-dateien$/.exec(pathName);
    if (match) return this._newFiles(Number(match[1]), Number(params?.tage ?? "7"));
    const object = /^\/ilias\/objekte\/(\d+)\/(inhalt|neue-dateien)$/.exec(pathName);
    if (object && object[2] === "inhalt") return this._contents(Number(object[1]));
    if (object) return this._recentFiles(Number(object[1]), Number(params?.tage ?? "7"));
    const file = /^\/ilias\/dateien\/(\d+)$/.exec(pathName);
    if (file) return this._fileInfo(Number(file[1]));
    throw new Error(`unerwarteter Aufruf GET ${pathName}`);
  }

  async getBytes(req, pathName, { maxBytes }) {
    const user = req?.portal?.user;
    if (!user) throw new AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.");
    this.calls.push(["GET", pathName, null]);
    if (this.fail) throw new AdapterError(this.fail[0], this.fail[1] || BACKEND_UNAVAILABLE, "Fake");
    if (this.accounts !== null && !this.accounts.has(user.sub)) throw new AdapterError(404, errors.NO_ACCOUNT, "Fake");
    const match = /^\/ilias\/dateien\/(\d+)\/inhalt$/.exec(pathName);
    if (!match) throw new Error(`unerwarteter Aufruf GET ${pathName}`);
    const [, f] = this._file(Number(match[1]));
    const size = f.size ?? f.content.length;
    if (size > MAX_DOWNLOAD) throw new AdapterError(413, errors.TOO_LARGE, "Fake");
    if (f.versions * (Math.floor((size * 4) / 3) + 4) + 64 * 1024 > ALL_VERSIONS_MAX) {
      throw new AdapterError(413, errors.TOO_MANY_VERSIONS, "Fake");
    }
    if (f.content.length > maxBytes) throw new AdapterError(413, DOWNLOAD_TOO_LARGE, `mehr als maxBytes=${maxBytes}`);
    return Buffer.from(f.content);
  }

  // --- Objekte und Dateien: Grenze ist wie im Adapter nur das „Leserecht“ (forbidden) -----------------------------

  _blocked(...refs) {
    if (refs.some((ref) => this.forbidden.has(ref))) throw new AdapterError(403, errors.FORBIDDEN, "Fake");
  }

  _container(refId) {
    if (this.courses.has(refId)) {
      this._blocked(refId);
      return [refId, []];
    }
    if (this.folders.has(refId)) {
      const folder = this.folders.get(refId);
      this._blocked(refId);
      return [folder.course, folder.path];
    }
    throw new AdapterError(404, errors.NOT_FOUND, "Fake");
  }

  _file(refId) {
    for (const [course, files] of this.files) {
      const f = files.find((item) => item.ref_id === refId);
      if (!f) continue;
      this._blocked(refId);
      return [course, f];
    }
    throw new AdapterError(404, errors.NOT_FOUND, "Fake");
  }

  _item(f, folder) {
    return {
      ref_id: f.ref_id, title: f.title, folder, created: f.created.toISOString(), updated: f.updated.toISOString(),
      size: f.size, extension: f.extension, link: link(`file_${f.ref_id}`),
    };
  }

  _contents(refId) {
    const [course, path] = this._container(refId);
    const items = [...this.folders].filter(([ref, item]) => item.parent === refId && !this.forbidden.has(ref))
      .map(([ref, item]) => ({
        ref_id: ref, type: "fold", title: item.title, description: "", created: null, updated: null, size: null,
        extension: null, link: link(`fold_${ref}`),
      }));
    for (const f of this.files.get(course)) {
      if (!sameList(f.folder, path) || this.forbidden.has(f.ref_id)) continue;
      items.push({
        ref_id: f.ref_id, type: "file", title: f.title, description: "", created: f.created.toISOString(),
        updated: f.updated.toISOString(), size: f.size, extension: f.extension, link: link(`file_${f.ref_id}`),
      });
    }
    items.sort((a, b) => (caseKey(a.title) < caseKey(b.title) ? -1 : caseKey(a.title) > caseKey(b.title) ? 1 : a.ref_id - b.ref_id));
    return { ref_id: refId, items };
  }

  _recentFiles(refId, days) {
    const [course, path] = this._container(refId);
    const since = this.now.getTime() - days * DAY;
    const recent = this.files.get(course)
      .filter((f) => startsWith(f.folder, path) && newest(f) >= since && !this.forbidden.has(f.ref_id));
    recent.sort((a, b) => newest(b) - newest(a) || b.ref_id - a.ref_id);
    return { ref_id: refId, days, items: recent.map((f) => this._item(f, f.folder.slice(path.length))) };
  }

  _fileInfo(refId) {
    const [, f] = this._file(refId);
    const extension = f.title.includes(".") ? f.title.split(".").pop().toLowerCase() : null;
    return {
      ref_id: refId, title: f.title, filename: f.title, size: f.size ?? f.content.length,
      media_type: MEDIA_TYPES[extension] ?? "application/octet-stream", extension, version: f.versions,
      updated: f.updated.toISOString(), link: link(`file_${refId}`),
    };
  }

  _newFiles(course, days) {
    if (!this.courses.has(course)) throw new AdapterError(404, errors.NOT_FOUND, "Fake");
    if (this.forbidden.has(course)) throw new AdapterError(403, errors.FORBIDDEN, "Fake");
    if (this.broken.has(course)) throw new AdapterError(504, BACKEND_TIMEOUT, "Fake");
    const since = this.now.getTime() - days * DAY;
    const recent = this.files.get(course).filter((f) => newest(f) >= since);
    recent.sort((a, b) => newest(b) - newest(a) || b.ref_id - a.ref_id);
    return {
      course_ref_id: course,
      days,
      items: recent.map((f) => this._item(f, f.folder)),
    };
  }

  /** Wie der Adapter: Kurse nach Titel, je Kurs die neuen Dateien; ein Problem steht nur bei diesem Kurs. */
  _overview(days) {
    const courses = [...this.courses].sort((a, b) => a[1].toLowerCase().localeCompare(b[1].toLowerCase()));
    const items = courses.map(([refId, title]) => {
      const course = { ref_id: refId, title, link: link(`crs_${refId}`) };
      try {
        return { course, files: this._newFiles(refId, days).items, problem: null };
      } catch (err) {
        if (!(err instanceof AdapterError)) throw err;
        const known = err.type === errors.FORBIDDEN || err.type === errors.NOT_FOUND;
        return { course, files: [], problem: known ? err.type : errors.TECHNICAL };
      }
    });
    return { days, items };
  }
}

module.exports = { FakeIlias, BASE_URL, NOW };
