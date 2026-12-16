"use strict";

/** Zugang: Daten aus Exchange und ILIAS über den Zugangsdienst (Beschreibung: README.md in diesem Ordner). */

const { AdapterError } = require("../../errors");
const { CONTRACT_VIOLATION } = require("../transport");

const ARTEN = Object.freeze(["mails", "kalender", "kurse"]);
const MAX_EINTRAEGE = 200;

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

function gueltig(data, arten) {
  if (!isObject(data) || Object.keys(data).sort().join() !== "daten,fehler") return false;
  const { daten, fehler } = data;
  if (!isObject(daten) || !isObject(fehler)) return false;
  const keys = [...Object.keys(daten), ...Object.keys(fehler)];
  return keys.every((art) => arten.includes(art)) && new Set(keys).size === keys.length
    && Object.values(daten).every((liste) => Array.isArray(liste) && liste.length <= MAX_EINTRAEGE && liste.every(isObject))
    && Object.values(fehler).every((wert) => wert === "technisch");
}

/**
 * Mails, Kalender (Exchange) und Kurse (ILIAS) der angemeldeten Person, Recht `zugang:exchange` bzw. `zugang:ilias`.
 *
 * Die Person setzt bei der Anmeldung das Häkchen; das Passwort sieht die App nie. Jeder Aufruf verbraucht den `zug`
 * der Anfrage (gilt genau einmal). Falsche Arten sind ein TypeError, bevor etwas gesendet wird. Fehler des Adapters
 * kommen als AdapterError, z. B. `zugang-not-connected`.
 */
class ZugangClient {
  constructor(transport) {
    this._t = transport;
  }

  /**
   * Daten je Art, z. B. ["mails", "kalender"] → { daten: { mails: [...] }, fehler: { kalender: "technisch" } }.
   * `fehler` nennt Arten, deren Fachsystem gerade nicht erreichbar war.
   */
  async holen(req, arten) {
    if (!Array.isArray(arten) || arten.length === 0 || new Set(arten).size !== arten.length
      || !arten.every((art) => typeof art === "string" && ARTEN.includes(art))) {
      throw new TypeError("Arten: Liste aus mails, kalender, kurse, jede höchstens einmal.");
    }
    const data = await this._t.postJson(req, "/zugang/daten", { arten: [...arten] });
    if (!gueltig(data, arten)) throw new AdapterError(502, CONTRACT_VIOLATION, "");
    return { daten: data.daten, fehler: data.fehler };
  }
}

module.exports = { ZugangClient };
