"""ILIAS-Übersicht im SDK (lokaler Prototyp, Branch ilias-lokal): overview(), Modelle, FakeIlias.

Die Fälle in ``ilias_uebersicht_faelle.json`` prüft JavaScript genauso (``ilias-uebersicht.test.js``).
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from platform_sdk.adapters.ilias import IliasClient, errors
from platform_sdk.adapters.ilias.testing import FakeIlias
from platform_sdk.adapters.transport import BACKEND_TIMEOUT, BACKEND_UNAVAILABLE, CONTRACT_VIOLATION
from platform_sdk.context import User, current_user
from platform_sdk.errors import AdapterError

FAELLE = json.loads((Path(__file__).parent / "ilias_uebersicht_faelle.json").read_text(encoding="utf-8"))


class Recorder:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[tuple[str, Any]] = []

    async def get(self, path: str, params: dict[str, str] | None) -> Any:
        self.calls.append((path, params))
        return self.answer


def as_user(coroutine, sub: str = "student-test"):
    async def run():
        current_user.set(User(sub=sub, name="Test", roles=("student",)))
        return await coroutine
    return asyncio.run(run())


def scenario() -> FakeIlias:
    """Gleiche Testdaten wie in JavaScript."""
    fake = FakeIlias()
    fake.add_course(101, "Mathematik 1")
    fake.add_course(102, "Betriebssysteme")
    fake.add_course(103, "Chemie")
    fake.add_file(101, 201, "Blatt 1.pdf", folder=["Übungen"], days_ago=3)
    fake.add_file(101, 202, "Blatt 2.pdf", days_ago=1)
    fake.add_file(101, 203, "Alt.pdf", days_ago=30)
    fake.add_file(103, 301, "Versuch.pdf", days_ago=1)
    fake.forbidden = {102}
    fake.broken = {103}
    return fake


def test_ein_aufruf_mit_adresse_wie_im_adapter():
    recorder = Recorder(FAELLE["gueltig"])
    result = asyncio.run(IliasClient(recorder).overview(14))
    assert recorder.calls == [("/ilias/uebersicht", {"tage": "14"})]
    assert result.days == 14
    assert [(i.course.ref_id, i.problem) for i in result.items] == [
        (102, errors.FORBIDDEN), (103, errors.TECHNICAL), (101, None), (104, "ilias-neuer-fall")]
    files = result.items[2].files
    assert [f.ref_id for f in files] == [201] and files[0].folder == ["Übungen"]
    assert files[0].created.utcoffset() is not None


def test_standard_sind_sieben_tage():
    recorder = Recorder({"days": 7, "items": []})
    asyncio.run(IliasClient(recorder).overview())
    assert recorder.calls == [("/ilias/uebersicht", {"tage": "7"})]


@pytest.mark.parametrize("fall", FAELLE["ungueltig"], ids=[f["warum"] for f in FAELLE["ungueltig"]])
def test_vertragsverletzung(fall):
    with pytest.raises(AdapterError) as exc:
        asyncio.run(IliasClient(Recorder(fall["antwort"])).overview(14))
    assert exc.value.type == CONTRACT_VIOLATION and exc.value.status == 502


@pytest.mark.parametrize("days", [0, 91, True, "7", 7.0])
def test_tage_ausserhalb_ohne_aufruf(days):
    recorder = Recorder({"days": 7, "items": []})
    with pytest.raises(ValueError):
        asyncio.run(IliasClient(recorder).overview(days))
    assert recorder.calls == []


def test_fake_wie_der_adapter():
    fake = scenario()
    result = as_user(fake.client().overview(FAELLE["fake"]["tage"]))
    got = [{"ref_id": i.course.ref_id, "title": i.course.title, "problem": i.problem,
            "dateien": [f.ref_id for f in i.files]} for i in result.items]
    assert got == FAELLE["fake"]["erwartet"]
    assert fake.calls == [("GET", "/ilias/uebersicht", {"tage": "14"})]


def test_fake_broken_gilt_auch_fuer_new_files():
    fake = scenario()
    with pytest.raises(AdapterError) as exc:
        as_user(fake.client().new_files(103))
    assert exc.value.status == 504 and exc.value.type == BACKEND_TIMEOUT


def test_fake_ohne_konto_und_fail_wie_bei_anderen_aufrufen():
    fake = scenario()
    fake.accounts = {"jemand-anderes"}
    with pytest.raises(AdapterError) as exc:
        as_user(fake.client().overview())
    assert exc.value.status == 404 and exc.value.type == errors.NO_ACCOUNT
    fake.accounts = None
    fake.fail = (503, None)
    with pytest.raises(AdapterError) as exc:
        as_user(fake.client().overview())
    assert exc.value.status == 503 and exc.value.type == BACKEND_UNAVAILABLE


def test_fake_install_fuer_apps():
    from types import SimpleNamespace
    portal = SimpleNamespace(adapters=SimpleNamespace(ilias="original"))
    fake = scenario().install(portal)
    assert isinstance(portal.adapters.ilias, IliasClient)
    fake.uninstall()
    assert portal.adapters.ilias == "original"
