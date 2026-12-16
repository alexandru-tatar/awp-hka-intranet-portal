"use strict";

/** Matrix (Räume und Nachrichten der angemeldeten Person): lesen und Text senden. Beschreibung: README.md hier. */

const errors = require("./errors");
const { MatrixClient } = require("./client");

module.exports = { MatrixClient, errors };
