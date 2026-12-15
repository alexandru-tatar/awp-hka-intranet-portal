"""Monitor auf der Statusseite (HKA-85): Prüfverlauf in SQLite, Datensicherung, „Jetzt sichern“."""

import asyncio
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from conftest import login, write_manifest
from fastapi.testclient import TestClient

from portal.app import create_app
from portal.backup import BackupStatus, RunInfo, VolumeStatus, write_backup_status
from portal.core.config import ConfigError, load_config
from portal.registry import Prober, ProbeHistory
from portal.registry.history import HOUR, MIGRATIONS
from portal.service.monitor_service import _spark

T0 = 1_764_550_800  # 2026-12-01 01:00 UTC, volle Stunde


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# ── Prüfverlauf ───────────────────────────────────────────────────────────────

@pytest.fixture
def history(tmp_path):
    clock = Clock(T0)
    h = ProbeHistory(tmp_path / "monitor.db", keep_days=7, clock=clock)
    h.clock = clock
    yield h
    h.close()


def test_history_db_has_migrations_with_user_version(history):
    with sqlite3.connect(history.path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    # Erneutes Öffnen migriert nicht noch einmal und behält die Daten (Neustart des Portals).
    history.record_probe("noten", True, 12)
    again = ProbeHistory(history.path, clock=history.clock)
    assert again.summary(["noten"])["noten"].checks_24h == 1
    again.close()


def test_availability_latency_and_timeline(history):
    for minute in range(60):                                # Stunde 1: alles gut, 10–69 ms
        history.clock.now = T0 - 2 * HOUR + minute * 60
        history.record_probe("noten", True, 10 + minute)
    for minute in range(0, 60, 2):                          # Stunde 2: Hälfte fehlgeschlagen
        history.clock.now = T0 - HOUR + minute * 60
        history.record_probe("noten", minute % 4 == 0, 50 if minute % 4 == 0 else None)
    history.clock.now = T0 + 30
    history.record_probe("noten", False, None)               # aktuelle Stunde: Ausfall

    s = history.summary(["noten", "neu"])["noten"]
    assert s.checks_24h == 91
    assert s.availability_24h == pytest.approx(75 / 91)
    assert s.last_ms == 50 and s.avg_ms_24h == round((sum(range(10, 70)) + 15 * 50) / 75)
    assert len(s.buckets) == 24 and [b.level for b in s.buckets[-3:]] == ["ok", "partial", "down"]
    assert s.buckets[0].level == "none"
    empty = history.summary(["noten", "neu"])["neu"]
    assert empty.availability_24h is None and len(empty.buckets) == 24


def test_events_newest_first_and_prune(history):
    history.record_event("noten", "registering", "healthy")
    history.clock.now += 60
    history.record_event("noten", "healthy", "unhealthy")
    assert [(e.from_state, e.to_state) for e in history.events()] == [("healthy", "unhealthy"),
                                                                       ("registering", "healthy")]
    history.clock.now += 8 * 86400
    history.prune()
    assert history.events() == [] and history.summary(["noten"])["noten"].availability_7d is None


def test_unwritable_history_does_not_break_the_portal(probe_cfg, tmp_path):
    text = probe_cfg.read_text().replace("registry:\n  probe: true\n",
                                         f"registry:\n  probe: true\n  history_db: {tmp_path}/fehlt/monitor.db\n")
    probe_cfg.write_text(text)
    portal = create_app(probe_cfg).state.portal
    assert portal.history is None and portal.prober is not None


# ── Prober schreibt in den Verlauf ────────────────────────────────────────────

def manifest(slug="pruefung", **changes):
    return {"slug": slug, "name": "Prüfungen", "name_en": "Examinations", "category": "Studium",
            "menu": {"label": "Prüfungen", "label_en": "Examinations", "icon": "grades"},
            "roles": ["student"], "version": "1.0.0", **changes}


@pytest.fixture
def probe_cfg(env):
    path = env / "gateway.dev.yml"
    text = path.read_text(encoding="utf-8").replace("state_file: state.yml\n", "")
    path.write_text(text + "\napps:\n  upstream: http://app-{slug}:8080\nregistry:\n  probe: true\n", encoding="utf-8")
    for f in (env / "manifests").glob("*.json"):
        f.unlink()
    return path


def test_prober_records_probes_and_status_changes(probe_cfg, env, tmp_path):
    text = probe_cfg.read_text().replace("registry:\n  probe: true\n",
                                         "registry:\n  probe: true\n  history_db: monitor.db\n  history_days: 7\n")
    probe_cfg.write_text(text)
    down: set[str] = set()

    def apps(request: httpx.Request) -> httpx.Response:
        if request.url.host.removeprefix("app-") in down:
            raise httpx.ConnectError("weg", request=request)
        return httpx.Response(200)

    client = TestClient(create_app(probe_cfg, app_transport=httpx.MockTransport(apps)), follow_redirects=False)
    portal = client.app.state.portal
    assert portal.history is not None and portal.cfg.registry.history_days == 7
    clock = Clock(1000.0)
    prober = Prober(portal.registry, portal.cfg.apps, httpx.MockTransport(apps), monotonic=clock,
                    history=portal.history)
    write_manifest(env, manifest())
    portal.registry.refresh()

    async def drive(seconds: int) -> None:
        for _ in range(seconds):
            clock.now += 1
            await prober.tick()

    asyncio.run(drive(6))                                     # registering -> healthy
    down.add("pruefung")
    asyncio.run(drive(70))                                    # 3 Fehler -> unhealthy
    events = [(e.from_state, e.to_state) for e in portal.history.events()]
    assert events == [("healthy", "unhealthy"), ("registering", "healthy")]
    s = portal.history.summary(["pruefung"])["pruefung"]
    assert s.checks_24h >= 6 and 0 < s.availability_24h < 1 and s.last_ms is not None


# ── Statusseite ───────────────────────────────────────────────────────────────

@pytest.fixture
def backup_env(env):
    """Dev-Konfiguration mit Abschnitt backup und beschreibbarem Ordner requests/."""
    (env / "backup" / "requests").mkdir(parents=True)
    path = env / "gateway.dev.yml"
    path.write_text(path.read_text() + "\nbackup:\n  dir: backup\n  stale_hours: 26\n")
    return env


def write_status(env, **volumes):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    status = BackupStatus(keep_days=14, last_run=RunInfo(started_at=now - timedelta(minutes=5),
                                                         finished_at=now - timedelta(minutes=4), ok=True,
                                                         trigger="timer", volumes_ok=len(volumes)))
    for name, (age_hours, ok) in volumes.items():
        slug = name.removeprefix("app-").removesuffix("-data")
        last_ok = now - timedelta(hours=age_hours) if age_hours is not None else None
        status.volumes[name] = VolumeStatus(slug=slug, last_attempt_at=now, ok=ok, last_ok_at=last_ok,
                                            error=None if ok else "integrity_check fehlgeschlagen",
                                            size_bytes=1234567, files=3, databases=1, integrity="ok")
    write_backup_status(env / "backup" / "status.json", status)


@pytest.fixture
def admin(backup_env):
    client = TestClient(create_app(backup_env / "gateway.dev.yml"), follow_redirects=False)
    return login(client, "admin")


def csrf(client) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/_portal/status").text).group(1)


def row(html: str, slug: str) -> str:
    """Panel einer App."""
    start = html.index(f'<span class="muted small mono">{slug}</span>')
    return html[html.rindex('<li class="tile ', 0, start):html.index("</li>", start)]


def test_page_shows_kpis_and_backup_state_per_app(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (2, True), "app-stundenplan-data": (30, True),
                                "app-nachricht-data": (1, False)})
    html = admin.get("/_portal/status").text
    assert 'class="kpis"' in html and "Anwendungen" in html
    assert "aktuell" in row(html, "noten") and "1,2 MB" in row(html, "noten")
    assert "veraltet" in row(html, "stundenplan")
    assert "fehlgeschlagen" in row(html, "nachricht") and "integrity_check fehlgeschlagen" in row(html, "nachricht")
    assert "keine Sicherung" in row(html, "antraege")
    assert "Bei 5 Anwendung(en) fehlt eine aktuelle Sicherung." in html
    assert 'href="/_portal/status/noten"' in html
    assert 'src="/_portal/status/monitor.js"' in html


