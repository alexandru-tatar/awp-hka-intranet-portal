"""Registry in SQLite (HKA-74): Daten überstehen Neustarts, Migration, Ablehnung ohne Änderung, Backup."""

import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import login
from portal.app import create_app
from portal.core.config import load_config
from portal.registry import ManifestValidator, Registry
from portal.registry.__main__ import main
from portal.registry.db import SCHEMA_VERSION, DatabaseTooNew, DbRegistrar, SqliteSource, backup, connect
from portal.registry.registration import NotRegistered, Rejected

OWNER = "alexandru-tatar/pruefungen"
GOOD = {"slug": "pruefung", "name": "Prüfungen", "name_en": "Examinations", "category": "Studium",
        "menu": {"label": "Prüfungen", "label_en": "Examinations", "icon": "grades"}, "roles": ["student"],
        "version": "1.0.0"}
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def cfg_path(env) -> Path:
    """Konfiguration mit ``registry.db``; der Manifest-Ordner bleibt nur Quelle für ``migrate``."""
    path = env / "gateway.dev.yml"
    (env / "registry").mkdir()
    text = path.read_text(encoding="utf-8").split("\nregistry:")[0].rstrip("\n")
    path.write_text(text + "\nregistry:\n  db: registry/registry.db\n  owners_file: registry/owners.json\n"
                    "  admin_write: true\n", encoding="utf-8")
    return path


@pytest.fixture
def db(env) -> Path:
    return env / "registry" / "registry.db"


def run(cfg_path, *args, manifest=None, owner=OWNER):
    """``python -m portal.registry`` aufrufen; ``owner`` nur bei Befehlen, die ihn brauchen.

    :return: Exit-Code, Standardausgabe, Fehlerausgabe
    """
    argv = [*args, "--config", str(cfg_path)]
    if args[0] in ("check", "register", "remove"):
        argv += ["--owner", owner]
    raw = manifest if isinstance(manifest, bytes) else json.dumps(manifest or {}).encode()
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, io.BytesIO(raw), out, err, now=lambda: NOW)
    return code, out.getvalue(), err.getvalue()


def rows(db: Path) -> dict[str, list[tuple]]:
    """Inhalt aller Tabellen, zum Vergleich vorher/nachher."""
    with sqlite3.connect(db) as conn:
        return {table: conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in ("apps", "audit")}


def registrar(cfg_path, **kwargs) -> DbRegistrar:
    cfg = load_config(cfg_path)
    return DbRegistrar(cfg.registry.db, ManifestValidator(cfg.schema_path, cfg.role_vocabulary, cfg.adapter_scopes),
                       cfg.role_vocabulary, now=lambda: NOW, **kwargs)


def menu(cfg_path) -> str:
    """Ein frisch gestartetes Portal (wie nach einem Neustart) als Studierende/r öffnen und die Startseite liefern."""
    client = login(TestClient(create_app(cfg_path), follow_redirects=False), "david")
    response = client.get("/")
    assert response.status_code == 200
    return response.text


# --- Schema (03 §11, REG1–REG3, REG17) ---

def test_schema_is_created_once_with_wal(tmp_path):
    path = tmp_path / "registry.db"
    connect(path).close()
    conn = connect(path)                                 # zweites Öffnen: nichts mehr zu tun
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 3
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} >= {
        "apps", "audit", "reservations"}
    conn.close()


def test_existing_version_1_database_gets_the_reservations_table(tmp_path):
    """HKA-177: Eine Datenbank von HKA-74 (Version 1) bekommt beim Öffnen nur die neue Tabelle, die Apps bleiben."""
    from portal.registry.db import MIGRATIONS
    path = tmp_path / "registry.db"
    old = sqlite3.connect(path, isolation_level=None)
    for statement in MIGRATIONS[0]:
        old.execute(statement)
    old.execute("INSERT INTO apps (slug, manifest_json, version, owner_repo, registered_at, updated_at)"
                " VALUES ('noten', '{}', '1.0.0', 'konto/app-noten', 't', 't')")
    old.execute("PRAGMA user_version = 1")
    old.close()
    conn = connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert conn.execute("SELECT owner_repo FROM apps WHERE slug = 'noten'").fetchone()[0] == "konto/app-noten"
    assert conn.execute("SELECT count(*) FROM reservations").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("slug, ok", [
    ("Ab", False), ("a", False), ("1abc", False), ("a_b", False), ("a" * 32, False), ("noten", True), ("a1-b", True),
])
def test_slug_check_in_the_database(tmp_path, slug, ok):
    conn = connect(tmp_path / "registry.db")
    insert = ("INSERT INTO apps (slug, manifest_json, version, registered_at, updated_at) "
              "VALUES (?, '{}', '1.0.0', 'x', 'x')")
    if ok:
        conn.execute(insert, (slug,))
    else:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, (slug,))
    conn.close()


