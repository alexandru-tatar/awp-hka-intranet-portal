"""Offene Reviews: Hinweis auf der Startseite, Zähler im Menü und Seite ``/_portal/reviews``, ohne echtes GitLab."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from portal.core.config import ConfigError, load_config
from conftest import login
from fakes.fake_gitlab import WEB, FakeGitLab
from test_app_creation import SECTION, Setup

PAGE = "/_portal/reviews"


def mr(slug: str, *, iid: int = 1, hours: float = 1, **extra) -> dict:
    """Ein Merge Request, wie ihn GitLab in der Liste einer Gruppe liefert."""
    created = datetime.now(timezone.utc) - timedelta(hours=hours)
    return {"iid": iid, "title": f"Erste Version {slug}", "author": {"name": "Erika Ersteller"}, "draft": False,
            "has_conflicts": False, "reviewers": [], "target_branch": "main", "source_branch": "develop",
            "created_at": created.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "web_url": f"{WEB}/apps/app-{slug}/-/merge_requests/{iid}",
            "references": {"full": f"apps/app-{slug}!{iid}"}, **extra}


@pytest.fixture
def fake() -> FakeGitLab:
    return FakeGitLab(merge_requests=[mr("neu", hours=2), mr("alt", hours=5 * 24), mr("entwurf", draft=True, title="Draft: Erste Version entwurf")])


@pytest.fixture
def setup(env, fake) -> Setup:
    return Setup(env, fake)


def test_page_lists_oldest_first_and_drafts_apart(setup):
    html = login(setup.client, "admin").get(PAGE).text
    assert html.index("Erste Version alt") < html.index("Erste Version neu") < html.index("Entwürfe") \
        < html.index("Erste Version entwurf")
    assert f'href="{WEB}/apps/app-alt/-/merge_requests/1"' in html
    assert "seit 5 Tagen" in html and "seit 2 Std." in html
    assert "Draft:" not in html
    assert html.count("Wartet lange") == 1 and "Noch niemand eingetragen" in html


def test_home_and_menu_show_the_number_without_drafts(setup):
    client = login(setup.client, "admin")
    client.app.state.portal.review_service.find_open(0)
    html = client.get("/").text
    assert "Apps warten auf Ihr Review" in html and "Am längsten wartet „alt“ von Erika Ersteller" in html
    assert '<span class="nav__count">2<' in html
    assert '<span class="nav__count">2<' in client.get("/nav").text      # auch in den Apps


@pytest.mark.parametrize("user", ["ersteller", "max"])
def test_others_see_nothing_and_cause_no_request(setup, user):
    client = login(setup.client, user)
    html = client.get("/").text
    assert "review-call" not in html and PAGE not in html
    assert client.get(PAGE).status_code == 403
    assert setup.fake.calls == []


def test_configured_role_sees_reviews_but_no_administration(env, fake):
    setup = Setup(env, fake, SECTION + "  reviewer_roles: [maintainer]\n")
    setup.client.app.state.portal.review_service.find_open(0)
    html = login(setup.client, "entwickler").get("/").text
    assert "review-call" in html and f'href="{PAGE}"' in html
    assert "/_portal/admin" not in html and "/_portal/status" not in html
    assert login(setup.client, "admin").get(PAGE).status_code == 403


def test_nothing_open_shows_no_banner_and_a_friendly_page(env):
    client = login(Setup(env, FakeGitLab()).client, "admin")
    client.get(PAGE)
    home = client.get("/").text
    assert "review-call" not in home and "nav__count" not in home
    assert "Alles geprüft" in client.get(PAGE).text


def test_one_review_uses_the_singular(env):
    client = login(Setup(env, FakeGitLab(merge_requests=[mr("eins")])).client, "admin")
    client.get(PAGE)
    html = client.get("/").text
    assert "App wartet auf Ihr Review" in html and "„eins“ von Erika Ersteller, seit 1 Std." in html


def test_gitlab_down_from_the_start(env):
    client = login(Setup(env, FakeGitLab(fail={"merge_requests": 502})).client, "admin")
    assert client.get("/").status_code == 200
    html = client.get(PAGE).text
    assert "Das GitLab antwortet gerade nicht" in html and "Alles geprüft" not in html


def test_refresh_button_finds_a_new_merge_request(setup):
    client = login(setup.client, "admin")
    html = client.get(PAGE).text
    assert "Jetzt prüfen" in html and "Geprüft," not in html
    setup.fake.merge_requests.append(mr("frisch", hours=0))
    client.app.state.portal.review_service._tried -= 10       # der Stand ist 10 Sekunden alt
    html = client.get(PAGE, params={"geprueft": "1"}).text
    assert "Geprüft, 3 Apps warten." in html and "Erste Version frisch" in html


def test_refresh_button_stays_when_gitlab_is_down(env):
    client = login(Setup(env, FakeGitLab(fail={"merge_requests": 502})).client, "admin")
    html = client.get(PAGE, params={"geprueft": "1"}).text
    assert "Jetzt prüfen" in html and "Geprüft," not in html


def test_gitlab_down_later_keeps_the_last_state(setup):
    service = setup.client.app.state.portal.review_service
    service.find_open(0)
    setup.fake.fail["merge_requests"] = 502
    found = service.find_open(0)
    assert not found.available and found.loaded and [item.app for item in found.waiting] == ["alt", "neu"]


def test_home_never_asks_gitlab_but_the_page_updates_the_number(setup):
    client = login(setup.client, "admin")
    assert "review-call" not in client.get("/").text
    assert setup.fake.calls == []
    client.get(PAGE)
    assert "Apps warten auf Ihr Review" in client.get("/").text
    assert len(setup.fake.calls) == 1


@pytest.mark.parametrize("now, hours", [
    ("2026-12-16T06:00:00+00:00", 1),       # 7 Uhr Winterzeit
    ("2026-12-16T07:00:00+00:00", 24),      # genau 8 Uhr
    ("2026-07-01T07:00:00+00:00", 23),      # 9 Uhr Sommerzeit
    ("2027-03-27T07:00:00+00:00", 23),      # in der Nacht beginnt die Sommerzeit
])
def test_next_request_is_at_eight_german_time(setup, now, hours):
    service = setup.client.app.state.portal.review_service
    service._now = lambda: datetime.fromisoformat(now)
    assert service._pause() == hours * 3600


def test_after_a_failure_the_next_try_is_soon(setup):
    service = setup.client.app.state.portal.review_service
    setup.fake.fail["merge_requests"] = 502
    service.find_open(0)
    service._now = lambda: datetime.fromisoformat("2026-12-16T07:00:00+00:00")
    assert service._pause() == 15 * 60


def test_background_task_fills_the_menu(setup):
    with TestClient(setup.client.app) as client:
        service = client.app.state.portal.review_service
        for _ in range(200):
            if service.open_count():
                break
            client.get("/readyz")
        assert service.open_count() == 2


def test_hostile_and_incomplete_entries(env):
    fake = FakeGitLab(merge_requests=[
        mr("gut", title="<script>alert(1)</script>"), mr("link", web_url="javascript:alert(1)"), {"target_branch": "main"}])
    html = login(Setup(env, fake).client, "admin").get(PAGE).text
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html and "javascript:" not in html


def test_conflict_reviewer_and_app_name_in_english(env):
    fake = FakeGitLab(merge_requests=[mr("noten", has_conflicts=True, reviewers=[{"name": "Petra Prüferin"}])])
    setup = Setup(env, fake)
    name = setup.client.app.state.portal.registry.snapshot().apps["noten"].display_name("en")
    html = login(setup.client, "admin").get(PAGE, headers={"Accept-Language": "en"}).text
    assert "Conflict with main" in html and "Reviewer: Petra Prüferin" in html
    assert f'<span class="review-row__app">{name}</span>' in html


def test_without_gitlab_the_page_is_off(client):
    login(client, "admin")
    assert client.get(PAGE).status_code == 404
    assert PAGE not in client.get("/").text


@pytest.mark.parametrize("value", ["[unbekannt]", "platform-admin"])
def test_reviewer_roles_are_checked(env, fake, value):
    setup = Setup(env, fake)
    setup.cfg.write_text(setup.cfg.read_text(encoding="utf-8") + f"  reviewer_roles: {value}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="reviewer_roles"):
        load_config(setup.cfg)
