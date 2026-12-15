"""Verwaltungsseite /_portal/admin: Apps ansehen, entfernen, Rollen der Apps und Grants ändern (nur platform-admin)."""

import re
from datetime import datetime, timezone

import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import login
from portal.app import create_app

BASE = "/_portal/admin"


def csrf_of(client: TestClient) -> str:
    """CSRF-Token der Session aus der Verwaltungsseite lesen."""
    return re.search(r'name="csrf" value="([^"]+)"', client.get(BASE).text).group(1)


def make_client(env, *, write: bool = True, grants: bool = True, owners: bool = True, audit: bool = True) -> TestClient:
    """Test-Client mit Verwaltungsseite; die Konfiguration der Kopie von ``dev/`` wird angepasst.

    Mit ``audit`` (und ``owners``) schreibt die Seite das Änderungsprotokoll nach ``audit.db`` (HKA-141).
    """
    cfg = env / "gateway.dev.yml"
    text = cfg.read_text(encoding="utf-8").split("\nregistry:")[0].rstrip("\n") + "\n"
    text = re.sub(r"(?m)^grants_file:.*\n", "", text)
    if grants:
        (env / "grants.yml").write_text("grants:\n  - sub: abc-1\n    roles: [pilot-tester]\n", encoding="utf-8")
        text += "grants_file: grants.yml\n"
    if owners:
        text += f"registry:\n  owners_file: owners.json\n  admin_write: {'true' if write else 'false'}\n  extra_roles: true\n"
        if audit:
            text += "  audit_db: audit.db\n"
    cfg.write_text(text, encoding="utf-8")
    return TestClient(create_app(cfg), follow_redirects=False)


@pytest.fixture
def admin(env) -> TestClient:
    return login(make_client(env), "admin")


def test_page_only_for_platform_admin(env):
    client = make_client(env)
    assert client.get(BASE).status_code == 302          # nicht angemeldet: Login
    login(client, "alexandru")
    assert client.get(BASE).status_code == 403
    assert client.post(f"{BASE}/apps/noten/remove", data={"csrf": "x"}).status_code == 403


def test_header_link_only_for_platform_admin(env):
    client = make_client(env)
    assert BASE not in login(client, "alexandru").get("/").text
    client.cookies.clear()
    assert BASE in login(client, "admin").get("/").text


def test_page_lists_all_apps_with_status_and_roles(admin):
    r = admin.get(BASE)
    assert r.status_code == 200
    for slug in ("noten", "stundenplan", "nachricht", "antraege", "raumbuchung", "abschlussarbeiten"):
        assert f'href="/_portal/admin/apps/{slug}"' in r.text
    assert "gestört" in r.text and "wird geprüft" in r.text and "in Betrieb" in r.text
    assert "von Hand eingerichtet" in r.text            # noch keine Besitzerdatei


def test_remove_app_needs_csrf_and_removes_from_menu(env, admin):
    before = len(list((env / "manifests").glob("*.json")))
    assert admin.post(f"{BASE}/apps/noten/remove", data={"csrf": "falsch"}).status_code == 400
    assert len(list((env / "manifests").glob("*.json"))) == before
    r = admin.post(f"{BASE}/apps/noten/remove", data={"csrf": csrf_of(admin)})
    assert r.status_code == 303 and r.headers["location"] == f"{BASE}?notice=app_removed"
    assert not (env / "manifests" / "noten.json").exists()
    assert "stillgelegt" in admin.get(BASE).text
    assert "Die Anwendung wurde entfernt" in admin.get(r.headers["location"]).text
    assert "/apps/noten/" not in admin.get("/").text
    # Doppelt entfernen und Unbekanntes: 404, nichts ändert sich
    assert admin.post(f"{BASE}/apps/noten/remove", data={"csrf": csrf_of(admin)}).status_code == 404
    assert admin.post(f"{BASE}/apps/gibtsnicht/remove", data={"csrf": csrf_of(admin)}).status_code == 404


def test_set_app_roles_rewrites_manifest_and_menu(env, admin):
    r = admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["student", "pilot-tester"]})
    assert r.status_code == 303 and r.headers["location"] == f"{BASE}/apps/noten?notice=app_roles"
    import json
    manifest = json.loads((env / "manifests" / "noten.json").read_text(encoding="utf-8"))
    assert manifest["roles"] == ["pilot-tester", "student"] and manifest["slug"] == "noten"
    assert manifest["menu"] == {"label": "Meine Noten", "label_en": "My grades", "icon": "grades"}      # alles andere bleibt
    client = login(TestClient(admin.app, follow_redirects=False), "neumann")    # Rolle professor
    assert "/apps/noten/" not in client.get("/").text


def test_set_app_roles_rejects_empty_and_unknown(admin, env):
    before = (env / "manifests" / "noten.json").read_bytes()
    r = admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin)})
    assert r.status_code == 422 and "mindestens eine Rolle" in r.text
    r = admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["gott"]})
    assert r.status_code == 422 and "gibt es nicht" in r.text
    assert admin.post(f"{BASE}/apps/gibtsnicht/roles", data={"csrf": csrf_of(admin), "roles": ["student"]}).status_code == 404
    assert admin.post(f"{BASE}/apps/noten/roles", data={"csrf": "falsch", "roles": ["student"]}).status_code == 400
    assert (env / "manifests" / "noten.json").read_bytes() == before


