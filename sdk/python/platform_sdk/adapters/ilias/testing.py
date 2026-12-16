"""ILIAS für Tests der App: Kurse und Dateien im Speicher, die sich wie der Adapter verhalten (gleiche Fehlertypen).

Beispiel (pytest)::

    from platform_sdk.adapters.ilias.testing import FakeIlias

    @pytest.fixture
    def ilias():
        fake = FakeIlias()
        fake.add_course(101, "Mathematik 1")
        fake.add_folder(101, 150, "Übungen")
        fake.add_file(101, 201, "Blatt 1.pdf", folder=["Übungen"], days_ago=1, content=b"%PDF-1.4 ...")
        fake.install(portal)          # portal.adapters.ilias arbeitet jetzt mit dem Fake
        yield fake
        fake.uninstall()
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from ...context import current_user
from ...errors import AdapterError
from ..transport import BACKEND_TIMEOUT, BACKEND_UNAVAILABLE, DOWNLOAD_TOO_LARGE, NO_USER_CONTEXT
from . import errors
from .client import MAX_DOWNLOAD, IliasClient

ALL_VERSIONS_MAX = 32 * 1024 * 1024  # wie der Adapter: Inhalt aller Versionen in einer Antwort von ILIAS

BASE_URL = "https://ilias.example.test/"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
# Typ nach Endung, wie die feste Liste des Adapters (Auszug); sonst application/octet-stream.
MEDIA_TYPES = {"pdf": "application/pdf", "txt": "text/plain", "zip": "application/zip", "png": "image/png",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def _link(target: str) -> str:
    return f"{BASE_URL}goto.php?{urlencode({'target': target, 'client_id': 'HSKA'})}"


class FakeIlias:
    """Kurse und Dateien im Speicher. Die Person kommt wie im Adapter nur aus der Anmeldung (``sub``).

    - ``add_course``, ``add_folder`` und ``add_file`` legen Testdaten an; Zeiten relativ zu ``now`` (fest, Standard
      ``NOW``). Ordner erscheinen in ``contents`` nur, wenn sie mit ``add_folder`` angelegt sind; Dateien gehören über
      ``folder`` (Namen von oben nach unten) zu ihnen.
    - ``accounts``: Personen (``sub``) mit verbundenem Konto; ``None`` (Standard): jede Person. Sonst
      ``ilias-no-account``.
    - ``forbidden``: Kurse, Ordner oder Dateien (ref_id), die ILIAS verweigert (``ilias-forbidden``). Wie im Adapter
      (und in ILIAS 9) nur genau diese Objekte, nicht, was darunter liegt; in Listen fehlen sie.
    - ``broken``: Kurse (ref_id), deren neue Dateien technisch scheitern (``backend-timeout``); in der Übersicht steht
      bei ihnen ``problem = "technical"``, die anderen Kurse bleiben.
    - ``calls``: jeder Aufruf als ``(methode, pfad, params)``.
    - ``fail = (status, type)``: jeder folgende Aufruf scheitert so (``type`` None → ``backend-unavailable``).
    """

    def __init__(self) -> None:
        self.now = NOW
        self.courses: dict[int, str] = {}
        self.files: dict[int, list[dict[str, Any]]] = {}
        self.folders: dict[int, dict[str, Any]] = {}
        self.accounts: set[str] | None = None
        self.forbidden: set[int] = set()
        self.broken: set[int] = set()
        self.calls: list[tuple[str, str, Any]] = []
        self.fail: tuple[int, str | None] | None = None
        self._installed: tuple[Any, Any] | None = None

    # --- Einbau -----------------------------------------------------------------------------------------------

    def client(self) -> IliasClient:
        return IliasClient(self)

    def install(self, portal: Any) -> FakeIlias:
        """``portal.adapters.ilias`` durch einen Client mit diesem Fake ersetzen (``uninstall`` stellt zurück)."""
        self._installed = (portal, portal.adapters.ilias)
        portal.adapters.ilias = self.client()
        return self

    def uninstall(self) -> None:
        if self._installed:
            portal, original = self._installed
            portal.adapters.ilias = original
            self._installed = None

    # --- Testdaten --------------------------------------------------------------------------------------------

    def add_course(self, ref_id: int, title: str) -> None:
        self.courses[ref_id] = title
        self.files.setdefault(ref_id, [])

    def add_file(self, course: int, ref_id: int, title: str, *, folder: list[str] | None = None,
                 days_ago: float = 0, updated_days_ago: float | None = None, size: int | None = 1024,
                 extension: str | None = "pdf", content: bytes | None = None, versions: int = 1) -> None:
        """Datei im Kurs ``course`` (muss es geben), angelegt vor ``days_ago`` Tagen, geändert vor
        ``updated_days_ago`` Tagen (ohne Angabe: gleich angelegt). ``content``: Inhalt für ``download`` (ohne Angabe:
        ein kurzer Text); ``size`` über 10 MB → ``ilias-too-large`` wie im Adapter. ``versions``: Zahl der Versionen;
        zusammen zu groß (wie im Adapter geschätzt) → ``ilias-too-many-versions``."""
        if course not in self.courses:
            raise KeyError(f"Kurs {course} fehlt: zuerst add_course")
        created = self.now - timedelta(days=days_ago)
        updated = self.now - timedelta(days=days_ago if updated_days_ago is None else updated_days_ago)
        self.files[course].append({"ref_id": ref_id, "title": title, "folder": list(folder or []),
                                   "created": created, "updated": updated, "size": size, "extension": extension,
                                   "content": content if content is not None else f"Inhalt von {title}".encode(),
                                   "versions": versions})

    def add_folder(self, parent: int, ref_id: int, title: str) -> None:
        """Ordner in einem Kurs oder Ordner ``parent`` (muss es geben)."""
        if parent in self.courses:
            course, path = parent, [title]
        elif parent in self.folders:
            course, path = self.folders[parent]["course"], [*self.folders[parent]["path"], title]
        else:
            raise KeyError(f"Kurs oder Ordner {parent} fehlt: zuerst add_course oder add_folder")
        self.folders[ref_id] = {"parent": parent, "course": course, "path": path, "title": title}

    # --- wie der Adapter --------------------------------------------------------------------------------------

    async def get(self, path: str, params: dict[str, str] | None) -> Any:
        user = current_user.get()
        if user is None:
            raise AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.")
        self.calls.append(("GET", path, params))
        if self.fail:
            status, kind = self.fail
            raise AdapterError(status, kind or BACKEND_UNAVAILABLE, "Fake")
        if self.accounts is not None and user.sub not in self.accounts:
            raise AdapterError(404, errors.NO_ACCOUNT, "Fake")
        if path == "/ilias/kurse":
            items = sorted(self.courses.items(), key=lambda course: course[1].casefold())
            return {"items": [{"ref_id": ref_id, "title": title, "link": _link(f"crs_{ref_id}")}
                              for ref_id, title in items]}
        if path == "/ilias/uebersicht":
            return self._overview(int((params or {}).get("tage", "7")))
        parts = path.split("/")
        if len(parts) == 5 and parts[1:3] == ["ilias", "kurse"] and parts[4] == "neue-dateien" and parts[3].isdigit():
            return self._new_files(int(parts[3]), int((params or {}).get("tage", "7")))
        if len(parts) == 5 and parts[1:3] == ["ilias", "objekte"] and parts[3].isdigit():
            if parts[4] == "inhalt":
                return self._contents(int(parts[3]))
            if parts[4] == "neue-dateien":
                return self._recent_files(int(parts[3]), int((params or {}).get("tage", "7")))
        if len(parts) == 4 and parts[1:3] == ["ilias", "dateien"] and parts[3].isdigit():
            return self._file_info(int(parts[3]))
        raise AssertionError(f"unerwarteter Aufruf GET {path}")

    async def get_bytes(self, path: str, *, max_bytes: int) -> bytes:
        user = current_user.get()
        if user is None:
            raise AdapterError(500, NO_USER_CONTEXT, "Aufruf außerhalb einer Anfrage einer angemeldeten Person.")
        self.calls.append(("GET", path, None))
        if self.fail:
            status, kind = self.fail
            raise AdapterError(status, kind or BACKEND_UNAVAILABLE, "Fake")
        if self.accounts is not None and user.sub not in self.accounts:
            raise AdapterError(404, errors.NO_ACCOUNT, "Fake")
        parts = path.split("/")
        if len(parts) == 5 and parts[1:3] == ["ilias", "dateien"] and parts[4] == "inhalt" and parts[3].isdigit():
            _, f = self._file(int(parts[3]))
            size = f["size"] if f["size"] is not None else len(f["content"])
            if size > MAX_DOWNLOAD:
                raise AdapterError(413, errors.TOO_LARGE, "Fake")
            if f["versions"] * (size * 4 // 3 + 4) + 64 * 1024 > ALL_VERSIONS_MAX:
                raise AdapterError(413, errors.TOO_MANY_VERSIONS, "Fake")
            if len(f["content"]) > max_bytes:
                raise AdapterError(413, DOWNLOAD_TOO_LARGE, f"mehr als max_bytes={max_bytes}")
            return f["content"]
        raise AssertionError(f"unerwarteter Aufruf GET {path}")

    # --- Objekte und Dateien: Grenze ist wie im Adapter nur das „Leserecht“ (forbidden) --------------------------

    def _blocked(self, *refs: int) -> None:
        if any(ref in self.forbidden for ref in refs):
            raise AdapterError(403, errors.FORBIDDEN, "Fake")

    def _container(self, ref_id: int) -> tuple[int, list[str]]:
        """Kurs und Ordnerpfad eines Kurses oder Ordners; sonst ilias-not-found."""
        if ref_id in self.courses:
            self._blocked(ref_id)
            return ref_id, []
        if ref_id in self.folders:
            folder = self.folders[ref_id]
            self._blocked(ref_id)
            return folder["course"], folder["path"]
        raise AdapterError(404, errors.NOT_FOUND, "Fake")

    def _file(self, ref_id: int) -> tuple[int, dict[str, Any]]:
        for course, files in self.files.items():
            for f in files:
                if f["ref_id"] == ref_id:
                    self._blocked(ref_id)
                    return course, f
        raise AdapterError(404, errors.NOT_FOUND, "Fake")

    def _item(self, f: dict[str, Any], folder: list[str]) -> dict[str, Any]:
        return {"ref_id": f["ref_id"], "title": f["title"], "folder": folder, "created": f["created"].isoformat(),
                "updated": f["updated"].isoformat(), "size": f["size"], "extension": f["extension"],
                "link": _link(f"file_{f['ref_id']}")}

    def _contents(self, ref_id: int) -> dict[str, Any]:
        course, path = self._container(ref_id)
        items = [{"ref_id": ref, "type": "fold", "title": item["title"], "description": "", "created": None,
                  "updated": None, "size": None, "extension": None, "link": _link(f"fold_{ref}")}
                 for ref, item in self.folders.items() if item["parent"] == ref_id and ref not in self.forbidden]
        items += [{"ref_id": f["ref_id"], "type": "file", "title": f["title"], "description": "",
                   "created": f["created"].isoformat(), "updated": f["updated"].isoformat(), "size": f["size"],
                   "extension": f["extension"], "link": _link(f"file_{f['ref_id']}")}
                  for f in self.files[course] if f["folder"] == path and f["ref_id"] not in self.forbidden]
        items.sort(key=lambda item: (item["title"].casefold(), item["ref_id"]))
        return {"ref_id": ref_id, "items": items}

    def _recent_files(self, ref_id: int, days: int) -> dict[str, Any]:
        course, path = self._container(ref_id)
        since = self.now - timedelta(days=days)
        recent = [f for f in self.files[course]
                  if f["folder"][:len(path)] == path and max(f["created"], f["updated"]) >= since
                  and f["ref_id"] not in self.forbidden]
        recent.sort(key=lambda f: (max(f["created"], f["updated"]), f["ref_id"]), reverse=True)
        return {"ref_id": ref_id, "days": days, "items": [self._item(f, f["folder"][len(path):]) for f in recent]}

    def _file_info(self, ref_id: int) -> dict[str, Any]:
        _, f = self._file(ref_id)
        filename = f["title"]
        extension = filename.rpartition(".")[2].lower() if "." in filename else None
        return {"ref_id": ref_id, "title": f["title"], "filename": filename,
                "size": f["size"] if f["size"] is not None else len(f["content"]),
                "media_type": MEDIA_TYPES.get(extension or "", "application/octet-stream"), "extension": extension,
                "version": f["versions"], "updated": f["updated"].isoformat(), "link": _link(f"file_{ref_id}")}

    def _new_files(self, course: int, days: int) -> dict[str, Any]:
        if course not in self.courses:
            raise AdapterError(404, errors.NOT_FOUND, "Fake")
        if course in self.forbidden:
            raise AdapterError(403, errors.FORBIDDEN, "Fake")
        if course in self.broken:
            raise AdapterError(504, BACKEND_TIMEOUT, "Fake")
        since = self.now - timedelta(days=days)
        recent = [f for f in self.files[course] if max(f["created"], f["updated"]) >= since]
        recent.sort(key=lambda f: (max(f["created"], f["updated"]), f["ref_id"]), reverse=True)
        return {"course_ref_id": course, "days": days, "items": [self._item(f, f["folder"]) for f in recent]}

    def _overview(self, days: int) -> dict[str, Any]:
        """Wie der Adapter: Kurse nach Titel, je Kurs die neuen Dateien; ein Problem steht nur bei diesem Kurs."""
        items = []
        for ref_id, title in sorted(self.courses.items(), key=lambda course: course[1].casefold()):
            course = {"ref_id": ref_id, "title": title, "link": _link(f"crs_{ref_id}")}
            try:
                files, problem = self._new_files(ref_id, days)["items"], None
            except AdapterError as error:
                files = []
                problem = error.type if error.type in (errors.FORBIDDEN, errors.NOT_FOUND) else errors.TECHNICAL
            items.append({"course": course, "files": files, "problem": problem})
        return {"days": days, "items": items}
