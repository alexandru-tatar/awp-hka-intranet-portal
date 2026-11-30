"""Raumzeit (HKA-121): Client über HTTP gegen einen Mock-Adapter, Fake, Testdaten für make dev, Fehlertypen."""

import asyncio
import json
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from platform_sdk.adapters import transport as transport_module
from platform_sdk.adapters.raumzeit import RaumzeitClient, errors
from platform_sdk.adapters.raumzeit.testing import TESTDATEN, FakeRaumzeit
from platform_sdk.adapters.transport import CONTRACT_VIOLATION, SCOPE_NOT_GRANTED, FixtureTransport, HttpTransport
from platform_sdk.context import current_assertion, current_user
from platform_sdk.errors import AdapterError

MONTAG = date(2026, 11, 30)
DIENSTAG = date(2026, 12, 1)
RAUM = {"name": "E-103", "bezeichnung": "Seminarraum E-103", "kapazitaet": 40, "art": "Seminarraum"}


@pytest.fixture
def in_request():
    a = current_assertion.set("token")
    u = current_user.set(SimpleNamespace(sub="test-person"))
    yield
    current_assertion.reset(a)
    current_user.reset(u)


def run(coro):
    return asyncio.run(coro)


def client_for(monkeypatch, handler):
    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(transport_module, "httpx", SimpleNamespace(
        AsyncClient=factory, TimeoutException=httpx.TimeoutException, HTTPError=httpx.HTTPError,
        Timeout=httpx.Timeout,
    ))
    return RaumzeitClient(HttpTransport("http://adapter.test"))


def problem(status, kind):
    return httpx.Response(status, json={"type": f"urn:hka:problem:{kind}", "detail": "Adaptertext"})


# --- AK1: Aufrufe über HTTP, gleiche Felder wie der Adapter --------------------------------------------------

def test_rooms_belegung_und_freie_raeume_ueber_http(monkeypatch, in_request):
    seen = []

    def adapter(request):
        seen.append((request.url.path, dict(request.url.params)))
        assert request.headers["authorization"] == "Bearer token"
        if request.url.path == "/raumzeit/gebaeude/E/raeume":
            return httpx.Response(200, json={"gebaeude": "E", "raeume": [RAUM]})
        if request.url.path == "/raumzeit/raeume/E-103/belegung":
            return httpx.Response(200, json={"raum": "E-103", "datum": "2026-11-30", "belegungen": [
                {"beginn": "10:00", "ende": "11:30", "veranstaltung": "Seminar Datenbanken (Beispiel)"}]})
        if request.url.path == "/raumzeit/raeume/frei":
            return httpx.Response(200, json={"gebaeude": "E", "datum": "2026-11-30", "von": "10:00", "bis": "12:00",
                                             "raeume": [RAUM | {"bezeichnung": None, "kapazitaet": None, "art": None}]})
        return httpx.Response(500)

    client = client_for(monkeypatch, adapter)
    raeume = run(client.rooms("E"))
    assert raeume.gebaeude == "E" and raeume.raeume[0].kapazitaet == 40
    plan = run(client.bookings("E-103", MONTAG))
    assert [(b.beginn, b.ende) for b in plan.belegungen] == [("10:00", "11:30")]
    frei = run(client.free_rooms("E", MONTAG, "10:00", "12:00"))
    assert frei.raeume[0].bezeichnung is None
    assert seen == [
        ("/raumzeit/gebaeude/E/raeume", {}),
        ("/raumzeit/raeume/E-103/belegung", {"datum": "2026-11-30"}),
        ("/raumzeit/raeume/frei", {"gebaeude": "E", "datum": "2026-11-30", "von": "10:00", "bis": "12:00"}),
    ]


@pytest.mark.parametrize("body", [
    {"gebaeude": "E", "raeume": [RAUM | {"lehrende": "x"}]},           # unbekanntes Feld
    {"gebaeude": "E", "raeume": [{k: v for k, v in RAUM.items() if k != "art"}]},  # Feld fehlt
    {"gebaeude": "E", "raeume": [RAUM | {"kapazitaet": -1}]},
    {"gebaeude": "E", "raeume": "E-103"},
])
def test_antwort_ausserhalb_der_beschreibung_ist_contract_violation(monkeypatch, in_request, body):
    client = client_for(monkeypatch, lambda request: httpx.Response(200, json=body))
    with pytest.raises(AdapterError) as err:
        run(client.rooms("E"))
    assert (err.value.status, err.value.type) == (502, CONTRACT_VIOLATION)


# --- AK2, AK4, AK5: Fehlertypen vom Adapter -------------------------------------------------------------------

@pytest.mark.parametrize(("status", "kind"), [
    (404, errors.NOT_FOUND), (422, errors.INVALID), (423, errors.NOT_RELEASED), (403, SCOPE_NOT_GRANTED),
])
def test_fehler_des_adapters_kommen_mit_type(monkeypatch, in_request, status, kind):
    client = client_for(monkeypatch, lambda request: problem(status, kind))
    with pytest.raises(AdapterError) as err:
        run(client.bookings("X-999", MONTAG))
    assert (err.value.status, err.value.type) == (status, kind)


