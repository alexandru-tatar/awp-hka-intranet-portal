"use strict";

/** Raumzeit (Räume, Belegung, freie Räume), nur lesend. Beschreibung: README.md in diesem Ordner. */

const errors = require("./errors");
const { RaumzeitClient } = require("./client");

module.exports = { RaumzeitClient, errors };
