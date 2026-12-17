"""Ein erfundenes GitLab für die Tests von HKA-177: ``httpx.MockTransport`` mit Zustand, ohne Netz.

Es prüft wie GitLab das Token im Header ``PRIVATE-TOKEN``. Jeder Schreibaufruf landet in ``writes``. ``fail`` lässt einen
Schritt mit einem Status scheitern, ``pending_polls`` lässt den Fork eine Weile ``started`` melden.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote

import httpx

TOKEN = "nur-ein-testwert-fuer-das-fake-gitlab"
BASE_URL = "https://gitlab.test/api/v4"
WEB = "https://gitlab.test"
SSH = "ssh://git@gitlab.test:2222"

MANIFEST = json.dumps({"slug": "meine-app", "name": "Meine App", "category": "Sonstiges",
                       "menu": {"label": "Meine App", "icon": "info"}, "roles": ["employee"], "version": "0.1.0"},
                      indent=2) + "\n"


@dataclass
class FakeGitLab:
    """Zustand und Aufrufprotokoll des erfundenen GitLab.

    :ivar templates: Projektpfade der Golden Master
    :ivar users: Konten mit ihrem Zustand (``active``, ``blocked_pending_approval`` …)
    :ivar projects: Angelegte Projekte nach Nummer
    :ivar taken: Weitere vorhandene Projektpfade (ohne Inhalt)
    :ivar fail: Schritt (``fork``, ``put_file``, ``create_branch``, ``configure``, ``add_member``, ``protect``) und
        HTTP-Status
    :ivar pending_polls: So oft meldet ein neuer Fork noch ``started``
    :ivar fork_status: Endzustand des Forks (``finished`` oder ``failed``)
    :ivar clone_urls: Ob ein neues Projekt eine Adresse zum Klonen nennt
    :ivar merge_requests: Offene Merge Requests der Gruppe ``apps``, wie GitLab sie liefert
    :ivar calls: Alle Aufrufe als ``(Methode, Pfad)``
    :ivar writes: Nur die schreibenden Aufrufe als ``(Methode, Pfad, Nutzlast)``
    :ivar tokens: Die ``PRIVATE-TOKEN``-Header der Aufrufe
    """
    templates: tuple[str, ...] = ("vorlagen/awp-hka-gold-python", "vorlagen/awp-hka-gold-js")
    users: dict[str, str] = field(default_factory=lambda: {"erika": "active", "neu": "blocked_pending_approval"})
    projects: dict[int, dict] = field(default_factory=dict)
    taken: set[str] = field(default_factory=set)
    fail: dict[str, int] = field(default_factory=dict)
    pending_polls: int = 0
    fork_status: str = "finished"
    clone_urls: bool = True
    merge_requests: list[dict] = field(default_factory=list)
    calls: list[tuple[str, str]] = field(default_factory=list)
    writes: list[tuple[str, str, object]] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)

    def client(self) -> httpx.Client:
        """Ein HTTP-Client, der nur dieses erfundene GitLab erreicht.

        :return: Der Client mit ``base_url``
        :rtype: httpx.Client
        """
        return httpx.Client(transport=httpx.MockTransport(self.handle), base_url=BASE_URL)

    def by_path(self, path: str) -> dict | None:
        """Ein angelegtes Projekt über seinen Pfad.

        :param path: ``gruppe/name``
        :return: Das Projekt oder ``None``
        :rtype: dict | None
        """
        return next((p for p in self.projects.values() if p["path"] == path), None)

    @staticmethod
    def _respond(status: int, body: object = None) -> httpx.Response:
        return httpx.Response(status, json=body if body is not None else {})

    def _project_view(self, project: dict) -> dict:
        if project["polls"] < self.pending_polls:
            project["polls"] += 1
            status = "started"
        else:
            status = self.fork_status
        view = {"id": project["id"], "path_with_namespace": project["path"], "web_url": f"{WEB}/{project['path']}",
                "import_status": status, "topics": list(project["topics"])}
        if self.clone_urls:
            view |= {"ssh_url_to_repo": f"{SSH}/{project['path']}.git"}
        return view

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Einen Aufruf beantworten wie GitLab.

        :param request: Aufruf
        :return: Antwort
        :rtype: httpx.Response
        """
        method = request.method
        raw = request.url.raw_path.decode().split("?", 1)[0].removeprefix("/api/v4")
        query = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.calls.append((method, raw))
        token = request.headers.get("private-token", "")
        self.tokens.append(token)
        if token != TOKEN:
            return self._respond(401, {"message": "401 Unauthorized"})
        body = json.loads(request.content) if request.content else None
        if method != "GET":
            self.writes.append((method, raw, body if body is not None else query))

        if raw == "/users" and method == "GET":
            name = query.get("username", "")
            state = self.users.get(name)
            return self._respond(200, [{"id": 100 + len(name), "username": name, "state": state}] if state else [])

        if raw == "/groups/apps/merge_requests" and method == "GET":
            if "merge_requests" in self.fail:
                return self._respond(self.fail["merge_requests"])
            assert query["state"] == "opened" and query["scope"] == "all"
            return self._respond(200, [mr for mr in self.merge_requests if mr["target_branch"] == query["target_branch"]])

        if (m := re.fullmatch(r"/projects/([^/]+)", raw)) and method == "GET":
            key = unquote(m[1])
            if key in self.templates:
                return self._respond(200, {"id": 1 + self.templates.index(key), "path_with_namespace": key,
                                           "import_status": "none", "topics": []})
            project = self.projects.get(int(key)) if key.isdigit() else self.by_path(key)
            if project is not None:
                return self._respond(200, self._project_view(project))
            if key in self.taken:
                return self._respond(200, {"id": 999, "path_with_namespace": key})
            return self._respond(404, {"message": "404 Project Not Found"})

        if (m := re.fullmatch(r"/projects/([^/]+)/fork", raw)) and method == "POST":
            if "fork" in self.fail:
                return self._respond(self.fail["fork"], {"message": "boom"})
            template = unquote(m[1])
            if template not in self.templates:
                return self._respond(404)
            path = f"{body['namespace_path']}/{body['path']}"
            if path in self.taken or self.by_path(path):
                return self._respond(409, {"message": {"name": ["has already been taken"]}})
            pid = 500 + len(self.projects)
            self.projects[pid] = {
                "id": pid, "path": path, "from": template, "forked": True, "visibility": body["visibility"],
                "description": body["description"], "manifest": MANIFEST, "last_commit": "c1",
                "branches": {"main"}, "topics": [], "members": {}, "polls": 0,
                "protected": {"main": {"push": 40, "merge": 40}},   # Voreinstellung von GitLab
                "heads": {}, "project_mrs": [],   # Meine Apps: Commits je Zweig (sonst last_commit), Merge Requests
            }
            view = {"id": pid, "web_url": f"{WEB}/{path}", "import_status": "scheduled"}
            if self.clone_urls:
                view |= {"http_url_to_repo": f"{WEB}/{path}.git", "ssh_url_to_repo": f"{SSH}/{path}.git"}
            return self._respond(201, view)

        m = re.fullmatch(r"/projects/(\d+)(/.*)?", raw)
        if m is None:
            return self._respond(404, {"message": f"unbekannter Aufruf {method} {raw}"})
        project = self.projects.get(int(m[1]))
        if project is None:
            return self._respond(404)
        rest = m[2] or ""

        if (b := re.fullmatch(r"/repository/branches/([^/]+)", rest)) and method == "GET":
            if "branch" in self.fail:
                return self._respond(self.fail["branch"])
            name = unquote(b[1])
            if name not in project["branches"]:
                return self._respond(404, {"message": "404 Branch Not Found"})
            commit = project["heads"].get(name) or {"id": project["last_commit"], "title": "Slug gesetzt",
                                                    "author_name": "Portal", "committed_date": "2026-12-17T09:00:00Z"}
            return self._respond(200, {"name": name, "commit": commit})
        if rest == "/merge_requests" and method == "GET":
            if "project_mrs" in self.fail:
                return self._respond(self.fail["project_mrs"])
            assert query["state"] == "all"
            return self._respond(200, [mr for mr in project["project_mrs"] if mr["target_branch"] == query["target_branch"]])
        if rest == "/fork" and method == "DELETE":
            return self._respond(403, {"message": "403 Forbidden"})   # nur Owner; der Bot ist Maintainer
        if rest == "/repository/files/manifest.json":
            if method == "GET":
                return self._respond(200, {"content": base64.b64encode(project["manifest"].encode()).decode(),
                                           "last_commit_id": project["last_commit"]})
            if "put_file" in self.fail:
                return self._respond(self.fail["put_file"])
            if body.get("last_commit_id") != project["last_commit"] or body.get("branch") != "main":
                return self._respond(400, {"message": "You are attempting to update a file that has changed"})
            project["manifest"] = body["content"]
            project["last_commit"] = "c2"
            return self._respond(200, {"file_path": "manifest.json"})
        if rest == "/repository/branches" and method == "POST":
            if "create_branch" in self.fail:
                return self._respond(self.fail["create_branch"])
            if query.get("ref") not in project["branches"]:
                return self._respond(400)
            project["branches"].add(query["branch"])
            return self._respond(201, {"name": query["branch"]})
        if rest == "" and method == "PUT":
            if "configure" in self.fail:
                return self._respond(self.fail["configure"])
            project["topics"] = body["topics"]
            project["mr_target_self"] = body.get("mr_default_target_self", False)
            return self._respond(200, self._project_view(project))
        if rest == "/members" and method == "POST":
            if "add_member" in self.fail:
                return self._respond(self.fail["add_member"])
            project["members"][body["user_id"]] = body["access_level"]
            return self._respond(201, {"id": body["user_id"]})
        if rest == "/protected_branches/main" and method == "DELETE":
            return httpx.Response(204) if project["protected"].pop("main", None) else self._respond(404)
        if rest == "/protected_branches" and method == "POST":
            if "protect" in self.fail:
                return self._respond(self.fail["protect"])
            if body["name"] in project["protected"]:
                return self._respond(409, {"message": "Protected branch 'main' already exists"})
            project["protected"][body["name"]] = {"push": body["push_access_level"],
                                                  "merge": body["merge_access_level"],
                                                  "force": body["allow_force_push"]}
            return self._respond(201, {"name": body["name"]})
        return self._respond(404, {"message": f"unbekannter Aufruf {method} {raw}"})
