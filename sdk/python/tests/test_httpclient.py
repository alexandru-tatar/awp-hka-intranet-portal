"""Ein HTTP-Client je Prozess statt einer je Aufruf (HKA-162): Menü, JWKS und Adapter teilen ihn, Herunterfahren schließt ihn."""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from conftest import make_app, make_portal, make_token
from fastapi import FastAPI
from fastapi.testclient import TestClient
from platform_sdk import layout as layout_module
from platform_sdk.adapters.transport import CONNECT_TIMEOUT_SECONDS, FILE_TIMEOUT_SECONDS, HttpTransport
from platform_sdk.context import current_assertion
from platform_sdk.errors import AdapterError
from platform_sdk.httpclient import SharedHttp
from platform_sdk.jwks import JwksCache


@pytest.fixture
def created(monkeypatch):
    """Zählt jeden ``httpx.AsyncClient``, den das SDK anlegt; Antworten kommen aus ``created.handler``."""

    class Created(list):
        handler = staticmethod(lambda request: httpx.Response(200, text="<nav>Menü vom Portal</nav>",
                                                              headers={"X-Portal-Kit": "kit-abc"}))

    clients = Created()
    real = httpx.AsyncClient

    def factory(**kwargs):
        client = real(transport=httpx.MockTransport(lambda request: clients.handler(request)), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(layout_module.httpx, "AsyncClient", factory)
    return clients


def test_nav_uses_the_same_client_for_every_page_and_it_is_closed_on_shutdown(created):
    """AK4: `_fetch_nav()` zweimal gibt denselben Client; beim Herunterfahren ist er geschlossen."""
    portal = make_portal()
    app = make_app(portal)
    headers = {"X-Portal-Assertion": make_token()}
    with TestClient(app) as client:
        assert client.get("/", headers=headers).status_code == 200
        assert client.get("/", headers=headers).status_code == 200
        assert len(created) == 1 and not created[0].is_closed
    assert len(created) == 1 and created[0].is_closed


def test_fetch_nav_called_twice_returns_menu_from_one_client(created):
    portal = make_portal()

    async def run():
        current_assertion.set(make_token())
        return [await portal._layout._fetch_nav(), await portal._layout._fetch_nav()]

    assert asyncio.run(run()) == ["<nav>Menü vom Portal</nav>"] * 2
    assert len(created) == 1


@pytest.mark.parametrize("failure", ["timeout", "error"])
def test_nav_failures_use_the_fallback_menu_and_never_add_a_client(created, failure):
    """AK2: Portal antwortet nicht (Zeitüberschreitung nach 2 s) oder mit Fehler: Ersatz-Menü, 600 Aufrufe, ein Client."""
    seen_timeouts = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(request.extensions["timeout"]["read"])
        if failure == "timeout":
            raise httpx.ReadTimeout("zu langsam", request=request)
        return httpx.Response(500)

    created.handler = staticmethod(handler)
    portal = make_portal()

    async def run():
        current_assertion.set(make_token())
        return [await portal._layout._fetch_nav() for _ in range(600)]

    assert asyncio.run(run()) == [None] * 600
    assert len(created) == 1
    assert seen_timeouts == [2] * 600  # die Zeitgrenze gilt je Aufruf, nicht am Client


def test_page_shows_the_fallback_menu_when_the_portal_is_down(created):
    created.handler = staticmethod(lambda request: httpx.Response(503))
    with TestClient(make_app(make_portal())) as client:
        response = client.get("/", headers={"X-Portal-Assertion": make_token()})
    assert response.status_code == 200 and "Menü vom Portal" not in response.text and "<nav" in response.text


def test_jwks_refetch_uses_the_shared_client(created):
    from cryptography.hazmat.primitives.asymmetric import rsa
    import jwt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True) | {"kid": "k1"}
    created.handler = staticmethod(lambda request: httpx.Response(200, json={"keys": [jwk]}))
    http = SharedHttp()
    cache = JwksCache("http://portal.test/.well-known/jwks.json", http=http)

    async def run():
        await cache.get("k1", now=1_000.0)
        cache._fetched_at = 0.0  # abgelaufen: noch ein Abruf
        await cache.get("k1", now=2_000.0)

    asyncio.run(run())
    assert len(created) == 1


