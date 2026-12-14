"""``hka-app-backup`` auf der VM (HKA-85): nur App-Volumes, feste Docker-Argumente, keine Secrets, Anforderungen."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BACKUP = ROOT / "extras" / "compose" / "vm" / "backup"
SCRIPT = BACKUP / "hka-app-backup"
VOLUMES = ["app-noten-data", "app-noten_cache", "app-noten-alt-data", "app-raum-data", "hka-adapter-data",
           "hka-vm_keycloak", "gateway-redis-data", "app-x-data"]

pytestmark = [
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                       reason="Als root ignoriert das Skript Umgebung und PATH (Absicht)"),
]

FAKE_DOCKER = r"""#!/bin/bash
case "$1 $2" in
  "volume ls") printf '%s\n' $FAKE_VOLUMES ;;
  "ps -aq") [ "$4" = "volume=app-noten-data" ] && echo c-noten ;;
  *) printf '%s\n' "$@" >> "$DOCKER_LOG"; echo --- >> "$DOCKER_LOG" ;;
esac
# Ersatz für den Restore-Container: Exit-Code aus FAKE_RESTORE_RC (HKA-154).
if [ "$1" = run ]; then
  for arg in "$@"; do [ "$arg" = restore ] && exit "${FAKE_RESTORE_RC:-0}"; done
