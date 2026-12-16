"""Branch zugang-lokal: Rechte ``zugang:exchange`` und ``zugang:ilias`` im Manifest (Feld ``adapters``).

Mit einem dieser Rechte legt das Gateway den verschlüsselten ``zug`` in die Assertion der App. Nur in der lokalen
Konfiguration, nicht auf der VM.
"""
import yaml

from conftest import ROOT
from portal.registry import ManifestValidator
from test_manifest import mutate


def validator(name):
    cfg = yaml.safe_load((ROOT / "dev" / name).read_text())
    return ManifestValidator(ROOT / "schemas" / "manifest.schema.json", cfg["role_vocabulary"], cfg["adapter_scopes"])


def test_lokal_darf_eine_app_zugang_verlangen():
    v = validator("gateway.compose.yml")
    assert v.problems(mutate(adapters=["zugang:exchange"])) == []
    assert v.problems(mutate(adapters=["zugang:exchange", "zugang:ilias", "bwsync:read"])) == []
    assert v.problems(mutate(adapters=["zugang:bwsync"])) == ["/adapters: unknown adapter scope 'zugang:bwsync'"]


def test_auf_der_vm_noch_nicht():
    assert validator("gateway.vm.yml").problems(mutate(adapters=["zugang:exchange"])) == [
        "/adapters: unknown adapter scope 'zugang:exchange'"]
