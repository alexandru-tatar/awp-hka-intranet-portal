"""tools/build-image.sh und make docker (HKA-65), gegen einen Platzhalter für docker: Es wird nichts gebaut."""

import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("make") is None,
                                reason="bash und make fehlen")

# Merkt sich vergebene Tags (docker image inspect findet sie) und schreibt jeden Aufruf mit.
DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
case "$1" in
  buildx) exit 0 ;;
  build)
    while [ $# -gt 0 ]; do
      if [ "$1" = --iidfile ]; then echo "sha256:platzhalter$(wc -l < "$FAKE_LOG" | tr -d ' ')" > "$2"; fi
      shift
    done ;;
  image) grep -qxF "$3" "$FAKE_TAGS"; exit $? ;;
  tag) echo "$3" >> "$FAKE_TAGS" ;;
esac
"""


class Platzhalter:
    FREMD = {"STUFE", "BAUZEIT", "DOCKERFILE", "PLATFORM", "MAKEFLAGS", "MAKELEVEL", "MFLAGS"}

    def __init__(self, tmp_path: Path):
        bindir = tmp_path / "bin"
        bindir.mkdir()
        (bindir / "docker").write_text(DOCKER, encoding="utf-8")
        (bindir / "docker").chmod(0o755)
        self.log, self.tags = tmp_path / "aufrufe.log", tmp_path / "tags"
        self.log.write_text("", encoding="utf-8")
        self.tags.write_text("", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if k not in self.FREMD} | {
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "FAKE_TAGS": str(self.tags),
        }

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(list(args), cwd=ROOT, env=self.env | env, capture_output=True, text=True, timeout=60)

    def aufrufe(self, befehl: str) -> list[str]:
        return [z for z in self.log.read_text(encoding="utf-8").splitlines() if z.startswith(f"docker {befehl} ")]


@pytest.fixture
def platzhalter(tmp_path):
    return Platzhalter(tmp_path)


def label(aufruf: str, name: str) -> str:
    return re.search(rf"--label org\.opencontainers\.image\.{name}=(\S+)", aufruf).group(1)


def test_make_docker_tag_mit_bauzeit(platzhalter):
    berlin = ZoneInfo("Europe/Berlin")
    vorher = datetime.now(berlin).replace(second=0, microsecond=0)
    result = platzhalter.run("make", "-s", "docker")
    nachher = datetime.now(berlin)
    assert result.returncode == 0, result.stderr
    tag = re.fullmatch(r"hka/portal:test-(\d{8}-\d{4})", result.stdout.strip())
    assert tag, result.stdout
    gebaut = datetime.strptime(tag.group(1), "%Y%m%d-%H%M").replace(tzinfo=berlin)
    assert vorher <= gebaut <= nachher
    (aufruf,) = platzhalter.aufrufe("build")
    assert "--file Dockerfile --platform linux/amd64" in aufruf


@pytest.mark.parametrize(
    ("make_args", "bauzeit", "tag"),
    [
        pytest.param((), "2026-11-25T14:30:00+01:00", "test-20261125-1430", id="test-winterzeit"),
        pytest.param(("STUFE=prod",), "2026-07-01T09:05:59+02:00", "prod-20260701-0905", id="prod-sommerzeit"),
    ],
)
def test_make_docker_tag_und_stufe(platzhalter, make_args, bauzeit, tag):
    result = platzhalter.run("make", "-s", "docker", *make_args, BAUZEIT=bauzeit)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"hka/portal:{tag}"
    assert label(platzhalter.aufrufe("build")[0], "created") == bauzeit


def test_make_docker_dockerfile_und_plattform(platzhalter):
    result = platzhalter.run("make", "-s", "docker", "DOCKERFILE=Dockerfile.trixie", "PLATFORM=linux/arm64")
    assert result.returncode == 0, result.stderr
    assert "--file Dockerfile.trixie --platform linux/arm64" in platzhalter.aufrufe("build")[0]


@pytest.mark.parametrize(
    ("args", "env"),
    [
        pytest.param((), {"STUFE": "staging"}, id="stufe-staging"),
        pytest.param(("hka/portal:latest",), {}, id="name-mit-tag"),
        pytest.param(("--tag", "hka/portal:latest"), {}, id="option-tag"),
        pytest.param((), {"BAUZEIT": "2026-11-25T14:30:00+00:00"}, id="zeit-utc"),
    ],
)
def test_build_image_lehnt_ab(platzhalter, args, env):
    result = platzhalter.run("bash", "tools/build-image.sh", *args, **env)
    assert result.returncode != 0
    assert "FEHLER" in result.stderr
    assert platzhalter.aufrufe("build") == []


def test_build_image_zaehler(platzhalter):
    refs = []
    for sekunde in ("00", "20", "40"):
        result = platzhalter.run("bash", "tools/build-image.sh", BAUZEIT=f"2026-11-25T14:30:{sekunde}+01:00")
        assert result.returncode == 0, result.stderr
        refs.append(result.stdout.strip())
    basis = "hka/portal:test-20261125-1430"
    assert refs == [basis, f"{basis}-2", f"{basis}-3"]
    assert [aufruf.split()[-1] for aufruf in platzhalter.aufrufe("tag")] == refs


def test_gleich_wie_golden_master():
    """Bis auf Kopf und Standardnamen gleich wie tools/build-image.sh in awp-hka-gold-python."""
    gold = ROOT.parent / "awp-hka-gold-python" / "tools" / "build-image.sh"
    if not gold.is_file():
        pytest.skip("awp-hka-gold-python liegt nicht neben diesem Repository")

    def rumpf(text: str) -> str:
        text = text.split("\nset -euo pipefail\n", 1)[1]
        return re.sub(r"\n  NAME=\$\(sed .*?\n  \[ -n \"\$NAME\" \].*?\n|\n  NAME=\"hka/portal\"\n", "\n<NAME>\n", text,
                      flags=re.S)

    assert rumpf((ROOT / "tools" / "build-image.sh").read_text(encoding="utf-8")) == rumpf(
        gold.read_text(encoding="utf-8"))
