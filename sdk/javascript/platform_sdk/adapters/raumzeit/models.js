"use strict";

/**
 * Raumzeit: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder und falsche Werte sind ein Fehler.
 *
 * Die Feldnamen sind die des Adapters (`kuerzel`, `fachsemester` …). Zeiten sind "HH:MM", Daten "JJJJ-MM-TT".
 */

const { ContractError } = require("../transport");

const COURSE = /^[A-Za-z]{2,8}$/;
const TIME = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;

function plain(value, what, keys) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new ContractError(what);
  const allowed = new Set(keys);
  if (Object.keys(value).some((k) => !allowed.has(k))) throw new ContractError("unbekanntes Feld");
  // Wie Pydantic: jedes Feld muss da sein (auch wenn es null sein darf).
  if (keys.some((k) => !(k in value))) throw new ContractError("fehlendes Feld");
}

function pattern(value, re, what) {
  if (typeof value !== "string" || !re.test(value)) throw new ContractError(what);
  return value;
}

function text(value, min, max, what) {
  if (typeof value !== "string" || value.length < min || value.length > max) throw new ContractError(what);
  return value;
}

function list(value, min, max, what) {
  if (!Array.isArray(value) || value.length < min || value.length > max) throw new ContractError(what);
  return value;
}

/** Ein Studiengang: `{kuerzel, name, fakultaet}`. */
function course(item) {
  plain(item, "Studiengang", ["kuerzel", "name", "fakultaet"]);
  return Object.freeze({
    kuerzel: pattern(item.kuerzel, COURSE, "kuerzel"),
    name: text(item.name, 1, 200, "name"),
    fakultaet: text(item.fakultaet, 1, 20, "fakultaet"),
  });
}

/** Eine Fakultät: `{kuerzel, name}`. */
function faculty(item) {
  plain(item, "Fakultät", ["kuerzel", "name"]);
  return Object.freeze({ kuerzel: text(item.kuerzel, 1, 20, "kuerzel"), name: text(item.name, 1, 200, "name") });
}

/** Fakultäten (nur die mit Studiengängen, nach Kürzel) und alle Studiengänge (nach Fakultät und Kürzel). */
function courseList(data) {
  plain(data, "Studiengänge", ["fakultaeten", "studiengaenge"]);
  return Object.freeze({
    fakultaeten: Object.freeze(list(data.fakultaeten, 0, 100, "fakultaeten").map(faculty)),
    studiengaenge: Object.freeze(list(data.studiengaenge, 0, 500, "studiengaenge").map(course)),
  });
}

/** Fachsemester eines Studiengangs, z. B. ["WIIB.1.A", "WIIB.1.B"], sortiert. */
function semesterList(data) {
  plain(data, "Fachsemester", ["studiengang", "fachsemester"]);
  const names = list(data.fachsemester, 0, 200, "fachsemester");
  if (names.some((n) => typeof n !== "string")) throw new ContractError("fachsemester");
  return Object.freeze({ studiengang: pattern(data.studiengang, COURSE, "studiengang"), fachsemester: Object.freeze([...names]) });
}

/** Ein Termin: Beginn, Ende, Veranstaltung, Kürzel (null bei Sprechstunde und Reservierung) und Räume. */
function entry(item) {
  plain(item, "Termin", ["beginn", "ende", "veranstaltung", "kuerzel", "raeume"]);
  const kuerzel = item.kuerzel === null ? null : text(item.kuerzel, 0, 200, "kuerzel");
  const raeume = list(item.raeume, 0, 20, "raeume");
  if (raeume.some((r) => typeof r !== "string")) throw new ContractError("raeume");
  return Object.freeze({
    beginn: pattern(item.beginn, TIME, "beginn"),
    ende: pattern(item.ende, TIME, "ende"),
    veranstaltung: text(item.veranstaltung, 1, 200, "veranstaltung"),
    kuerzel,
    raeume: Object.freeze([...raeume]),
  });
}

/** Ein Tag des Wochenplans mit seinen Terminen, nach Beginn sortiert. */
function day(item) {
  plain(item, "Tag", ["datum", "termine"]);
  return Object.freeze({
    datum: pattern(item.datum, DATE, "datum"),
    termine: Object.freeze(list(item.termine, 0, 200, "termine").map(entry)),
  });
}

/** Wochenplan Montag bis Freitag eines Fachsemesters (`art: "fachsemester"`) oder Raums (`art: "raum"`). */
function weekPlan(data) {
  plain(data, "Wochenplan", ["art", "name", "montag", "tage"]);
  if (data.art !== "fachsemester" && data.art !== "raum") throw new ContractError("art");
  return Object.freeze({
    art: data.art,
    name: text(data.name, 1, 40, "name"),
    montag: pattern(data.montag, DATE, "montag"),
    tage: Object.freeze(list(data.tage, 5, 5, "tage").map(day)),
  });
}

module.exports = { ContractError, courseList, semesterList, weekPlan };
