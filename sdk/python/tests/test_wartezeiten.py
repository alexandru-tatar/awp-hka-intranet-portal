"""Wartezeiten des SDK auf den Adapter (HKA-172): lesen 8 s, Dateien 28 s, auch der ZIP-Download (open_stream).

Regel: Adapter (lesen 6 s, Dateien 25 s) < SDK < Gateway (30 s). JavaScript hat dieselben Werte
(sdk/javascript/tests/wartezeiten.test.js prüft den Vergleich). Der HTTP-Client ist geteilt (HKA-162); jeder Aufruf
gibt seine Zeitgrenze selbst mit, deshalb wird sie hier an der Anfrage gelesen.
"""
import asyncio

import httpx
import pytest

from conftest import make_token
from platform_sdk.adapters import transport as transport_module
from platform_sdk.adapters.transport import HttpTransport
from platform_sdk.context import current_assertion
from platform_sdk.httpclient import SharedHttp


def test_values():
    assert transport_module.READ_TIMEOUT_SECONDS == 8.0
    assert transport_module.FILE_TIMEOUT_SECONDS == 28.0
    assert 6.0 < transport_module.READ_TIMEOUT_SECONDS and 25.0 < transport_module.FILE_TIMEOUT_SECONDS < 30.0


def ok(request):
    if request.method == "GET" and request.url.path.endswith("/liste"):
        return httpx.Response(200, json={})
    if request.method == "GET":
        return httpx.Response(200, content=b"x")
    return httpx.Response(204)


@pytest.mark.parametrize("call, read, connect", [
    (lambda t: t.get("/liste", None), 8.0, 8.0),
    (lambda t: t.send("POST", "/aktion", {}), 28.0, 28.0),
    (lambda t: t.put_bytes("/datei", b"x"), 28.0, 28.0),
    (lambda t: t.get_bytes("/datei", max_bytes=10), 28.0, 28.0),
    (lambda t: t.open_stream("/ordner.zip"), 28.0, 5.0),   # ZIP: 28 s statt bisher 60 s
], ids=["get", "send", "put_bytes", "get_bytes", "open_stream"])
def test_each_call_uses_its_wait(call, read, connect):
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return ok(request)

    http = SharedHttp(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False))

    async def run():
        current_assertion.set(make_token())
        result = await call(HttpTransport("http://adapter.test", http))
        if hasattr(result, "aclose"):
            await result.aclose()
        await http.aclose()

    asyncio.run(run())
    [timeout] = seen
    assert timeout["read"] == read and timeout["connect"] == connect
