"""GitLabClient: die wenigen GitLab-Aufrufe, die das Anlegen einer App braucht (HKA-177, vorher GitHub in HKA-82).

Das Portal spricht mit dem lokalen GitLab als Dienstkonto mit einem Access Token (Scope ``api``). Das Token wird nur beim
Start aus der Datei gelesen und nie ausgegeben. Fehler tragen nur den Namen des Schrittes und den HTTP-Status, nie Header,
Token oder Antworttexte.
"""

from __future__ import annotations

import base64
from typing import Any, Final
from urllib.parse import quote

import httpx

from ..core.config import AppCreationConfig

LIST_TIMEOUT: Final = 5  # Sekunden; auf die Liste der Merge Requests kann eine Seite warten
DEVELOPER: Final = 30
MAINTAINER: Final = 40
NO_ONE: Final = 0


class GitLabError(Exception):
    """Ein GitLab-Aufruf ist fehlgeschlagen. Der Text enthält nie Token, Header oder Antworttexte.

    :ivar op: Name des Aufrufs, zum Beispiel ``protect_branch``
    :ivar status: HTTP-Status oder ``None`` bei einem Verbindungsfehler
    """

    def __init__(self, op: str, status: int | None = None) -> None:
        """:param op: Name des Aufrufs
        :param status: HTTP-Status, ``None`` bei Verbindungsfehler
        """
        super().__init__(f"GitLab {op} fehlgeschlagen" + (f" (HTTP {status})" if status is not None else " (keine Verbindung)"))
        self.op: str = op
        self.status: int | None = status


def _enc(path: str) -> str:
    """Einen Projekt- oder Dateipfad für die URL kodieren (``gruppe/name`` wird zu ``gruppe%2Fname``)."""
    return quote(path, safe="")


