"""Matrix (HKA-134): Client über HTTP gegen einen Mock-Adapter, Fake, Testdaten für make dev, Fehlertypen; dazu
Räume, ein Raum und Senden für die Matrix-App.

AK1: Raum, Absender, Zeit und Text kommen so an, wie der Adapter sie liefert. AK2: Person ohne Matrix-Konto ergibt
den Fehlertyp ``matrix-no-account`` mit 404.
"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from platform_sdk.adapters import transport as transport_module
from platform_sdk.adapters.matrix import MatrixClient, errors
from platform_sdk.adapters.matrix.testing import TESTDATEN, FakeMatrix
from platform_sdk.adapters.transport import (
    BACKEND_TIMEOUT,
    BACKEND_UNAVAILABLE,
    CONTRACT_VIOLATION,
    SCOPE_NOT_GRANTED,
    FixtureTransport,
    HttpTransport,
)
from platform_sdk.context import current_assertion, current_user
from platform_sdk.errors import AdapterError

NACHRICHT = {"absender": "IT-Service", "zeit": "2026-12-14T10:15:00+01:00", "text": "Die Wartung ist verschoben."}
VERSCHLUESSELT = {"absender": "Verwaltung (Beispiel)", "zeit": "2026-12-14T09:30:00+01:00", "text": None}
ANTWORT = {"raeume": [
    {"id": "!it-info:hka.example", "name": "Info IT-Service", "ungelesen": 2, "verschluesselt": False,
     "nachrichten": [NACHRICHT]},
    {"id": "!vertraulich:hka.example", "name": None, "ungelesen": 1, "verschluesselt": True,
     "nachrichten": [VERSCHLUESSELT]},
]}


def in_request_as(sub):
    a = current_assertion.set("token")
    u = current_user.set(SimpleNamespace(sub=sub))
    return lambda: (current_assertion.reset(a), current_user.reset(u))


@pytest.fixture
def in_request():
    reset = in_request_as("student-test")
    yield
    reset()


def run(coro):
    return asyncio.run(coro)


def client_for(monkeypatch, handler):
    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(transport_module, "httpx", SimpleNamespace(
        AsyncClient=factory, TimeoutException=httpx.TimeoutException, HTTPError=httpx.HTTPError,
        Timeout=httpx.Timeout,
    ))
    return MatrixClient(HttpTransport("http://adapter.test"))


def problem(status, kind):
    return httpx.Response(status, json={"type": f"urn:hka:problem:{kind}", "detail": "Adaptertext"})


# --- AK1: Raum, Absender, Zeit und Text über HTTP ---------------------------------------------------------------

def test_ak1_neue_nachrichten_ueber_http(monkeypatch, in_request):
    seen = []

    def adapter(request):
        seen.append((request.url.path, dict(request.url.params), request.headers["authorization"]))
        return httpx.Response(200, json=ANTWORT)

    result = run(client_for(monkeypatch, adapter).new_messages(limit=5))
    assert seen == [("/matrix/nachrichten", {"limit": "5"}, "Bearer token")]
    it, vertraulich = result.raeume
    assert (it.id, it.name, it.ungelesen, it.verschluesselt) == ("!it-info:hka.example", "Info IT-Service", 2, False)
    assert (it.nachrichten[0].absender, it.nachrichten[0].zeit, it.nachrichten[0].text) == tuple(NACHRICHT.values())
    assert (vertraulich.name, vertraulich.verschluesselt, vertraulich.nachrichten[0].text) == (None, True, None)


def test_ak1_standardlimit_20(monkeypatch, in_request):
    seen = []

    def adapter(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"raeume": []})

    assert run(client_for(monkeypatch, adapter).new_messages()).raeume == []
    assert seen == [{"limit": "20"}]


@pytest.mark.parametrize("body", [
    {"raeume": [{**ANTWORT["raeume"][0], "extra": 1}]},                                  # unbekanntes Feld
    {"raeume": [{**ANTWORT["raeume"][0], "ungelesen": 0}]},                              # ungelesen mindestens 1
    {"raeume": [{**ANTWORT["raeume"][0], "id": "it-info"}]},                             # keine Raum-ID
    {"raeume": [{**ANTWORT["raeume"][0], "nachrichten": [{**NACHRICHT, "zeit": "gestern"}]}]},
    {"raeume": [{**ANTWORT["raeume"][0], "nachrichten": [{"absender": "A", "zeit": NACHRICHT["zeit"]}]}]},
    {"items": []},
])
def test_antwort_ausserhalb_der_beschreibung_ist_contract_violation(monkeypatch, in_request, body):
    client = client_for(monkeypatch, lambda request: httpx.Response(200, json=body))
    with pytest.raises(AdapterError) as err:
        run(client.new_messages())
    assert (err.value.status, err.value.type) == (502, CONTRACT_VIOLATION)


# --- AK2: Person ohne Matrix-Konto und weitere Fehler -----------------------------------------------------------

@pytest.mark.parametrize("response,status,kind", [
    (problem(404, "matrix-no-account"), 404, errors.NO_ACCOUNT),
    (problem(403, "scope-not-granted"), 403, SCOPE_NOT_GRANTED),
    (httpx.Response(501, json={"detail": "Matrix is not connected"}), 501, BACKEND_UNAVAILABLE),
    (httpx.Response(502, json={"detail": "Matrix rejected the adapter"}), 502, BACKEND_UNAVAILABLE),
    (httpx.Response(504, json={"detail": "timeout"}), 504, BACKEND_TIMEOUT),
])
def test_ak2_fehler_des_adapters_kommen_mit_type(monkeypatch, in_request, response, status, kind):
    client = client_for(monkeypatch, lambda request: response)
    with pytest.raises(AdapterError) as err:
        run(client.new_messages())
    assert (err.value.status, err.value.type) == (status, kind)


def test_fehlertypen_als_konstanten():
    assert errors.NO_ACCOUNT == "matrix-no-account"


@pytest.mark.parametrize("limit", [0, 51, -1, 2.5, "5", True, None])
def test_falsches_limit_wird_nicht_gesendet(monkeypatch, in_request, limit):
    client = client_for(monkeypatch, lambda request: pytest.fail("darf nicht gesendet werden"))
    with pytest.raises(ValueError):
        run(client.new_messages(limit=limit))


# --- Fake ---------------------------------------------------------------------------------------------------------

def test_fake_mit_testdaten_und_limit(in_request):
    result = run(FakeMatrix().client().new_messages(limit=1))
    assert [r.name for r in result.raeume] == ["Info IT-Service", "Verwaltung intern (Beispiel)",
                                                "Fachschaft INFB (Beispiel)"]
    it = result.raeume[0]
    assert it.ungelesen == 2 and len(it.nachrichten) == 1
    assert [m.text for m in result.raeume[1].nachrichten] == [None]


def test_ak2_fake_person_ohne_konto_404():
    reset = in_request_as("student-empty")
    try:
        with pytest.raises(AdapterError) as err:
            run(FakeMatrix().client().new_messages())
        assert (err.value.status, err.value.type) == (404, errors.NO_ACCOUNT)
    finally:
        reset()


def test_fake_fail_install_und_ohne_anmeldung(in_request):
    portal = SimpleNamespace(adapters=SimpleNamespace(matrix="original"))
    fake = FakeMatrix({"personen": {"student-test": {"raeume": []}}}).install(portal)
    assert run(portal.adapters.matrix.new_messages()).raeume == []
    fake.fail = (503, None)
    with pytest.raises(AdapterError) as err:
        run(portal.adapters.matrix.new_messages())
    assert err.value.type == BACKEND_UNAVAILABLE
    assert fake.calls == [("GET", "/matrix/nachrichten", {"limit": "20"})] * 2
    fake.uninstall()
    assert portal.adapters.matrix == "original"


def test_fake_ohne_anfrage():
    with pytest.raises(AdapterError) as err:
        run(FakeMatrix().client().new_messages())
    assert err.value.type == "no-user-context"


# --- Testdaten für make dev (FixtureTransport) --------------------------------------------------------------

def test_make_dev_liefert_testdaten(in_request):
    matrix = MatrixClient(FixtureTransport())
    assert len(run(matrix.new_messages()).raeume) == 3
    reset = in_request_as("student-empty")
    try:
        with pytest.raises(AdapterError) as err:
            run(matrix.new_messages())
        assert err.value.type == errors.NO_ACCOUNT
    finally:
        reset()


def test_testdaten_ohne_personenbezug():
    data = json.loads(TESTDATEN.read_text(encoding="utf-8"))
    assert set(data) == {"personen"} and set(data["personen"]) == {"student-test"}
    rooms = data["personen"]["student-test"]["raeume"]
    assert all(room["id"].endswith(":hka.example") for room in rooms)
    senders = {m["absender"] for room in rooms for m in room["nachrichten"] if not m["eigene"]}
    assert senders == {"IT-Service", "Fachschaft (Beispiel)", "Verwaltung (Beispiel)", "Projekt-Bot (Beispiel)"}
    own = {m["absender"] for room in rooms for m in room["nachrichten"] if m["eigene"]}
    assert own == {"Erika Musterfrau"}  # erfundener Name der Testperson aus platform_sdk/devshim.py
    assert all(m["text"] is None for room in rooms if room["verschluesselt"] for m in room["nachrichten"])


# --- Räume, ein Raum, Senden (Matrix-App) -------------------------------------------------------------------------

RAUM = {"id": "!fachschaft:hka.example", "name": "Fachschaft INFB (Beispiel)", "ungelesen": 0,
        "verschluesselt": False, "nachrichten": [{**NACHRICHT, "eigene": True}]}


def http(monkeypatch, handler):
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    return client_for(monkeypatch, record), seen


def test_raeume_und_ein_raum_ueber_http(monkeypatch, in_request):
    space = {"id": "!infb:hka.example", "name": "Fakultät Informatik (Beispiel)"}
    summary = {**{k: RAUM[k] for k in ("id", "name", "ungelesen", "verschluesselt")}, "spaces": [space]}

    def handler(request):
        if request.url.path == "/matrix/raeume":
            return httpx.Response(200, json={"raeume": [summary]})
        return httpx.Response(200, json=RAUM)

    matrix, seen = http(monkeypatch, handler)
    room = run(matrix.rooms()).raeume[0]
    assert room.ungelesen == 0 and [s.name for s in room.spaces] == ["Fakultät Informatik (Beispiel)"]
    view = run(matrix.room("!fachschaft:hka.example", limit=5))
    assert view.nachrichten[0].eigene is True
    assert seen[1].url.raw_path == b"/matrix/raeume/%21fachschaft%3Ahka.example?limit=5"


def test_senden_ueber_http(monkeypatch, in_request):
    matrix, seen = http(monkeypatch, lambda request: httpx.Response(201, json={"id": "$neu"}))
    assert run(matrix.send("!fachschaft:hka.example", "Hallo")) is None
    assert (seen[0].method, seen[0].url.raw_path) == ("POST", b"/matrix/raeume/%21fachschaft%3Ahka.example/nachrichten")
    assert json.loads(seen[0].content) == {"text": "Hallo"}


@pytest.mark.parametrize("raum_id", ["fachschaft", "!a b:hka.example", "!x:hka.example/../y", 7, ""])
def test_falsche_raum_id_wird_nicht_gesendet(monkeypatch, in_request, raum_id):
    matrix, seen = http(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(ValueError):
        run(matrix.room(raum_id))
    with pytest.raises(ValueError):
        run(matrix.send(raum_id, "Hallo"))
    assert seen == []


@pytest.mark.parametrize("text", ["", "   ", "x" * 2001, None])
def test_falscher_text_wird_nicht_gesendet(monkeypatch, in_request, text):
    matrix, seen = http(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(ValueError):
        run(matrix.send("!fachschaft:hka.example", text))
    assert seen == []


@pytest.mark.parametrize("status,kind", [(404, errors.NOT_FOUND), (409, errors.ENCRYPTED), (422, errors.INVALID)])
def test_fehler_beim_senden_kommen_mit_type(monkeypatch, in_request, status, kind):
    matrix, _ = http(monkeypatch, lambda request: problem(status, kind))
    with pytest.raises(AdapterError) as err:
        run(matrix.send("!fachschaft:hka.example", "Hallo"))
    assert (err.value.status, err.value.type) == (status, kind)


def test_fake_raeume_ein_raum_und_senden(in_request):
    fake = FakeMatrix()
    matrix = fake.client()
    names = [r.name for r in run(matrix.rooms()).raeume]
    assert names == ["Info IT-Service", "Verwaltung intern (Beispiel)", "Fachschaft INFB (Beispiel)",
                     "Projektgruppe (Beispiel)"]
    run(matrix.send("!projekt:hka.example", "Bis Montag."))
    assert fake.sent == [("!projekt:hka.example", "Bis Montag.")]
    assert run(matrix.rooms()).raeume[0].name == "Projektgruppe (Beispiel)"  # jetzt zuletzt aktiv
    view = run(matrix.room("!projekt:hka.example", limit=2))
    assert [(m.text, m.eigene, m.absender) for m in view.nachrichten] == [
        ("Bis Montag.", True, "Erika Musterfrau"), ("Danke, ich schaue es mir am Montag an.", True, "Erika Musterfrau")]
    assert "Projektgruppe (Beispiel)" not in [r.name for r in run(matrix.new_messages()).raeume]


def test_fake_fehler_wie_der_adapter(in_request):
    matrix = FakeMatrix().client()
    for call, kind in ((matrix.room("!gibtsnicht:hka.example"), errors.NOT_FOUND),
                       (matrix.send("!gibtsnicht:hka.example", "Hallo"), errors.NOT_FOUND),
                       (matrix.send("!vertraulich:hka.example", "Hallo"), errors.ENCRYPTED)):
        with pytest.raises(AdapterError) as err:
            run(call)
        assert err.value.type == kind


def test_make_dev_senden_bleibt_bis_zum_neustart(monkeypatch, in_request):
    from platform_sdk.adapters.matrix import testing

    monkeypatch.setattr(testing, "_dev", None)
    matrix = MatrixClient(FixtureTransport())
    run(matrix.send("!fachschaft:hka.example", "Ich komme."))
    assert run(MatrixClient(FixtureTransport()).room("!fachschaft:hka.example")).nachrichten[0].text == "Ich komme."
    monkeypatch.setattr(testing, "_dev", None)
    assert run(matrix.room("!fachschaft:hka.example")).nachrichten[0].text != "Ich komme."


# --- Spaces -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("spaces", [None, [{"id": "kein-raum", "name": "X"}], [{"id": "!s:hka.example"}]])
def test_raeume_ohne_gueltige_spaces_ist_contract_violation(monkeypatch, in_request, spaces):
    room = {"id": "!r:hka.example", "name": None, "ungelesen": 0, "verschluesselt": False}
    if spaces is not None:
        room["spaces"] = spaces
    matrix, _ = http(monkeypatch, lambda request: httpx.Response(200, json={"raeume": [room]}))
    with pytest.raises(AdapterError) as err:
        run(matrix.rooms())
    assert err.value.type == CONTRACT_VIOLATION


def test_fake_raeume_mit_spaces_space_ist_kein_raum(in_request):
    matrix = FakeMatrix().client()
    spaces = {r.id: [s.id for s in r.spaces] for r in run(matrix.rooms()).raeume}
    assert spaces["!fachschaft:hka.example"] == spaces["!projekt:hka.example"] == ["!infb:hka.example"]
    assert spaces["!it-info:hka.example"] == [] and "!infb:hka.example" not in spaces
    for call in (matrix.room("!infb:hka.example"), matrix.send("!infb:hka.example", "Hallo")):
        with pytest.raises(AdapterError) as err:
            run(call)
        assert err.value.type == errors.NOT_FOUND
