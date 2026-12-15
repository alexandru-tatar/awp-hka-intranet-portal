"""Personenverwaltung /_portal/admin/personen: Liste, Rechte „Apps anlegen“ und „Doku bearbeiten“, weitere Rollen."""

import re

import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import login
from fakes.fake_gitlab import FakeGitLab
from portal.app import create_app
from portal.service.people_service import PAGE_SIZE
from test_admin import make_client as admin_client
from test_app_creation import PAGE as NEW_APP
from test_app_creation import Setup

LIST = "/_portal/admin/personen"
PERSON = "/_portal/admin/person"
SUB = "dev:alexandru"


def make_client(env, **options) -> TestClient:
    """Verwaltungsseite wie in ``test_admin``, dazu ein Docs-Speicher: Er merkt sich, wer schon da war."""
    admin_client(env, **options)
    cfg = env / "gateway.dev.yml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "docs:\n  dir: docs\n", encoding="utf-8")
    return TestClient(create_app(cfg), follow_redirects=False)


def csrf_of(client: TestClient) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/").text).group(1)


def visit(client: TestClient, user: str) -> TestClient:
    """Als Testperson anmelden und die Startseite öffnen; danach kennt das Portal die Person."""
    client.cookies.clear()
    login(client, user).get("/")
    return client


def save(client: TestClient, sub: str = SUB, **data):
    return client.post(PERSON, data={"csrf": csrf_of(client), "sub": sub, **data})


def grants(env) -> list[dict]:
    return yaml.safe_load((env / "grants.yml").read_text(encoding="utf-8"))["grants"]


def shown(client: TestClient, query: str = "") -> list[str]:
    return re.findall(r'class="person-row__name">([^<]+)<', client.get(LIST + query).text)


def switches(html: str) -> dict[str, str]:
    """Schalter der Rechte: Wert und was danach im Markup steht (checked, disabled)."""
    return {key: rest.strip() for key, rest in re.findall(r'name="rights" value="(\w+)"([^>]*)>', html)}


@pytest.fixture
def admin(env) -> TestClient:
    client = make_client(env)
    for user in ("alexandru", "ersteller", "entwickler", "admin"):
        visit(client, user)
    return client


def test_people_pages_only_for_platform_admin(env):
    client = make_client(env)
    assert client.get(LIST).status_code == 302
    login(client, "ersteller")
    assert client.get(LIST).status_code == client.get(f"{PERSON}?sub=x").status_code == 403
    assert client.post(PERSON, data={"csrf": csrf_of(client), "sub": "dev:ersteller", "rights": "apps"}).status_code == 403
    assert LIST not in client.get("/").text
    assert LIST in visit(client, "admin").get("/").text


def test_list_shows_everyone_who_signed_in_plus_grants(admin):
    assert shown(admin) == ["abc-1", "Admin", "Alexandru Tatar", "Erika Ersteller", "Eva Entwicklerin"]
    page = admin.get(LIST).text
    assert "Max Beispiel" not in page and "<select" not in page      # war noch nie da; keine Auswahlliste mehr
    assert f'href="{PERSON}?sub=dev%3Aalexandru"' in page and "noch nie angemeldet" in page


def test_list_filters_and_searches(admin):
    assert shown(admin, "?filter=apps") == ["Admin", "Erika Ersteller"]
    assert shown(admin, "?filter=docs") == ["Eva Entwicklerin"]
    assert shown(admin, "?filter=extra") == ["abc-1"]
    assert shown(admin, "?q=TATAR") == ["Alexandru Tatar"] and shown(admin, "?q=dev:erst") == ["Erika Ersteller"]
    assert len(shown(admin, "?filter=quatsch")) == 5
    assert "Keine Person passt" in admin.get(f"{LIST}?q=gibtsnicht").text
    assert "<script>x" not in admin.get(f"{LIST}?q=<script>x").text


def test_list_has_pages(admin):
    store = admin.app.state.portal.doc_service.repo
    for number in range(PAGE_SIZE):
        store.touch_person(f"s-{number}", f"Student {number:03}", ("student",))
    assert len(shown(admin)) == PAGE_SIZE and "Seite 1 von 2" in admin.get(LIST).text
    assert len(shown(admin, "?seite=2")) == 5 and shown(admin, "?seite=99") == shown(admin, "?seite=2")


def test_person_page_marks_rights_from_the_login_as_fixed(admin):
    creator = switches(admin.get(f"{PERSON}?sub=dev:ersteller").text)
    assert creator == {"apps": "checked disabled", "docs": ""}
    assert switches(admin.get(f"{PERSON}?sub=dev:entwickler").text) == {"apps": "", "docs": "checked disabled"}
    assert "Kommt aus der Anmeldung" in admin.get(f"{PERSON}?sub=dev:ersteller").text


