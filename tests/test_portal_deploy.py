"""Manuelle Registrierung auf der VM mit ``portal-deploy`` (HKA-53, HKA-56, HKA-74): nur ``check``, ``register``, ``list``,
``remove``, ``migrate`` und ``backup``, feste Docker-Argumente."""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "extras" / "compose" / "vm" / "deploy"
SCRIPT = DEPLOY / "portal-deploy"
OWNER = "alexandru-tatar/meine-app"

pytestmark = [
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                       reason="Als root ignoriert das Skript Umgebung und PATH (Absicht)"),
]


@pytest.fixture
def box(tmp_path):
    """Ersatz für ``docker`` und ``logger``, die ihre Aufrufe aufschreiben; dazu eine Einstellungsdatei."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$DOCKER_ARGS"\ncat > "$DOCKER_STDIN"\n')
    (bin_dir / "logger").write_text('#!/bin/bash\necho "$*" >> "$LOG_FILE"\n')
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    settings = tmp_path / "deploy.env"
    settings.write_text("PORTAL_IMAGE=hka/portal:test\nMANIFESTS_DIR=/srv/m\nREGISTRY_DIR=/srv/r\nSTATUS_DIR=/srv/s\n")
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "PORTAL_DEPLOY_ENV": str(settings),
            "DOCKER_ARGS": str(tmp_path / "docker.args"), "DOCKER_STDIN": str(tmp_path / "docker.stdin"),
            "LOG_FILE": str(tmp_path / "log")}

    class Box:
        args_file = Path(base["DOCKER_ARGS"])
        stdin_file = Path(base["DOCKER_STDIN"])
        log_file = Path(base["LOG_FILE"])

        @staticmethod
        def run(*args: str, stdin: bytes = b'{"slug": "x"}', env: dict[str, str] | None = None):
            return subprocess.run([str(SCRIPT), *args], env={**base, **(env or {})}, input=stdin, capture_output=True,
                                  timeout=30)

        @staticmethod
        def docker_args() -> list[str]:
            return Box.args_file.read_text().splitlines()

    return Box


@pytest.mark.parametrize("command", [
    "bash", "sh -c id", "check; id", "check bash", "$(id)", "`id`", "CHECK", "Register", "", " check", "check ", "../check",
])
def test_everything_but_the_six_commands_is_refused(box, command):
    result = box.run(command, "--owner", OWNER)
    assert result.returncode == 2
    assert "nur check, register, list, remove, migrate oder backup erlaubt" in result.stderr.decode()
    assert not box.args_file.exists()                          # docker wurde nicht aufgerufen
    assert "abgelehnt" in box.log_file.read_text()


@pytest.mark.parametrize("args", [
    (), ("check",), ("check", "--owner"), ("check", "--owner", ""), ("check", "--owner", "ohne-schrägstrich"),
    ("check", "--owner", "a/b c"), ("check", "--owner", "a/b;id"), ("check", "--owner", "a/b$(id)"),
    ("check", "--owner", "../x/y"), ("check", "--owner", "/b"), ("check", "--owner", "a/"),
    ("check", "--owner", OWNER, "extra"), ("check", "--eigentuemer", OWNER), ("check", "--owner=a/b"),
    ("--owner", OWNER, "check"),
    ("list", "extra"), ("list", "--owner", OWNER),
    ("remove",), ("remove", "noten"), ("remove", "noten", "--owner"), ("remove", "--owner", OWNER, "noten"),
    ("remove", "noten", "--owner", "a/b;id"), ("remove", "../x", "--owner", OWNER), ("remove", "Noten", "--owner", OWNER),
    ("remove", "no", "--owner", OWNER), ("remove", "noten;id", "--owner", OWNER), ("remove", "$(id)", "--owner", OWNER),
    ("remove", "noten", "--owner", OWNER, "extra"),
])
def test_arguments_are_checked_before_anything_runs(box, args):
    result = box.run(*args)
    assert result.returncode == 2 and not box.args_file.exists()


def test_check_runs_the_container_read_only_without_network(box):
    result = box.run("check", "--owner", OWNER, stdin=b'{"slug": "noten"}')
    assert result.returncode == 0, result.stderr
    args = box.docker_args()
    assert args[:2] == ["run", "--rm"] and "-i" in args
    assert args[args.index("--network") + 1] == "none"
    assert "--read-only" in args and args[args.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges" in args and "--memory" in args and "--pids-limit" in args
    # SQLite im WAL-Modus braucht auch zum Lesen Schreibrecht im Ordner der Datenbank (HKA-74)
    assert "/srv/m:/var/lib/portal/manifests:ro" in args and "/srv/r:/var/lib/portal/registry:rw" in args
    assert args[args.index("--entrypoint") + 1] == "python"
    tail = args[args.index("hka/portal:test") + 1:]
    assert tail == ["-m", "portal.registry", "check", "--config", "/opt/app/dev/gateway.vm.yml", "--owner", OWNER]
    assert box.stdin_file.read_bytes() == b'{"slug": "noten"}'           # das Manifest kommt im Container an
    assert "check owner=" + OWNER in box.log_file.read_text()


def test_register_writes_only_the_registry_folder(box):
    assert box.run("register", "--owner", OWNER).returncode == 0
    args = box.docker_args()
    assert "/srv/m:/var/lib/portal/manifests:ro" in args and "/srv/r:/var/lib/portal/registry:rw" in args
    assert args[-5:-2] == ["register", "--config", "/opt/app/dev/gateway.vm.yml"]


def test_list_mounts_the_status_folder_read_only(box):
    result = box.run("list", stdin=b"")
    assert result.returncode == 0, result.stderr
    args = box.docker_args()
    assert args[args.index("--network") + 1] == "none" and "--read-only" in args
    assert "/srv/m:/var/lib/portal/manifests:ro" in args and "/srv/r:/var/lib/portal/registry:rw" in args
    assert "/srv/s:/var/lib/portal/status:ro" in args
    assert args[args.index("hka/portal:test") + 1:] == ["-m", "portal.registry", "list", "--config",
                                                        "/opt/app/dev/gateway.vm.yml"]
    assert "list owner=-" in box.log_file.read_text()


def test_list_without_status_folder_still_runs(box, tmp_path):
    (tmp_path / "deploy.env").write_text("PORTAL_IMAGE=hka/portal:test\nMANIFESTS_DIR=/srv/m\nREGISTRY_DIR=/srv/r\n")
    result = box.run("list", stdin=b"")
    assert result.returncode == 0, result.stderr
    assert not any(":/var/lib/portal/status" in arg for arg in box.docker_args())


def test_remove_mounts_writable_and_passes_slug_and_owner(box):
    result = box.run("remove", "noten", "--owner", OWNER, stdin=b"")
    assert result.returncode == 0, result.stderr
    args = box.docker_args()
    assert "/srv/m:/var/lib/portal/manifests:ro" and "/srv/r:/var/lib/portal/registry:rw" in args
    assert not any(":/var/lib/portal/status" in arg for arg in args)
    assert args[args.index("hka/portal:test") + 1:] == ["-m", "portal.registry", "remove", "noten", "--config",
                                                        "/opt/app/dev/gateway.vm.yml", "--owner", OWNER]
    assert f"remove slug=noten owner={OWNER}" in box.log_file.read_text()


def test_missing_settings_stop_the_script(box, tmp_path):
    (tmp_path / "deploy.env").write_text("PORTAL_IMAGE=hka/portal:test\n")
    result = box.run("check", "--owner", OWNER)
    assert result.returncode != 0 and b"MANIFESTS_DIR" in result.stderr and not box.args_file.exists()


def test_script_is_executable_and_settings_example_is_complete():
    assert SCRIPT.stat().st_mode & stat.S_IXUSR
    assert SCRIPT.read_text().startswith("#!/bin/bash\n")
    settings = (DEPLOY / "deploy.env.example").read_text()
    assert all(key in settings for key in ("PORTAL_IMAGE=", "MANIFESTS_DIR=", "REGISTRY_DIR="))


def test_container_gets_the_language_german_by_default(box):
    assert box.run("check", "--owner", OWNER).returncode == 0
    args = box.docker_args()
    assert args[args.index("-e") + 1] == "PORTAL_LANG=de"
    assert args.index("-e") < args.index("hka/portal:test")            # eine Option von docker, kein Argument des Befehls


@pytest.mark.parametrize("env, expected", [
    ({"PORTAL_LANG": "en"}, "en"), ({"PORTAL_LANG": "de", "LANG": "en_US.UTF-8"}, "de"), ({"LANG": "en_US.UTF-8"}, "en"),
    ({"LANG": "en_GB"}, "en"), ({"LC_ALL": "C", "LANG": "en_US.UTF-8"}, "de"), ({"LC_MESSAGES": "en_US.UTF-8"}, "en"),
    ({"LANG": "de_DE.UTF-8"}, "de"), ({"PORTAL_LANG": "fr", "LANG": "en_US.UTF-8"}, "en"),
    ({"PORTAL_LANG": "en; id"}, "de"),
])
def test_language_goes_into_the_container(box, env, expected):
    assert box.run("list", stdin=b"", env=env).returncode == 0
    args = box.docker_args()
    assert args[args.index("-e") + 1] == f"PORTAL_LANG={expected}"


def test_language_from_the_settings_file(box, tmp_path):
    (tmp_path / "deploy.env").write_text(
        "PORTAL_IMAGE=hka/portal:test\nMANIFESTS_DIR=/srv/m\nREGISTRY_DIR=/srv/r\nPORTAL_LANG=en\n")
    assert box.run("list", stdin=b"").returncode == 0
    args = box.docker_args()
    assert args[args.index("-e") + 1] == "PORTAL_LANG=en"
    refused = box.run("bash", "--owner", OWNER)
    assert "only check, register, list, remove, migrate or backup allowed" in refused.stderr.decode()


@pytest.mark.parametrize("args, text", [
    (("bash", "--owner", OWNER), "only check, register, list, remove, migrate or backup allowed"),
    (("check",), "wrong number of arguments"),
    (("check", "--eigentuemer", OWNER), "call without --owner"),
    (("check", "--owner", "a/b;id"), "invalid owner"),
    (("remove", "Noten", "--owner", OWNER), "invalid app name"),
])
def test_refusals_in_english(box, args, text):
    result = box.run(*args, env={"LANG": "en_US.UTF-8"})
    stderr = result.stderr.decode()
    assert result.returncode == 2 and text in stderr and "Usage: sudo portal-deploy" in stderr
    assert "refused" in box.log_file.read_text() and not box.args_file.exists()


def test_missing_settings_in_english(box, tmp_path):
    (tmp_path / "deploy.env").write_text("PORTAL_IMAGE=hka/portal:test\n")
    result = box.run("check", "--owner", OWNER, env={"PORTAL_LANG": "en"})
    assert result.returncode != 0 and b"MANIFESTS_DIR is missing in" in result.stderr


def test_script_passes_bash_syntax_check():
    assert subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True).returncode == 0


@pytest.mark.parametrize("line", ['PORTAL_LANG="en"', "PORTAL_LANG='en'"])
def test_language_from_the_settings_file_with_quotes(box, tmp_path, line):
    (tmp_path / "deploy.env").write_text(
        f"PORTAL_IMAGE=hka/portal:test\nMANIFESTS_DIR=/srv/m\nREGISTRY_DIR=/srv/r\n{line}\n")
    assert box.run("list", stdin=b"", env={"LANG": "de_DE.UTF-8"}).returncode == 0
    args = box.docker_args()
    assert args[args.index("-e") + 1] == "PORTAL_LANG=en"


def test_migrate_reads_the_old_folder_and_writes_the_registry(box):
    result = box.run("migrate", stdin=b"")
    assert result.returncode == 0, result.stderr
    args = box.docker_args()
    assert "/srv/m:/var/lib/portal/manifests:ro" in args and "/srv/r:/var/lib/portal/registry:rw" in args
    assert args[args.index("hka/portal:test") + 1:] == ["-m", "portal.registry", "migrate", "--config",
                                                        "/opt/app/dev/gateway.vm.yml"]


def test_backup_writes_one_file_per_day_into_the_backup_folder(box, tmp_path):
    with (tmp_path / "deploy.env").open("a") as settings:
        settings.write("REGISTRY_BACKUP_DIR=/srv/b\n")
    result = box.run("backup", stdin=b"")
    assert result.returncode == 0, result.stderr
    args = box.docker_args()
    assert "/srv/b:/var/backups/portal:rw" in args
    tail = args[args.index("hka/portal:test") + 1:]
    assert tail[:3] == ["-m", "portal.registry", "backup"]
    assert re.fullmatch(r"/var/backups/portal/registry-\d{4}-\d{2}-\d{2}\.db", tail[3])
    assert tail[4:] == ["--config", "/opt/app/dev/gateway.vm.yml"]


def test_backup_without_backup_folder_stops(box):
    result = box.run("backup", stdin=b"")
    assert result.returncode != 0 and b"REGISTRY_BACKUP_DIR" in result.stderr and not box.args_file.exists()


@pytest.mark.parametrize("args", [("migrate", "x"), ("backup", "/tmp/x.db"), ("check", "--owner", "")])
def test_new_commands_take_no_arguments_and_owner_stays_checked(box, args):
    result = box.run(*args)
    assert result.returncode == 2 and not box.args_file.exists()
