"use strict";

/** ILIAS: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder und falsche Werte sind ein Fehler. */

const { ContractError } = require("../transport");

const LINK_RE = /^https:\/\/\S+$/;
const AWARE_RE = /(Z|[+-]\d{2}:\d{2})$/; // Zeit mit Zeitzone, wie AwareDatetime in Python

function plain(value, what) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new ContractError(what);
}

function onlyKeys(value, keys) {
  if (Object.keys(value).some((k) => !keys.has(k))) throw new ContractError("unbekanntes Feld");
  for (const key of keys) if (!(key in value)) throw new ContractError(`${key} fehlt`);
}

const refId = (value, what) => {
  if (!(Number.isInteger(value) && value >= 1)) throw new ContractError(what);
  return value;
};
const text = (value, max, what) => {
  if (typeof value !== "string" || value.length > max) throw new ContractError(what);
  return value;
};
const link = (value) => {
  if (typeof value !== "string" || value.length > 2048 || !LINK_RE.test(value)) throw new ContractError("link");
  return value;
};
const time = (value, what) => {
  if (typeof value !== "string" || !AWARE_RE.test(value) || Number.isNaN(Date.parse(value))) {
    throw new ContractError(what);
  }
  return new Date(value);
};

const COURSE_KEYS = new Set(["ref_id", "title", "link"]);
const FILE_KEYS = new Set(["ref_id", "title", "folder", "created", "updated", "size", "extension", "link"]);

/** Ein Kurs der Person: `{ref_id, title, link}`; `link` führt nach ILIAS (baut der Adapter). */
function course(item) {
  plain(item, "Kurs");
  onlyKeys(item, COURSE_KEYS);
  return Object.freeze({ ref_id: refId(item.ref_id, "ref_id"), title: text(item.title, 255, "title"), link: link(item.link) });
}

/** Kurse der Person, nach Titel sortiert (sortiert der Adapter). */
function courseList(data) {
  plain(data, "Liste");
  onlyKeys(data, new Set(["items"]));
  if (!Array.isArray(data.items) || data.items.length > 500) throw new ContractError("items");
  return Object.freeze({ items: Object.freeze(data.items.map(course)) });
}

/** Eine Datei im Kurs; `folder`: Ordner unterhalb des Kurses, `created`/`updated` als Date. */
function newFile(item) {
  plain(item, "Datei");
  onlyKeys(item, FILE_KEYS);
  if (!Array.isArray(item.folder) || item.folder.length > 50 || item.folder.some((f) => typeof f !== "string")) {
    throw new ContractError("folder");
  }
  const size = item.size;
  if (size !== null && !(Number.isInteger(size) && size >= 0)) throw new ContractError("size");
  const extension = item.extension === null ? null : text(item.extension, 20, "extension");
  return Object.freeze({
    ref_id: refId(item.ref_id, "ref_id"),
    title: text(item.title, 255, "title"),
    folder: Object.freeze([...item.folder]),
    created: time(item.created, "created"),
    updated: time(item.updated, "updated"),
    size,
    extension,
    link: link(item.link),
  });
}

/** Dateien eines Kurses, die in den letzten `days` Tagen angelegt oder geändert wurden, neueste zuerst. */
function newFiles(data) {
  plain(data, "Dateien");
  onlyKeys(data, new Set(["course_ref_id", "days", "items"]));
  if (!(Number.isInteger(data.days) && data.days >= 1 && data.days <= 90)) throw new ContractError("days");
  if (!Array.isArray(data.items) || data.items.length > 2000) throw new ContractError("items");
  return Object.freeze({
    course_ref_id: refId(data.course_ref_id, "course_ref_id"),
    days: data.days,
    items: Object.freeze(data.items.map(newFile)),
  });
}

const PROBLEM_RE = /^[a-z][a-z0-9-]{0,63}$/;

/**
 * Ein Kurs der Übersicht mit seinen neuen Dateien: `{course, files, problem}`. `problem`: warum es für diesen Kurs
 * keine Liste gibt, sonst `null`. Bekannt: `ilias-forbidden`, `ilias-not-found`, `technical` (Konstanten in
 * `errors`); einen anderen Wert wie `technical` behandeln. Ein Problem betrifft nur diesen Kurs.
 */
function courseNews(item) {
  plain(item, "Kurs der Übersicht");
  onlyKeys(item, new Set(["course", "files", "problem"]));
  if (!Array.isArray(item.files) || item.files.length > 2000) throw new ContractError("files");
  if (item.problem !== null && (typeof item.problem !== "string" || !PROBLEM_RE.test(item.problem))) {
    throw new ContractError("problem");
  }
  return Object.freeze({ course: course(item.course), files: Object.freeze(item.files.map(newFile)), problem: item.problem });
}