def test_fehlertypen_als_konstanten():
    assert (errors.NOT_FOUND, errors.INVALID, errors.NOT_RELEASED) == (
        "raumzeit-not-found", "raumzeit-invalid", "raumzeit-not-released")
    for kind in (errors.NOT_FOUND, errors.INVALID, errors.NOT_RELEASED):
        assert transport_module.category(AdapterError(400, kind, "")) == "domain"


@pytest.mark.parametrize(("call", "args"), [
    ("rooms", ("E/../x",)), ("rooms", ("",)), ("bookings", ("E103", MONTAG)), ("bookings", ("E-103/..", MONTAG)),
    ("bookings", ("E-103", "2026-11-30")), ("free_rooms", ("E", MONTAG, "8:00", "10:00")),
    ("free_rooms", ("E", MONTAG, "10:00", "24:00")),
])
def test_falsche_eingaben_werden_nicht_gesendet(monkeypatch, in_request, call, args):
    client = client_for(monkeypatch, lambda request: pytest.fail("unerwarteter Aufruf"))
    with pytest.raises(ValueError):
        run(getattr(client, call)(*args))


# --- Fake (AK2) ---------------------------------------------------------------------------------------------

def test_fake_mit_testdaten(in_request):
    raumzeit = FakeRaumzeit().client()
    assert [r.name for r in run(raumzeit.rooms("e")).raeume] == ["E-101", "E-102", "E-103", "E-201"]
    assert [b.veranstaltung for b in run(raumzeit.bookings("E-102", DIENSTAG)).belegungen] == [
        "Betriebswirtschaft (Beispiel)", "Sprechstunde"]
    assert run(raumzeit.bookings("E-102", MONTAG)).belegungen == []
    # Montag 10:00–12:00: E-101 ab 11:30 belegt, E-103 10:00–11:30, E-201 bis 11:15; ein Ende genau bei von stört nicht
    assert [r.name for r in run(raumzeit.free_rooms("E", MONTAG, "10:00", "12:00")).raeume] == ["E-102"]
    assert [r.name for r in run(raumzeit.free_rooms("E", MONTAG, "09:30", "10:00")).raeume] == [
        "E-101", "E-102", "E-103"]


@pytest.mark.parametrize(("call", "args", "status", "kind"), [
    ("bookings", ("X-999", MONTAG), 404, errors.NOT_FOUND),
    ("rooms", ("Q",), 404, errors.NOT_FOUND),
    ("bookings", ("M-U11", MONTAG), 423, errors.NOT_RELEASED),
    ("free_rooms", ("M", MONTAG, "08:00", "10:00"), 423, errors.NOT_RELEASED),
    ("free_rooms", ("E", MONTAG, "12:00", "10:00"), 422, errors.INVALID),
])
def test_fake_meldet_dieselben_typen_wie_der_adapter(in_request, call, args, status, kind):
    with pytest.raises(AdapterError) as err:
        run(getattr(FakeRaumzeit().client(), call)(*args))
    assert (err.value.status, err.value.type) == (status, kind)


def test_fake_fail_install_und_ohne_anmeldung(in_request):
    portal = SimpleNamespace(adapters=SimpleNamespace(raumzeit="original"))
    fake = FakeRaumzeit(raeume=[RAUM], belegung=[]).install(portal)
    assert [r.name for r in run(portal.adapters.raumzeit.rooms("E")).raeume] == ["E-103"]
    fake.fail = (403, SCOPE_NOT_GRANTED)
    with pytest.raises(AdapterError) as err:
        run(portal.adapters.raumzeit.rooms("E"))
    assert err.value.type == SCOPE_NOT_GRANTED
    assert fake.calls[0] == ("GET", "/raumzeit/gebaeude/E/raeume", None)
    fake.uninstall()
    assert portal.adapters.raumzeit == "original"


def test_fake_ohne_anfrage():
    with pytest.raises(AdapterError) as err:
        run(FakeRaumzeit().client().rooms("E"))
    assert err.value.type == "no-user-context"


# --- Testdaten für make dev (FixtureTransport) --------------------------------------------------------------

def test_make_dev_liefert_testdaten(in_request):
    raumzeit = RaumzeitClient(FixtureTransport())
    assert len(run(raumzeit.rooms("E")).raeume) == 4
    with pytest.raises(AdapterError) as err:
        run(raumzeit.bookings("M-U11", MONTAG))
    assert err.value.type == errors.NOT_RELEASED


def test_testdaten_ohne_personen():
    data = json.loads(TESTDATEN.read_text(encoding="utf-8"))
    assert set(data) == {"raeume", "belegung", "nicht_freigegeben"}
    namen = {r["name"] for r in data["raeume"]}
    assert all(b["raum"] in namen for b in data["belegung"])
    assert not any("person" in b["veranstaltung"].lower() for b in data["belegung"])