def test_dashboard_shows_situation_timelines_and_response_curve(admin, history):
    """Lagebanner, Zeitleiste aller Apps und Antwortzeit-Kurve aus dem Prüfverlauf; ohne Inline-Styles (CSP)."""
    service = admin.app.state.portal.monitor_service
    service._history = history
    service._clock = lambda: datetime.fromtimestamp(history.now(), timezone.utc)
    for hour, ok in ((3, True), (2, True), (1, False)):
        history.clock.now = T0 - hour * HOUR
        history.record_probe("raumbuchung", ok, 40 if ok else None)
        history.record_probe("noten", True, 20)
    history.record_event("raumbuchung", "healthy", "unhealthy")
    history.clock.now = T0
    html = admin.get("/_portal/status").text
    assert "hero--bad" in html and "1 Anwendung gestört" in html and "Beginn vor 1 Std." in html
    assert "2 Prüfungen, 1 fehlgeschlagen" in html                                   # alle Apps zusammen
    assert 'class="plot__line"' in row(html, "raumbuchung") and "Ø 40 ms" in row(html, "raumbuchung")
    assert 'class="plot__line"' not in row(html, "antraege")                              # nie geprüft
    assert "Langsamste Antwort (p95) · Raumbuchung" in html
    assert "style=" not in html
    # Das Banner zeigt immer die Gesamtlage, auch wenn die Suche die gestörte App ausblendet.
    assert "1 Anwendung gestört" in admin.get("/_portal/status?q=noten").text