def test_read_only_page_shows_notice_and_refuses_changes(env):
    client = login(make_client(env, write=False), "admin")
    r = client.get(BASE)
    assert r.status_code == 200 and "nur lesend" in r.text
    detail = client.get(f"{BASE}/apps/noten").text
    assert "nur lesend" in detail and "/remove" not in detail and "Speichern" not in detail
    assert re.search(r'value="student"[^>]* checked disabled', detail)
    token = csrf_of(client)
    assert client.post(f"{BASE}/apps/noten/remove", data={"csrf": token}).status_code == 403
    assert client.post(f"{BASE}/apps/noten/roles", data={"csrf": token, "roles": ["student"]}).status_code == 403
    assert (env / "manifests" / "noten.json").exists()


def test_without_registry_section_page_still_renders_read_only(env):
    client = login(make_client(env, owners=False, grants=False), "admin")
    r = client.get(BASE)
    assert r.status_code == 200 and "nur lesend" in r.text


def test_admin_config_needs_owners_file(env):
    cfg = env / "gateway.dev.yml"
    cfg.write_text(cfg.read_text(encoding="utf-8").split("\nregistry:")[0] + "\nregistry:\n  admin_write: true\n",
                   encoding="utf-8")
    from portal.core.config import ConfigError, load_config
    with pytest.raises(ConfigError, match="admin_write needs owners_file"):
        load_config(cfg)


def test_removed_name_stays_bound_and_retired_is_listed(env, admin):
    admin.post(f"{BASE}/apps/noten/remove", data={"csrf": csrf_of(admin)})
    import json
    retired = json.loads((env / "retired.json").read_text(encoding="utf-8"))
    assert "noten" in retired and datetime.fromisoformat(retired["noten"]).tzinfo is timezone.utc


def test_missing_grants_file_is_allowed_with_admin_write_and_created_on_first_change(env):
    client = make_client(env, grants=False)
    cfg = env / "gateway.dev.yml"
    cfg.write_text("grants_file: neu/grants.yml\n" + cfg.read_text(encoding="utf-8"), encoding="utf-8")
    (env / "neu").mkdir()
    client = login(TestClient(create_app(cfg), follow_redirects=False), "admin")
    assert client.get(BASE).status_code == 200
    token = csrf_of(client)
    assert client.post(f"{BASE}/person", data={"csrf": token, "sub": "x", "roles": ["student"]}).status_code == 303
    assert yaml.safe_load((env / "neu" / "grants.yml").read_text(encoding="utf-8"))["grants"] == [
        {"sub": "x", "roles": ["student"]}]


def test_set_app_roles_on_old_manifest_without_english_fields(env, admin):
    """HKA-101: Apps, die vor den englischen Pflichtfeldern registriert wurden, bleiben in den Rollen änderbar."""
    import json
    path = env / "manifests" / "noten.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.pop("name_en", None)
    manifest["menu"].pop("label_en", None)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    client = login(make_client(env), "admin")
    r = client.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(client), "roles": ["student"]})
    assert r.status_code == 303 and r.headers["location"] == f"{BASE}/apps/noten?notice=app_roles"
    assert json.loads(path.read_text(encoding="utf-8"))["roles"] == ["student"]


def test_switcher_after_post_goes_home(admin):
    """Nach einem POST zeigt der Umschalter auf die Startseite, nicht auf die POST-Adresse."""
    r = admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin)})
    assert r.status_code == 422 and 'href="/sprache/en?next=/"' in r.text


def checked_roles(html: str) -> set[str]:
    """Eingeschaltete Rollen der Seite einer App."""
    return set(re.findall(r'name="roles" value="([^"]+)" checked', html))


def test_app_page_shows_roles_as_switches_with_plain_names(admin):
    r = admin.get(f"{BASE}/apps/noten")
    assert r.status_code == 200 and "<h1" in r.text and 'action="/_portal/admin/apps/noten/remove"' in r.text
    assert checked_roles(r.text) == {"student"}
    assert r.text.count('name="roles"') == 8 and "Studierende" in r.text and "Plattform-Admins" in r.text
    admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["employee", "lecturer"]})
    page = admin.get(f"{BASE}/apps/noten?notice=app_roles").text
    assert checked_roles(page) == {"employee", "lecturer"} and "wurden gespeichert" in page


def test_app_page_is_only_for_platform_admin_and_known_apps(env, admin):
    assert admin.get(f"{BASE}/apps/gibtsnicht").status_code == 404
    client = login(make_client(env), "alexandru")
    assert client.get(f"{BASE}/apps/noten").status_code == 403


def test_app_page_keeps_the_selection_after_an_error(admin):
    r = admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin)})
    assert r.status_code == 422 and checked_roles(r.text) == set() and 'action="/_portal/admin/apps/noten/roles"' in r.text


def test_retired_app_has_a_page_without_actions(admin):
    admin.post(f"{BASE}/apps/noten/remove", data={"csrf": csrf_of(admin)})
    r = admin.get(f"{BASE}/apps/noten")
    assert r.status_code == 200 and "stillgelegt" in r.text
    assert "/apps/noten/remove" not in r.text and 'name="roles"' not in r.text


def test_overview_filters_and_searches(admin):
    def found(query: str) -> set[str]:
        return set(re.findall(r'class="app-card" href="/_portal/admin/apps/([^"]+)"', admin.get(BASE + query).text))
    everything = found("")
    assert found("?q=NOTEN") == {"noten"} and found("?q=gibtsnicht") == set()
    assert "Keine Anwendung passt" in admin.get(f"{BASE}?q=gibtsnicht").text
    healthy, attention = found("?filter=healthy"), found("?filter=attention")
    assert healthy and attention and not healthy & attention and healthy | attention == everything
    assert found("?filter=quatsch") == everything and found("?filter=retired") == set()
    admin.post(f"{BASE}/apps/noten/remove", data={"csrf": csrf_of(admin)})
    assert found("?filter=retired") == {"noten"}
    assert "<script>x" not in admin.get(f"{BASE}?q=<script>x").text
