"""ILIAS im SDK (lokaler Prototyp, Branch ilias-lokal): Inhalt, neue Dateien unter einem Objekt, Datei-Infos,
Download; Client, Modelle und Fake."""

import asyncio
from typing import Any

import pytest
from platform_sdk.adapters.ilias import IliasClient, errors
from platform_sdk.adapters.ilias.client import MAX_DOWNLOAD
from platform_sdk.adapters.ilias.testing import FakeIlias
from platform_sdk.adapters.transport import CONTRACT_VIOLATION, DOWNLOAD_TOO_LARGE
from platform_sdk.context import User, current_user
from platform_sdk.errors import AdapterError

LINK = "https://ilias.example.test/goto.php?target=file_201&client_id=HSKA"
OBJECT = {"ref_id": 150, "type": "fold", "title": "Übungen", "description": "", "created": None, "updated": None,
          "size": None, "extension": None, "link": "https://ilias.example.test/goto.php?target=fold_150&client_id=HSKA"}
INFO = {"ref_id": 201, "title": "Blatt 1.pdf", "filename": "Blatt 1.pdf", "size": 2048,
        "media_type": "application/pdf", "extension": "pdf", "version": 1, "updated": "2026-12-07T10:00:00+01:00",
        "link": LINK}


class Recorder:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[tuple[str, Any]] = []

    async def get(self, path: str, params: dict[str, str] | None) -> Any:
        self.calls.append((path, params))
        return self.answer

    async def get_bytes(self, path: str, *, max_bytes: int) -> bytes:
        self.calls.append((path, max_bytes))
        return self.answer


def as_user(coroutine, sub: str = "student-test"):
    async def run():
        current_user.set(User(sub=sub, name="Test", roles=("student",)))
        return await coroutine
    return asyncio.run(run())


# --- Client: Adressen wie im Adapter, strenge Modelle ---------------------------------------------------------------

def test_adressen_wie_im_adapter():
    rec = Recorder({"ref_id": 101, "items": [OBJECT]})
    assert asyncio.run(IliasClient(rec).contents(101)).items[0].type == "fold"
    rec2 = Recorder({"ref_id": 150, "days": 14, "items": []})
    asyncio.run(IliasClient(rec2).recent_files(150, days=14))
    rec3 = Recorder(INFO)
    info = asyncio.run(IliasClient(rec3).file_info(201))
    rec4 = Recorder(b"%PDF")
    assert asyncio.run(IliasClient(rec4).download(201)) == b"%PDF"
    assert rec.calls + rec2.calls + rec3.calls + rec4.calls == [
        ("/ilias/objekte/101/inhalt", None), ("/ilias/objekte/150/neue-dateien", {"tage": "14"}),
        ("/ilias/dateien/201", None), ("/ilias/dateien/201/inhalt", MAX_DOWNLOAD)]
    assert info.filename == "Blatt 1.pdf" and info.updated.utcoffset() is not None


@pytest.mark.parametrize("answer", [
    {**INFO, "neu": 1},
    {**INFO, "filename": ""},
    {**INFO, "media_type": "PDF"},
    {**INFO, "version": 0},
    {**INFO, "link": "http://ilias.example.test/"},
    {**INFO, "updated": "2026-12-07T10:00:00"},
])
def test_datei_infos_vertragsverletzung(answer):
    with pytest.raises(AdapterError) as exc:
        asyncio.run(IliasClient(Recorder(answer)).file_info(201))
    assert exc.value.type == CONTRACT_VIOLATION


@pytest.mark.parametrize("item", [{**OBJECT, "type": "Fold"}, {**OBJECT, "owner": 9}, {**OBJECT, "size": -1}])
def test_inhalt_vertragsverletzung(item):
    with pytest.raises(AdapterError) as exc:
        asyncio.run(IliasClient(Recorder({"ref_id": 101, "items": [item]})).contents(101))
    assert exc.value.type == CONTRACT_VIOLATION


@pytest.mark.parametrize("call", [
    lambda c: c.contents(0), lambda c: c.file_info(True), lambda c: c.download("201"),
    lambda c: c.download(201, max_bytes=-1), lambda c: c.recent_files(101, days=91),
])
def test_falsche_eingabe_ohne_aufruf(call):
    rec = Recorder({})
    with pytest.raises(ValueError):
        asyncio.run(call(IliasClient(rec)))
    assert rec.calls == []


# --- Fake -------------------------------------------------------------------------------------------------------------

