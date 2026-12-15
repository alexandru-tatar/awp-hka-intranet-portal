"use strict";

/** Einstellungen aus der Umgebung (06 §2). */

const fs = require("node:fs");

const DEV_REFUSED = "Der Entwicklungsmodus darf nicht in Produktion laufen.";
const PUBLIC_URL_INVALID = "PORTAL_PUBLIC_URL muss http(s)://host[:port] ohne Pfad sein.";
// Adresse des Portals: Schema, Host und Port, sonst nichts (P16)
const PUBLIC_URL = /^https?:\/\/[A-Za-z0-9.-]+(:[0-9]{1,5})?$/;

class Config {
  constructor({ env, slug, basePath, apiUrl, adaptersUrl, issuer, dev, manifest, publicUrl = "" }) {
    this.env = env;
    this.slug = slug;
    this.basePath = basePath;
    this.apiUrl = apiUrl;
    this.adaptersUrl = adaptersUrl;
    this.issuer = issuer;
    this.dev = dev;
    this.manifest = manifest;
    // P16: Adresse des Portals für Links aus der App (Startseite, Abmelden). Leer = Portal und App auf demselben Host
    // (Links relativ, wie bisher); gesetzt auf App-Hosts (<slug>.<app-domain>), dann ist PORTAL_BASE_PATH leer.
    this.publicUrl = publicUrl;
    Object.freeze(this);
  }

  static fromEnv(manifestPath = "manifest.json") {
    const e = process.env;
    const env = e.PORTAL_ENV ?? "development";
    const basePath = (e.PORTAL_BASE_PATH ?? "").replace(/\/+$/, "");
    const publicUrl = (e.PORTAL_PUBLIC_URL ?? "").trim().replace(/\/+$/, "");
    if (publicUrl && !PUBLIC_URL.test(publicUrl)) {
      throw new Error(PUBLIC_URL_INVALID);
    }
    const devRequested = !["", "0"].includes(e.PORTAL_DEV ?? "");
    if (devRequested && (env === "production" || basePath || publicUrl)) {
      throw new Error(DEV_REFUSED);
    }
    const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf-8"));
    return new Config({
      env,
      slug: e.PORTAL_SLUG || manifest.slug,
      basePath,
      apiUrl: (e.PORTAL_API_URL ?? "http://portal-api:8001").replace(/\/+$/, ""),
      adaptersUrl: e.PORTAL_ADAPTERS_URL || (devRequested ? null : "http://portal-adapters:8002"),
      issuer: e.PORTAL_ISSUER ?? "https://portal.hka.example/",
      dev: devRequested,
      manifest,
      publicUrl,
    });
  }
}

module.exports = { Config, DEV_REFUSED, PUBLIC_URL_INVALID };
