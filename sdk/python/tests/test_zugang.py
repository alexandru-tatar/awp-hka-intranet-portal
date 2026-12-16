"""Zugang (Branch zugang-lokal): Client über HTTP gegen einen Mock-Adapter, strenge Arten, Antwortform, Fehlertypen."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from platform_sdk.adapters import Adapters
from platform_sdk.adapters import transport as transport_module
from platform_sdk.adapters.transport import CONTRACT_VIOLATION, NOT_IMPLEMENTED, FixtureTransport, HttpTransport
from platform_sdk.adapters.zugang import ZugangClient, errors
from platform_sdk.context import current_assertion, current_user
from platform_sdk.errors import AdapterError

DATEN = {"daten": {"mails": [{"betreff": "Erfunden"}]}, "fehler": {"kalender": "technisch"}}


@pytest.fixture
def in_request():
    a = current_assertion.set("token")
    u = current_user.set(SimpleNamespace(sub="test-person"))
    yield
    current_assertion.reset(a)
    current_user.reset(u)


def client_for(monkeypatch, handler):
    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(transport_module, "httpx", SimpleNamespace(
        AsyncClient=factory, TimeoutException=httpx.TimeoutException, HTTPError=httpx.HTTPError,
        Timeout=httpx.Timeout,
    ))
    return ZugangClient(HttpTransport("http://adapter.test"))


def test_holen_schickt_nur_die_arten_und_gibt_daten_und_fehler(monkeypatch, in_request):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json=DATEN)
    assert asyncio.run(client_for(monkeypatch, handler).holen(["mails", "kalender"])) == DATEN
    assert seen == [("POST", "/zugang/daten", "Bearer token", {"arten": ["mails", "kalender"]})]


@pytest.mark.parametrize("arten", [[], ["mails", "mails"], ["noten"], "mails", ["Mails"], [1], None])
def test_falsche_arten_vor_dem_senden(monkeypatch, in_request, arten):
    client = client_for(monkeypatch, lambda r: pytest.fail("darf nicht senden"))
    with pytest.raises(ValueError):
        asyncio.run(client.holen(arten))


@pytest.mark.parametrize("antwort", [
    {"daten": {"kurse": []}, "fehler": {}}, {"daten": {"mails": ["x"]}, "fehler": {}},
    {"daten": {"mails": []}, "fehler": {"mails": "technisch"}}, {"daten": {}, "fehler": {"mails": "Text"}},
    {"daten": {}, "fehler": {}, "mehr": 1}, [],
])
def test_fremde_antwortform_ist_contract_violation(monkeypatch, in_request, antwort):
    client = client_for(monkeypatch, lambda r: httpx.Response(200, json=antwort))
    with pytest.raises(AdapterError) as err:
        asyncio.run(client.holen(["mails"]))
    assert (err.value.status, err.value.type) == (502, CONTRACT_VIOLATION)


@pytest.mark.parametrize(("status", "kind"), [
    (404, errors.NOT_CONNECTED), (401, errors.TOKEN_USED), (401, errors.TOKEN_INVALID), (401, errors.TOKEN_MISSING),
    (403, errors.FORBIDDEN), (423, errors.LOCKED), (423, errors.REJECTED),
])
def test_fehlertypen_des_adapters(monkeypatch, in_request, status, kind):
    client = client_for(monkeypatch, lambda r: httpx.Response(
        status, json={"type": f"urn:hka:problem:{kind}", "detail": "x"}))
    with pytest.raises(AdapterError) as err:
        asyncio.run(client.holen(["mails"]))
    assert (err.value.status, err.value.type) == (status, kind)


def test_ohne_adapter_nicht_verfuegbar_und_in_adapters_eingehaengt(in_request):
    with pytest.raises(AdapterError) as err:
        asyncio.run(ZugangClient(FixtureTransport()).holen(["mails"]))
    assert err.value.type == NOT_IMPLEMENTED
    assert isinstance(Adapters(SimpleNamespace(adapters_url=None)).zugang, ZugangClient)
