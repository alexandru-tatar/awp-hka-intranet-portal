"""Statusseite <base>/status: welcher Stand läuft (HKA-71). Gleiche Fälle wie javascript/tests/status.test.js."""

import pytest
from conftest import make_app, make_portal, make_token
from fastapi.testclient import TestClient

GUELTIG = {
    "PORTAL_IMAGE_TAG": "test-20261125-1430",
    "PORTAL_IMAGE_CREATED": "2026-11-25T14:30:00+01:00",
    "PORTAL_IMAGE_REVISION": "a1b2c3d",
}
FELDER = ["app", "commit", "gebaut", "tag"]


ANMELDUNG = {"X-Portal-Assertion": make_token()}


@pytest.fixture(autouse=True)
def ohne_build_daten(monkeypatch):
    for name in GUELTIG:
        monkeypatch.delenv(name, raising=False)


def test_ohne_build_daten_unbekannt(client):
    response = client.get("/status", headers=ANMELDUNG)
    assert response.status_code == 200
    assert response.json() == {"app": "noten", "tag": "unbekannt", "gebaut": "unbekannt", "commit": "unbekannt"}
    assert response.headers["cache-control"] == "no-store"


def test_mit_build_daten(client, monkeypatch):
    for name, value in GUELTIG.items():
        monkeypatch.setenv(name, value)
    assert client.get("/status", headers=ANMELDUNG).json() == {
        "app": "noten", "tag": "test-20261125-1430", "gebaut": "2026-11-25T14:30:00+01:00", "commit": "a1b2c3d",
    }


@pytest.mark.parametrize("name, value", [
    ("PORTAL_IMAGE_TAG", "latest"),
    ("PORTAL_IMAGE_TAG", "test-20261125-1430\nGEHEIM=1"),
    ("PORTAL_IMAGE_CREATED", "gestern"),
    ("PORTAL_IMAGE_REVISION", "$(cat /run/secrets/key)"),
    ("PORTAL_IMAGE_REVISION", "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3"),
])
def test_ungueltige_werte_werden_nie_ausgegeben(client, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    body = client.get("/status", headers=ANMELDUNG).text
    assert value not in body
    assert "unbekannt" in body


def test_prod_tag_mit_zaehler_und_dirty(client, monkeypatch):
    monkeypatch.setenv("PORTAL_IMAGE_TAG", "prod-20261125-1430-2")
    monkeypatch.setenv("PORTAL_IMAGE_REVISION", "a1b2c3d-dirty")
    data = client.get("/status", headers=ANMELDUNG).json()
    assert (data["tag"], data["commit"]) == ("prod-20261125-1430-2", "a1b2c3d-dirty")


def test_keine_secrets_und_keine_umgebung(client, monkeypatch):
    monkeypatch.setenv("PORTAL_GEHEIM_TEST", "nicht-ausgeben")
    response = client.get("/status", headers=ANMELDUNG)
    assert sorted(response.json()) == FELDER
    assert "nicht-ausgeben" not in response.text


def test_unter_dem_basis_pfad_der_app(monkeypatch):
    client = TestClient(make_app(make_portal(base_path="/apps/noten")))
    assert client.get("/apps/noten/status", headers=ANMELDUNG).status_code == 200
    assert client.get("/status", headers=ANMELDUNG).status_code != 200


def test_statusseite_verlangt_anmeldung(client):
    # R-PORT-2: offen ist nur /healthz
    assert client.get("/status").status_code == 401
    assert client.get("/status", headers={"X-Portal-Assertion": make_token(aud=["andere-app"])}).status_code == 401
