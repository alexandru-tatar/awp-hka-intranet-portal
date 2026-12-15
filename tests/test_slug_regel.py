"""P16: Der Slug wird Teil der Adresse ``<slug>.<app-domain>`` und muss dafür gültig sein.

Regel wie bisher ``^[a-z][a-z0-9-]{2,30}$``, zusätzlich kein „-“ am Ende, kein „--“ an Stelle 3–4 (``xn--``) und
gesperrte Namen. Maßgeblich ist das Manifest-Schema beim Registrieren; alle anderen Stellen nutzen dasselbe Muster.
"""

import itertools
import json
import re
import subprocess

import pytest

from conftest import ROOT
from portal.backup import status as backup_status
from portal.registry import ManifestValidator
from portal.registry import registration
from portal.registry.models import RESERVED_SLUGS, SLUG_PATTERN

OLD = re.compile(r"^[a-z][a-z0-9-]{2,30}$")
SKRIPT = ROOT / "tools" / "neue-app.sh"
GOOD = {
    "slug": "noten",
    "name": "Meine Noten",
    "name_en": "My grades",
    "category": "Studium",
    "menu": {"label": "Meine Noten", "label_en": "My grades", "icon": "grades"},
    "roles": ["student"],
    "version": "1.0.0",
}


def form_ok(slug: str) -> bool:
    """Die Form-Regel in Worten, als Vergleich für das Muster ohne Lookahead."""
    return OLD.fullmatch(slug) is not None and not slug.endswith("-") and slug[2:4] != "--"


@pytest.fixture
def validator() -> ManifestValidator:
    return ManifestValidator(ROOT / "schemas" / "manifest.schema.json", ["student"], [])


def test_one_pattern_everywhere():
    schema = json.loads((ROOT / "schemas" / "manifest.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["slug"]["pattern"] == SLUG_PATTERN
    assert registration.SLUG_RE.pattern == SLUG_PATTERN
    assert backup_status.SLUG_RE.pattern == SLUG_PATTERN


def test_pattern_matches_the_rule_for_all_short_strings():
    pattern = re.compile(SLUG_PATTERN)
    for length in range(8):
        for chars in itertools.product("a1-", repeat=length):
            slug = "".join(chars)
            assert (pattern.fullmatch(slug) is not None) is form_ok(slug), slug


@pytest.mark.parametrize("length", [30, 31, 32])
def test_length_limits_stay(length):
    pattern = re.compile(SLUG_PATTERN)
    for slug in ("a" * length, "a-" + "b" * (length - 2), "ab" + "-" * (length - 3) + "c"):
        assert (pattern.fullmatch(slug) is not None) is form_ok(slug), slug


@pytest.mark.parametrize("slug", ["kurse", "raeume", "raumbuchung-probe", "raumbuchung-test", "syncshare-test", "ab-c",
                                  "a-b", "abc--d"])
def test_valid_slug_registers(validator, slug):
    assert validator.problems({**GOOD, "slug": slug}) == []


@pytest.mark.parametrize("slug", ["kurse-", "abc-", "ab--cd", "xn--abc", "a1--b"])
def test_dash_at_end_or_double_dash_at_3_4_is_rejected(validator, slug):
    problems = validator.problems({**GOOD, "slug": slug})
    assert len(problems) == 1 and problems[0].startswith("/slug: ")


@pytest.mark.parametrize("slug", ["portal", "www", "auth", "login", "logout", "admin", "api", "static", "assets",
                                  "mail", "apps"])
def test_reserved_names_are_rejected(validator, slug):
    assert slug in RESERVED_SLUGS
    assert validator.problems({**GOOD, "slug": slug}) == [f"/slug: '{slug}' is reserved"]


@pytest.mark.parametrize("slug", ["kurse", "ab-c", "abc--d", "a" * 31, "kurse-", "ab--cd", "xn--abc", "a" * 32, "ab"])
def test_same_pattern_works_in_bash(slug):
    """``tools/neue-app.sh`` prüft mit ``[[ =~ ]]`` (POSIX ERE): das Muster darf kein Lookahead brauchen."""
    muster = re.search(r"^SLUG_MUSTER='([^']+)'", SKRIPT.read_text(encoding="utf-8"), re.MULTILINE).group(1)
    result = subprocess.run(["bash", "-c", '[[ "$1" =~ $2 ]]', "_", slug, muster], check=False)
    assert result.returncode in (0, 1), "Bash kann das Muster nicht lesen"
    assert (result.returncode == 0) is form_ok(slug)
