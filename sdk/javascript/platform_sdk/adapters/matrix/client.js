"use strict";

/** Matrix: alle Aufrufe des Matrix-Adapters (Beschreibung: README.md in diesem Ordner). */

const { AdapterError } = require("../../errors");
const { CONTRACT_VIOLATION } = require("../transport");
const { ContractError, MAX_LIMIT, MAX_TEXT, messageList, roomList, roomView } = require("./models");

const ROOM_ID = /^![A-Za-z0-9._=+-]{1,200}:[A-Za-z0-9.-]{1,255}(:[0-9]{1,5})?$/;

function checkLimit(limit) {
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_LIMIT) {
    throw new TypeError(`limit muss eine ganze Zahl von 1 bis ${MAX_LIMIT} sein.`);
  }
  return String(limit);
}

function roomPath(raumId) {
  if (typeof raumId !== "string" || !ROOM_ID.test(raumId)) {
    throw new TypeError("Raum-ID hat nicht das erwartete Format.");
  }
  return `/matrix/raeume/${encodeURIComponent(raumId)}`;
}

/**
 * Matrix-Nachrichten der angemeldeten Person (über den Matrix-Adapter): lesen mit Recht `matrix:read`, Text senden
 * mit `matrix:send`.
 *
 * Die Person ist immer die angemeldete; eine andere lässt sich nicht wählen. Falsche Eingaben (`limit`, Raum-ID,
 * Text) sind ein TypeError, bevor etwas gesendet wird. Fehler des Adapters kommen als AdapterError, z. B.
 * `matrix-no-account` oder `matrix-encrypted`.
 */
class MatrixClient {
  constructor(transport) {
    this._t = transport;
  }

  async _read(parse, req, pathName, params) {
    const data = await this._t.get(req, pathName, params);
    try {
      return parse(data);
    } catch (err) {
      if (err instanceof ContractError) throw new AdapterError(502, CONTRACT_VIOLATION, "");
      throw err;
    }
  }

  /** Räume mit ungelesenen Nachrichten, je Raum bis zu `limit` neue Nachrichten. Kein Konto: 404. */
  async newMessages(req, limit = 20) {
    return this._read(messageList, req, "/matrix/nachrichten", { limit: checkLimit(limit) });
  }

  /** Alle Räume der Person, zuletzt aktive zuerst, ohne Nachrichten. */
  async rooms(req) {
    return this._read(roomList, req, "/matrix/raeume", undefined);
  }

  /** Ein Raum mit den letzten `limit` Nachrichten, auch eigenen. Unbekannt oder nicht Mitglied: 404. */
  async room(req, raumId, limit = 30) {
    return this._read(roomView, req, roomPath(raumId), { limit: checkLimit(limit) });
  }

  /** Text in einen Raum senden (Recht `matrix:send`). Verschlüsselter Raum: 409 `matrix-encrypted`. */
  async send(req, raumId, text) {
    const pathName = `${roomPath(raumId)}/nachrichten`;
    if (typeof text !== "string" || !text.trim() || [...text].length > MAX_TEXT) {
      throw new TypeError(`text muss 1 bis ${MAX_TEXT} Zeichen haben.`);
    }
    await this._t.send(req, "POST", pathName, { text });
  }
}

module.exports = { MatrixClient };
