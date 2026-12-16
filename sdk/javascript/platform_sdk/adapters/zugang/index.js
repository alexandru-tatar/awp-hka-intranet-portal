"use strict";

/** Zugang (Mails, Kalender, Kurse mit dem Passwort der Person, das nur der Zugangsdienst kurz öffnet). README.md hier. */

const errors = require("./errors");
const { ZugangClient } = require("./client");

module.exports = { ZugangClient, errors };
