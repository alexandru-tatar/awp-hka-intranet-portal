"""HKA-177: neue App im lokalen GitLab anlegen (Portal-Seite und JSON-Schnittstelle), ohne echtes GitLab.

Baut auf HKA-82 auf (damals GitHub App). Die Fälle sind dieselben, nur der Weg zu GitLab ist neu.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from portal.app import create_app
from portal.core.config import ConfigError, load_config
from portal.registry.registration import Rejected
from conftest import login
from fakes.fake_gitlab import MANIFEST, SSH, TOKEN, WEB, FakeGitLab

API = "/_portal/api/apps"
PAGE = "/_portal/neue-app"
SECTION = """
app_creation:
  gitlab_url: https://gitlab.test
  token_file: gitlab-token
  namespace: apps
  templates: {python: vorlagen/awp-hka-gold-python, js: vorlagen/awp-hka-gold-js}
  audit_file: app-creation.jsonl
  wait_seconds: 0
  wait_tries: 5
"""
GOOD = {"slug": "urlaubsantrag", "language": "python", "gitlab_login": "erika"}
REPO = "apps/app-urlaubsantrag"


class Setup:
    """Anwendung mit erfundenem GitLab, Token-Datei und Protokolldatei."""

    def __init__(self, env, fake: FakeGitLab, section: str = SECTION, token: str = TOKEN) -> None:
        self.env, self.fake = env, fake
        (env / "owners.json").unlink(missing_ok=True)   # lokale Reste aus dev/ (in .gitignore) nicht mitnehmen
        cfg = env / "gateway.dev.yml"
        (env / "gitlab-token").write_text(token + "\n", encoding="utf-8")
        cfg.write_text(cfg.read_text(encoding="utf-8").rstrip("\n") + "\n" + section, encoding="utf-8")
        self.cfg = cfg
        self.client = TestClient(create_app(cfg, gitlab_http_client=fake.client(), sleep=lambda _: None),
                                 follow_redirects=False)

    @property
    def audit(self) -> list[dict]:
        path = self.env / "app-creation.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    @property
    def owners(self) -> dict:
        path = self.env / "owners.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def project(self) -> dict:
        project = self.fake.by_path(REPO)
        assert project is not None
        return project

    def csrf(self) -> str:
        return re.search(r'name="csrf" value="([^"]+)"', self.client.get(PAGE).text).group(1)

    def post_api(self, body: dict | None = None, *, csrf: str | None = None):
        return self.client.post(API, json=GOOD if body is None else body,
                                headers={"X-CSRF-Token": self.csrf() if csrf is None else csrf})


@pytest.fixture
def setup(env) -> Setup:
    return Setup(env, FakeGitLab())


@pytest.fixture
def creator(setup) -> Setup:
    login(setup.client, "ersteller")
    return setup


def writes(setup: Setup) -> list[tuple[str, str, object]]:
    return setup.fake.writes


# ── AK1: das Ergebnis ──────────────────────────────────────────────────────────────────────────


def test_api_creates_project_with_branches_topic_member_and_protected_main(creator):
    r = creator.post_api()
    assert r.status_code == 201, r.text
    assert r.json() == {"slug": "urlaubsantrag", "repo": REPO, "url": f"{WEB}/{REPO}"}
    project = creator.project()
    assert project["from"] == "vorlagen/awp-hka-gold-python" and project["visibility"] == "private"
    assert project["mr_target_self"] is True                          # Merge Requests nie an den Golden Master
    assert not any(method == "DELETE" and path.endswith("/fork") for method, path, _ in writes(creator))   # nur Owner
    assert project["branches"] == {"main", "develop"}
    assert project["topics"] == ["hka-app"]
    assert project["members"] == {105: 30}                            # erika als Developer
    assert project["protected"] == {"main": {"push": 0, "merge": 40, "force": False}}


def test_manifest_changes_only_the_slug(creator):
    creator.post_api()
    assert creator.project()["manifest"] == MANIFEST.replace('"meine-app"', '"urlaubsantrag"')


def test_protection_comes_last_because_main_is_locked_afterwards(creator):
    creator.post_api()
    steps = [(method, path.rsplit("/", 1)[-1]) for method, path, _ in writes(creator)]
    assert steps[0] == ("POST", "fork") and steps[-1] == ("POST", "protected_branches")
    assert ("PUT", "manifest.json") in steps and ("POST", "branches") in steps and ("POST", "members") in steps


def test_javascript_template_and_internal_visibility(env):
    setup = Setup(env, FakeGitLab(), SECTION + "  visibility: internal\n")
    login(setup.client, "ersteller")
    r = setup.post_api({**GOOD, "language": "js", "slug": "noten-js"})
    assert r.status_code == 201
    project = setup.fake.by_path("apps/app-noten-js")
    assert project["from"] == "vorlagen/awp-hka-gold-js" and project["visibility"] == "internal"


def test_waits_until_gitlab_has_copied_the_template(env):
    setup = Setup(env, FakeGitLab(pending_polls=3))
    login(setup.client, "ersteller")
    assert setup.post_api().status_code == 201


def test_gives_up_when_the_fork_never_finishes(env):
    setup = Setup(env, FakeGitLab(pending_polls=99))
    login(setup.client, "ersteller")
    r = setup.post_api()
    assert r.status_code == 502 and r.json()["step"] == "warten" and r.json()["created"] is True


def test_failed_fork_is_reported_at_the_waiting_step(env):
    setup = Setup(env, FakeGitLab(fork_status="failed"))
    login(setup.client, "ersteller")
    r = setup.post_api()
    assert r.status_code == 502 and r.json()["step"] == "warten" and r.json()["created"] is True


def test_registry_reservation_is_bound_to_the_new_project(creator):
    creator.post_api()
    assert creator.owners == {"urlaubsantrag": REPO}


# ── Die Portal-Seite ───────────────────────────────────────────────────────────────────────────


def test_page_creates_app_and_shows_the_link(creator):
    r = creator.client.post(PAGE, data={**GOOD, "csrf": creator.csrf()})
    assert r.status_code == 200
    assert f"{WEB}/{REPO}" in r.text and "erika" in r.text
    assert creator.fake.by_path(REPO) is not None


def test_page_offers_to_open_the_project_in_vscode(creator):   # HKA-129 AK1
    r = creator.client.post(PAGE, data={**GOOD, "csrf": creator.csrf()})
    link = re.search(r'href="(vscode:[^"]+)"', r.text).group(1)
    assert link == ("vscode://ms-vscode-remote.remote-containers/cloneInVolume"
                    "?url=ssh%3A%2F%2Fgit%40gitlab.test%3A2222%2Fapps%2Fapp-urlaubsantrag.git")
    assert "In VS Code öffnen" in r.text and f"git clone -b develop {SSH}/{REPO}.git" in r.text
    docs = creator.client.get("/_portal/docs").text
    for page in ("vscode", "docker", "ssh", "t3"):   # die verlinkten Anleitungen gibt es
        assert f'href="/_portal/docs#{page}"' in r.text and f'data-page="{page}"' in docs


def test_page_has_no_vscode_button_without_a_repository(creator):   # HKA-129 AK2
    assert "vscode:" not in creator.client.get(PAGE).text
    creator.fake.clone_urls = False
    r = creator.client.post(PAGE, data={**GOOD, "csrf": creator.csrf()})
    assert r.status_code == 200 and f'href="{WEB}/{REPO}"' in r.text
    assert "vscode:" not in r.text and "In VS Code öffnen" not in r.text and "git clone" not in r.text


def test_page_shows_the_form_with_both_templates(creator):
    r = creator.client.get(PAGE)
    assert r.status_code == 200 and 'value="python"' in r.text and 'value="js"' in r.text
    assert "gitlab-login" in r.text and "GitHub" not in r.text


def test_page_reports_a_bad_slug_next_to_the_field_with_422(creator):
    r = creator.client.post(PAGE, data={**GOOD, "slug": "Ungültig!", "csrf": creator.csrf()})
    assert r.status_code == 422 and 'href="#slug"' in r.text and "Kleinbuchstaben" in r.text
    assert writes(creator) == []


def test_page_reports_an_unknown_gitlab_account_next_to_the_field(creator):
    r = creator.client.post(PAGE, data={**GOOD, "gitlab_login": "neu", "csrf": creator.csrf()})
    assert r.status_code == 422 and 'href="#gitlab-login"' in r.text and "freigeschaltet" in r.text
    assert writes(creator) == [] and creator.owners == {}


def test_page_reports_a_taken_slug_with_409(creator):
    creator.fake.taken.add(REPO)
    r = creator.client.post(PAGE, data={**GOOD, "csrf": creator.csrf()})
    assert r.status_code == 409 and "schon vergeben" in r.text and writes(creator) == []


def test_page_names_the_failed_step_and_the_existing_project(creator):
    creator.fake.fail["protect"] = 403
    r = creator.client.post(PAGE, data={**GOOD, "csrf": creator.csrf()})
    assert r.status_code == 502 and "Schutz für main" in r.text and REPO in r.text
    assert r.text.count("Es wurde nichts gelöscht") == 1   # nur in der Fehlerliste


def test_page_needs_csrf(creator):
    assert creator.client.post(PAGE, data={**GOOD, "csrf": "falsch"}).status_code == 400
    assert writes(creator) == []


def test_header_link_only_for_creators(setup):
    assert PAGE in login(setup.client, "ersteller").get("/").text
    setup.client.cookies.clear()
    assert PAGE in login(setup.client, "admin").get("/").text
    setup.client.cookies.clear()
    assert PAGE not in login(setup.client, "max").get("/").text


def test_page_is_available_in_english(creator):
    creator.client.cookies.set("hka_lang", "en")
    r = creator.client.get(PAGE)
    assert r.status_code == 200 and "Create a new app" in r.text


# ── AK2: nicht berechtigte Rolle oder vergebener Name ──────────────────────────────────────────


@pytest.mark.parametrize("user", ["alexandru", "max", "neumann", "gast"])
def test_other_roles_get_403_and_nothing_is_created(setup, user):
    login(setup.client, user)
    assert setup.client.get(PAGE).status_code == 403
    assert setup.client.post(PAGE, data={**GOOD, "csrf": "x"}).status_code in (400, 403)
    r = setup.client.post(API, json=GOOD, headers={"X-CSRF-Token": "x"})
    assert r.status_code == 403 and r.headers["content-type"].startswith("application/json")
    assert setup.fake.calls == [] and writes(setup) == [] and setup.owners == {}


def test_api_answers_403_forbidden_for_the_wrong_role_even_with_a_valid_csrf_token(setup):
    login(setup.client, "max")
    token = re.search(r'name="csrf" value="([^"]+)"', setup.client.get("/").text).group(1)   # Formular zum Abmelden
    r = setup.client.post(API, json=GOOD, headers={"X-CSRF-Token": token})
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}
    assert setup.fake.calls == [] and writes(setup) == []


@pytest.mark.parametrize("user", ["ersteller", "admin"])
def test_creator_and_platform_admin_may_create(setup, user):
    login(setup.client, user)
    assert setup.post_api().status_code == 201


def test_without_login_page_redirects_and_api_answers_401(setup):
    assert setup.client.get(PAGE).status_code == 302
    r = setup.client.post(API, json=GOOD, headers={"X-CSRF-Token": "x"})
    assert r.status_code == 401 and r.json() == {"error": "login_required"}
    assert setup.fake.calls == []


def test_api_needs_the_csrf_header(creator):
    r = creator.post_api(csrf="falsch")
    assert r.status_code == 403 and r.json() == {"error": "csrf"} and writes(creator) == []


def test_creator_roles_come_from_the_configuration(env):
    setup = Setup(env, FakeGitLab(), SECTION + "  creator_roles: [platform-admin]\n")
    login(setup.client, "ersteller")
    assert setup.client.get(PAGE).status_code == 403
    setup.client.cookies.clear()
    login(setup.client, "admin")
    assert setup.post_api().status_code == 201


@pytest.mark.parametrize("slug", ["", "ab", "Gross", "mit space", "1start", "a" * 32, "unter_strich", "../x"])
def test_invalid_slug_is_rejected_before_anything_is_created(creator, slug):
    r = creator.post_api({**GOOD, "slug": slug})
    assert r.status_code == 422 and r.json()["field"] == "slug"
    assert creator.fake.calls == [] and creator.owners == {}


@pytest.mark.parametrize("slug", ["meine-app", "andere-app", "admin", "apps"])
def test_placeholder_and_reserved_slugs_are_rejected(creator, slug):
    r = creator.post_api({**GOOD, "slug": slug})
    assert r.status_code == 422 and r.json() == {"error": "invalid", "field": "slug", "reason": "slug_reserved"}
    assert creator.fake.calls == []


@pytest.mark.parametrize("body", [
    {**GOOD, "language": "ruby"}, {**GOOD, "gitlab_login": "-bad"}, {**GOOD, "gitlab_login": "a b"},
    {**GOOD, "gitlab_login": "x" * 61}, {**GOOD, "gitlab_login": "../root"}, {**GOOD, "language": ""},
])
def test_invalid_language_or_gitlab_name_is_rejected(creator, body):
    assert creator.post_api(body).status_code == 422
    assert creator.fake.calls == [] and writes(creator) == []


@pytest.mark.parametrize("login_name", ["neu", "gibt-es-nicht"])
def test_unknown_or_unapproved_gitlab_account_is_rejected_before_any_write(creator, login_name):
    r = creator.post_api({**GOOD, "gitlab_login": login_name})
    assert r.status_code == 422
    assert r.json() == {"error": "invalid", "field": "gitlab_login", "reason": "gitlab_login_unknown"}
    assert writes(creator) == [] and creator.owners == {}


@pytest.mark.parametrize("body", [[], {"slug": "x"}, {**GOOD, "extra": 1}, {**GOOD, "slug": 5}])
def test_malformed_body_is_422_not_500(creator, body):
    r = creator.post_api(body)
    assert r.status_code == 422 and r.headers["content-type"].startswith("application/json")


def test_slug_of_a_registered_app_is_taken(creator):
    r = creator.post_api({**GOOD, "slug": "noten"})   # dev/manifests/noten.json: von Hand eingerichtet
    assert r.status_code == 409 and r.json() == {"error": "slug_taken"}
    assert writes(creator) == []


def test_slug_reserved_for_another_project_is_taken(creator):
    (creator.env / "owners.json").write_text(json.dumps({"urlaubsantrag": "andere/app-urlaubsantrag"}), encoding="utf-8")
    r = creator.post_api()
    assert r.status_code == 409 and writes(creator) == []


def test_existing_gitlab_project_is_taken(creator):
    creator.fake.taken.add(REPO)
    r = creator.post_api()
    assert r.status_code == 409 and writes(creator) == [] and creator.owners == {}


def test_missing_template_stops_before_any_write(env):
    setup = Setup(env, FakeGitLab(templates=()))
    login(setup.client, "ersteller")
    r = setup.post_api()
    assert r.status_code == 502 and r.json()["created"] is False and r.json()["step"] == "vorlage"
    assert setup.fake.writes == [] and setup.owners == {}


# ── Fehler mitten im Ablauf ────────────────────────────────────────────────────────────────────


def test_failure_before_the_project_exists_releases_the_name(creator):
    creator.fake.fail["fork"] = 500
    r = creator.post_api()
    assert r.status_code == 502 and r.json()["created"] is False and r.json()["repo"] is None
    assert creator.owners == {}
    creator.fake.fail.clear()
    assert creator.post_api().status_code == 201     # derselbe Name ist wieder frei


@pytest.mark.parametrize("step,fail", [("slug", "put_file"),
                                       ("develop", "create_branch"), ("einstellungen", "configure"),
                                       ("mitglied", "add_member"), ("schutz", "protect")])
def test_failure_after_creation_reports_the_step_and_keeps_everything(creator, step, fail):
    creator.fake.fail[fail] = 500
    r = creator.post_api()
    assert r.status_code == 502
    assert r.json() == {"error": "failed", "step": step, "created": True, "repo": REPO, "url": f"{WEB}/{REPO}"}
    assert creator.fake.by_path(REPO) is not None                                   # nichts gelöscht
    assert not any(method == "DELETE" and path.endswith(str(creator.project()["id"]))
                   for method, path, _ in writes(creator))
    assert creator.owners == {"urlaubsantrag": REPO}                                # Name bleibt belegt


def test_name_taken_in_gitlab_meanwhile_is_a_failure_before_creation(creator, monkeypatch):
    real = creator.fake.handle

    def racing(request):   # zwischen Prüfung und Fork legt jemand das Projekt an
        if request.method == "POST" and request.url.raw_path.decode().endswith("/fork"):
            creator.fake.taken.add(REPO)
        return real(request)
    monkeypatch.setattr(creator.fake, "handle", racing)
    creator.client.app.state.portal.gitlab._http = __import__("httpx").Client(
        transport=__import__("httpx").MockTransport(racing), base_url="https://gitlab.test/api/v4")
    r = creator.post_api()
    assert r.status_code == 502 and r.json()["created"] is False and r.json()["step"] == "anlegen"
    assert creator.owners == {}


# ── AK3: das Token bleibt auf dem Server ──────────────────────────────────────────────────────


def _all_output(setup: Setup, responses: list, caplog) -> str:
    audit = setup.env / "app-creation.jsonl"
    return "\n".join([*(r.text + str(dict(r.headers)) for r in responses), caplog.text,
                      audit.read_text(encoding="utf-8") if audit.exists() else ""])


def test_token_never_appears_in_responses_logs_or_audit(creator, caplog):
    responses = [creator.client.get(PAGE), creator.post_api(),
                 creator.client.post(PAGE, data={**GOOD, "slug": "zweite-app", "csrf": creator.csrf()})]
    creator.fake.fail["protect"] = 500
    responses.append(creator.post_api({**GOOD, "slug": "dritte-app"}))
    creator.fake.fail["fork"] = 500
    responses.append(creator.post_api({**GOOD, "slug": "vierte-app"}))
    output = _all_output(creator, responses, caplog)
    assert TOKEN not in output and "PRIVATE-TOKEN" not in output
    assert all(token == TOKEN for token in creator.fake.tokens)   # das Token wurde wirklich benutzt


def test_gitlab_error_text_has_no_header_and_no_token():
    from portal.gitlab import GitLabError
    text = str(GitLabError("protect_main", 403))
    assert text == "GitLab protect_main fehlgeschlagen (HTTP 403)" and "TOKEN" not in text.upper()


def test_client_repr_and_bad_token_file_do_not_print_the_token(env, tmp_path):
    from portal.gitlab import GitLabClient
    setup = Setup(env, FakeGitLab())
    client = setup.client.app.state.portal.gitlab
    assert TOKEN not in repr(client) and "gitlab.test" in repr(client)
    cfg = load_config(env / "gateway.dev.yml").app_creation
    for content in ("", "GEHEIM mit leerzeichen\n"):
        bad = tmp_path / "token"
        bad.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError) as error:
            GitLabClient(replace(cfg, token_file=bad))
        assert "GEHEIM" not in str(error.value)


def test_wrong_token_is_refused_and_nothing_is_written(env):
    setup = Setup(env, FakeGitLab(), token="falscher-testwert")
    login(setup.client, "ersteller")
    r = setup.post_api()
    assert r.status_code == 502 and r.json()["created"] is False
    assert setup.fake.writes == [] and setup.owners == {}


def test_tracebacks_do_not_print_local_variables(tmp_path):
    import io

    from loguru import logger

    from portal.core.config import LoggingConfig
    from portal.core.log import configure_logging
    logfile = tmp_path / "portal.log"
    configure_logging(LoggingConfig(console_level="CRITICAL", file=logfile, file_level="DEBUG"))
    try:
        def boom() -> None:
            private_key = "SEHR-GEHEIM-1234"  # noqa: F841
            raise RuntimeError("x")
        try:
            boom()
        except RuntimeError:
            logger.exception("fehler")
        logger.complete()
        assert "SEHR-GEHEIM-1234" not in logfile.read_text(encoding="utf-8")
    finally:
        logger.remove()
        io.StringIO()


# ── Protokoll ──────────────────────────────────────────────────────────────────────────────────


def test_creation_is_audited_with_who_when_and_which_app(creator):
    creator.post_api()
    actions = [entry["action"] for entry in creator.audit]
    assert actions == ["app_creation_started", "app_created"]
    entry = creator.audit[-1]
    assert entry["actor"] == "dev:ersteller" and entry["slug"] == "urlaubsantrag"
    assert entry["repo"] == REPO and re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:]+\+00:00", entry["ts"])


def test_rejections_and_failures_are_audited_too(creator):
    creator.post_api({**GOOD, "slug": "meine-app"})
    creator.post_api({**GOOD, "slug": "neue-app", "gitlab_login": "neu"})
    creator.fake.fail["protect"] = 500
    creator.post_api({**GOOD, "slug": "kaputt-app"})
    seen = {(entry["action"], entry.get("reason") or entry.get("step")) for entry in creator.audit}
    assert ("app_creation_rejected", "slug_reserved") in seen
    assert ("app_creation_rejected", "gitlab_login_unknown") in seen
    assert ("app_creation_failed", "schutz") in seen


def test_forbidden_attempt_is_audited(setup):
    login(setup.client, "max")
    assert setup.client.get(PAGE).status_code == 403
    assert [(e["action"], e["reason"], e["actor"]) for e in setup.audit] == [("app_creation_rejected", "role", "dev:max")]


def test_creation_is_refused_when_the_audit_file_cannot_be_written(env):
    section = SECTION.replace("audit_file: app-creation.jsonl", "audit_file: gibt-es-nicht/audit.jsonl")
    setup = Setup(env, FakeGitLab(), section)
    login(setup.client, "ersteller")
    r = setup.post_api()
    assert r.status_code == 502 and r.json()["step"] == "protokollieren" and r.json()["created"] is False
    assert setup.fake.writes == [] and setup.owners == {}


# ── Aus, wenn nicht eingerichtet ───────────────────────────────────────────────────────────────


def test_feature_is_off_without_the_section(client):
    login(client, "ersteller")
    assert client.get(PAGE).status_code == 404
    r = client.post(API, json=GOOD, headers={"X-CSRF-Token": "x"})
    assert r.status_code == 404 and r.json() == {"error": "disabled"}
    assert PAGE not in client.get("/").text


# ── Konfiguration ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("change,message", [
    (lambda s: s.replace("  namespace: apps\n", ""), "missing key namespace"),
    (lambda s: s + "  unbekannt: 1\n", "unknown app_creation key"),
    (lambda s: s.replace("{python: vorlagen/awp-hka-gold-python, js: vorlagen/awp-hka-gold-js}", "{python: x/y}"),
     "templates"),
    (lambda s: s.replace("vorlagen/awp-hka-gold-js}", "awp-hka-gold-js}"), "templates"),
    (lambda s: s + "  creator_roles: [gibt-es-nicht]\n", "not in role_vocabulary"),
    (lambda s: s.replace("token_file: gitlab-token", "token_file: fehlt"), "token_file does not exist"),
    (lambda s: s + "  ca_file: fehlt.pem\n", "ca_file does not exist"),
    (lambda s: s + "  visibility: public\n", "visibility must be private or internal"),
    (lambda s: s.replace("https://gitlab.test", "ftp://x"), "gitlab_url"),
    (lambda s: s.replace("namespace: apps", "namespace: apps/unter"), "namespace"),
])
def test_invalid_app_creation_section(env, change, message):
    (env / "gitlab-token").write_text(TOKEN, encoding="utf-8")
    cfg = env / "gateway.dev.yml"
    cfg.write_text(cfg.read_text(encoding="utf-8").rstrip("\n") + "\n" + change(SECTION), encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(cfg)


def test_section_needs_a_registry_that_can_reserve(env):
    (env / "gitlab-token").write_text(TOKEN, encoding="utf-8")
    cfg = env / "gateway.dev.yml"
    text = cfg.read_text(encoding="utf-8").replace("  owners_file: owners.json\n", "").replace("  admin_write: true\n", "")
    cfg.write_text(text.rstrip("\n") + "\n" + SECTION, encoding="utf-8")
    with pytest.raises(ConfigError, match="registry db or owners_file"):
        load_config(cfg)


def test_ca_file_is_used_for_tls(env):
    (env / "gitlab-ca.pem").write_text("x", encoding="utf-8")
    setup = Setup(env, FakeGitLab(), SECTION + "  ca_file: gitlab-ca.pem\n")
    assert setup.client.app.state.portal.cfg.app_creation.ca_file == (env / "gitlab-ca.pem").resolve()


# ── Registrar: Reservierung ────────────────────────────────────────────────────────────────────


@pytest.fixture
def registrar(setup):
    return setup.client.app.state.portal.app_creation_service._registrar


def test_reserve_binds_the_name_and_is_idempotent_for_the_same_owner(setup, registrar):
    assert registrar.reserve("neue-app", "hka/app-neue-app") is True
    assert registrar.reserve("neue-app", "hka/app-neue-app") is False
    assert setup.owners == {"neue-app": "hka/app-neue-app"}


def test_reserve_refuses_another_owner_with_pf_202(setup, registrar):
    registrar.reserve("neue-app", "hka/app-neue-app")
    with pytest.raises(Rejected) as error:
        registrar.reserve("neue-app", "fremd/app-neue-app")
    assert error.value.code == "PF-202"


def test_release_removes_only_a_reservation_of_the_same_owner_without_manifest(setup, registrar):
    registrar.reserve("neue-app", "hka/app-neue-app")
    assert registrar.release("neue-app", "fremd/x") is False
    assert registrar.release("neue-app", "hka/app-neue-app") is True and setup.owners == {}
    assert registrar.release("neue-app", "hka/app-neue-app") is False


def test_reserve_rejects_malformed_input(registrar):
    with pytest.raises(ValueError):
        registrar.reserve("Neu App", "hka/app-x")
    with pytest.raises(ValueError):
        registrar.reserve("neue-app", "ohne-schrägstrich")


# ── Registry in SQLite (HKA-74): dieselbe Reservierung ─────────────────────────────────────────


@pytest.fixture
def db_registrar(tmp_path):
    from portal.registry.db import DbRegistrar
    from portal.registry.validation import ManifestValidator
    from conftest import ROOT
    roles = ("student", "employee", "professor", "platform-admin")
    validator = ManifestValidator(ROOT / "schemas" / "manifest.schema.json", roles, ())
    return DbRegistrar(tmp_path / "registry.db", validator, roles)


def _manifest(slug: str) -> bytes:
    from conftest import ROOT
    manifest = json.loads((ROOT / "dev" / "manifests" / "antraege.json").read_text(encoding="utf-8"))
    return json.dumps({**manifest, "slug": slug, "roles": ["employee"]}).encode()


def test_db_reserve_binds_the_name_until_the_same_project_registers(db_registrar):
    assert db_registrar.reserve("neue-app", "apps/app-neue-app") is True
    assert db_registrar.reserve("neue-app", "apps/app-neue-app") is False
    with pytest.raises(Rejected) as error:
        db_registrar.register(_manifest("neue-app"), "fremd/app-neue-app")
    assert error.value.code == "PF-202"
    with pytest.raises(Rejected):
        db_registrar.check(_manifest("neue-app"), "fremd/app-neue-app")
    manifest, known = db_registrar.register(_manifest("neue-app"), "apps/app-neue-app")
    assert manifest["slug"] == "neue-app" and known is False
    assert db_registrar.release("neue-app", "apps/app-neue-app") is False      # Reservierung ist abgelöst
    assert db_registrar.reserve("neue-app", "apps/app-neue-app") is False      # schon registriert


def test_db_reserve_refuses_another_owner_and_a_registered_name(db_registrar):
    db_registrar.reserve("neue-app", "apps/app-neue-app")
    with pytest.raises(Rejected) as error:
        db_registrar.reserve("neue-app", "fremd/app-neue-app")
    assert error.value.code == "PF-202"
    db_registrar.register(_manifest("zweite-app"), "andere/app-zweite-app")
    with pytest.raises(Rejected):
        db_registrar.reserve("zweite-app", "apps/app-zweite-app")


def test_db_release_only_for_the_same_owner(db_registrar):
    db_registrar.reserve("neue-app", "apps/app-neue-app")
    assert db_registrar.release("neue-app", "fremd/x") is False
    assert db_registrar.release("neue-app", "apps/app-neue-app") is True
    assert db_registrar.reserve("neue-app", "fremd/app-neue-app") is True     # wieder frei


def test_db_reserve_rejects_malformed_input(db_registrar):
    with pytest.raises(ValueError):
        db_registrar.reserve("Neu App", "apps/app-x")
    with pytest.raises(ValueError):
        db_registrar.reserve("neue-app", "apps/unter/app-x")


def test_db_reservations_do_not_show_up_as_apps(db_registrar):
    db_registrar.reserve("neue-app", "apps/app-neue-app")
    assert db_registrar.entries() == []
