"""P16: Das Design-Kit kommt im Gateway-Modus auch ohne Assertion (App-Hosts holen es ohne Sitzung).

Nur GET und HEAD unter ``/_portal/static/``; alles andere verlangt weiter eine gültige Assertion. Kein ``Set-Cookie``.
"""
from test_gateway_identity import integrated  # noqa: F401  (Fixture)


def test_kit_ohne_assertion(integrated):  # noqa: F811
    client, _app, _token, _calls = integrated
    for methode in ("GET", "HEAD"):
        response = client.request(methode, "/_portal/static/icons.svg")
        assert response.status_code == 200
        assert "set-cookie" not in response.headers


def test_kit_ohne_assertion_nur_lesen(integrated):  # noqa: F811
    client, _app, _token, _calls = integrated
    for methode in ("POST", "PUT", "DELETE"):
        assert client.request(methode, "/_portal/static/icons.svg").status_code == 401


def test_unbekannte_datei_404_ohne_seite(integrated):  # noqa: F811
    client, _app, _token, _calls = integrated
    response = client.get("/_portal/static/gibt-es-nicht.css")
    assert response.status_code == 404 and response.content == b""


def test_rest_bleibt_geschuetzt(integrated):  # noqa: F811
    client, _app, _token, _calls = integrated
    for pfad in ("/", "/_portal/nav", "/_portal/staticx", "/_portal/error/403"):
        assert client.get(pfad).status_code == 401
