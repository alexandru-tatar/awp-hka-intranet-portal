"""Änderungsprotokoll /_portal/admin/protokoll (HKA-141): wer hat wann eine App, Rolle oder Freigabe geändert.

AK1: Zeit, Person, Objekt, alter und neuer Wert stehen im Protokoll.
AK2: Einträge lassen sich über die Oberfläche (und in der Datenbank) nicht ändern.
AK3: Ohne platform-admin gibt es „Kein Zugriff“ (403).
"""

import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import login
from portal.app import create_app
from portal.core.i18n import current_language
from portal.registry import AuditLog
from portal.service import AuditService
from test_admin import BASE, csrf_of, make_client

LOG = f"{BASE}/protokoll"


@pytest.fixture
def admin(env) -> TestClient:
    return login(make_client(env), "admin")


def entries(client: TestClient):
    """Einträge direkt aus dem Protokoll der Anwendung, neueste zuerst."""
    return client.app.state.portal.audit.entries()


def rows(client: TestClient) -> list[str]:
    """Zeilen der Tabelle auf der Protokollseite (HTML je Zeile)."""
    page = client.get(LOG)
    assert page.status_code == 200
    body = page.text.split("<tbody>", 1)[1].split("</tbody>", 1)[0] if "<tbody>" in page.text else ""
    return [row for row in body.split("<tr>")[1:]]


# ── AK1: Zeit, Person, Objekt, alter und neuer Wert ──────────────────────────────────────────────────────────

def test_ak1_role_change_shows_time_person_object_old_and_new(admin):
    before = datetime.now(timezone.utc).replace(microsecond=0)
    r = admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["student", "employee"]})
    assert r.status_code == 303

    [entry] = entries(admin)
    assert (entry.actor_sub, entry.actor_name, entry.action, entry.object) == ("dev:admin", "Admin", "app_roles", "noten")
    assert entry.old_value == ("student",) and entry.new_value == ("employee", "student")
    assert before.timestamp() <= entry.at <= datetime.now(timezone.utc).timestamp()

    [row] = rows(admin)
    assert '<time datetime="' in row and datetime.fromtimestamp(entry.at, timezone.utc).isoformat() in row
    assert "Admin" in row and "dev:admin" in row                      # Person
    assert "Rollen der Anwendung geändert" in row                      # Art der Änderung
    assert "Meine Noten" in row or "noten" in row                      # Objekt
    cells = row.split("<td>")
    assert cells[-2].strip().startswith("student")                     # vorher
    assert cells[-1].strip().startswith("employee, student")           # nachher


def test_unchanged_roles_are_not_logged(admin):
    admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["student"]})
    assert entries(admin) == []


def test_failed_change_is_not_logged(admin):
    assert admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["gott"]}).status_code == 422
    assert admin.post(f"{BASE}/apps/noten/roles", data={"csrf": "falsch", "roles": ["employee"]}).status_code == 400
    assert admin.post(f"{BASE}/person", data={"csrf": csrf_of(admin), "sub": "x", "roles": ["gott"]}).status_code == 422
    assert entries(admin) == []


def test_remove_app_is_logged_with_its_old_roles(admin):
    admin.post(f"{BASE}/apps/noten/remove", data={"csrf": csrf_of(admin)})
    [entry] = entries(admin)
    assert (entry.action, entry.object, entry.object_label) == ("app_remove", "noten", "Meine Noten")
    assert entry.old_value == ("student",) and entry.new_value is None
    assert "Anwendung entfernt" in rows(admin)[0]


def test_grants_set_change_and_delete_are_logged(admin):
    token = csrf_of(admin)
    admin.post(f"{BASE}/person", data={"csrf": token, "sub": "neu-2", "roles": ["employee"]})       # neu
    admin.post(f"{BASE}/person", data={"csrf": token, "sub": "abc-1", "roles": ["employee"]})      # geändert
    admin.post(f"{BASE}/person", data={"csrf": token, "sub": "abc-1"})                             # ohne Rollen: gelöscht
    admin.post(f"{BASE}/person", data={"csrf": token, "sub": "neu-2"})                             # ohne Rollen: gelöscht
    admin.post(f"{BASE}/person", data={"csrf": token, "sub": "nie-da"})                            # nichts passiert
    got = [(e.action, e.object, e.old_value, e.new_value) for e in reversed(entries(admin))]
    assert got == [
        ("grant_set", "neu-2", None, ("employee",)),
        ("grant_set", "abc-1", ("pilot-tester",), ("employee",)),
        ("grant_delete", "abc-1", ("employee",), None),
        ("grant_delete", "neu-2", ("employee",), None),
    ]
    first = rows(admin)[-1]
    assert "Zusätzliche Rollen gesetzt" in first and "neu-2" in first and "–" in first