class GitLabClient:
    """Spricht mit der GitLab-API (``/api/v4``) als Dienstkonto."""

    def __init__(self, cfg: AppCreationConfig, http: httpx.Client | None = None) -> None:
        """Konstruktor; liest das Token.

        :param cfg: Einstellungen des Abschnitts ``app_creation``
        :param http: Fertiger HTTP-Client, in Tests mit ``httpx.MockTransport``
        :raises ValueError: Falls die Token-Datei nicht lesbar oder leer ist (ohne Inhalt in der Meldung)
        """
        self._cfg = cfg
        try:
            token = cfg.token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        if not token or any(c.isspace() for c in token):
            raise ValueError("Das GitLab-Token ist nicht lesbar oder leer")
        self._token = token
        verify: Any = str(cfg.ca_file) if cfg.ca_file is not None else True
        self._http = http or httpx.Client(base_url=f"{cfg.gitlab_url}/api/v4", timeout=15, follow_redirects=False,
                                          trust_env=False, verify=verify)
        self._owned = http is None

    def __repr__(self) -> str:
        return f"GitLabClient(url={self._cfg.gitlab_url})"

    def close(self) -> None:
        """Den eigenen HTTP-Client schließen."""
        if self._owned:
            self._http.close()

    def _call(self, op: str, method: str, path: str, *, json: Any = None, params: dict | None = None,
              expect: tuple[int, ...] = (200,), timeout: Any = httpx.USE_CLIENT_DEFAULT) -> httpx.Response:
        try:
            response = self._http.request(method, path, headers={"PRIVATE-TOKEN": self._token}, json=json, params=params,
                                          timeout=timeout)
        except httpx.HTTPError:
            raise GitLabError(op) from None
        if response.status_code not in expect:
            raise GitLabError(op, response.status_code)
        return response

    @staticmethod
    def _json(op: str, response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            raise GitLabError(op, response.status_code) from None

    # ── Lesen ──────────────────────────────────────────────────────────────────────────────────

    def project(self, path: str) -> dict | None:
        """Ein Projekt lesen.

        :param path: ``gruppe/name`` oder die Nummer des Projekts
        :return: Die Antwort von GitLab oder ``None``, falls es das Projekt nicht gibt
        :rtype: dict | None
        :raises GitLabError: Bei anderen Fehlern
        """
        response = self._call("project", "GET", f"/projects/{_enc(str(path))}", expect=(200, 404))
        return self._json("project", response) if response.status_code == 200 else None

    def active_user_id(self, username: str) -> int | None:
        """Die Nummer eines aktiven Kontos.

        :param username: Benutzername in GitLab (beim LDAP-Login der HKA-Name in Kleinbuchstaben)
        :return: Nummer oder ``None``, falls es das Konto nicht gibt oder es gesperrt bzw. noch nicht freigegeben ist
        :rtype: int | None
        :raises GitLabError: Bei Fehlern
        """
        users = self._json("user", self._call("user", "GET", "/users", params={"username": username}))
        for user in users if isinstance(users, list) else []:
            if isinstance(user, dict) and user.get("username", "").lower() == username.lower():
                return int(user["id"]) if user.get("state") == "active" else None
        return None

    def file(self, project_id: int, path: str, ref: str = "main") -> tuple[str, str] | None:
        """Eine Datei lesen.

        :param project_id: Nummer des Projekts
        :param path: Pfad der Datei
        :param ref: Zweig
        :return: Inhalt und letzter Commit der Datei oder ``None``, falls es die Datei noch nicht gibt
        :rtype: tuple[str, str] | None
        :raises GitLabError: Bei anderen Fehlern
        """
        response = self._call("file", "GET", f"/projects/{project_id}/repository/files/{_enc(path)}",
                              params={"ref": ref}, expect=(200, 404))
        if response.status_code == 404:
            return None
        data = self._json("file", response)
        try:
            return base64.b64decode(data["content"]).decode("utf-8"), data["last_commit_id"]
        except (KeyError, ValueError, TypeError):
            raise GitLabError("file", response.status_code) from None

    def open_merge_requests(self, group: str, target: str) -> list[dict]:
        """Die offenen Merge Requests aller Projekte einer Gruppe, die ältesten zuerst, höchstens 100.

        :param group: Gruppe der App-Projekte
        :param target: Zielzweig
        :return: Die Merge Requests, wie GitLab sie liefert
        :rtype: list[dict]
        :raises GitLabError: Bei Fehlern
        """
        response = self._call("merge_requests", "GET", f"/groups/{_enc(group)}/merge_requests", timeout=LIST_TIMEOUT, params={
            "state": "opened", "scope": "all", "target_branch": target, "order_by": "created_at", "sort": "asc",
            "per_page": 100})
        data = self._json("merge_requests", response)
        if not isinstance(data, list):
            raise GitLabError("merge_requests", response.status_code)
        return data

    def branch_commit(self, project_id: int, branch: str) -> dict | None:
        """Der letzte Commit eines Zweigs.

        :param project_id: Nummer des Projekts
        :param branch: Zweig
        :return: Der Commit, wie GitLab ihn liefert (``id``, ``title``, ``author_name``, ``committed_date``), oder
            ``None``, falls es den Zweig nicht gibt
        :rtype: dict | None
        :raises GitLabError: Bei anderen Fehlern
        """
        response = self._call("branch", "GET", f"/projects/{project_id}/repository/branches/{_enc(branch)}",
                              expect=(200, 404), timeout=LIST_TIMEOUT)
        if response.status_code == 404:
            return None
        data = self._json("branch", response)
        commit = data.get("commit") if isinstance(data, dict) else None
        return commit if isinstance(commit, dict) else None

    def project_merge_requests(self, project_id: int, target: str) -> list[dict]:
        """Die letzten Merge Requests eines Projekts in einen Zweig, offene und erledigte, die neuesten zuerst.

        :param project_id: Nummer des Projekts
        :param target: Zielzweig
        :return: Höchstens 20 Merge Requests, wie GitLab sie liefert
        :rtype: list[dict]
        :raises GitLabError: Bei Fehlern
        """
        response = self._call("merge_requests", "GET", f"/projects/{project_id}/merge_requests", timeout=LIST_TIMEOUT,
                              params={"state": "all", "target_branch": target, "order_by": "updated_at",
                                      "sort": "desc", "per_page": 20})
        data = self._json("merge_requests", response)
        if not isinstance(data, list):
            raise GitLabError("merge_requests", response.status_code)
        return [item for item in data if isinstance(item, dict)]

    # ── Schreiben ──────────────────────────────────────────────────────────────────────────────

    def fork(self, template: str, namespace: str, name: str, *, description: str, visibility: str) -> dict:
        """Den Golden Master in die Gruppe der Apps forken. GitLab kopiert im Hintergrund weiter.

        :param template: Projektpfad des Golden Master
        :param namespace: Gruppe des neuen Projekts
        :param name: Name und Pfad des neuen Projekts
        :param description: Beschreibung
        :param visibility: ``private`` oder ``internal``
        :return: Das neue Projekt (``id``, ``web_url``, ``ssh_url_to_repo``, ``import_status``)
        :rtype: dict
        :raises GitLabError: Bei Fehlern, auch wenn der Name in der Gruppe schon vergeben ist (HTTP 409)
        """
        response = self._call("fork", "POST", f"/projects/{_enc(template)}/fork", expect=(201,), json={
            "namespace_path": namespace, "name": name, "path": name, "description": description,
            "visibility": visibility})
        data = self._json("fork", response)
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise GitLabError("fork", response.status_code)
        return data

    def put_file(self, project_id: int, path: str, text: str, last_commit_id: str, message: str,
                 branch: str = "main") -> None:
        """Eine vorhandene Datei ersetzen. Scheitert, wenn sich die Datei inzwischen geändert hat.

        :param project_id: Nummer des Projekts
        :param path: Pfad der Datei
        :param text: Neuer Inhalt
        :param last_commit_id: Letzter Commit der Datei beim Lesen
        :param message: Commit-Nachricht
        :param branch: Zweig
        :raises GitLabError: Bei Fehlern
        """
        self._call("put_file", "PUT", f"/projects/{project_id}/repository/files/{_enc(path)}", json={
            "branch": branch, "content": text, "commit_message": message, "last_commit_id": last_commit_id})

    def create_branch(self, project_id: int, branch: str, ref: str = "main") -> None:
        """Einen Zweig anlegen.

        :param project_id: Nummer des Projekts
        :param branch: Name des neuen Zweigs
        :param ref: Zweig, von dem er abzweigt
        :raises GitLabError: Bei Fehlern
        """
        self._call("create_branch", "POST", f"/projects/{project_id}/repository/branches", expect=(201,),
                   params={"branch": branch, "ref": ref})

    def configure(self, project_id: int, topics: list[str], topic: str) -> None:
        """Topic ergänzen (vorhandene bleiben) und Merge Requests standardmäßig ins eigene Projekt richten.

        Die Fork-Beziehung zum Golden Master bleibt: Sie zu lösen darf nur ein Owner, der Bot ist Maintainer. Mit
        ``mr_default_target_self`` zeigt ein neuer Merge Request trotzdem nie auf den Golden Master.

        :param project_id: Nummer des Projekts
        :param topics: Topics des Projekts
        :param topic: Neues Topic
        :raises GitLabError: Bei Fehlern
        """
        self._call("configure", "PUT", f"/projects/{project_id}", json={
            "topics": topics if topic in topics else [*topics, topic], "mr_default_target_self": True})

    def add_member(self, project_id: int, user_id: int, access_level: int = DEVELOPER) -> None:
        """Eine Person ins Projekt aufnehmen (Developer: darf auf ``develop`` pushen, nicht auf ``main``).

        :param project_id: Nummer des Projekts
        :param user_id: Nummer des Kontos
        :param access_level: Rolle im Projekt
        :raises GitLabError: Bei Fehlern
        """
        self._call("add_member", "POST", f"/projects/{project_id}/members", expect=(201, 409),
                   json={"user_id": user_id, "access_level": access_level})

    def protect_main(self, project_id: int) -> None:
        """``main`` schützen: niemand pusht direkt, mergen dürfen nur Maintainer, kein Force-Push.

        Ein Schutz, den GitLab beim Anlegen schon gesetzt hat, wird ersetzt.

        :param project_id: Nummer des Projekts
        :raises GitLabError: Bei Fehlern
        """
        self._call("unprotect_main", "DELETE", f"/projects/{project_id}/protected_branches/main", expect=(204, 404))
        self._call("protect_main", "POST", f"/projects/{project_id}/protected_branches", expect=(201,), json={
            "name": "main", "push_access_level": NO_ONE, "merge_access_level": MAINTAINER, "allow_force_push": False})