def fake_with_tree() -> FakeIlias:
    fake = FakeIlias()
    fake.add_course(101, "Mathematik 1")
    fake.add_folder(101, 150, "Übungen")
    fake.add_folder(150, 151, "Lösungen")
    fake.add_file(101, 201, "Blatt 1.pdf", folder=["Übungen"], days_ago=1, content=b"%PDF-1.4 Blatt")
    fake.add_file(101, 202, "Lösung 1.pdf", folder=["Übungen", "Lösungen"], days_ago=2)
    fake.add_file(101, 203, "Skript.pdf", days_ago=40)
    fake.add_file(101, 204, "Video.mp4", days_ago=3, size=MAX_DOWNLOAD + 1, extension="mp4")
    return fake


def test_fake_inhalt_eine_ebene_sortiert():
    fake = fake_with_tree()
    course = as_user(fake.client().contents(101))
    # nach Titel ohne Groß/klein (casefold, wie der Adapter): „Ü“ steht nach „V“
    assert [(o.type, o.title) for o in course.items] == [("file", "Skript.pdf"), ("file", "Video.mp4"),
                                                         ("fold", "Übungen")]
    folder = as_user(fake.client().contents(150))
    assert [(o.type, o.title) for o in folder.items] == [("file", "Blatt 1.pdf"), ("fold", "Lösungen")]


def test_fake_neue_dateien_unter_ordner_relativ():
    result = as_user(fake_with_tree().client().recent_files(150, days=7))
    assert [(f.title, f.folder) for f in result.items] == [("Blatt 1.pdf", []), ("Lösung 1.pdf", ["Lösungen"])]


def test_fake_datei_infos_und_download():
    fake = fake_with_tree()
    info = as_user(fake.client().file_info(201))
    assert (info.filename, info.media_type, info.size, info.version) == ("Blatt 1.pdf", "application/pdf", 1024, 1)
    assert as_user(fake.client().download(201)) == b"%PDF-1.4 Blatt"
    assert fake.calls[-1] == ("GET", "/ilias/dateien/201/inhalt", None)


@pytest.mark.parametrize(("setup", "call", "status", "kind"), [
    (lambda f: None, lambda c: c.download(204), 413, errors.TOO_LARGE),
    (lambda f: None, lambda c: c.download(201, max_bytes=3), 413, DOWNLOAD_TOO_LARGE),
    (lambda f: None, lambda c: c.file_info(150), 404, errors.NOT_FOUND),  # Ordner ist keine Datei
    (lambda f: None, lambda c: c.contents(999), 404, errors.NOT_FOUND),
    (lambda f: f.forbidden.add(202), lambda c: c.download(202), 403, errors.FORBIDDEN),  # nur das Objekt selbst
    (lambda f: f.forbidden.add(150), lambda c: c.recent_files(150), 403, errors.FORBIDDEN),
    (lambda f: setattr(f, "accounts", {"jemand-anderes"}), lambda c: c.download(201), 404, errors.NO_ACCOUNT),
])
def test_fake_fehler_wie_der_adapter(setup, call, status, kind):
    fake = fake_with_tree()
    setup(fake)
    with pytest.raises(AdapterError) as exc:
        as_user(call(fake.client()))
    assert (exc.value.status, exc.value.type) == (status, kind)


def test_fake_verweigerte_objekte_fehlen_im_inhalt():
    fake = fake_with_tree()
    fake.forbidden.add(151)
    assert "Lösungen" not in [o.title for o in as_user(fake.client().contents(150)).items]


def test_fake_download_nur_waehrend_einer_anfrage():
    with pytest.raises(AdapterError) as exc:
        asyncio.run(fake_with_tree().client().download(201))
    assert exc.value.status == 500


def test_fake_zu_viele_versionen():
    fake = fake_with_tree()
    fake.add_file(101, 205, "Folien.pdf", size=3 * 1024 * 1024, versions=9)
    fake.add_file(101, 206, "Kurz.pdf", size=3 * 1024 * 1024, versions=2)
    with pytest.raises(AdapterError) as exc:
        as_user(fake.client().download(205))
    assert (exc.value.status, exc.value.type) == (413, errors.TOO_MANY_VERSIONS)
    assert as_user(fake.client().file_info(205)).version == 9
    assert as_user(fake.client().download(206)) == b"Inhalt von Kurz.pdf"


def test_neuer_fehlertyp():
    assert errors.TOO_MANY_VERSIONS == "ilias-too-many-versions"


def test_fake_forbidden_nur_das_objekt_selbst():
    fake = fake_with_tree()
    fake.forbidden.update({101, 150})  # Kurs und Ordner gesperrt, Dateien darin nicht
    assert as_user(fake.client().download(201)) == b"%PDF-1.4 Blatt"
    assert as_user(fake.client().file_info(202)).ref_id == 202
    assert [o.title for o in as_user(fake.client().contents(151)).items] == ["Lösung 1.pdf"]
    with pytest.raises(AdapterError) as exc:
        as_user(fake.client().contents(150))
    assert exc.value.type == errors.FORBIDDEN