def test_maintainer_add_and_remove_are_logged_once(client):
    login(client, "alexandru").get("/")            # Besuch: Name ist bekannt
    client.cookies.clear()
    login(client, "admin")
    token = csrf_of(client)
    client.post(f"{BASE}/person", data={"csrf": token, "sub": "dev:alexandru", "rights": "docs"})
    client.post(f"{BASE}/person", data={"csrf": token, "sub": "dev:alexandru", "rights": "docs"})      # schon freigegeben
    client.post(f"{BASE}/person", data={"csrf": token, "sub": "dev:alexandru"})
    got = [(e.action, e.object, e.object_label, e.old_value, e.new_value) for e in reversed(entries(client))]
    assert got == [
        ("maintainer_add", "dev:alexandru", "Alexandru Tatar", None, ("maintainer",)),
        ("maintainer_remove", "dev:alexandru", "Alexandru Tatar", ("maintainer",), None),
    ]
    text = client.get(LOG).text
    assert "Als Maintainer freigegeben" in text and "Freigabe als Maintainer entfernt" in text


def test_log_survives_restart_and_lists_newest_first(env):
    client = login(make_client(env), "admin")
    client.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(client), "roles": ["employee"]})
    client.post(f"{BASE}/apps/stundenplan/remove", data={"csrf": csrf_of(client)})
    client.app.state.portal.audit.close()
    restarted = login(TestClient(create_app(env / "gateway.dev.yml"), follow_redirects=False), "admin")
    assert [e.action for e in entries(restarted)] == ["app_remove", "app_roles"]
    shown = rows(restarted)
    assert "stundenplan" in shown[0] and "noten" in shown[1]


# ── AK2: Einträge lassen sich nicht ändern ───────────────────────────────────────────────────────────────────

def test_ak2_page_offers_no_way_to_change_entries(admin):
    admin.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(admin), "roles": ["employee"]})
    page = admin.get(LOG).text
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    assert "<form" not in main and "<button" not in main and "<input" not in main
    token = csrf_of(admin)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(admin, method)(LOG).status_code == 405, method
        assert admin.request(method.upper(), f"{LOG}/1", data={"csrf": token}).status_code in (404, 405), method
    assert len(entries(admin)) == 1


