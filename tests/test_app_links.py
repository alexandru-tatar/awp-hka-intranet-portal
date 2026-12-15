"""P16 Schritt 6: Links des Portals auf Apps.

Mit ``gateway.app_domain`` (gleicher Wert wie ``GW_APP_DOMAIN``) zeigen Startseite, Menü und Monitor auf
``<scheme>://<slug>.<app-domain>[:port]/``; das Menü-Fragment erscheint dann auch auf App-Hosts, darum sind dort auch
die Links auf Portal-Seiten absolut. Ohne ``app_domain`` bleibt alles wie heute (``/apps/<slug>/``, relativ).
"""
import re

from fastapi.testclient import TestClient
import pytest

from conftest import login
from portal.app import create_app
from portal.core.app_links import AppLinks
from portal.core.config import ConfigError, load_config

GATEWAY = """
gateway:
  issuer: {public}/
  jwks_url: http://gateway:8080/.well-known/jwks.json
  public_url: {public}
  app_domain: {domain}
"""


def with_gateway(env, public="https://portal.example.org", domain="apps.example.org"):
    """Die Testkopie von ``gateway.dev.yml`` um einen Gateway-Abschnitt mit App-Domain ergänzen."""
    path = env / "gateway.dev.yml"
    path.write_text(path.read_text(encoding="utf-8") + GATEWAY.format(public=public, domain=domain), encoding="utf-8")
    return path


def hrefs(html):
    """Ziele der Links (``<a href>``); Icons (``<use href>``) und Stylesheets zählen nicht."""
    return re.findall(r'<a\b[^>]*\bhref="([^"]+)"', html)


# ── AppLinks ────────────────────────────────────────────────────────────────

def test_without_app_domain_links_stay_as_today():
    for links in (AppLinks(), AppLinks("https://portal.example.org")):
        assert links.app("noten") == "/apps/noten/"
        assert links.portal == ""


@pytest.mark.parametrize("public, expected", [
    ("https://portal.example.org", "https://noten.apps.example.org/"),
    ("http://localhost:18080", "http://noten.apps.example.org:18080/"),
    ("https://portal.example.org:8443", "https://noten.apps.example.org:8443/"),
])
def test_with_app_domain_scheme_and_port_come_from_the_portal(public, expected):
    links = AppLinks(public, "apps.example.org")
    assert links.app("noten") == expected
    assert links.portal == public


# ── Konfiguration ───────────────────────────────────────────────────────────

def test_config_reads_app_domain(env):
    cfg = load_config(with_gateway(env))
    assert cfg.gateway.app_domain == "apps.example.org"
    assert cfg.app_links == AppLinks("https://portal.example.org", "apps.example.org")


def test_config_without_gateway_or_app_domain_keeps_paths(env):
    assert load_config(env / "gateway.dev.yml").app_links.app("noten") == "/apps/noten/"
    path = env / "gateway.dev.yml"
    path.write_text(path.read_text(encoding="utf-8") + GATEWAY.replace("  app_domain: {domain}\n", "").format(
        public="https://portal.example.org"), encoding="utf-8")
    assert load_config(path).app_links.app("noten") == "/apps/noten/"


@pytest.mark.parametrize("domain", ["Apps.example.org", "https://apps.example.org", "apps.example.org:443",
                                    "apps.example.org/", "-apps.example.org", "apps..example.org", "'*.example.org'"])
def test_config_rejects_odd_app_domains(env, domain):
    with pytest.raises(ConfigError, match="app_domain"):
        load_config(with_gateway(env, domain=domain))


def test_config_rejects_portal_under_the_app_domain(env):
    with pytest.raises(ConfigError, match="must not lie under app_domain"):
        load_config(with_gateway(env, public="https://portal.apps.example.org"))


# ── Seiten ──────────────────────────────────────────────────────────────────

@pytest.fixture
def app_domain_client(env):
    return TestClient(create_app(with_gateway(env)), follow_redirects=False)


def test_home_links_apps_to_their_own_hosts(app_domain_client):
    login(app_domain_client, "alexandru")
    links = hrefs(app_domain_client.get("/").text)
    assert "https://noten.apps.example.org/" in links
    assert not [h for h in links if h.startswith("/apps/")]


def test_nav_fragment_links_apps_and_portal_pages_absolute(app_domain_client):
    login(app_domain_client, "admin")
    response = app_domain_client.get("/nav")
    assert response.status_code == 200
    links = hrefs(response.text)
    assert "https://antraege.apps.example.org/" in links
    for page in ("/_portal/status", "/_portal/admin", "/_portal/admin/protokoll"):
        assert "https://portal.example.org" + page in links
    assert not [h for h in links if h.startswith("/apps/") or h.startswith("/_portal/")]


def test_monitor_reads_build_info_on_the_portal_host(app_domain_client):
    """Die Detailseite lädt die Statusseite der App per fetch von der eigenen Seite. Das geht nur auf dem Portal-Host
    (gleiche Herkunft, Portal-Cookie), deshalb bleibt dort der alte Pfad, solange es ihn gibt."""
    login(app_domain_client, "admin")
    page = app_domain_client.get("/_portal/status/noten").text
    assert 'data-src="/apps/noten/status"' in page
    assert "noten.apps.example.org" not in page


def test_without_app_domain_pages_keep_relative_links(client):
    login(client, "admin")
    links = hrefs(client.get("/").text) + hrefs(client.get("/nav").text)
    assert "/apps/antraege/" in links and "/_portal/status" in links
    assert not [h for h in links if "apps.example.org" in h]
