"use strict";

/**
 * Raumzeit: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder und falsche Werte sind ein Fehler.
 *
 * Die Feldnamen sind die des Adapters (`bezeichnung`, `kapazitaet` …). Zeiten sind "HH:MM", Daten "JJJJ-MM-TT".
 */

const { ContractError } = require("../transport");

const ROOM = /^[A-Za-z]{1,4}-[A-Za-z0-9.]{1,10}$/;
const BUILDING = /^[A-Z]{1,4}$/;
const TIME = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;

function plain(value, what, keys) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new ContractError(what);
  const allowed = new Set(keys);
  if (Object.keys(value).some((k) => !allowed.has(k))) throw new ContractError("unbekanntes Feld");
  // Wie Pydantic: jedes Feld muss da sein (auch wenn es null sein darf).
  if (keys.some((k) => !(k in value))) throw new ContractError("fehlendes Feld");
}

function text(value, re, what) {
  if (typeof value !== "string" || !re.test(value)) throw new ContractError(what);
  return value;
}

function list(value, max, what) {
  if (!Array.isArray(value) || value.length > max) throw new ContractError(what);
  return value;
}

/** Ein Raum: `{name, bezeichnung, kapazitaet, art}`; Bezeichnung, Plätze und Art sind null, wenn unbekannt. */
function room(item) {
  plain(item, "Raum", ["name", "bezeichnung", "kapazitaet", "art"]);
  const { bezeichnung, kapazitaet, art } = item;
  for (const [value, what] of [[bezeichnung, "bezeichnung"], [art, "art"]]) {
    if (value !== null && !(typeof value === "string" && value.length <= 200)) throw new ContractError(what);
  }
  if (kapazitaet !== null && !(Number.isInteger(kapazitaet) && kapazitaet >= 0)) throw new ContractError("kapazitaet");
  return Object.freeze({ name: text(item.name, ROOM, "name"), bezeichnung, kapazitaet, art });
}

/** Räume eines Gebäudes, nach Namen sortiert. */
function roomList(data) {
  plain(data, "Raumliste", ["gebaeude", "raeume"]);
  return Object.freeze({
    gebaeude: text(data.gebaeude, BUILDING, "gebaeude"),
    raeume: Object.freeze(list(data.raeume, 2000, "raeume").map(room)),
  });
}

/** Ein Termin: Beginn und Ende ("HH:MM") und Veranstaltung (nie eine Person). */
function booking(item) {
  plain(item, "Termin", ["beginn", "ende", "veranstaltung"]);
  const { veranstaltung } = item;
  if (typeof veranstaltung !== "string" || veranstaltung.length < 1 || veranstaltung.length > 200) {
    throw new ContractError("veranstaltung");
  }
  return Object.freeze({ beginn: text(item.beginn, TIME, "beginn"), ende: text(item.ende, TIME, "ende"), veranstaltung });
}

/** Belegung eines Raums an einem Tag, nach Beginn sortiert. */
function bookingList(data) {
  plain(data, "Belegung", ["raum", "datum", "belegungen"]);
  return Object.freeze({
    raum: text(data.raum, ROOM, "raum"),
    datum: text(data.datum, DATE, "datum"),
    belegungen: Object.freeze(list(data.belegungen, 500, "belegungen").map(booking)),
  });
}

/** Räume eines Gebäudes ohne Termin im Zeitraum `von`–`bis` am `datum`, nach Namen sortiert. */
function freeRooms(data) {
  plain(data, "freie Räume", ["gebaeude", "datum", "von", "bis", "raeume"]);
  return Object.freeze({
    gebaeude: text(data.gebaeude, BUILDING, "gebaeude"),
    datum: text(data.datum, DATE, "datum"),
    von: text(data.von, TIME, "von"),
    bis: text(data.bis, TIME, "bis"),
    raeume: Object.freeze(list(data.raeume, 2000, "raeume").map(room)),
  });
}

module.exports = { ContractError, bookingList, freeRooms, roomList };
