"""Compose-Datei des Portal-Backends (extras/compose/backend/compose.yml): Healthcheck (HKA-161), ohne Docker."""

import http.server
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[1] / "extras/compose/backend/compose.yml"


@pytest.fixture(scope="module")
def backend() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["backend"]


def test_backend_has_a_healthcheck_on_readyz_inside_the_container(backend):
    check = backend["healthcheck"]
    assert check["test"][0] == "CMD" and check["test"][1:3] == ["python", "-c"]
    assert "http://127.0.0.1:8000/readyz" in check["test"][3]
    assert "curl" not in " ".join(check["test"])  # das Image hat kein curl
    # Anlaufzeit rund 5 s (HKA-143): erste Prüfung nach interval, "unhealthy" erst nach mehreren Fehlschlägen
    assert check["interval"] == "3s" and check["retries"] >= 5


def test_healthcheck_needs_no_port_and_no_secret(backend):
    assert "ports" not in backend and "expose" not in backend  # AK4: kein Port nach außen
    check = " ".join(backend["healthcheck"]["test"])
    assert "registry_service_token" not in check and "Authorization" not in check and "X-Portal-Assertion" not in check


class _Server(http.server.BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        self.send_response(self.status if self.path == "/readyz" else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def _run_check(backend: dict, port: int) -> int:
    code = backend["healthcheck"]["test"][3].replace("127.0.0.1:8000", f"127.0.0.1:{port}")
    return subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=20).returncode


def test_check_command_exits_0_only_when_readyz_answers_200(backend):
    server = http.server.HTTPServer(("127.0.0.1", 0), _Server)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _Server.status = 200
        assert _run_check(backend, port) == 0
        _Server.status = 503  # AK2: noch nicht bereit
        assert _run_check(backend, port) != 0
    finally:
        server.shutdown()
    assert _run_check(backend, port) != 0  # nichts lauscht (Container gerade gestartet)