def test_audit_is_append_only(tmp_path):
    conn = connect(tmp_path / "registry.db")
    conn.execute("INSERT INTO audit (ts, actor, action) VALUES ('t', 'a', 'x')")
    for statement in ("UPDATE audit SET actor = 'b'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(statement)
    conn.close()


def test_newer_database_is_refused(tmp_path):
    path = tmp_path / "registry.db"
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(DatabaseTooNew):
        connect(path)


# --- AK1: Registrierung übersteht den Neustart ---

def test_ak1_registered_app_is_in_the_menu_after_restart(cfg_path, db):
    assert "Prüfungen" not in menu(cfg_path)
    code, out, err = run(cfg_path, "register", manifest=GOOD)
    assert (code, err) == (0, "") and "Neu registriert" in out
    assert "Prüfungen" in menu(cfg_path)                 # neues Portal = Neustart
    assert "Prüfungen" in menu(cfg_path)                 # und noch einmal
    assert rows(db)["apps"][0][:4] == ("pruefung", json.dumps(GOOD, ensure_ascii=False), "1.0.0", OWNER)


def test_ak1_running_portal_takes_the_app_over_without_restart(cfg_path):
    cfg = load_config(cfg_path)
    validator = ManifestValidator(cfg.schema_path, cfg.role_vocabulary, cfg.adapter_scopes)
    registry = Registry(SqliteSource(cfg.registry.db, validator, probe=True), keep_status=True)
    registry.reload()
    assert "pruefung" not in registry.refresh().apps
    run(cfg_path, "register", manifest=GOOD)
    app = registry.refresh().apps["pruefung"]
    assert app.status == "registering" and app.last_deployed_at == "2026-12-14 09:00:00 UTC"
    run(cfg_path, "remove", "pruefung")
    assert "pruefung" not in registry.refresh().apps


def test_register_again_updates_and_keeps_registered_at(cfg_path, db):
    run(cfg_path, "register", manifest=GOOD)
    code, out, _ = run(cfg_path, "register", manifest={**GOOD, "version": "1.1.0"})
    assert code == 0 and "Aktualisiert" in out
    (row,) = rows(db)["apps"]
    assert row[2] == "1.1.0" and row[4] == NOW.isoformat()
    assert [r[3] for r in rows(db)["audit"]] == ["app_put", "app_put"]


# --- AK2: Migration aus dem alten Manifest-Ordner ---

def test_ak2_migration_takes_over_all_valid_apps_once(cfg_path, env, db):
    manifests = env / "manifests"
    expected = sorted(json.loads(p.read_text(encoding="utf-8"))["slug"] for p in manifests.glob("*.json"))
    (manifests / "kaputt.json").write_text("{", encoding="utf-8")
    (manifests / "doppelt.json").write_text((manifests / "noten.json").read_text(encoding="utf-8"), encoding="utf-8")
    (env / "registry" / "owners.json").write_text(json.dumps({"noten": "hka/noten", "alt": "hka/alt"}), encoding="utf-8")
    (env / "registry" / "retired.json").write_text(json.dumps({"alt": "2026-12-01T00:00:00+00:00"}), encoding="utf-8")

    code, out, err = run(cfg_path, "migrate")
    assert (code, err) == (0, "")
    assert f"OK: {len(expected) + 1} übernommen, 0 schon vorhanden, 2 übersprungen." in out
    assert "kaputt.json" in out and "steht schon in einer anderen Datei" in out
    entries = {e.slug: e for e in registrar(cfg_path).entries()}
    assert sorted(slug for slug, e in entries.items() if e.retired_at is None) == expected
    assert entries["noten"].owner == "hka/noten" and entries["antraege"].owner is None   # von Hand eingerichtet
    assert entries["alt"].retired_at == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert sorted(Registry(SqliteSource(db, _validator(cfg_path))).reload().apps) == expected

    before = rows(db)
    code, out, _ = run(cfg_path, "migrate")                # zweiter Lauf: nichts ändert sich
    assert code == 0 and f"OK: 0 übernommen, {len(expected) + 1} schon vorhanden" in out
    assert rows(db) == before


def test_ak2_migrated_names_keep_owner_and_cooldown(cfg_path, env):
    (env / "registry" / "owners.json").write_text(json.dumps({"noten": "hka/noten", "alt": "hka/alt"}), encoding="utf-8")
    (env / "registry" / "retired.json").write_text(json.dumps({"alt": "2026-12-01T00:00:00+00:00"}), encoding="utf-8")
    run(cfg_path, "migrate")
    noten = json.loads((env / "manifests" / "noten.json").read_text(encoding="utf-8"))
    assert run(cfg_path, "register", manifest=noten, owner="fremd/noten")[0] == 1                 # PF-202
    assert run(cfg_path, "register", manifest=noten, owner="hka/noten")[0] == 0
    alt = {**GOOD, "slug": "alt"}
    code, _, err = run(cfg_path, "register", manifest=alt, owner="fremd/alt")
    assert code == 1 and "PF-202" in err and "gesperrt" in err                                    # Sperrfrist 90 Tage
    antraege = json.loads((env / "manifests" / "antraege.json").read_text(encoding="utf-8"))
    code, _, err = run(cfg_path, "register", manifest=antraege)
    assert code == 1 and "keinen Besitzer" in err                                                 # von Hand eingerichtet


def test_migrate_and_backup_need_registry_db(env):
    code, _, err = run(env / "gateway.dev.yml", "migrate")
    assert code == 3 and "registry.db fehlt" in err


# --- AK3: ungültiges Manifest ändert nichts ---

@pytest.mark.parametrize("manifest", [
    {**GOOD, "roles": ["unbekannt"]},
    {k: v for k, v in GOOD.items() if k != "version"},
    b"{kein json",
])
def test_ak3_invalid_manifest_is_rejected_and_database_unchanged(cfg_path, db, manifest):
    run(cfg_path, "register", manifest={**GOOD, "slug": "vorher"})
    before = rows(db)
    code, out, err = run(cfg_path, "register", manifest=manifest)
    assert code == 1 and out == "" and "PF-104" in err
    assert rows(db) == before


def test_ak3_foreign_owner_is_rejected_and_database_unchanged(cfg_path, db):
    run(cfg_path, "register", manifest=GOOD)
    before = rows(db)
    code, _, err = run(cfg_path, "register", manifest={**GOOD, "version": "2.0.0"}, owner="fremd/repo")
    assert code == 1 and "PF-202" in err
    assert rows(db) == before


def test_running_write_gives_pf204_and_changes_nothing(cfg_path, db):
    reg = registrar(cfg_path, lock_timeout=0.2)
    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(Rejected) as caught:
            reg.register(json.dumps(GOOD).encode(), OWNER)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert caught.value.code == "PF-204"
    assert rows(db)["apps"] == []
    reg.register(json.dumps(GOOD).encode(), OWNER)       # Sperre frei: geht


# --- Verwalten (HKA-56) auf der Datenbank ---

def test_remove_keeps_owner_and_same_owner_may_register_again(cfg_path):
    run(cfg_path, "register", manifest=GOOD)
    assert run(cfg_path, "remove", "pruefung", owner="fremd/repo")[0] == 1
    code, out, _ = run(cfg_path, "remove", "pruefung")
    assert code == 0 and "Stillgelegt" in out
    assert run(cfg_path, "remove", "pruefung")[0] == 1                       # schon stillgelegt
    (entry,) = registrar(cfg_path).entries()
    assert (entry.owner, entry.version, entry.retired_at) == (OWNER, None, NOW)
    assert run(cfg_path, "register", manifest={**GOOD, "slug": "pruefung"}, owner="fremd/repo")[0] == 1
    assert run(cfg_path, "register", manifest=GOOD)[0] == 0
    code, out, _ = run(cfg_path, "list")
    assert code == 0 and OWNER in out and "1.0.0" in out


def test_other_owner_may_take_the_name_after_the_cooldown(cfg_path):
    run(cfg_path, "register", manifest=GOOD)
    run(cfg_path, "remove", "pruefung")
    later = registrar(cfg_path)
    later._now = lambda: NOW + timedelta(days=91)
    _, known = later.register(json.dumps(GOOD).encode(), "neu/repo")
    assert not known and later.entries()[0].owner == "neu/repo"


def test_admin_sets_roles_and_removes(cfg_path, db):
    reg = registrar(cfg_path)
    reg.register(json.dumps(GOOD).encode(), OWNER)
    assert reg.set_roles("pruefung", ["employee", "student"]) == ["student"]     # Rollen vorher, fürs Protokoll
    assert json.loads(rows(db)["apps"][0][1])["roles"] == ["employee", "student"]
    reg.remove_as_admin("pruefung")
    with pytest.raises(NotRegistered):
        reg.set_roles("pruefung", ["student"])
    assert [r[2:4] for r in rows(db)["audit"]] == [(OWNER, "app_put"), ("admin", "roles_set"), ("admin", "app_retire")]


def test_admin_page_uses_the_database(cfg_path):
    registrar(cfg_path).register(json.dumps(GOOD).encode(), OWNER)
    client = login(TestClient(create_app(cfg_path), follow_redirects=False), "admin")
    page = client.get("/_portal/admin")
    assert page.status_code == 200 and "pruefung" in page.text and OWNER in page.text



def test_admin_change_with_database_lands_in_the_audit_log(cfg_path):
    """Mit ``registry.db`` stehen im Änderungsprotokoll (HKA-141) die alten Rollen, nicht „gab es nicht“."""
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8") + "  audit_db: registry/audit.db\n", encoding="utf-8")
    registrar(cfg_path).register(json.dumps(GOOD).encode(), OWNER)
    client = login(TestClient(create_app(cfg_path), follow_redirects=False), "admin")
    csrf = client.get("/_portal/admin").text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    r = client.post("/_portal/admin/apps/pruefung/roles", data={"csrf": csrf, "roles": ["student", "employee"]})
    assert r.status_code == 303
    [entry] = client.app.state.portal.audit.entries()
    assert (entry.action, entry.object, entry.old_value, entry.new_value) == (
        "app_roles", "pruefung", ("student",), ("employee", "student"))


# --- AK4: Backup ---

def test_ak4_backup_writes_a_readable_copy_while_running(cfg_path, db, tmp_path):
    run(cfg_path, "register", manifest=GOOD)
    reader = connect(db)                                 # laufende Registry: offene Verbindung
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM apps").fetchall()
    target = tmp_path / "registry-2026-12-14.db"
    try:
        code, out, err = run(cfg_path, "backup", str(target))
    finally:
        reader.execute("ROLLBACK")
        reader.close()
    assert (code, err) == (0, "") and "1 Apps" in out
    with sqlite3.connect(target) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT slug, owner_repo FROM apps").fetchall() == [("pruefung", OWNER)]
    assert rows(target) == rows(db)
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_ak4_restore_from_backup_gives_the_same_menu(cfg_path, db, tmp_path):
    run(cfg_path, "register", manifest=GOOD)
    target = tmp_path / "copy.db"
    backup(db, target)
    run(cfg_path, "remove", "pruefung")
    assert "Prüfungen" not in menu(cfg_path)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db}{suffix}").unlink(missing_ok=True)
    target.replace(db)
    assert "Prüfungen" in menu(cfg_path)


def test_backup_without_database_is_a_broken_operation(cfg_path, tmp_path):
    code, _, err = run(cfg_path, "backup", str(tmp_path / "x.db"))
    assert code == 3 and "gibt es nicht" in err


# --- Konfiguration ---

def test_vm_config_uses_the_database(env):
    text = (env / "gateway.vm.yml").read_text(encoding="utf-8")
    assert "db: /var/lib/portal/registry/registry.db" in text


def _validator(cfg_path) -> ManifestValidator:
    cfg = load_config(cfg_path)
    return ManifestValidator(cfg.schema_path, cfg.role_vocabulary, cfg.adapter_scopes)
