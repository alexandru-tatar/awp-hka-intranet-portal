"use strict";

/** ILIAS der angemeldeten Person, nur lesend (Kurse, Übersicht, Inhalt, neue Dateien, Datei-Infos, Download). Beschreibung: README.md in diesem Ordner. */

const errors = require("./errors");
const { IliasClient } = require("./client");

module.exports = { IliasClient, errors };