fi
exit 0
"""


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "logger").write_text('#!/bin/bash\necho "$*" >> "$LOG_FILE"\n')
    (bin_dir / "flock").write_text("#!/bin/bash\nexit 0\n")
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    shared = tmp_path / "shared"
    (shared / "requests").mkdir(parents=True)
    settings = tmp_path / "backup.env"
    settings.write_text(f"PORTAL_IMAGE=hka/portal:test\nBACKUP_DIR={tmp_path / 'backups'}\nSHARED_DIR={shared}\n"
                        f"KEEP_DAYS=14\nSECRETS_DIR=/srv/portal/gateway/secrets\n")
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HKA_BACKUP_ENV": str(settings),
            "HKA_BACKUP_LOCK": str(tmp_path / "lock"), "DOCKER_LOG": str(tmp_path / "docker.log"),
            "LOG_FILE": str(tmp_path / "log"), "FAKE_VOLUMES": " ".join(VOLUMES)}

    class Box:
        requests = shared / "requests"

        @staticmethod
        def run(*args: str, stdin: bytes = b"", env: dict[str, str] | None = None):
            return subprocess.run([str(SCRIPT), *args], env={**base, **(env or {})}, input=stdin,
                                  capture_output=True, timeout=30)

        @staticmethod
        def calls() -> list[list[str]]:
            log = Path(base["DOCKER_LOG"])
            if not log.exists():
                return []
            return [block.strip("\n").split("\n") for block in log.read_text().split("---\n") if block.strip()]

    return Box


def mounts(call: list[str]) -> list[str]:
    return [call[i + 1] for i, arg in enumerate(call) if arg == "-v"]


def test_ak1_run_backs_up_only_app_volumes(box, tmp_path):
    result = box.run("run")
    assert result.returncode == 0, result.stderr
    [call] = box.calls()
    vols = [m.split(":")[0] for m in mounts(call) if m.split(":")[1].startswith("/src/")]
    assert vols == ["app-noten-data", "app-noten_cache", "app-noten-alt-data", "app-raum-data"]
    assert "--trigger" in call and call[call.index("--trigger") + 1] == "timer" and "--partial" not in call


def test_ak4_backup_never_mounts_secrets_or_infrastructure(box):
    box.run("run")
    [call] = box.calls()
    joined = " ".join(mounts(call))
    for forbidden in ("secrets", "hka-adapter-data", "keycloak", "redis", "/srv/portal/registry", "docker.sock"):
        assert forbidden not in joined


def test_backup_container_is_locked_down(box):
    box.run("run")
    [call] = box.calls()
    for flag in ("--rm", "--read-only", "--cap-drop", "no-new-privileges"):
        assert flag in call
    assert call[call.index("--network") + 1] == "none"
    # HKA-152: beim Sichern genau eine Capability mehr (SQLite legt -shm im Ordner der App an), keine weitere.
    caps = [call[i + 1] for i, a in enumerate(call) if a == "--cap-add"]
    assert caps == ["DAC_READ_SEARCH", "CHOWN", "DAC_OVERRIDE"]
    assert "--privileged" not in call and "-p" not in call
    assert call[call.index("--entrypoint") + 1] == "python" and "portal.backup" in call


@pytest.mark.parametrize("command", [["verify"], ["list"], ["check-secrets"]])
def test_read_only_commands_do_not_get_the_extra_capability(box, command):
    """HKA-152: DAC_OVERRIDE nur beim Sichern; verify, list und check-secrets bleiben bei den beiden Grund-Capabilities."""
    assert box.run(*command).returncode == 0
    [call] = box.calls()
    assert [call[i + 1] for i, a in enumerate(call) if a == "--cap-add"] == ["DAC_READ_SEARCH", "CHOWN"]


@pytest.mark.parametrize("command", [["run"], ["now"], ["now", "noten"]])
def test_every_way_to_back_up_has_the_same_capabilities(box, command):
    box.run(*command)
    [call] = box.calls()
    assert [call[i + 1] for i, a in enumerate(call) if a == "--cap-add"] == ["DAC_READ_SEARCH", "CHOWN", "DAC_OVERRIDE"]
    assert "--network" in call and call[call.index("--network") + 1] == "none"


def test_restore_keeps_its_own_two_extra_capabilities(box):
    assert box.run("restore", "noten", "--yes").returncode == 0
    restores = [c for c in box.calls() if c[0] == "run"]
    assert restores and all([c[i + 1] for i, a in enumerate(c) if a == "--cap-add"]
                            == ["DAC_READ_SEARCH", "CHOWN", "DAC_OVERRIDE", "FOWNER"] for c in restores)


def test_now_with_slug_backs_up_only_that_app(box):
    assert box.run("now", "noten").returncode == 0
    [call] = box.calls()
    vols = sorted(m.split(":")[0] for m in mounts(call) if ":/src/" in m)
    assert vols == ["app-noten-data", "app-noten_cache"]            # nicht app-noten-alt-data
    assert "--partial" in call


@pytest.mark.parametrize("bad", ["../etc", "Noten", "noten;id", "$(id)", "a"])
def test_bad_slugs_are_refused(box, bad):
    assert box.run("now", bad).returncode == 2
    assert box.run("restore", bad, "--yes").returncode == 2
    assert box.calls() == []


@pytest.mark.parametrize("command", ["bash", "RUN", "rm", "", "run;id"])
def test_unknown_commands_are_refused(box, command):
    assert box.run(command).returncode == 2
    assert box.calls() == []


def test_requests_from_the_portal_are_processed_and_removed(box):
    (box.requests / "noten").touch()
    (box.requests / "Unsinn!").touch()
    assert box.run("requests").returncode == 0
    [call] = box.calls()
    assert call[call.index("--trigger") + 1] == "request" and "--partial" in call
    assert list(box.requests.iterdir()) == []


def test_request_all_backs_up_everything(box):
    (box.requests / "_all").touch()
    (box.requests / "noten").touch()
    box.run("requests")
    [call] = box.calls()
    assert "--partial" not in call and len([m for m in mounts(call) if ":/src/" in m]) == 4


def test_restore_needs_confirmation_and_stops_and_starts_the_app(box):
    result = box.run("restore", "noten", stdin=b"falsch\n")
    assert result.returncode == 1 and box.calls() == []

    result = box.run("restore", "noten", "--run", "20261201T013000Z", stdin=b"noten\n")
    assert result.returncode == 0, result.stderr
    calls = box.calls()
    assert calls[0] == ["stop", "c-noten"] and calls[-1] == ["start", "c-noten"]
    restores = calls[1:-1]
    assert [mounts(c)[1] for c in restores] == ["app-noten-data:/dest", "app-noten_cache:/dest"]
    assert all(mounts(c)[0].endswith(":/backups:ro") for c in restores)
    assert all(c[c.index("--run") + 1] == "20261201T013000Z" for c in restores)


def test_restore_failure_before_the_delete_still_starts_the_app(box):
    """Exit 1 des Restore-Containers: das Volume ist unverändert, die App startet wie bisher (HKA-154 AK3)."""
    result = box.run("restore", "noten", "--yes", env={"FAKE_RESTORE_RC": "1"})
    assert result.returncode == 1
    calls = box.calls()
    assert calls[0] == ["stop", "c-noten"] and calls[-1] == ["start", "c-noten"]
    assert b"UNVOLLST" not in result.stderr


def test_restore_failure_after_the_delete_keeps_the_app_stopped(box):
    """Exit 3: Fehler nach dem Löschen. Die App startet nicht, die Meldung nennt den Weg mit ``--run`` (HKA-154 AK2)."""
    result = box.run("restore", "noten", "--yes", env={"FAKE_RESTORE_RC": "3"})
    assert result.returncode == 1
    assert [c[0] for c in box.calls()] == ["stop", "run", "run"]       # kein "start"
    assert "UNVOLLSTÄNDIG" in result.stderr.decode() and "--run <älterer Lauf>" in result.stderr.decode()


def test_restore_refuses_a_bad_run_name(box):
    assert box.run("restore", "noten", "--run", "../../etc", "--yes").returncode == 2


def test_check_secrets_mounts_secrets_read_only_and_backups_read_only(box):
    assert box.run("check-secrets").returncode == 0
    [call] = box.calls()
    assert mounts(call) == [f"{box.requests.parent.parent / 'backups'}:/backups:ro", "/srv/portal/gateway/secrets:/secrets:ro"]


def test_systemd_units_point_to_the_script():
    assert "ExecStart=/usr/local/sbin/hka-app-backup run" in (BACKUP / "hka-app-backup.service").read_text()
    assert "Europe/Berlin" in (BACKUP / "hka-app-backup.timer").read_text()
    assert "DirectoryNotEmpty=/srv/portal/backup/requests" in (BACKUP / "hka-app-backup-request.path").read_text()
    assert "hka-app-backup requests" in (BACKUP / "hka-app-backup-request.service").read_text()
