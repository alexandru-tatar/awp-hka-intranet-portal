"""ILIAS im SDK (lokaler Prototyp, Branch ilias-lokal): Client, Modelle und Fake."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from platform_sdk.adapters import Adapters
from platform_sdk.adapters.ilias import IliasClient, errors
from platform_sdk.adapters.ilias.testing import FakeIlias
from platform_sdk.adapters.transport import BACKEND_UNAVAILABLE, CONTRACT_VIOLATION, NO_USER_CONTEXT
from platform_sdk.context import User, current_user
from platform_sdk.errors import AdapterError

LINK = "https://ilias.example.test/goto.php?target=crs_101&client_id=HSKA"
FILE = {"ref_id": 201, "title": "Blatt 1.pdf", "folder": ["Übungen"], "created": "2026-12-07T10:00:00+01:00",
        "updated": "2026-12-07T10:00:00+01:00", "size": 2048, "extension": "pdf",
        "link": "https://ilias.example.test/goto.php?target=file_201&client_id=HSKA"}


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


def test_courses_und_new_files_mit_adressen_wie_im_adapter():
    courses = Recorder({"items": [{"ref_id": 101, "title": "Mathe", "link": LINK}]})
    result = asyncio.run(IliasClient(courses).courses())
    assert courses.calls == [("/ilias/kurse", None)]
    assert result.items[0].ref_id == 101 and result.items[0].link == LINK

    files = Recorder({"course_ref_id": 101, "days": 14, "items": [FILE]})
    result = asyncio.run(IliasClient(files).new_files(101, days=14))
    assert files.calls == [("/ilias/kurse/101/neue-dateien", {"tage": "14"})]
    assert result.items[0].folder == ["Übungen"] and result.items[0].created.utcoffset() is not None


@pytest.mark.parametrize("answer", [
    {"items": [{"ref_id": 101, "title": "Mathe", "link": LINK, "neu": 1}]},  # unbekanntes Feld
    {"items": [{"ref_id": 101, "title": "Mathe", "link": "http://ilias.example.test/"}]},  # kein https
    {"items": [{"ref_id": 0, "title": "Mathe", "link": LINK}]},
    [],
])
def test_courses_vertragsverletzung(answer):
    with pytest.raises(AdapterError) as exc:
        asyncio.run(IliasClient(Recorder(answer)).courses())
    assert exc.value.type == CONTRACT_VIOLATION and exc.value.status == 502


@pytest.mark.parametrize("change", [{"created": "2026-12-07T10:00:00"}, {"size": -1}, {"link": None},
                                    {"extra": True}])
def test_new_files_vertragsverletzung(change):
    item = {**FILE, **change}
    item = {k: v for k, v in item.items() if not (k == "link" and v is None)}
    with pytest.raises(AdapterError) as exc:
        asyncio.run(IliasClient(Recorder({"course_ref_id": 101, "days": 7, "items": [item]})).new_files(101))
    assert exc.value.type == CONTRACT_VIOLATION


@pytest.mark.parametrize(("ref_id", "days"), [(0, 7), (-1, 7), ("101", 7), (True, 7), (101, 0), (101, 91), (101, 7.5)])
def test_new_files_falsche_eingabe_ohne_aufruf(ref_id, days):
    recorder = Recorder({})
    with pytest.raises(ValueError):
        asyncio.run(IliasClient(recorder).new_files(ref_id, days=days))
    assert recorder.calls == []


def test_entwicklungsmodus_ohne_testdaten():
    adapters = Adapters(SimpleNamespace(adapters_url=None))
    with pytest.raises(AdapterError) as exc:
        as_user(adapters.ilias.courses())
    assert exc.value.type == "not-implemented"


# --- Fake ----------------------------------------------------------------------------------------------------------

def fake_with_data() -> FakeIlias:
    fake = FakeIlias()
    fake.add_course(102, "programmieren 2")
    fake.add_course(101, "Mathematik 1")
    fake.add_file(101, 201, "Blatt 1.pdf", folder=["Übungen"], days_ago=1)
    fake.add_file(101, 202, "Alt.pdf", days_ago=40, updated_days_ago=2)
    fake.add_file(101, 203, "Sehr alt.pdf", days_ago=60)
    return fake


def test_fake_kurse_sortiert_mit_links():
    result = as_user(fake_with_data().client().courses())
    assert [c.title for c in result.items] == ["Mathematik 1", "programmieren 2"]
    assert result.items[0].link == LINK


def test_fake_neue_dateien_nach_tagen_neueste_zuerst():
    fake = fake_with_data()
    result = as_user(fake.client().new_files(101))
    assert [f.title for f in result.items] == ["Blatt 1.pdf", "Alt.pdf"]
    assert as_user(fake.client().new_files(101, days=90)).items[-1].title == "Sehr alt.pdf"
    assert fake.calls[0] == ("GET", "/ilias/kurse/101/neue-dateien", {"tage": "7"})


@pytest.mark.parametrize(("setup", "ref_id", "status", "kind"), [
    (lambda f: None, 999, 404, errors.NOT_FOUND),
    (lambda f: f.forbidden.add(101), 101, 403, errors.FORBIDDEN),
    (lambda f: setattr(f, "accounts", {"jemand-anderes"}), 101, 404, errors.NO_ACCOUNT),
    (lambda f: setattr(f, "fail", (503, None)), 101, 503, BACKEND_UNAVAILABLE),
])
def test_fake_fehler_wie_der_adapter(setup, ref_id, status, kind):
    fake = fake_with_data()
    setup(fake)
    with pytest.raises(AdapterError) as exc:
        as_user(fake.client().new_files(ref_id))
    assert (exc.value.status, exc.value.type) == (status, kind)


def test_fake_nur_waehrend_einer_anfrage():
    with pytest.raises(AdapterError) as exc:
        asyncio.run(fake_with_data().client().courses())
    assert exc.value.type == NO_USER_CONTEXT


def test_fake_install_und_uninstall():
    class Portal:
        adapters = Adapters(SimpleNamespace(adapters_url=None))
    original = Portal.adapters.ilias
    fake = FakeIlias().install(Portal)
    assert Portal.adapters.ilias is not original
    fake.uninstall()
    assert Portal.adapters.ilias is original
