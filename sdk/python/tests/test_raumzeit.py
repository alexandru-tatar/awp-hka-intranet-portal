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
MITTWOCH = date(2026, 12, 2)
TERMIN = {"beginn": "08:00", "ende": "09:30", "veranstaltung": "Grundlagen", "kuerzel": "T1", "raeume": ["E-101"]}
PLAN = {"art": "fachsemester", "name": "INFB.1.A", "montag": "2026-11-30", "tage": [
    {"datum": f"2026-{d}", "termine": [TERMIN] if i == 0 else []}
    for i, d in enumerate(["11-30", "12-01", "12-02", "12-03", "12-04"])]}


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


def termine(plan):
    return [(tag.datum, t.beginn, t.veranstaltung) for tag in plan.tage for t in tag.termine]


# --- AK1: Aufrufe über HTTP, gleiche Felder wie der Adapter --------------------------------------------------

def test_aufrufe_ueber_http(monkeypatch, in_request):
    seen = []

    def adapter(request):
        seen.append((request.url.path, dict(request.url.params)))
        assert request.headers["authorization"] == "Bearer token"
        if request.url.path == "/raumzeit/studiengaenge":
            return httpx.Response(200, json={"fakultaeten": [{"kuerzel": "IWI", "name": "Informatik"}], "studiengaenge": [
                {"kuerzel": "INFB", "name": "Informatik (B)", "fakultaet": "IWI"}]})
        if request.url.path == "/raumzeit/studiengaenge/INFB/fachsemester":
            return httpx.Response(200, json={"studiengang": "INFB", "fachsemester": ["INFB.1.A"]})
        if request.url.path == "/raumzeit/plaene/raum/E-101":
            return httpx.Response(200, json=PLAN | {"art": "raum", "name": "E-101"})
        return httpx.Response(200, json=PLAN)

    client = client_for(monkeypatch, adapter)
    assert run(client.courses()).studiengaenge[0].fakultaet == "IWI"
    assert run(client.course_semesters("INFB")).fachsemester == ["INFB.1.A"]
    plan = run(client.semester_plan("INFB.1.A", MITTWOCH))
    assert plan.montag == "2026-11-30" and plan.tage[0].termine[0].raeume == ["E-101"]
    assert run(client.room_plan("E-101")).art == "raum"
    assert seen == [
        ("/raumzeit/studiengaenge", {}),
        ("/raumzeit/studiengaenge/INFB/fachsemester", {}),
        ("/raumzeit/plaene/fachsemester/INFB.1.A", {"datum": "2026-12-02"}),
        ("/raumzeit/plaene/raum/E-101", {}),
    ]


@pytest.mark.parametrize("body", [
    PLAN | {"lehrende": ["x"]},                                       # unbekanntes Feld
    PLAN | {"tage": PLAN["tage"][:4]},                                # nicht Montag bis Freitag
    PLAN | {"art": "lehrende"},
    PLAN | {"tage": [{"datum": "2026-11-30", "termine": [TERMIN | {"lehrende": ["x"]}]}] + PLAN["tage"][1:]},
    PLAN | {"tage": [{"datum": "2026-11-30", "termine": [{k: v for k, v in TERMIN.items() if k != "kuerzel"}]}]
            + PLAN["tage"][1:]},                                      # Feld fehlt
])
def test_antwort_ausserhalb_der_beschreibung_ist_contract_violation(monkeypatch, in_request, body):
    client = client_for(monkeypatch, lambda request: httpx.Response(200, json=body))
    with pytest.raises(AdapterError) as err:
        run(client.semester_plan("INFB.1.A"))
    assert (err.value.status, err.value.type) == (502, CONTRACT_VIOLATION)


# --- AK2, AK4, AK5: Fehlertypen vom Adapter -------------------------------------------------------------------

@pytest.mark.parametrize(("status", "kind"), [
    (404, errors.NOT_FOUND), (423, errors.NOT_RELEASED), (403, SCOPE_NOT_GRANTED),
])
def test_fehler_des_adapters_kommen_mit_type(monkeypatch, in_request, status, kind):
    client = client_for(monkeypatch, lambda request: problem(status, kind))
    with pytest.raises(AdapterError) as err:
        run(client.room_plan("X-999", MONTAG))
    assert (err.value.status, err.value.type) == (status, kind)


def test_fehlertypen_als_konstanten():
    assert (errors.NOT_FOUND, errors.NOT_RELEASED) == ("raumzeit-not-found", "raumzeit-not-released")
    for kind in (errors.NOT_FOUND, errors.NOT_RELEASED):
        assert transport_module.category(AdapterError(400, kind, "")) == "domain"


