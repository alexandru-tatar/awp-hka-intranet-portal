"""Datensicherung der App-Volumes (HKA-85): Kern ``portal.backup`` ohne Docker."""

import base64
import hashlib
import json
import os
import random
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from portal.backup import ALL, BackupRequests, read_backup_status, slug_of_volume
from portal.backup.__main__ import main
from portal.backup import engine
from portal.backup.engine import BackupError, RestoreIncompleteError, latest_archive, prune, restore_volume, \
    run_backup, run_dirs, verify_archive

T0 = datetime(2026, 12, 1, 1, 30, tzinfo=timezone.utc)


def make_db(path: Path, rows: int = 3, *, wal: bool = True) -> sqlite3.Connection:
    """Datenbank wie eine App sie anlegt; die Verbindung bleibt offen (App läuft)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS note (id INTEGER PRIMARY KEY, text TEXT)")
    conn.executemany("INSERT INTO note (text) VALUES (?)", [(f"Eintrag {i}",) for i in range(rows)])
    conn.commit()
    return conn


@pytest.fixture
def vm(tmp_path):
    """Ordner wie im Backup-Container: /src/<volume>, /backups, /shared/status.json."""
    class VM:
        src = tmp_path / "src"
        out = tmp_path / "backups"
        status = tmp_path / "shared" / "status.json"

        def volume(self, name: str) -> Path:
            path = self.src / name
            path.mkdir(parents=True, exist_ok=True)
            return path

        def run(self, *, at: datetime = T0, keep_days: int = 14, **kwargs):
            return run_backup(self.src, self.out, self.status, keep_days=keep_days, clock=lambda: at, **kwargs)

    return VM()


@pytest.mark.parametrize("volume, slug", [
    ("app-noten-data", "noten"), ("app-raum-buchung-data", "raum-buchung"), ("app-noten_db", "noten"),
    ("app-my-data-data", "my-data"), ("hka-adapter-data", None), ("app-x-data", None), ("app-noten", None),
    ("gateway-redis", None), ("app-../etc-data", None), ("app-Noten-data", None),
])
def test_only_app_volumes_count(volume, slug):
    assert slug_of_volume(volume) == slug


def test_ak3_sqlite_is_copied_consistently_while_the_app_writes(vm):
    """Online-Backup-API: die offene WAL-Datenbank (Daten noch in -wal) landet vollständig im Archiv."""
    conn = make_db(vm.volume("app-noten-data") / "app.db", rows=50)
    (vm.src / "app-noten-data" / "uploads").mkdir()
    (vm.src / "app-noten-data" / "uploads" / "a.txt").write_text("Hallo")
    assert (vm.src / "app-noten-data" / "app.db-wal").exists()

    result = vm.run()
    conn.close()

    assert result.ok and result.errors == {}
    archive = latest_archive(vm.out, "app-noten-data")
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "app.db" in names and "uploads/a.txt" in names
    assert not any(n.endswith(("-wal", "-shm")) for n in names)
    assert verify_archive(archive) == {"app.db": "ok"}


def test_idle_wal_database_is_backed_up_and_the_app_can_write_afterwards(vm):
    """HKA-152 AK1, AK2: keine offene Verbindung, WAL-Datenbank: Sicherung gelingt, -wal/-shm gehören dem Besitzer der DB.

    Dass der Sicherungs-Container dafür ``DAC_OVERRIDE`` braucht (Ordner der App für root ohne Capability nicht
    beschreibbar), prüft ``test_backup_script.py`` und die Probe mit Docker; als Nicht-root ist es hier nicht nachstellbar.
    """
    from portal.backup.engine import read_archive_info
    volume = vm.volume("app-noten-data")
    make_db(volume / "app.db", rows=5).close()
    assert not (volume / "app.db-wal").exists()

    result = vm.run()

    assert result.ok
    assert read_archive_info(latest_archive(vm.out, "app-noten-data")).integrity == {"app.db": "ok"}
    owner = (volume / "app.db").stat()
    for suffix in ("-wal", "-shm"):
        side = volume / f"app.db{suffix}"
        if side.exists():
            assert (side.stat().st_uid, side.stat().st_gid) == (owner.st_uid, owner.st_gid)
    with sqlite3.connect(volume / "app.db") as conn:
        conn.execute("INSERT INTO note (text) VALUES ('danach')")


def test_ak2_ak3_restore_brings_back_the_data_and_passes_integrity_check(vm, tmp_path):
    make_db(vm.volume("app-noten-data") / "app.db", rows=7).close()
    vm.run()
    dest = tmp_path / "restored"
    dest.mkdir()
    (dest / "alt.txt").write_text("muss weg")

    results = restore_volume(latest_archive(vm.out, "app-noten-data"), dest)

    assert results == {"app.db": "ok"}
    assert not (dest / "alt.txt").exists()
    with sqlite3.connect(dest / "app.db") as conn:
        assert conn.execute("SELECT count(*) FROM note").fetchone()[0] == 7


def test_corrupt_database_fails_the_run_and_leaves_no_archive(vm):
    vol = vm.volume("app-kaputt-data")
    make_db(vol / "app.db", rows=200, wal=False).close()
    data = bytearray((vol / "app.db").read_bytes())
    data[4096:8192] = b"\xff" * 4096    # Seite 2 überschreiben, Kopf bleibt (wird als SQLite erkannt)
    (vol / "app.db").write_bytes(bytes(data))
    make_db(vm.volume("app-gut-data") / "app.db").close()

    result = vm.run()

    assert not result.ok and "app-kaputt-data" in result.errors and "app-gut-data" in result.archives
    assert latest_archive(vm.out, "app-kaputt-data") is None
    status = read_backup_status(vm.status)
    assert status.volumes["app-kaputt-data"].ok is False and status.volumes["app-kaputt-data"].last_ok_at is None
    assert status.volumes["app-gut-data"].ok is True
    assert status.last_run.ok is False and status.last_run.volumes_failed == 1


def test_tampered_archive_is_refused_on_restore(vm, tmp_path):
    (vm.volume("app-noten-data") / "a.txt").write_text("x")
    vm.run()
    archive = latest_archive(vm.out, "app-noten-data")
    archive.write_bytes(archive.read_bytes() + b"x")
    with pytest.raises(BackupError, match="Prüfsumme"):
        restore_volume(archive, tmp_path)


def broken_archive(vm, how: str) -> Path:
    """Echte Sicherung, danach beschädigt, mit neu geschriebener Prüfsumme (die Prüfsumme meldet also nichts).

    ``truncated`` wirft beim Entpacken ``EOFError``, ``flipped`` (4 KiB mitten im gepackten Strom gedreht) in der Regel
    ``zlib.error``; beide sind weder ``OSError`` noch ``tarfile.TarError``.
    """
    volume = vm.volume("app-noten-data")
    make_db(volume / "app.db").close()
    # Packbar, aber nicht winzig: Base64 von festen Zufallsbytes (gleiche Daten bei jedem Lauf).
    (volume / "daten.txt").write_bytes(base64.b64encode(random.Random(7).randbytes(300_000)))
    vm.run()
    archive = latest_archive(vm.out, "app-noten-data")
    data = bytearray(archive.read_bytes())
    if how == "truncated":
        data = data[: len(data) // 2]
    else:
        start = len(data) // 3
        for i in range(start, start + 4096):
            data[i] ^= 0xFF
    archive.write_bytes(bytes(data))
    meta = archive.with_name("app-noten-data.json")
    info = json.loads(meta.read_text(encoding="utf-8"))
    info["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    meta.write_text(json.dumps(info), encoding="utf-8")
    return archive


@pytest.mark.parametrize("how", ["truncated", "flipped"])
def test_broken_archive_with_matching_checksum_raises_backup_error(vm, tmp_path, how):
    archive = broken_archive(vm, how)
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(BackupError, match="entpacken nicht möglich"):
        restore_volume(archive, dest)
    with pytest.raises(BackupError, match="entpacken nicht möglich"):
        verify_archive(archive)


@pytest.mark.parametrize("how", ["truncated", "flipped"])
def test_cli_reports_a_broken_archive_in_german_without_traceback(vm, tmp_path, capsys, how):
    broken_archive(vm, how)
    assert main(["verify", "--out", str(vm.out)]) == 1
    out = capsys.readouterr()
    assert "FEHLER entpacken nicht möglich" in out.out
    assert "Traceback" not in out.out + out.err

    dest = tmp_path / "dest"
    dest.mkdir()
    assert main(["restore", "--out", str(vm.out), "--volume", "app-noten-data", "--dest", str(dest)]) == 1
    out = capsys.readouterr()
    assert "app-noten-data: entpacken nicht möglich" in out.err
    assert "Traceback" not in out.out + out.err


@pytest.mark.parametrize("how", ["truncated", "flipped"])
def test_restore_of_an_unreadable_archive_leaves_the_volume_untouched(vm, tmp_path, how):
    """HKA-154 AK1: Prüfsumme passt, Archiv ist kaputt. Das Archiv wird vor dem Löschen gelesen, nichts geht verloren."""
    archive = broken_archive(vm, how)
    dest = tmp_path / "dest"
    (dest / "dateien").mkdir(parents=True)
    (dest / "app.db").write_text("alt")
    (dest / "dateien" / "a.txt").write_text("noch da")

    with pytest.raises(BackupError, match="entpacken nicht möglich") as caught:
        restore_volume(archive, dest)

    assert not isinstance(caught.value, RestoreIncompleteError)
    assert (dest / "app.db").read_text() == "alt"
    assert (dest / "dateien" / "a.txt").read_text() == "noch da"


def test_failure_after_the_delete_is_reported_as_incomplete(vm, tmp_path, monkeypatch, capsys):
    """HKA-154 AK2: Platte voll beim Entpacken. Eigene Fehlerart und eigener Exit-Code, damit die App gestoppt bleibt."""
    make_db(vm.volume("app-noten-data") / "app.db").close()
    vm.run()
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "alt.txt").write_text("wird gelöscht")

    def disk_full(*_args, **_kwargs):
        raise BackupError("entpacken nicht möglich: [Errno 28] No space left on device")

    monkeypatch.setattr(engine, "_extract", disk_full)
    with pytest.raises(RestoreIncompleteError, match="unvollständig"):
        restore_volume(latest_archive(vm.out, "app-noten-data"), dest)
    assert not (dest / "alt.txt").exists()

    assert main(["restore", "--out", str(vm.out), "--volume", "app-noten-data", "--dest", str(dest)]) == 3
    assert "unvollständig" in capsys.readouterr().err


def test_restore_exit_codes_differ_before_and_after_the_delete(vm, tmp_path, capsys):
    """Fehler vor dem Löschen bleiben Exit 1 (das Skript startet die App), nur nach dem Löschen gilt Exit 3."""
    broken_archive(vm, "truncated")
    dest = tmp_path / "dest"
    dest.mkdir()
    assert main(["restore", "--out", str(vm.out), "--volume", "app-noten-data", "--dest", str(dest)]) == 1
    assert "unvollständig" not in capsys.readouterr().err


def test_archive_description_records_owner_and_mode_of_the_root_folder(vm):
    """HKA-156: der Wurzelordner steht nicht im Archiv, sein Besitzer und seine Rechte stehen in der ``.json``."""
    volume = vm.volume("app-noten-data")
    make_db(volume / "app.db").close()
    os.chmod(volume, 0o750)
    vm.run()
    meta = json.loads(latest_archive(vm.out, "app-noten-data").with_name("app-noten-data.json").read_text("utf-8"))
    assert (meta["root_uid"], meta["root_gid"], meta["root_mode"]) == (os.getuid(), os.getgid(), 0o750)


def set_root_fields(vm, **fields):
    meta = latest_archive(vm.out, "app-noten-data").with_name("app-noten-data.json")
    info = json.loads(meta.read_text("utf-8"))
    for key in ("root_uid", "root_gid", "root_mode"):
        info.pop(key, None)
    info.update(fields)
    meta.write_text(json.dumps(info), encoding="utf-8")


def spy_on_root(monkeypatch, dest: Path, *, chown_error: Exception | None = None) -> list[tuple]:
    """``os.chown`` und ``os.chmod`` nur für den Wurzelordner ``dest`` abfangen (tarfile ruft beide für jeden Eintrag auf)."""
    calls: list[tuple] = []
    real_chown, real_chmod = os.chown, os.chmod

    def chown(path, uid, gid, *args, **kwargs):
        if Path(path) != dest:
            return real_chown(path, uid, gid, *args, **kwargs)
        calls.append(("chown", dest, uid, gid))
        if chown_error is not None:
            raise chown_error

    def chmod(path, mode, *args, **kwargs):
        if Path(path) != dest:
            return real_chmod(path, mode, *args, **kwargs)
        calls.append(("chmod", dest, mode))

    monkeypatch.setattr(engine.os, "chown", chown)
    monkeypatch.setattr(engine.os, "chmod", chmod)
    return calls


def test_restore_applies_owner_and_mode_to_the_root_folder(vm, tmp_path, monkeypatch):
    """HKA-156 AK1: ein neues Volume gehört root; nach dem Zurückspielen gehört ``/data`` wieder der App (10001)."""
    make_db(vm.volume("app-noten-data") / "app.db").close()
    vm.run()
    set_root_fields(vm, root_uid=10001, root_gid=10001, root_mode=0o755)
    dest = tmp_path / "neu"
    dest.mkdir()
    calls = spy_on_root(monkeypatch, dest)

    assert restore_volume(latest_archive(vm.out, "app-noten-data"), dest) == {"app.db": "ok"}

    assert ("chown", dest, 10001, 10001) in calls and ("chmod", dest, 0o755) in calls


def test_restore_of_an_old_archive_without_the_new_fields_works_as_before(vm, tmp_path, monkeypatch):
    """HKA-156 AK2: ``.json`` von vor diesem Ticket (so liegen sie schon auf der VM): kein chown, kein chmod, kein Fehler."""
    make_db(vm.volume("app-noten-data") / "app.db", rows=4).close()
    vm.run()
    set_root_fields(vm)
    dest = tmp_path / "alt"
    dest.mkdir()

    calls = spy_on_root(monkeypatch, dest)

    assert restore_volume(latest_archive(vm.out, "app-noten-data"), dest) == {"app.db": "ok"}
    assert calls == []      # ohne Angaben in der .json bleibt der Ordner unverändert
    with sqlite3.connect(dest / "app.db") as conn:
        assert conn.execute("SELECT count(*) FROM note").fetchone()[0] == 4


def test_failing_chown_is_reported_as_incomplete(vm, tmp_path, monkeypatch):
    """Kann der Besitzer nicht gesetzt werden, kann die App evtl. nicht schreiben: Fehler, App bleibt gestoppt."""
    make_db(vm.volume("app-noten-data") / "app.db").close()
    vm.run()
    set_root_fields(vm, root_uid=10001, root_gid=10001, root_mode=0o755)
    dest = tmp_path / "neu"
    dest.mkdir()

    spy_on_root(monkeypatch, dest, chown_error=PermissionError(1, "Operation not permitted"))
    with pytest.raises(RestoreIncompleteError, match="Operation not permitted"):
        restore_volume(latest_archive(vm.out, "app-noten-data"), dest)


def test_ak1_retention_deletes_old_runs_but_keeps_the_last_backup_of_each_volume(vm):
    (vm.volume("app-noten-data") / "a.txt").write_text("x")
    (vm.volume("app-alt-data") / "a.txt").write_text("x")
    vm.run(at=T0 - timedelta(days=20))
    vm.run(at=T0 - timedelta(days=16))
    os.rename(vm.src / "app-alt-data", vm.src.parent / "weg")      # App stillgelegt, Volume gelöscht
    vm.run(at=T0 - timedelta(days=15))
    result = vm.run(at=T0)

    runs = [d.name for d in run_dirs(vm.out)]
    assert runs == ["20261115T013000Z", "20261201T013000Z"]          # 20 Tage alt: weg; 16 Tage: alt-data bleibt
    assert latest_archive(vm.out, "app-alt-data").parent.name == "20261115T013000Z"
    assert "20261111T013000Z/app-noten-data.tar.gz" in result.removed
    status = read_backup_status(vm.status)
    assert status.keep_days == 14 and status.running is None
    assert status.last_run.ok and status.last_run.volumes_ok == 1


def test_prune_never_deletes_the_only_backup(tmp_path):
    run = tmp_path / "20250101T000000Z"
    run.mkdir()
    (run / "app-noten-data.tar.gz").write_bytes(b"x")
    assert prune(tmp_path, 1, T0) == []
    assert (run / "app-noten-data.tar.gz").exists()


def test_status_file_is_readable_for_the_portal_and_has_no_contents(vm):
    (vm.volume("app-noten-data") / "geheim.txt").write_text("Inhalt der App")
    vm.run(trigger="timer")
    text = vm.status.read_text()
    assert "Inhalt der App" not in text and "geheim.txt" not in text
    assert oct(vm.status.stat().st_mode & 0o777) == "0o644"
    status = read_backup_status(vm.status)
    entry = status.volumes["app-noten-data"]
    assert entry.slug == "noten" and entry.ok and entry.last_ok_at == T0 and entry.files == 1
    assert entry.integrity == "none" and status.last_run.trigger == "timer"


def test_archives_are_only_readable_by_root(vm):
    (vm.volume("app-noten-data") / "a.txt").write_text("x")
    vm.run()
    archive = latest_archive(vm.out, "app-noten-data")
    assert archive.stat().st_mode & 0o077 == 0
    assert vm.out.stat().st_mode & 0o077 == 0


def test_partial_run_keeps_other_entries(vm):
    (vm.volume("app-noten-data") / "a.txt").write_text("x")
    (vm.volume("app-raum-data") / "a.txt").write_text("x")
    vm.run()
    os.rename(vm.src / "app-raum-data", vm.src.parent / "raum")
    vm.run(at=T0 + timedelta(hours=1), partial=True, trigger="request")
    status = read_backup_status(vm.status)
    assert set(status.volumes) == {"app-noten-data", "app-raum-data"}
    assert status.volumes["app-raum-data"].last_ok_at == T0
    assert status.volumes["app-noten-data"].last_ok_at == T0 + timedelta(hours=1)


def test_foreign_folders_under_src_are_ignored(vm):
    (vm.volume("hka-adapter-data") / "credentials.db").write_text("x")
    (vm.volume("app-noten-data") / "a.txt").write_text("x")
    result = vm.run()
    assert set(result.archives) == {"app-noten-data"}


def test_symlinks_are_stored_not_followed(vm, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("nicht sichern")
    vol = vm.volume("app-noten-data")
    (vol / "link").symlink_to(outside)
    vm.run()
    with tarfile.open(latest_archive(vm.out, "app-noten-data")) as tar:
        member = tar.getmember("link")
        assert member.issym() and member.linkname == str(outside)
        assert all(b"nicht sichern" not in (tar.extractfile(m).read() if m.isfile() else b"") for m in tar)


def test_ak4_check_secrets_counts_hits_without_printing_them(vm, tmp_path, capsys):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "registry-service-token").write_text("tok_1234567890abcdefXYZ\n")
    (secrets / "signing-key.pem").write_text(
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----\n")
    (vm.volume("app-noten-data") / "a.txt").write_text("harmlos")
    vm.run()
    assert main(["check-secrets", "--out", str(vm.out), "--secrets", str(secrets)]) == 0
    out = capsys.readouterr().out
    assert "0 Treffer" in out and "tok_1234567890" not in out

    (vm.volume("app-leck-data") / "config.txt").write_text("key=MIIEvQIBADANBgkqhkiG9w0BAQEFAASC")
    vm.run(at=T0 + timedelta(minutes=1))
    assert main(["check-secrets", "--out", str(vm.out), "--secrets", str(secrets)]) == 1
    out = capsys.readouterr().out
    assert "app-leck-data.tar.gz: 1 Treffer" in out and "MIIEvQ" not in out


def test_cli_run_verify_restore_list(vm, tmp_path, capsys):
    make_db(vm.volume("app-noten-data") / "app.db").close()
    assert main(["run", "--src", str(vm.src), "--out", str(vm.out), "--status", str(vm.status),
                 "--keep-days", "7", "--trigger", "timer"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] and summary["volumes"]["app-noten-data"]["databases"] == 1

    assert main(["verify", "--out", str(vm.out)]) == 0
    assert "app.db: ok" in capsys.readouterr().out

    dest = tmp_path / "dest"
    dest.mkdir()
    assert main(["restore", "--out", str(vm.out), "--volume", "app-noten-data", "--dest", str(dest)]) == 0
    assert "PRAGMA integrity_check app.db: ok" in capsys.readouterr().out
    assert main(["restore", "--out", str(vm.out), "--volume", "../etc", "--dest", str(dest)]) == 2
    assert main(["restore", "--out", str(vm.out), "--volume", "app-gibtsnicht-data", "--dest", str(dest)]) == 1

    assert main(["list", "--out", str(vm.out)]) == 0
    assert "app-noten-data.tar.gz" in capsys.readouterr().out


def big_volume(vm, *, big_bytes: int = 3_000_000) -> None:
    """Volume mit kleiner Datenbank und einer großen, nicht packbaren Datei (steht für „Archiv größer als /tmp“)."""
    volume = vm.volume("app-gross-data")
    make_db(volume / "app.db").close()
    (volume / "dateien").mkdir()
    (volume / "dateien" / "gross.bin").write_bytes(random.Random(11).randbytes(big_bytes))


def test_verify_extracts_only_the_databases_and_reads_everything_else(vm, monkeypatch):
    """HKA-155 AK1: große Dateien im Archiv füllen /tmp nicht; nur die Datenbank wird entpackt."""
    big_volume(vm)
    vm.run()
    archive = latest_archive(vm.out, "app-gross-data")
    extracted: list[str] = []
    original = tarfile.TarFile.extract

    def recording_extract(self, member, *args, **kwargs):
        extracted.append(getattr(member, "name", member))
        return original(self, member, *args, **kwargs)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("extractall darf bei verify nicht laufen")

    monkeypatch.setattr(tarfile.TarFile, "extract", recording_extract)
    monkeypatch.setattr(tarfile.TarFile, "extractall", forbidden)

    assert verify_archive(archive) == {"app.db": "ok"}
    assert extracted == ["app.db"]


def test_verify_reads_the_whole_stream_so_a_flipped_byte_in_a_big_file_is_found(vm, tmp_path):
    """Die Datei wird nicht entpackt, aber gelesen: ein kaputter Strom fällt trotzdem auf."""
    archive = broken_archive(vm, "flipped")
    with pytest.raises(BackupError, match="entpacken nicht möglich"):
        verify_archive(archive, work_dir=tmp_path)


def test_verify_says_so_when_one_database_does_not_fit(vm, tmp_path):
    """HKA-155 AK2: eine einzelne Datenbank, die nicht passt: „zu groß zum Prüfen“ statt „No space left“."""
    big_volume(vm)
    vm.run()
    archive = latest_archive(vm.out, "app-gross-data")
    size = (vm.volume("app-gross-data") / "app.db").stat().st_size
    with pytest.raises(BackupError, match="zu groß zum Prüfen") as caught:
        verify_archive(archive, work_dir=tmp_path, max_database_bytes=size - 1)
    assert "No space left" not in str(caught.value)
    assert verify_archive(archive, work_dir=tmp_path, max_database_bytes=size + 1) == {"app.db": "ok"}


def test_verify_turns_a_full_disk_into_the_same_message(vm, tmp_path, monkeypatch):
    """Ist der Platz zwischen Prüfung und Entpacken weg, kommt trotzdem die verständliche Meldung."""
    big_volume(vm)
    vm.run()
    archive = latest_archive(vm.out, "app-gross-data")

    def disk_full(self, *_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "extract", disk_full)
    with pytest.raises(BackupError, match="zu groß zum Prüfen"):
        verify_archive(archive, work_dir=tmp_path)


def test_verify_checks_each_database_of_a_volume_one_by_one(vm, tmp_path):
    volume = vm.volume("app-zwei-data")
    make_db(volume / "app.db", rows=5).close()
    make_db(volume / "unter" / "zweite.db", rows=2, wal=False).close()
    vm.run()
    assert verify_archive(latest_archive(vm.out, "app-zwei-data"), work_dir=tmp_path) == {
        "app.db": "ok", "unter/zweite.db": "ok"}


def test_broken_status_file_reads_as_empty(tmp_path):
    path = tmp_path / "status.json"
    for content in ("kaputt", "[]", '{"version": 99}', '{"version": 1, "volumes": {"../x": {"slug": "x"}}}'):
        path.write_text(content)
        assert read_backup_status(path).volumes == {}
    assert read_backup_status(None).written_at is None
    assert read_backup_status(tmp_path / "fehlt.json").last_run is None


def test_requests_are_files_named_after_the_slug(tmp_path):
    requests = BackupRequests(tmp_path / "requests")
    assert not requests.available and requests.pending() == frozenset()
    requests.directory.mkdir()
    assert requests.available
    assert requests.request("noten") is True
    assert requests.request("noten") is False
    assert requests.request(ALL) is True
    (requests.directory / "../böse").parent.joinpath("unsinn.txt").write_text("")
    (requests.directory / "Unsinn!").write_text("")
    assert requests.pending() == {"noten", ALL}
    for bad in ("../noten", "Noten", "", "a", "noten/x"):
        with pytest.raises(ValueError):
            requests.request(bad)
