"""P16: App auf eigenem Host (``<slug>.<app-domain>``): ``PORTAL_BASE_PATH`` leer, ``PORTAL_PUBLIC_URL`` für Links auf das
Portal. Gleiche Fälle wie ``javascript/tests/apphost.test.js``.
"""

import re

import pytest
from conftest import ISSUER, KEYS, MANIFEST, make_app, make_token
from fastapi.testclient import TestClient
from platform_sdk import Portal
from platform_sdk.config import DEV_REFUSED, PUBLIC_URL_INVALID, Config

PUBLIC = "https://portal.example.org"


@pytest.fixture
def app_host_client() -> TestClient:
    config = Config(env="test", slug="noten", base_path="", api_url="http://127.0.0.1:9", adapters_url=None,
                    issuer=ISSUER, dev=False, manifest=MANIFEST, public_url=PUBLIC)
    portal = Portal(config)
    portal.jwks = KEYS
    return TestClient(make_app(portal))


@pytest.fixture
def manifest_file(tmp_path, monkeypatch):
    for name in ("PORTAL_DEV", "PORTAL_ENV", "PORTAL_BASE_PATH", "PORTAL_PUBLIC_URL"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "manifest.json"
    path.write_text('{"slug": "noten"}')
    return str(path)


def test_public_url_aus_der_umgebung(monkeypatch, manifest_file):
    monkeypatch.setenv("PORTAL_PUBLIC_URL", " https://portal.example.org:8443/ ")
    config = Config.from_env(manifest_file)
    assert config.public_url == "https://portal.example.org:8443"
    assert config.base_path == ""


def test_ohne_public_url_leer(manifest_file):
    assert Config.from_env(manifest_file).public_url == ""


@pytest.mark.parametrize("value", ["portal.example.org", "https://portal.example.org/pfad", "ftp://portal.example.org",
                                   "https://portal.example.org?x=1", "https://u@portal.example.org",
                                   "https://portal.example.org:", "javascript:alert(1)"])
def test_ungueltige_public_url_abgelehnt(monkeypatch, manifest_file, value):
    monkeypatch.setenv("PORTAL_PUBLIC_URL", value)
    with pytest.raises(RuntimeError, match=re.escape(PUBLIC_URL_INVALID)):
        Config.from_env(manifest_file)


def test_dev_abgelehnt_mit_public_url(monkeypatch, manifest_file):
    monkeypatch.setenv("PORTAL_DEV", "1")
    monkeypatch.setenv("PORTAL_PUBLIC_URL", PUBLIC)
    with pytest.raises(RuntimeError, match=DEV_REFUSED):
        Config.from_env(manifest_file)


def test_rahmen_verlinkt_startseite_und_abmelden_auf_das_portal(app_host_client):
    html = app_host_client.get("/", headers={"X-Portal-Assertion": make_token()}).text
    assert f'<a class="brand" href="{PUBLIC}/">' in html
    # Ein POST vom App-Host wäre für das Gateway fremde Herkunft: GET auf die Abmelde-Seite des Portals
    assert f'<form id="logout-form" method="get" action="{PUBLIC}/logout" hidden></form>' in html
    assert f'<a href="{PUBLIC}/logout">' in html.split("<noscript>")[1].split("</noscript>")[0]
    # Eigene Inhalte der App bleiben relativ zum App-Host
    assert 'href="/static/app.css"' in html


def test_fehlerseite_im_rahmen_fuehrt_zur_startseite_des_portals(app_host_client):
    response = app_host_client.get("/nur-professor", headers={"X-Portal-Assertion": make_token(), "Accept": "text/html"})
    assert response.status_code == 403
    assert f'<a class="cta" href="{PUBLIC}/">zur Startseite</a>' in response.text
