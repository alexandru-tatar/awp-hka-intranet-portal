"""Meine Apps: angelegte Apps bleiben auffindbar, mit Stand aus GitLab und Registry und Live-Vorschau (localhost:8080)."""

from __future__ import annotations

import json
import re
import sqlite3

import pytest

from conftest import login
from fakes.fake_gitlab import WEB, FakeGitLab
from portal.registry.created_apps import CreatedApp, CreatedApps
from test_app_creation import GOOD, REPO, Setup
from test_registry_db import GOOD as GOOD_MANIFEST

LIST = "/_portal/meine-apps"
DETAIL = "/_portal/meine-apps/urlaubsantrag"


def with_db(env) -> None:
    """Registry in SQLite statt im Manifest-Ordner (wie auf der VM)."""
    cfg = env / "gateway.dev.yml"
    text = cfg.read_text(encoding="utf-8").replace("  owners_file: owners.json\n", "  db: registry.db\n", 1)
    cfg.write_text(text, encoding="utf-8")


@pytest.fixture
def setup(env) -> Setup:
    with_db(env)
    s = Setup(env, FakeGitLab())
    login(s.client, "ersteller")
    return s


def create(setup: Setup, **values) -> None:
    r = setup.client.post("/_portal/neue-app", data={**GOOD, **values, "csrf": setup.csrf()})
    assert r.status_code == 200, r.text


def store(setup: Setup) -> CreatedApps:
    return CreatedApps(setup.env / "registry.db")


# ── Merken, wer die App angelegt hat ───────────────────────────────────────────────────────────


def test_creating_an_app_remembers_it_for_the_creator(setup):
    create(setup)
    app = store(setup).get("urlaubsantrag")
    assert app is not None and app.creator == "dev:ersteller" and app.repo == REPO and app.gitlab_login == "erika"
    assert app.clone_url.endswith("/apps/app-urlaubsantrag.git") and app.failed_step is None


def test_result_page_links_to_the_page_of_the_app(setup):
    r = setup.client.post("/_portal/neue-app", data={**GOOD, "csrf": setup.csrf()})
    assert f'href="{DETAIL}"' in r.text and "Meine Apps" in r.text


def test_failure_after_the_fork_is_remembered_with_the_step(env):
    with_db(env)
    setup = Setup(env, FakeGitLab(fail={"add_member": 500}))
    login(setup.client, "ersteller")
    r = setup.client.post("/_portal/neue-app", data={**GOOD, "csrf": setup.csrf()})
    assert r.status_code == 502
    assert store(setup).get("urlaubsantrag").failed_step == "mitglied"
    page = setup.client.get(LIST).text
    assert "Anlegen abgebrochen" in page
    detail = setup.client.get(DETAIL).text
    assert "Sie ins Projekt aufnehmen" in detail and "abgebrochen" in detail


def test_failure_before_the_fork_is_not_remembered(env):
    with_db(env)
    setup = Setup(env, FakeGitLab(fail={"fork": 500}))
    login(setup.client, "ersteller")
    setup.client.post("/_portal/neue-app", data={**GOOD, "csrf": setup.csrf()})
    assert store(setup).get("urlaubsantrag") is None