/** Alle eigenen Kurse mit ihren neuen Dateien der letzten `days` Tage, in einem Aufruf, Kurse nach Titel. */
function overview(data) {
  plain(data, "Übersicht");
  onlyKeys(data, new Set(["days", "items"]));
  if (!(Number.isInteger(data.days) && data.days >= 1 && data.days <= 90)) throw new ContractError("days");
  if (!Array.isArray(data.items) || data.items.length > 500) throw new ContractError("items");
  return Object.freeze({ days: data.days, items: Object.freeze(data.items.map(courseNews)) });
}

const TYPE_RE = /^[a-z]{2,10}$/;
const MEDIA_RE = /^[a-z]+\/[a-z0-9.+-]+$/;
const OBJECT_KEYS = new Set(["ref_id", "type", "title", "description", "created", "updated", "size", "extension", "link"]);
const INFO_KEYS = new Set(["ref_id", "title", "filename", "size", "media_type", "extension", "version", "updated", "link"]);

const maybeTime = (value, what) => (value === null ? null : time(value, what));
const maybeSize = (value) => {
  if (value !== null && !(Number.isInteger(value) && value >= 0)) throw new ContractError("size");
  return value;
};

/** Dateien unterhalb eines Objekts (Kurs, Gruppe, Ordner), neueste zuerst; `folder` unterhalb dieses Objekts. */
function recentFiles(data) {
  plain(data, "Dateien");
  onlyKeys(data, new Set(["ref_id", "days", "items"]));
  if (!(Number.isInteger(data.days) && data.days >= 1 && data.days <= 90)) throw new ContractError("days");
  if (!Array.isArray(data.items) || data.items.length > 2000) throw new ContractError("items");
  return Object.freeze({ ref_id: refId(data.ref_id, "ref_id"), days: data.days, items: Object.freeze(data.items.map(newFile)) });
}

/** Ein Objekt in einem Kurs, einer Gruppe oder einem Ordner; `type` ist der ILIAS-Typ (`fold`, `file`, …). */
function iliasObject(item) {
  plain(item, "Objekt");
  onlyKeys(item, OBJECT_KEYS);
  if (typeof item.type !== "string" || !TYPE_RE.test(item.type)) throw new ContractError("type");
  return Object.freeze({
    ref_id: refId(item.ref_id, "ref_id"),
    type: item.type,
    title: text(item.title, 255, "title"),
    description: text(item.description, 4000, "description"),
    created: maybeTime(item.created, "created"),
    updated: maybeTime(item.updated, "updated"),
    size: maybeSize(item.size),
    extension: item.extension === null ? null : text(item.extension, 20, "extension"),
    link: link(item.link),
  });
}

/** Direkter Inhalt eines Objekts (eine Ebene), nach Titel sortiert. */
function objectList(data) {
  plain(data, "Inhalt");
  onlyKeys(data, new Set(["ref_id", "items"]));
  if (!Array.isArray(data.items) || data.items.length > 2000) throw new ContractError("items");
  return Object.freeze({ ref_id: refId(data.ref_id, "ref_id"), items: Object.freeze(data.items.map(iliasObject)) });
}

/** Angaben zur veröffentlichten Version einer Datei, ohne Inhalt. */
function fileInfo(data) {
  plain(data, "Datei");
  onlyKeys(data, INFO_KEYS);
  if (typeof data.filename !== "string" || data.filename.length < 1) throw new ContractError("filename");
  if (typeof data.media_type !== "string" || data.media_type.length > 255 || !MEDIA_RE.test(data.media_type)) {
    throw new ContractError("media_type");
  }
  if (!(Number.isInteger(data.size) && data.size >= 0)) throw new ContractError("size");
  if (!(Number.isInteger(data.version) && data.version >= 1)) throw new ContractError("version");
  return Object.freeze({
    ref_id: refId(data.ref_id, "ref_id"),
    title: text(data.title, 255, "title"),
    filename: text(data.filename, 255, "filename"),
    size: data.size,
    media_type: data.media_type,
    extension: data.extension === null ? null : text(data.extension, 20, "extension"),
    version: data.version,
    updated: maybeTime(data.updated, "updated"),
    link: link(data.link),
  });
}

module.exports = { ContractError, course, courseList, newFile, newFiles, courseNews, overview, recentFiles, iliasObject, objectList, fileInfo };