def test_adapter_calls_share_one_client_and_keep_their_own_time_limits(created):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.extensions["timeout"]))
        if request.method == "GET" and request.url.path == "/v1/noten/me/grades":
            return httpx.Response(200, json={"items": []})
        if request.method == "GET":
            return httpx.Response(200, content=b"abc")
        return httpx.Response(204)

    created.handler = staticmethod(handler)
    http = SharedHttp()
    transport = HttpTransport("http://adapter.test", http)

    async def run():
        current_assertion.set(make_token())
        await transport.get("/v1/noten/me/grades", None)
        await transport.send("DELETE", "/bwsync/x")
        await transport.put_bytes("/bwsync/files/a", b"1")
        assert await transport.get_bytes("/bwsync/files/a", max_bytes=10) == b"abc"
        stream = await transport.open_stream("/bwsync/zip")
        assert [chunk async for chunk in stream] == [b"abc"]
        await stream.aclose()  # mehrfaches Schließen schadet nicht
        await transport.get("/v1/noten/me/grades", None)

    asyncio.run(run())
    assert len(created) == 1 and not created[0].is_closed  # der Strom schließt nur seine Antwort, nicht den Client
    timeouts = {(m, p): t for m, p, t in seen}
    assert timeouts[("GET", "/v1/noten/me/grades")]["read"] == 8
    # Werte aus HKA-172 (Adapter < SDK < Gateway), Grenzen prüft test_wartezeiten.py
    assert timeouts[("DELETE", "/bwsync/x")]["read"] == FILE_TIMEOUT_SECONDS
    assert timeouts[("PUT", "/bwsync/files/a")]["read"] == FILE_TIMEOUT_SECONDS
    assert timeouts[("GET", "/bwsync/zip")]["read"] == FILE_TIMEOUT_SECONDS
    assert timeouts[("GET", "/bwsync/zip")]["connect"] == CONNECT_TIMEOUT_SECONDS


def test_adapter_failures_do_not_open_more_clients(created):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("abgelehnt", request=request)

    created.handler = staticmethod(handler)
    transport = HttpTransport("http://adapter.test", SharedHttp())

    async def run():
        current_assertion.set(make_token())
        for _ in range(50):
            with pytest.raises(AdapterError) as caught:
                await transport.get("/v1/noten/me/grades", None)
            assert caught.value.status == 503
            with pytest.raises(AdapterError):
                await transport.open_stream("/bwsync/zip")

    asyncio.run(run())
    assert len(created) == 1


def test_shutdown_also_runs_when_the_app_has_its_own_lifespan(created):
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("start")
        yield
        events.append("ende")

    portal = make_portal()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    portal.install(app)
    used = []

    @app.get("/client")
    async def client_route() -> dict:
        used.append(portal.http.client())
        return {}

    with TestClient(app, headers={"X-Portal-Assertion": make_token()}) as client:
        assert client.get("/client").status_code == 200
        assert events == ["start"] and not used[0].is_closed
    assert events == ["start", "ende"] and used[0].is_closed  # eigenes lifespan läuft weiter, der Client ist zu


def test_portal_aclose_closes_the_portal_client_and_the_adapter_client(created):
    """Menü/JWKS und Adapter haben je einen Client; `Portal.aclose()` schließt beide."""
    from dataclasses import replace

    base = make_portal()
    portal = type(base)(replace(base.config, adapters_url="http://adapter.test"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": []})

    created.handler = staticmethod(handler)

    async def run():
        current_assertion.set(make_token())
        await portal._layout._fetch_nav()
        await portal.adapters._transport.get("/v1/noten/me/grades", None)
        assert len(created) == 2 and not any(c.is_closed for c in created)
        await portal.aclose()
        await portal.aclose()  # mehrfaches Schließen schadet nicht

    asyncio.run(run())
    assert all(c.is_closed for c in created)


def test_shared_http_creates_a_new_client_for_a_new_event_loop_and_after_close():
    made = []
    http = SharedHttp(lambda: made.append(httpx.AsyncClient()) or made[-1])

    async def two_calls():
        assert http.client() is http.client()
        return http.client()

    first = asyncio.run(two_calls())
    second = asyncio.run(two_calls())  # andere Ereignisschleife (so laufen Tests mit asyncio.run): neuer Client
    assert first is not second and len(made) == 2

    async def closing():
        client = http.client()
        await http.aclose()
        await http.aclose()  # mehrfaches Schließen schadet nicht
        assert client.is_closed
        assert http.client() is not client  # nach dem Schließen legt der nächste Aufruf einen neuen an
        await http.aclose()

    asyncio.run(closing())


def test_shared_http_needs_a_running_loop():
    with pytest.raises(RuntimeError):
        SharedHttp().client()