def test_spark_breaks_at_hours_without_measurement():
    assert _spark([None, None]) is None
    assert _spark([10, None, 5, 10]).count("M") == 2
    assert _spark([10, None, 5, 10], area=True).count("Z") == 2


def test_problems_come_first_and_filters_work(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (1, True), "app-stundenplan-data": (1, True),
                                "app-antraege-data": (1, True), "app-nachricht-data": (1, True)})
    html = admin.get("/_portal/status").text
    order = re.findall(r'<span class="muted small mono">([a-z-]+)</span>', html)
    assert order[:2] == ["raumbuchung", "abschlussarbeiten"]   # gestört, wird geprüft (dev/state.yml)
    problems = admin.get("/_portal/status?filter=problems").text
    assert re.findall(r'<span class="muted small mono">([a-z-]+)</span>', problems) == ["raumbuchung", "abschlussarbeiten"]
    backup = admin.get("/_portal/status?filter=backup").text
    assert re.findall(r'<span class="muted small mono">([a-z-]+)</span>', backup) == ["raumbuchung", "abschlussarbeiten"]
    found = admin.get("/_portal/status?q=Noten").text
    assert re.findall(r'<span class="muted small mono">([a-z-]+)</span>', found) == ["noten"]
    assert "Keine Anwendung passt" in admin.get("/_portal/status?q=gibtsnicht").text
    assert admin.get("/_portal/status?filter=<script>").status_code == 200


def test_request_backup_for_one_app_creates_a_request_file(admin, backup_env, caplog):
    token = csrf(admin)
    r = admin.post("/_portal/status/backup", data={"csrf": token, "slug": "noten"})
    assert r.status_code == 303
    assert re.fullmatch(r"/_portal/status\?notice=backup_requested&target=noten&since=\d+", r.headers["location"])
    assert (backup_env / "backup" / "requests" / "noten").exists()
    assert "admin_action action=backup_request target=noten" in caplog.text
    r = admin.post("/_portal/status/backup", data={"csrf": token, "slug": "noten"})
    assert "notice=backup_already_requested&target=noten" in r.headers["location"]
    html = admin.get("/_portal/status").text
    assert "angefordert" in row(html, "noten") and "disabled" in row(html, "noten")


def test_request_backup_for_all(admin, backup_env):
    r = admin.post("/_portal/status/backup", data={"csrf": csrf(admin), "slug": "_all"})
    assert r.status_code == 303 and (backup_env / "backup" / "requests" / "_all").exists()


