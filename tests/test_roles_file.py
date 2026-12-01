"""``dev/roles.yml``: Rollen aus der Anmeldung (AD-Ordner, Titelliste, lokale Konten) für das Gateway.

Die Titelliste pflegt später die HKA-IT. Die Tests fangen typische Pflegefehler ab (doppelte Titel, Leerzeichen,
unbekannte Rollen) und halten die Entscheidungen fest, ohne eine exakte Titelliste zu verlangen: neue Titel brauchen
keine Test-Änderung.
"""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ROLES_FILE = ROOT / "dev" / "roles.yml"
CONFIGS = ("gateway.dev.yml", "gateway.compose.yml", "gateway.vm.yml")
PLATFORM_ROLES = {"platform-admin", "maintainer"}


class _StrictLoader(yaml.SafeLoader):
    """Wie ``SafeLoader``, bricht aber bei doppelten Schlüsseln ab (normales YAML nimmt stillschweigend den letzten)."""


def _no_duplicates(loader, node, deep=False):
    keys = [loader.construct_object(key, deep=deep) for key, _ in node.value]
    duplicates = sorted({k for k in keys if keys.count(k) > 1})
    if duplicates:
        raise yaml.constructor.ConstructorError(None, None, f"doppelt: {duplicates}", node.start_mark)
    return loader.construct_mapping(node, deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates)


def load_roles(text: str) -> dict:
    return yaml.load(text, Loader=_StrictLoader)


def maps(raw: dict) -> dict[str, dict]:
    return {source["claim"]: source["map"] for source in raw["sources"]}


@pytest.fixture(scope="module")
def raw() -> dict:
    return load_roles(ROLES_FILE.read_text(encoding="utf-8"))


def test_structure(raw):
    assert set(raw) == {"sources", "default_roles"}
    assert raw["default_roles"] == []
    claims = [source["claim"] for source in raw["sources"]]
    assert len(claims) == len(set(claims)), "jeder Claim nur einmal"
    for source in raw["sources"]:
        assert set(source) == {"claim", "map"} and isinstance(source["map"], dict), source


@pytest.mark.parametrize("config", CONFIGS)
def test_roles_only_from_vocabulary(raw, config):
    vocabulary = set(yaml.safe_load((ROOT / "dev" / config).read_text(encoding="utf-8"))["role_vocabulary"])
    used = {role for mapping in maps(raw).values() for role in mapping.values()}
    assert used <= vocabulary, f"Rollen fehlen in role_vocabulary von {config}: {sorted(used - vocabulary)}"


def test_values_are_clean_text(raw):
    for claim, mapping in maps(raw).items():
        for value, role in mapping.items():
            assert isinstance(value, str) and isinstance(role, str), (claim, value, role)
            assert value == value.strip() and value, f"{claim}: Leerzeichen am Anfang oder Ende in {value!r}"


def test_duplicate_title_is_reported():
    with pytest.raises(yaml.constructor.ConstructorError, match="doppelt"):
        load_roles('sources:\n  - claim: title\n    map:\n      "Professor": professor\n      "Professor": lecturer\n')


def test_decisions(raw):
    mapping = maps(raw)
    assert mapping["hka_konto"] == {"studenten": "student", "mitarbeiter": "employee"}
    titles = mapping["title"]
    for title in ("Professor", "Professorin", "Professor(in)"):
        assert titles.get(title) == "professor", title
    for title in ("Lehrbeauftragter", "Lehrbeauftragte", "Lehrbeauftragte(r)"):
        assert titles.get(title) == "lecturer", title
    assert "Student" not in titles, "Studierende bekommen ihre Rolle aus dem Ordner, nicht aus dem Titel"


def test_platform_rights_never_from_ad(raw):
    mapping = maps(raw)
    for claim in ("hka_konto", "title"):
        assert not set(mapping[claim].values()) & PLATFORM_ROLES, f"{claim}: Plattform-Rechte nur über Grants"