def test_older_apps_come_from_the_creation_log(env):
    with_db(env)
    entries = [
        {"ts": "2026-12-01T10:00:00+00:00", "actor": "dev:ersteller", "action": "app_created", "slug": "alt",
         "repo": "apps/app-alt", "template": "vorlagen/awp-hka-gold-js"},
        {"ts": "2026-12-01T10:00:00+00:00", "actor": "dev:ersteller", "action": "app_creation_failed", "slug": "kaputt"},
        "keine json-zeile",
    ]
    (env / "app-creation.jsonl").write_text(
        "\n".join(e if isinstance(e, str) else json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    setup = Setup(env, FakeGitLab())
    login(setup.client, "ersteller")
    apps = store(setup).by_creator("dev:ersteller")
    assert [(a.slug, a.repo, a.language) for a in apps] == [("alt", "apps/app-alt", "js")]


# ── Liste ──────────────────────────────────────────────────────────────────────────────────────


def test_list_shows_only_own_apps(setup):
    create(setup)
    store(setup).add(CreatedApp(slug="fremd", repo="apps/app-fremd", creator="dev:max"))
    html = setup.client.get(LIST).text
    assert f'href="{DETAIL}"' in html and REPO in html and "In Entwicklung" in html
    assert "app-fremd" not in html


def test_list_does_not_ask_gitlab(setup):
    create(setup)
    before = len(setup.fake.calls)
    assert setup.client.get(LIST).status_code == 200
    assert len(setup.fake.calls) == before


def test_empty_list_offers_a_new_app(setup):
    html = setup.client.get(LIST).text
    assert "noch keine App" in html and 'href="/_portal/neue-app"' in html


def test_link_appears_in_profile_menu_and_home_only_with_own_apps(setup):
    assert f'href="{LIST}"' not in setup.client.get("/").text
    create(setup)
    assert f'href="{LIST}"' in setup.client.get("/").text


def test_needs_registry_db(env):
    setup = Setup(env, FakeGitLab())   # owners_file, keine registry.db
    login(setup.client, "ersteller")
    assert setup.client.get(LIST).status_code == 404
    r = setup.client.post("/_portal/neue-app", data={**GOOD, "csrf": setup.csrf()})
    assert r.status_code == 200 and "/_portal/meine-apps" not in r.text


# ── Seite einer App ────────────────────────────────────────────────────────────────────────────


def test_detail_after_creation_shows_next_step_develop(setup):
    create(setup)
    r = setup.client.get(DETAIL)
    assert r.status_code == 200
    steps = re.findall(r'app-steps__step--(\w+)', r.text)
    assert steps == ["done", "current", "todo", "todo"]
    assert 'href="vscode://ms-vscode-remote.remote-containers/cloneInVolume?url=' in r.text
    assert f'href="{WEB}/{REPO}"' in r.text


def test_detail_shows_last_commit_and_open_merge_request(setup):
    create(setup)
    project = setup.fake.by_path(REPO)
    project["heads"]["develop"] = {"id": "d9", "title": "Urlaubsformular", "author_name": "Erika",
                                   "committed_date": "2026-12-17T10:00:00Z"}
    project["project_mrs"] = [{"iid": 3, "title": "Erste Version", "state": "opened", "target_branch": "main",
                               "web_url": f"{WEB}/{REPO}/-/merge_requests/3", "updated_at": "2026-12-17T11:00:00Z"}]
    html = setup.client.get(DETAIL).text
    assert re.findall(r'app-steps__step--(\w+)', html) == ["done", "done", "current", "todo"]
    assert "Urlaubsformular" in html and "Erika" in html and "!3 Erste Version" in html
    assert f'href="{WEB}/{REPO}/-/merge_requests/3"' in html
    assert "Merge Request stellen" not in html   # es gibt schon einen


def test_detail_offers_a_merge_request_after_the_first_push(setup):
    create(setup)
    setup.fake.by_path(REPO)["heads"]["develop"] = {"id": "d9", "title": "Neu", "author_name": "Erika",
                                                    "committed_date": "2026-12-17T10:00:00Z"}
    html = setup.client.get(DETAIL).text
    assert "Merge Request stellen" in html and "/-/merge_requests/new?merge_request%5Bsource_branch%5D=develop" in html


def test_detail_marks_live_once_registered(setup):
    create(setup)
    project = setup.fake.by_path(REPO)
    project["project_mrs"] = [{"iid": 1, "title": "v1", "state": "merged", "target_branch": "main",
                               "web_url": f"{WEB}/{REPO}/-/merge_requests/1", "updated_at": "2026-12-17T11:00:00Z"}]
    portal = setup.client.app.state.portal
    raw = json.dumps({**GOOD_MANIFEST, "slug": "urlaubsantrag"}).encode()
    portal.app_creation_service._registrar.register(raw, REPO)
    portal.registry.reload()
    html = setup.client.get(DETAIL).text
    assert re.findall(r'app-steps__step--(\w+)', html) == ["done", "done", "done", "done"]
    assert 'href="/apps/urlaubsantrag/"' in html
    assert "Im Portal" in setup.client.get(LIST).text


def test_detail_survives_gitlab_outage(env):
    with_db(env)
    fake = FakeGitLab()
    setup = Setup(env, fake)
    login(setup.client, "ersteller")
    create(setup)
    fake.fail["branch"] = 502
    r = setup.client.get(DETAIL)
    assert r.status_code == 200 and "antwortet gerade nicht" in r.text
    assert f'href="{WEB}/{REPO}"' in r.text   # Link aus der Datenbank


def test_detail_of_someone_else_is_404_but_admin_sees_it(setup):
    create(setup)
    login(setup.client, "max")
    assert setup.client.get(DETAIL).status_code == 404
    login(setup.client, "admin")
    r = setup.client.get(DETAIL)
    assert r.status_code == 200 and "andere Person" in r.text


def test_unknown_app_is_404(setup):
    assert setup.client.get("/_portal/meine-apps/gibtsnicht").status_code == 404


def test_detail_allows_only_the_local_preview_in_a_frame(setup):
    create(setup)
    r = setup.client.get(DETAIL)
    csp = r.headers["content-security-policy"]
    assert "frame-src http://localhost:8080 http://127.0.0.1:8080" in csp
    assert "frame-ancestors 'none'" in csp and "script-src" not in csp and "'unsafe-inline'" not in csp
    assert 'data-preview="http://localhost:8080/"' in r.text and "<iframe" in r.text
    assert '<script src="/_portal/meine-apps/vorschau.js" defer></script>' in r.text
    assert r.headers["cache-control"] == "no-store"


def test_other_pages_keep_their_policy(setup):
    create(setup)
    assert "localhost:8080" not in setup.client.get(LIST).headers.get("content-security-policy", "")


def test_preview_script_is_served(setup):
    r = setup.client.get("/_portal/meine-apps/vorschau.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert "no-cors" in r.text


def test_store_survives_a_broken_database(setup, monkeypatch):
    """Scheitert der Eintrag, ist die App trotzdem angelegt (nur „Meine Apps“ fehlt)."""
    def broken(self, app):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(CreatedApps, "add", broken)
    r = setup.client.post("/_portal/neue-app", data={**GOOD, "csrf": setup.csrf()})
    assert r.status_code == 200 and setup.fake.by_path(REPO) is not None


# ── Live-Ansicht ───────────────────────────────────────────────────────────────────────────────


def test_live_view_opens_localhost_with_one_click(setup):
    create(setup)
    assert f'href="{DETAIL}/live"' in setup.client.get(DETAIL).text
    assert f'href="{DETAIL}/live"' in setup.client.get(LIST).text
    r = setup.client.get(f"{DETAIL}/live")
    assert r.status_code == 200
    assert 'data-preview="http://localhost:8080/"' in r.text and "<iframe" in r.text
    assert "frame-src http://localhost:8080" in r.headers["content-security-policy"]
    assert 'class="nav"' not in r.text and "data-device-set=\"phone\"" in r.text   # ganze Fläche, ohne Menü
    assert f'href="{DETAIL}"' in r.text                                             # zurück zur Seite der App


def test_live_view_of_someone_else_is_404(setup):
    create(setup)
    login(setup.client, "max")
    assert setup.client.get(f"{DETAIL}/live").status_code == 404
