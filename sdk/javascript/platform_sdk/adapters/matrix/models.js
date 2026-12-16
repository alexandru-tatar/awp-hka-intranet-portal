"use strict";

/**
 * Matrix: Datenmodelle der Adapter-Antworten. Streng: unbekannte Felder und falsche Werte sind ein Fehler.
 *
 * Die Feldnamen sind die des Adapters (`raeume`, `ungelesen` …). `zeit` ist ISO 8601 mit Offset
 * ("2026-12-14T10:15:00+01:00").
 */

const { ContractError } = require("../transport");

const ROOM_ID = /^![^:\s]{1,200}:[^\s]{1,255}$/;
const TIME = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}$/;
const MAX_LIMIT = 50;
const MAX_TEXT = 2000;

function plain(value, what, keys) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new ContractError(what);
  const allowed = new Set(keys);
  if (Object.keys(value).some((k) => !allowed.has(k))) throw new ContractError("unbekanntes Feld");
  // Wie Pydantic: jedes Feld muss da sein (auch wenn es null sein darf).
  if (keys.some((k) => !(k in value))) throw new ContractError("fehlendes Feld");
}

function text(value, min, max, what) {
  if (typeof value !== "string" || value.length < min || value.length > max) throw new ContractError(what);
  return value;
}

function list(value, max, what) {
  if (!Array.isArray(value) || value.length > max) throw new ContractError(what);
  return value;
}

/** Eine neue Nachricht: Anzeigename des Absenders (sonst Matrix-ID), Zeit und Text (null: verschlüsselt). */
function message(item) {
  plain(item, "Nachricht", ["absender", "zeit", "text"]);
  if (typeof item.zeit !== "string" || !TIME.test(item.zeit)) throw new ContractError("zeit");
  return Object.freeze({
    absender: text(item.absender, 1, 255, "absender"),
    zeit: item.zeit,
    text: item.text === null ? null : text(item.text, 1, MAX_TEXT, "text"),
  });
}

/** Ein Raum mit ungelesenen Nachrichten. `ungelesen` zählt der Server; es kann mehr sein als `nachrichten`. */
function room(item) {
  plain(item, "Raum", ["id", "name", "ungelesen", "verschluesselt", "nachrichten"]);
  if (typeof item.id !== "string" || !ROOM_ID.test(item.id)) throw new ContractError("id");
  if (!Number.isInteger(item.ungelesen) || item.ungelesen < 1) throw new ContractError("ungelesen");
  if (typeof item.verschluesselt !== "boolean") throw new ContractError("verschluesselt");
  return Object.freeze({
    id: item.id,
    name: item.name === null ? null : text(item.name, 1, 255, "name"),
    ungelesen: item.ungelesen,
    verschluesselt: item.verschluesselt,
    nachrichten: Object.freeze(list(item.nachrichten, MAX_LIMIT, "nachrichten").map(message)),
  });
}

/** Räume mit ungelesenen Nachrichten, zuletzt aktive zuerst; Nachrichten je Raum neueste zuerst. */
function messageList(data) {
  plain(data, "Nachrichten", ["raeume"]);
  return Object.freeze({ raeume: Object.freeze(list(data.raeume, 500, "raeume").map(room)) });
}

const SUMMARY = ["id", "name", "ungelesen", "verschluesselt"];

function summaryFields(item) {
  if (typeof item.id !== "string" || !ROOM_ID.test(item.id)) throw new ContractError("id");
  if (!Number.isInteger(item.ungelesen) || item.ungelesen < 0) throw new ContractError("ungelesen");
  if (typeof item.verschluesselt !== "boolean") throw new ContractError("verschluesselt");
  return {
    id: item.id,
    name: item.name === null ? null : text(item.name, 1, 255, "name"),
    ungelesen: item.ungelesen,
    verschluesselt: item.verschluesselt,
  };
}

/** Ein Space der Person, der einen Raum führt (Space: Gruppe von Räumen in Matrix). */
function space(item) {
  plain(item, "Space", ["id", "name"]);
  if (typeof item.id !== "string" || !ROOM_ID.test(item.id)) throw new ContractError("id");
  return Object.freeze({ id: item.id, name: item.name === null ? null : text(item.name, 1, 255, "name") });
}

/** Ein Raum der Person ohne Nachrichten; `ungelesen` ist 0, wenn es nichts Neues gibt; `spaces` nach Name. */
function roomSummary(item) {
  plain(item, "Raum", [...SUMMARY, "spaces"]);
  return Object.freeze({ ...summaryFields(item), spaces: Object.freeze(list(item.spaces, 100, "spaces").map(space)) });
}

/** Alle Räume der Person, zuletzt aktive zuerst. */
function roomList(data) {
  plain(data, "Räume", ["raeume"]);
  return Object.freeze({ raeume: Object.freeze(list(data.raeume, 500, "raeume").map(roomSummary)) });
}

/** Eine Nachricht im Raum, auch eine eigene (`eigene`); `text` null: verschlüsselt. */
function chatMessage(item) {
  plain(item, "Nachricht", ["absender", "zeit", "text", "eigene"]);
  if (typeof item.eigene !== "boolean") throw new ContractError("eigene");
  const { eigene, ...rest } = item;
  return Object.freeze({ ...message(rest), eigene });
}

/** Ein Raum mit den letzten Nachrichten, neueste zuerst. */
function roomView(data) {
  plain(data, "Raum", [...SUMMARY, "nachrichten"]);
  return Object.freeze({
    ...summaryFields(data),
    nachrichten: Object.freeze(list(data.nachrichten, MAX_LIMIT, "nachrichten").map(chatMessage)),
  });
}

module.exports = { ContractError, MAX_LIMIT, MAX_TEXT, messageList, roomList, roomView };