def test_request_backup_needs_csrf_admin_and_known_app(admin, backup_env):
    assert admin.post("/_portal/status/backup", data={"csrf": "falsch", "slug": "noten"}).status_code == 400
    token = csrf(admin)
    for bad in ("gibtsnicht", "../etc", "", "Noten"):
        assert admin.post("/_portal/status/backup", data={"csrf": token, "slug": bad}).status_code == 404
    assert list((backup_env / "backup" / "requests").iterdir()) == []
    admin.cookies.clear()
    login(admin, "alexandru")
    assert admin.post("/_portal/status/backup", data={"csrf": token, "slug": "noten"}).status_code in (400, 403)
    assert admin.get("/_portal/status/monitor.js").status_code == 403


def test_request_backup_without_requests_dir_says_so(admin, backup_env):
    token = csrf(admin)
    (backup_env / "backup" / "requests").rmdir()
    r = admin.post("/_portal/status/backup", data={"csrf": token, "slug": "noten"})
    assert r.status_code == 503 and "hka-app-backup now" in r.text
    assert "Jetzt sichern" not in admin.get("/_portal/status").text


def test_monitor_script_is_served_as_javascript(admin):
    r = admin.get("/_portal/status/monitor.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert "data-monitor-body" in r.text


def test_without_backup_section_no_backup_column(client):
    login(client, "admin")
    html = client.get("/_portal/status").text
    assert "Jetzt sichern" not in html and "Sicherung" not in html and 'class="kpis"' in html
    assert "registry.history_db" in html


def test_page_in_english(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (2, True)})
    html = admin.get("/_portal/status", headers={"Accept-Language": "en"}).text
    assert "Operating status" in html and "Back up now" in html and "current" in row(html, "noten")


# ── Konfiguration ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("snippet, message", [
    ("registry:\n  history_db: monitor.db\n", "history_db needs probe"),
    ("backup:\n  stale_hours: 0\n", "stale_hours"),
    ("backup:\n  wohin: x\n", "unknown backup key"),
])
def test_config_is_checked(env, snippet, message):
    path = env / "gateway.dev.yml"
    path.write_text(path.read_text().replace("registry:\n  owners_file: owners.json\n  admin_write: true\n  audit_db: audit.db\n", "")
                    + "\n" + snippet)
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_config_backup_paths(backup_env):
    cfg = load_config(backup_env / "gateway.dev.yml")
    assert cfg.backup.status_file == (backup_env / "backup" / "status.json").resolve()
    assert cfg.backup.requests_dir == (backup_env / "backup" / "requests").resolve()


# ── Detailseite und Navigation ────────────────────────────────────────────────

def test_detail_page_shows_build_backup_and_history(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (2, True)})
    html = admin.get("/_portal/status/noten").text
    assert "Meine Noten" in html and 'aria-current="page">Meine Noten' in html          # Brotkrumen
    assert 'data-src="/apps/noten/status"' in html and "Laufender Stand" in html          # HKA-71
    assert "app-noten-data" in html and "1,2 MB" in html and "hka-app-backup restore noten" in html
    assert 'href="/apps/noten/"' in html and "Jetzt sichern" in html
    assert "style=" not in html                                                            # CSP: keine Inline-Styles


def test_detail_page_links_commit_to_the_owner_repository(env, backup_env):
    (env / "owners.json").write_text('{"noten": "alexandru-tatar/app-noten"}')
    client = login(TestClient(create_app(backup_env / "gateway.dev.yml"), follow_redirects=False), "admin")
    html = client.get("/_portal/status/noten").text
    assert 'data-repo="https://github.com/alexandru-tatar/app-noten"' in html


def test_detail_page_is_admin_only_and_unknown_app_is_404(admin):
    assert admin.get("/_portal/status/gibtsnicht").status_code == 404
    admin.cookies.clear()
    login(admin, "alexandru")
    r = admin.get("/_portal/status/noten")
    assert r.status_code == 403 and "<html" in r.text                                   # 403-Seite des Portals


def test_backup_from_detail_page_returns_there(admin):
    r = admin.post("/_portal/status/backup", data={"csrf": csrf(admin), "slug": "noten", "back": "detail"})
    assert r.headers["location"].startswith("/_portal/status/noten?notice=backup_requested&target=noten&since=")
    html = admin.get(r.headers["location"]).text
    assert "data-backup-progress" in html and "Sicherung für Meine Noten" in html