@pytest.mark.parametrize(("call", "args"), [
    ("course_semesters", ("IN/../x",)), ("course_semesters", ("",)), ("semester_plan", ("INFB",)),
    ("semester_plan", ("INFB.1.A/..",)), ("room_plan", ("E103",)), ("room_plan", ("E-103", "2026-11-30")),
])
def test_falsche_eingaben_werden_nicht_gesendet(monkeypatch, in_request, call, args):
    client = client_for(monkeypatch, lambda request: pytest.fail("unerwarteter Aufruf"))
    with pytest.raises(ValueError):
        run(getattr(client, call)(*args))


# --- Fake (AK2) ---------------------------------------------------------------------------------------------

def test_fake_mit_testdaten(in_request):
    raumzeit = FakeRaumzeit().client()
    assert [(c.fakultaet, c.kuerzel) for c in run(raumzeit.courses()).studiengaenge] == [
        ("IWI", "INFB"), ("IWI", "WIIB"), ("MMT", "MABB")]
    assert [f.name for f in run(raumzeit.courses()).fakultaeten] == [
        "Informatik und Wirtschaftsinformatik", "Maschinenbau und Mechatronik"]
    assert run(raumzeit.course_semesters("INFB")).fachsemester == ["INFB.1.A", "INFB.1.B", "INFB.3"]
    plan = run(raumzeit.semester_plan("INFB.1.A", MITTWOCH))
    assert plan.montag == "2026-11-30" and len(plan.tage) == 5
    assert termine(plan) == [("2026-11-30", "08:00", "Grundlagen der Programmierung"),
                             ("2026-11-30", "11:30", "Mathematik für Testzwecke"),
                             ("2026-12-02", "10:00", "Algorithmen (Beispiel)")]
    raum = run(raumzeit.room_plan("E-102", MONTAG))
    assert [(t.veranstaltung, t.kuerzel) for t in raum.tage[1].termine] == [
        ("Betriebswirtschaft (Beispiel)", "TEST106"), ("Sprechstunde", None)]


def test_fake_ohne_datum_nimmt_heute(in_request):
    plan = run(FakeRaumzeit(heute=MITTWOCH).client().room_plan("E-101"))
    assert plan.montag == "2026-11-30"


@pytest.mark.parametrize(("call", "args", "status", "kind"), [
    ("room_plan", ("X-999",), 404, errors.NOT_FOUND),
    ("semester_plan", ("INFB.9",), 404, errors.NOT_FOUND),
    ("course_semesters", ("XXXB",), 404, errors.NOT_FOUND),
    ("room_plan", ("M-U11",), 423, errors.NOT_RELEASED),
    ("semester_plan", ("MABB.1",), 423, errors.NOT_RELEASED),
])
def test_fake_meldet_dieselben_typen_wie_der_adapter(in_request, call, args, status, kind):
    with pytest.raises(AdapterError) as err:
        run(getattr(FakeRaumzeit().client(), call)(*args))
    assert (err.value.status, err.value.type) == (status, kind)


def test_fake_fail_install_und_ohne_anmeldung(in_request):
    portal = SimpleNamespace(adapters=SimpleNamespace(raumzeit="original"))
    fake = FakeRaumzeit().install(portal)
    assert run(portal.adapters.raumzeit.courses()).studiengaenge
    fake.fail = (403, SCOPE_NOT_GRANTED)
    with pytest.raises(AdapterError) as err:
        run(portal.adapters.raumzeit.courses())
    assert err.value.type == SCOPE_NOT_GRANTED
    assert fake.calls[0] == ("GET", "/raumzeit/studiengaenge", None)
    fake.uninstall()
    assert portal.adapters.raumzeit == "original"


def test_fake_ohne_anfrage():
    with pytest.raises(AdapterError) as err:
        run(FakeRaumzeit().client().courses())
    assert err.value.type == "no-user-context"


# --- Testdaten für make dev (FixtureTransport) --------------------------------------------------------------

def test_make_dev_liefert_testdaten(in_request):
    raumzeit = RaumzeitClient(FixtureTransport())
    assert len(run(raumzeit.courses()).studiengaenge) == 3
    with pytest.raises(AdapterError) as err:
        run(raumzeit.room_plan("M-U11", MONTAG))
    assert err.value.type == errors.NOT_RELEASED


def test_testdaten_ohne_personen():
    data = json.loads(TESTDATEN.read_text(encoding="utf-8"))
    assert set(data) == {"fakultaeten", "studiengaenge", "fachsemester", "raeume", "nicht_freigegeben", "termine"}
    semester = {n for names in data["fachsemester"].values() for n in names}
    assert all(set(t["raeume"]) <= set(data["raeume"]) and set(t["fachsemester"]) <= semester for t in data["termine"])
    assert not any("person" in t["veranstaltung"].lower() for t in data["termine"])