def test_ak2_database_refuses_update_and_delete(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    log.record(actor_sub="dev:admin", actor_name="Admin", action="app_roles", object="noten", old=["student"],
               new=["employee"])
    raw = sqlite3.connect(tmp_path / "audit.db")
    with pytest.raises(sqlite3.DatabaseError, match="cannot be changed"):
        raw.execute("UPDATE change SET new_value = '[]'")
    with pytest.raises(sqlite3.DatabaseError, match="cannot be deleted"):
        raw.execute("DELETE FROM change")
    raw.close()
    assert [e.new_value for e in log.entries()] == [("employee",)]
    assert not any(hasattr(log, name) for name in ("update", "delete", "remove", "prune"))


# ── AK3: ohne platform-admin kein Zugriff ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("user", ["alexandru", "neumann", "entwickler", "gast"])
def test_ak3_without_platform_admin_no_access(env, user):
    client = make_client(env)
    assert client.get(LOG).status_code == 302                          # nicht angemeldet: Anmeldung
    login(client, user)
    r = client.get(LOG)
    assert r.status_code == 403 and "Dafür fehlt Ihnen die Berechtigung" in r.text
    assert LOG not in client.get("/").text                             # kein Menüeintrag


def test_menu_entry_only_for_platform_admin(admin):
    home = admin.get("/").text
    assert f'href="{LOG}"' in home and "Änderungsprotokoll" in home
    page = admin.get(LOG).text
    assert f'<a href="{LOG}" aria-current="page"' in page
    assert '<a href="/_portal/admin" aria-current="page"' not in page   # Verwaltung ist hier nicht die aktuelle Seite
    assert f'href="{LOG}"' in admin.get(BASE).text                      # Link auf der Verwaltungsseite


# ── Einrichtung, Seiten, Fehler ──────────────────────────────────────────────────────────────────────────────

def test_without_audit_db_page_says_so_and_changes_still_work(env):
    client = login(make_client(env, audit=False), "admin")
    assert client.app.state.portal.audit is None
    assert client.post(f"{BASE}/apps/noten/roles", data={"csrf": csrf_of(client), "roles": ["employee"]}).status_code == 303
    r = client.get(LOG)
    assert r.status_code == 200 and "nicht eingerichtet" in r.text


def test_empty_log_and_english_texts(admin):
    assert "Es gibt noch keine Änderungen." in admin.get(LOG).text
    admin.post(f"{BASE}/person", data={"csrf": csrf_of(admin), "sub": "x", "roles": ["student"]})
    assert admin.get(f"/sprache/en?next={LOG}").status_code in (302, 303)
    text = admin.get(LOG).text
    assert "Change log" in text and "Extra roles set" in text and "Changed by" in text
    assert "Änderungsprotokoll" not in text


def test_unopenable_audit_db_does_not_stop_the_portal(env):
    (env / "audit.db").mkdir()                                         # ein Ordner statt einer Datei
    client = login(make_client(env), "admin")
    assert client.app.state.portal.audit is None
    assert "nicht eingerichtet" in client.get(LOG).text


def test_write_error_does_not_raise(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    log.close()
    log.record(actor_sub="s", actor_name="N", action="grant_set", object="x", old=None, new=["student"])  # kein Fehler
    assert log.entries() == []


def test_unknown_action_is_a_programming_error(tmp_path):
    with pytest.raises(ValueError):
        AuditLog(tmp_path / "audit.db").record(actor_sub="s", actor_name="N", action="foo", object="x", old=None,
                                               new=None)


def test_paging_with_older_entries(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    for n in range(5):
        log.record(actor_sub="s", actor_name="N", action="grant_set", object=f"p{n}", old=None, new=["student"])
    service = AuditService(log, page_size=2)
    first = service.find_page()
    assert [e.object for e in first.entries] == ["p4", "p3"] and first.older is not None
    second = service.find_page(first.older)
    assert [e.object for e in second.entries] == ["p2", "p1"]
    last = service.find_page(second.older)
    assert [e.object for e in last.entries] == ["p0"] and last.older is None
    assert AuditService(None).find_page().enabled is False


def test_paging_links_on_the_page(env):
    client = login(make_client(env), "admin")
    client.app.state.portal.audit_service._page_size = 1
    token = csrf_of(client)
    client.post(f"{BASE}/person", data={"csrf": token, "sub": "a", "roles": ["student"]})
    client.post(f"{BASE}/person", data={"csrf": token, "sub": "b", "roles": ["student"]})
    page = client.get(LOG).text
    older = f"{LOG}?vor={entries(client)[0].id}"
    assert f'href="{older}"' in page and "Ältere Einträge" in page
    assert "<td>\n          <span class=\"muted small\">Person:</span>\n          b" in page
    second = client.get(older).text
    assert "<td>\n          <span class=\"muted small\">Person:</span>\n          a" in second
    assert "Zu den neuesten Einträgen" in second and "Ältere Einträge" not in second


def test_time_is_shown_in_german_time(tmp_path):
    log = AuditLog(tmp_path / "audit.db", clock=lambda: datetime(2026, 12, 5, 12, 0, 5, tzinfo=timezone.utc).timestamp())
    log.record(actor_sub="s", actor_name="N", action="grant_set", object="x", old=None, new=["student"])
    token = current_language.set("de")
    try:
        [entry] = AuditService(log).find_page().entries
    finally:
        current_language.reset(token)
    assert entry.when == "05.12.2026, 13:00:05" and entry.iso == "2026-12-05T12:00:05+00:00"


def test_config_resolves_audit_db_relative_to_the_file(env):
    from portal.core.config import load_config
    cfg = load_config(env / "gateway.dev.yml")
    assert cfg.registry.audit_db == (env / "audit.db").resolve()