def _progress(client, target, since):
    r = client.get(f"/_portal/status/backup/progress?target={target}&since={int(since.timestamp())}")
    assert r.headers["cache-control"] == "no-store"
    return r


def test_progress_box_follows_the_backup_until_it_is_done(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (30, True)})          # alte Sicherung, vor der Anforderung
    r = admin.post("/_portal/status/backup", data={"csrf": csrf(admin), "slug": "noten"})
    html = admin.get(r.headers["location"]).text
    assert html.index("data-backup-progress") < html.index("data-monitor-body")   # Neuladen ersetzt sie nicht
    assert "Die Sicherung ist angefordert" not in html                             # keine doppelte Meldung
    since = datetime.now(timezone.utc) + timedelta(seconds=10)                    # nach dem letzten Versuch
    assert _progress(admin, "noten", since).json()["state"] == "waiting"           # Anforderung liegt noch da
    (backup_env / "backup" / "requests" / "noten").unlink()                        # die VM holt sie ab
    assert _progress(admin, "noten", since).json()["state"] == "waiting"           # alte Sicherung zählt nicht
    write_status(backup_env, **{"app-noten-data": (0, True)})                      # neuer Versuch, erfolgreich
    data = _progress(admin, "noten", since - timedelta(seconds=20)).json()
    assert data["state"] == "done" and data["title"] == "Sicherung für Meine Noten erfolgreich"
    assert "3 Dateien" in data["detail"] and "1,2 MB" in data["detail"] and "1 DB geprüft" in data["detail"]


def test_progress_reports_failure_all_apps_and_bad_input(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (5, False)})
    since = datetime.now(timezone.utc) - timedelta(minutes=1)
    data = _progress(admin, "noten", since).json()
    assert data["state"] == "failed" and data["detail"] == "integrity_check fehlgeschlagen"
    data = _progress(admin, "_all", datetime.now(timezone.utc) - timedelta(minutes=10)).json()
    assert data["state"] == "done" and "alle Anwendungen" in data["title"]
    assert _progress(admin, "gibtsnicht", since).status_code == 404
    assert "data-backup-progress" not in admin.get("/_portal/status?target=noten&since=1").text   # alter Link
    assert "data-backup-progress" not in admin.get("/_portal/status?target=../x&since=%d" % since.timestamp()).text
    admin.cookies.clear()
    login(admin, "alexandru")
    assert _progress(admin, "noten", since).status_code == 403


def test_progress_in_english(admin, backup_env):
    write_status(backup_env, **{"app-noten-data": (0, True)})
    admin.cookies.set("portal_lang", "en")
    data = admin.get("/_portal/status/backup/progress?target=noten&since=%d"
                     % (datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp(),
                     headers={"Accept-Language": "en"}).json()
    assert data["state"] == "done" and data["title"].startswith("Backup of") and "completed" in data["title"]


def test_detail_page_with_history_has_seven_days(probe_cfg, env, tmp_path):
    text = probe_cfg.read_text().replace("registry:\n  probe: true\n", "registry:\n  probe: true\n  history_db: monitor.db\n")
    probe_cfg.write_text(text)
    write_manifest(env, manifest())
    client = login(TestClient(create_app(probe_cfg), follow_redirects=False), "admin")
    portal = client.app.state.portal
    portal.registry.refresh()
    portal.history.record_probe("pruefung", True, 20)
    html = client.get("/_portal/status/pruefung").text
    assert html.count('class="days__item"') == 7 and html.count('class="timeline__bar') == 24
    assert "Verfügbarkeit (7 Tage)" in html


def test_platform_menu_only_for_admins(client):
    login(client, "admin")
    home = client.get("/").text
    assert 'href="/_portal/status"' in home and 'href="/_portal/admin"' in home and "Plattform" in home
    assert 'class="site-header__user"' in home
    header = home[home.index('class="site-header'):home.index("</header>")]
    assert "/_portal/admin" not in header                                                 # nicht mehr im Kopf
    status = client.get("/_portal/status").text
    assert 'href="/_portal/status" aria-current="page"' in status
    client.cookies.clear()
    login(client, "alexandru")
    assert "/_portal/status" not in client.get("/").text and "Plattform" not in client.get("/").text
