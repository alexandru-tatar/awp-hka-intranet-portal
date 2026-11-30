"use strict";

/** Öffentliche Schnittstelle des SDK (06 §3.1). */

const express = require("express");
const path = require("node:path");
const { Adapters } = require("./adapters");
const { buildInfo } = require("./buildinfo");
const bwsyncConnect = require("./adapters/bwsync/connect");
const { Config } = require("./config");
const devshim = require("./devshim");
const { language, t } = require("./i18n");
const { JwksCache } = require("./jwks");
const { Layout } = require("./layout");
const { portalMiddleware } = require("./middleware");
const pages = require("./pages");

const KIT_DIR = path.join(__dirname, "kit");

class Portal {
  constructor(config) {
    this.config = config;
    this.basePath = config.basePath;
    this.manifest = config.manifest;
    this.jwks = new JwksCache(`${config.apiUrl}/.well-known/jwks.json`);
    this.adapters = new Adapters(config);
    this._layout = new Layout(config);
  }

  static fromEnv(manifestPath = "manifest.json") {
    return new Portal(Config.fromEnv(manifestPath));
  }

  /** Prüfung der Anmeldung vor allen Routen, /healthz, Statusseite `<base>/status` und im Entwicklungsmodus die Test-Anmeldung. */
  install(app) {
    app.use(portalMiddleware(this));
    app.get("/healthz", (_req, res) => {
      res.json({ status: "ok" });
    });
    // Welcher Stand läuft (HKA-71): mit Anmeldung wie jede Seite (R-PORT-2), nur geprüfte Werte, nie die Umgebung
    app.get(this.url("/status"), (_req, res) => {
      res.set("Cache-Control", "no-store").json(buildInfo(this.config.slug));
    });
    // Browser-Skript des SDK (ohne Oberfläche); nur für angemeldete Personen, wie jede Seite der App
    app.get(this.url(bwsyncConnect.SCRIPT), (_req, res) => {
      res.set({ "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache" });
      res.type("text/javascript; charset=utf-8").sendFile(bwsyncConnect.SCRIPT_FILE);
    });
    if (this.config.dev) {
      // kit/ legt erst `make sdk-release` an; in den SDK-Tests fehlt es
      app.use("/__dev/kit", express.static(KIT_DIR));
      app.use("/__dev", devshim.router(this));
    }
  }

  /**
   * Standardbehandlung aller Fehler, die die App nicht selbst abfängt (sdk/README.md, „Fehler: Standard“).
   * Als **letzte** Zeile nach allen Routen aufrufen: Express ruft Fehler-Handler nur nach den Routen auf.
   */
  handleErrors(app) {
    app.use((err, req, res, next) => {
      if (res.headersSent) return next(err); // Antwort läuft schon (z. B. Strom): Express bricht sie ab
      return pages.fallback(err, req, res);
    });
  }

  /** Router der App; die App hängt ihn unter `portal.url("/")` ein. */
  router() {
    return express.Router();
  }

  /**
   * Schützt eine Route für die genannten Rollen (403 sonst, im Browser als Seite im Seitenrahmen des Portals mit
   * Weg zur Startseite). Die Person steht in `req.portal.user`.
   */
  requires(...roles) {
    return (req, res, next) => {
      const user = req.portal?.user;
      if (!user) {
        return pages.error(req, res, 401, t("login_missing_title", req), t("login_required_detail", req));
      }
      if (!user.roles.some((r) => roles.includes(r))) {
        return pages.errorInLayout(req, res, this._layout, 403, t("no_access_title", req), t("no_access_detail", req));
      }
      return next();
    };
  }

  /**
   * Sprache der Person für diese Anfrage: "de" oder "en" (Standard Deutsch). Sie kommt aus `Accept-Language`; das
   * Security-Gateway setzt den Header nach der Wahl im Portal. Eigene Texte der App folgen ihr (Regel R-UI-7).
   */
  language(req) {
    return language(req);
  }

  url(pathName) {
    if (!pathName.startsWith("/")) {
      throw new Error("portal.url() erwartet einen Pfad, der mit „/“ beginnt.");
    }
    return this.basePath + pathName;
  }

  async layout({ title, body, current, user }) {
    return this._layout.render({ title, body, current, user });
  }
}

module.exports = { Portal };
