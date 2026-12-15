"""Einstellungen aus der Umgebung (06 §2)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

DEV_REFUSED = "Der Entwicklungsmodus darf nicht in Produktion laufen."
PUBLIC_URL_INVALID = "PORTAL_PUBLIC_URL muss http(s)://host[:port] ohne Pfad sein."
# Adresse des Portals: Schema, Host und Port, sonst nichts (P16)
PUBLIC_URL = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")


@dataclass(frozen=True)
class Config:
    env: str
    slug: str
    base_path: str
    api_url: str
    adapters_url: str | None
    issuer: str
    dev: bool
    manifest: dict
    # P16: Adresse des Portals für Links aus der App (Startseite, Abmelden). Leer = Portal und App auf demselben Host
    # (Links relativ, wie bisher); gesetzt auf App-Hosts (<slug>.<app-domain>), dann ist PORTAL_BASE_PATH leer.
    public_url: str = ""

    @classmethod
    def from_env(cls, manifest_path: str = "manifest.json") -> Config:
        env = os.environ.get("PORTAL_ENV", "development")
        base_path = os.environ.get("PORTAL_BASE_PATH", "").rstrip("/")
        public_url = os.environ.get("PORTAL_PUBLIC_URL", "").strip().rstrip("/")
        if public_url and not PUBLIC_URL.fullmatch(public_url):
            raise RuntimeError(PUBLIC_URL_INVALID)
        dev_requested = os.environ.get("PORTAL_DEV", "") not in ("", "0")
        if dev_requested and (env == "production" or base_path or public_url):
            raise RuntimeError(DEV_REFUSED)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        return cls(
            env=env,
            slug=os.environ.get("PORTAL_SLUG") or manifest["slug"],
            base_path=base_path,
            api_url=os.environ.get("PORTAL_API_URL", "http://portal-api:8001").rstrip("/"),
            adapters_url=os.environ.get("PORTAL_ADAPTERS_URL") or (None if dev_requested else "http://portal-adapters:8002"),
            issuer=os.environ.get("PORTAL_ISSUER", "https://portal.hka.example/"),
            dev=dev_requested,
            manifest=manifest,
            public_url=public_url,
        )
