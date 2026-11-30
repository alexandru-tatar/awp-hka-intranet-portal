"use strict";

/** Raumzeit (Stundenpläne je Fachsemester und Raum), nur lesend. Beschreibung: README.md in diesem Ordner. */

const errors = require("./errors");
const { RaumzeitClient } = require("./client");

module.exports = { RaumzeitClient, errors };
