"""Adressen der Apps und des Portals für Links (P16: eigene Adresse je App).

Ohne ``gateway.app_domain`` liegen die Apps wie bisher unter ``/apps/<slug>/`` auf dem Portal-Host; alle Links bleiben
relativ. Mit ``app_domain`` (gleicher Wert wie ``GW_APP_DOMAIN`` im Gateway) hat jede App eine eigene Adresse
``<scheme>://<slug>.<app-domain>[:port]/``; Schema und Port kommen aus ``gateway.public_url``. Links auf Portal-Seiten
in Fragmenten, die auch auf App-Hosts erscheinen (Menü für das SDK), sind dann absolut.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class AppLinks:
    """Links auf Apps und auf das Portal.

    :ivar public_url: Adresse des Portals ohne ``/`` am Ende, z. B. ``https://portal.example.org``; leer ohne Gateway
    :ivar app_domain: Domain der App-Hosts, z. B. ``apps.example.org``; leer = Apps unter ``/apps/<slug>/``
    """

    public_url: str = ""
    app_domain: str = ""

    def app(self, slug: str) -> str:
        """Adresse einer App.

        :param slug: Slug der App
        :return: ``/apps/<slug>/`` oder ``<scheme>://<slug>.<app-domain>[:port]/``
        :rtype: str
        """
        if not self.app_domain:
            return f"/apps/{slug}/"
        parts = urlsplit(self.public_url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{slug}.{self.app_domain}{port}/"

    @property
    def portal(self) -> str:
        """Präfix für Links auf Portal-Seiten: leer (relativ) ohne App-Domain, sonst die Adresse des Portals.

        :return: ``""`` oder z. B. ``https://portal.example.org``
        :rtype: str
        """
        return self.public_url if self.app_domain else ""