def test_creator_right_is_saved_and_taken_away(env, admin):
    r = save(admin, rights=["apps"], roles=["pilot-tester"])
    assert r.status_code == 303 and r.headers["location"] == f"{PERSON}?sub=dev%3Aalexandru&notice=person_saved"
    assert {"sub": SUB, "roles": ["app-creator", "pilot-tester"]} in grants(env)
    page = admin.get(r.headers["location"]).text
    assert switches(page) == {"apps": "checked", "docs": ""} and "Die Rechte der Person wurden gespeichert" in page
    assert 'value="pilot-tester" checked' in page and 'name="roles" value="app-creator"' not in page
    save(admin, roles=["pilot-tester"])
    assert {"sub": SUB, "roles": ["pilot-tester"]} in grants(env)                       # nur dieses Recht weg
    save(admin)
    assert [g["sub"] for g in grants(env)] == ["abc-1"]


def test_granted_person_may_create_apps_at_once_without_new_login(env):
    """Die Freigabe wirkt in der laufenden Sitzung, obwohl die Rolle nicht aus der Anmeldung kommt."""
    setup = Setup(env, FakeGitLab())
    person = login(setup.client, "alexandru")
    assert person.get(NEW_APP).status_code == 403 and NEW_APP not in person.get("/").text
    boss = login(TestClient(person.app, follow_redirects=False), "admin")
    assert save(boss, rights=["apps"]).status_code == 303
    assert person.get(NEW_APP).status_code == 200 and NEW_APP in person.get("/").text
    assert setup.post_api().status_code == 201
    save(boss)
    assert person.get(NEW_APP).status_code == 403 and NEW_APP not in person.get("/").text


def test_extra_role_platform_admin_unlocks_nothing_in_the_portal(env):
    setup = Setup(env, FakeGitLab())
    person = login(setup.client, "alexandru")
    boss = login(TestClient(person.app, follow_redirects=False), "admin")
    save(boss, roles=["platform-admin"])
    assert person.get(NEW_APP).status_code == 403 and person.get(LIST).status_code == 403


def test_both_rights_are_in_the_audit_log(admin):
    save(admin, rights=["apps", "docs"])
    save(admin, rights=["apps", "docs"])                                               # unverändert: kein Eintrag
    save(admin)
    entries = [(e.action, e.object, e.object_label) for e in admin.app.state.portal.audit.entries()]
    assert sorted(entries) == sorted((a, SUB, "Alexandru Tatar") for a in
                                     ("grant_set", "maintainer_add", "grant_delete", "maintainer_remove"))


def test_person_who_never_signed_in_can_be_prepared(env, admin):
    page = admin.get(f"{PERSON}?sub=neu-1").text
    assert "war noch nie im Portal" in page and switches(page) == {"apps": "", "docs": ""}
    assert save(admin, "neu-1", rights=["apps", "docs"]).status_code == 303
    assert "neu-1" in shown(admin, "?filter=apps") and "neu-1" in shown(admin, "?filter=docs")


def test_subject_with_special_characters_survives_the_redirect(admin):
    sub = "a&b=c/ü#1"
    assert switches(admin.get(save(admin, sub, rights=["docs"]).headers["location"]).text)["docs"] == "checked"


def test_invalid_input_changes_nothing(env, admin):
    before = (env / "grants.yml").read_bytes()
    assert admin.post(PERSON, data={"csrf": "falsch", "sub": SUB, "rights": "apps"}).status_code == 400
    assert save(admin, "  ", rights=["apps"]).status_code == 422 and admin.get(f"{PERSON}?sub=").status_code == 422
    assert save(admin, "x" * 201, rights=["apps"]).status_code == 422
    r = save(admin, rights=["docs"], roles=["gott"])
    assert r.status_code == 422 and "gibt es nicht" in r.text
    assert (env / "grants.yml").read_bytes() == before and SUB not in shown(admin, "?filter=docs")
    assert "Alexandru Tatar" not in shown(admin, "?filter=docs")


def test_read_only_grants_still_allow_the_docs_right(env):
    client = visit(make_client(env, write=False), "admin")
    assert switches(client.get(f"{PERSON}?sub=abc-1").text) == {"apps": "disabled", "docs": ""}
    assert save(client, "abc-1", rights=["docs"]).status_code == 303                   # Rollen bleiben unberührt
    assert grants(env) == [{"sub": "abc-1", "roles": ["pilot-tester"]}]
    assert save(client, "abc-1", rights=["apps"]).status_code == 403


def test_without_grants_file_only_the_docs_right_is_offered(env):
    client = visit(make_client(env, grants=False), "admin")
    page = client.get(f"{PERSON}?sub=dev:admin").text
    assert switches(page) == {"apps": "checked disabled", "docs": ""} and 'name="roles"' not in page
    assert "filter=extra" not in client.get(LIST).text


@pytest.mark.parametrize(("name", "expected"), [
    ("Prof. Dr.-Ing. Rainer Neumann", "RN"), ("Admin", "A"), ("Gast ohne Rolle", "GR"), ("4711", "4")])
def test_initials(admin, name, expected):
    admin.app.state.portal.doc_service.repo.touch_person("i-1", name, ())
    assert admin.app.state.portal.people_service.find("i-1").initials == expected
