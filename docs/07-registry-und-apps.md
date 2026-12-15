# 07 – Registry und Apps

Das Portal kennt Apps über **Manifeste**. Die Registry (`src/portal/registry/`) liest sie, prüft sie und hält einen unveränderlichen
Snapshot, aus dem das Menü und die Zugriffsentscheidung entstehen. Vorgabe: `claude-proposal/03-registry.md`.

## Eine App hinzufügen

Datei `dev/manifests/<slug>.json` anlegen; im Dev-Modus wird der Ordner bei jeder Anfrage auf Änderungen geprüft
(`Registry.refresh()` in der Middleware), ein Neustart ist nicht nötig.

```json
{
  "slug": "noten",
  "name": "Meine Noten",
  "name_en": "My grades",
  "category": "Studium",
  "menu": { "label": "Meine Noten", "label_en": "My grades", "icon": "grades" },
  "roles": ["student"],
  "adapters": ["noten:read"],
  "claims": [],
  "version": "1.0.0"
}
```

| Feld | Pflicht | Regel |
|---|---|---|
| `slug` | ja | 3–31 Zeichen `a-z`, `0-9`, `-`, beginnt mit einem Buchstaben, endet nicht auf `-`, an Stelle 3–4 kein `--` (Muster `SLUG_PATTERN` in `registry/models.py`); nicht in der Liste reservierter Slugs (`RESERVED_SLUGS`, z. B. `admin`, `api`, `login`, `apps`, `www`, `mail`) |
| `name` | ja | 1–60 Zeichen, keine Steuerzeichen; Name auf Deutsch |
| `name_en` | ja (HKA-101) | wie `name`, auf Englisch |
| `category` | ja | `Studium`, `Verwaltung`, `Kommunikation` oder `Sonstiges` |
| `menu.label` | ja | 1–40 Zeichen; Beschriftung auf Deutsch |
| `menu.label_en` | ja (HKA-101) | wie `menu.label`, auf Englisch |
| `menu.icon` | ja | `grades`, `mail`, `calendar`, `document`, `people`, `book`, `room`, `settings` oder `info` |
| `roles` | ja | mindestens eine Rolle aus `role_vocabulary` der Konfiguration |
| `adapters` | nein | Scopes der Form `name:aktion`, aus `adapter_scopes` der Konfiguration |
| `claims` | nein | derzeit nur `email` |
| `version` | ja | `MAJOR.MINOR.PATCH` |

Unbekannte Felder sind ein Fehler. Die Datei `schemas/manifest.schema.json` ist die Quelle; neue Felder zuerst dort eintragen.

**Zwei Sprachen (HKA-101).** Das Menü, die Startseite und die Verwaltung zeigen `name_en` und `menu.label_en`, wenn die Person Englisch gewählt hat,
sonst `name` und `menu.label`. Die Kategorie bleibt der deutsche Schlüssel; die Überschrift kommt aus den Textdateien (`category.<name>`).
Die englischen Felder sind **Pflicht bei `check` und `register`** (PF-104). Beim **Laden** bereits registrierter Manifeste (`ManifestDirectorySource`,
`ManifestValidator.problems(..., lenient=True)`) dürfen sie noch fehlen: Sonst verschwänden nach dem Update des Portals alle schon registrierten
Apps aus dem Menü. Das Portal schreibt dann `manifest_missing_english` ins Log und zeigt den deutschen Text auch auf Englisch.

## Prüfung (`registry/validation.py`)

`ManifestValidator.problems()` liefert alle Probleme als `<json-pointer>: <meldung>`. Erst das JSON-Schema, danach die Regeln, die das
Schema nicht ausdrückt: reservierter Slug, unbekannte Rolle, unbekannter Adapter-Scope. Ungültige oder doppelte Manifeste werden mit
`manifest_rejected file=… reason=…` ins Log geschrieben und übersprungen; die übrigen Apps bleiben verfügbar. Der Dateiname ist egal,
es zählt der `slug` im Manifest.

## Status

Der Status einer App kommt aus einer von zwei Quellen:

- **Statusdatei** (`state_file`, lokal): `dev/state.yml` ersetzt den Prober von Hand. Apps ohne Eintrag sind `healthy`.
- **Prober** (`registry.probe: true`, VM): Das Portal fragt `/healthz` jeder App und setzt den Status selbst. Dann gibt es keine
  Statusdatei (die Konfiguration lehnt beides zusammen ab).

```yaml
noten:        { status: healthy,   last_probe_at: "2026-10-26 09:14:02", last_deployed_at: "2026-10-20 16:03" }
raumbuchung:  { status: unhealthy, last_probe_at: "…",                   last_deployed_at: "…" }
```

| Status | Menü | `/apps/<slug>/` |
|---|---|---|
| `healthy` | ja, für passende Rollen | erreichbar |
| `unhealthy` | ja, mit dem Hinweis „nicht verfügbar“ | 503 (für Benutzer mit passender Rolle) |
| `registering`, `failed`, `retired` | nein | 404 |

Ein unbekannter Status wird ins Log geschrieben (`state_rejected`) und die App übersprungen.

## Registrierung (HKA-53)

Einfache Stufe der Registry (03 §4 bis §8, ohne SQLite und ohne Schnittstelle mit Token): Nach dem Deployment kopiert ein Admin das
Manifest per `scp` auf die VM und legt es dort mit `portal-deploy` geprüft in den Manifest-Ordner. Das Portal übernimmt es von selbst, ohne Neustart.

```text
scp manifest.json --> VM: sudo portal-deploy check/register --docker run--> python -m portal.registry
                                                                            |  schreibt <slug>.json + owners.json
Portal (Hintergrundaufgabe): Ordner alle 5 s prüfen --> registering --3 x /healthz 200--> healthy --> Menü
```

**Befehl** (`registry/__main__.py`, `registry/registration.py`): `python -m portal.registry {check|register} --config <yml> --owner <owner/repo>`,
das Manifest auf der Standardeingabe (höchstens 64 KiB).

| Schritt | Prüfung | Fehler |
|---|---|---|
| 1 | JSON, Schema, reservierter Slug, Rollen aus `role_vocabulary`, Adapter-Scopes aus `adapter_scopes` (derselbe `ManifestValidator` wie im Portal) | **PF-104** mit Pointer, Meldung, erlaubten Rollen und Kategorien |
| 2 | Besitzer: Der erste `--owner` eines Namens bleibt es (`registry.owners_file`, `{slug: owner}`); ein Name, der von Hand eingerichtet wurde oder in einer zweiten Datei steht, ist belegt | **PF-202** |
| 3 | Nur `register`: Sperre (`owners.json.lock`, `flock`, wartet bis 10 s) | **PF-204** |
| 4 | Nur `register`: erst `owners.json`, dann `<slug>.json`, beide atomar (Hilfsdatei + `os.replace`, Rechte 0644) | Exit 3 bei Schreibfehler |

`check` macht die Schritte 1 und 2 und schreibt nichts. Bei jeder Ablehnung bleibt jede Datei unverändert, also auch das Menü. Die
Fehlerblöcke stehen im Format des Katalogs der Pipeline (`.agents/skills/pipeline-fehler/fehlercodes.md`) auf der Fehlerausgabe.
Exit-Codes: 0 in Ordnung, 1 abgelehnt, 2 falscher Aufruf, 3 Fehler im Betrieb (Konfiguration, Besitzerdatei, Schreibrechte).

**Sprache der Ausgabe (HKA-101).** Meldungen, Tabelle von `list` und Fehlerblöcke gibt es auf Deutsch und Englisch (`registry/cli_texts.py`).
Es gilt `PORTAL_LANG=de|en`, sonst die erste gesetzte Variable aus `LC_ALL`, `LC_MESSAGES`, `LANG` (beginnt sie mit `en`: Englisch), sonst Deutsch.
`portal-deploy` liest `PORTAL_LANG` aus der Umgebung oder aus `/etc/portal/deploy.env` (sudo gibt die Umgebung nicht immer weiter) und gibt den Wert
mit `-e PORTAL_LANG=…` an den Container. Beispiel: `sudo PORTAL_LANG=en portal-deploy list`.
**Reservierung (HKA-82, HKA-177).** Legt das Portal eine App an, bindet es den Namen schon vor dem Anlegen des Projekts:
`Registrar.reserve(slug, owner)` trägt `{slug: "<konto>/app-<slug>"}` in `owners.json` ein, ohne ein Manifest abzulegen (gleiche Sperre,
gleiche Prüfung PF-202 wie `register`). Gleicher Besitzer: keine Änderung. Die spätere `register`-Prüfung desselben Repositorys
gelingt, jedes andere Repository wird abgelehnt. `Registrar.release(slug, owner)` hebt eine Reservierung auf, solange noch kein
Manifest zum Namen gehört. Die Verwaltungsseite zeigt reservierte Namen erst, wenn ein Manifest registriert ist.
In der SQLite-Registry (`registry.db`) liegen Reservierungen in der Tabelle `reservations` (Migration 2); die erste Registrierung
desselben Projekts löst sie ab, `DbRegistrar.reserve`/`release` schreiben je eine Zeile in `audit`.

**Nachladen:** Eine Hintergrundaufgabe des Portals ruft alle `registry.refresh_seconds` (Standard 5) `Registry.refresh()` auf, in jeder
Umgebung. Wird dieselbe Datei neu geschrieben (anderer Inhalt oder neue Änderungszeit), gilt das als neue Registrierung, und die App
beginnt wieder bei `registering`.

**Prober** (`registry/prober.py`): `GET <apps.upstream>/healthz` mit 2 s Zeitlimit, ohne Token, ohne Cookie, ohne Weiterleitung; nur
200 zählt, der Body wird nicht gelesen. Höchstens 4 Prüfungen gleichzeitig.

| Von | Nach | Bedingung | Abstand danach |
|---|---|---|---|
| `registering` | `healthy` | 3 Erfolge in Folge | 30 s |
| `registering` | `failed` | 60 s ohne 3 Erfolge | 30 s |
| `healthy` | `unhealthy` | 3 Fehler in Folge | 10 s |
| `unhealthy` | `healthy` | 1 Erfolg | 30 s |
| `failed` | `registering` | 1 Erfolg | 2 s |

In `registering` wird alle 2 s geprüft. Gemessen lokal (Python-App aus dem Golden Master, Portal mit Prober): neues Manifest bis
Menüeintrag 5 s, Container gestoppt bis „nicht verfügbar“ 42 s, Container wieder da bis zurück im Menü ohne Hinweis 7 s.

**Abweichungen von 03 §7:**

- Unhealthy-Apps stehen **im Menü** mit dem Hinweis „nicht verfügbar“ (Text und Farbe, `badge--unhealthy`), nicht versteckt. So verlangt es
  HKA-53 (AK2). Der Link führt auf die 503-Seite.
- Nach einem Fehler in `healthy` folgt die nächste Prüfung nach 10 s statt nach 30 s. `unhealthy` steht dann nach etwa einer halben
  Minute da, nicht erst nach eineinhalb.
- `failed` wird alle 30 s weiter geprüft (03: keine Prüfung mehr). So kommt eine App nach einem Neustart der VM von selbst zurück.
- Kein Jitter. Nach einem Neustart des Portals beginnen alle Apps bei `registering` und sind nach etwa 5 s wieder im Menü.
- Nicht geprüft: Versionsrückschritt (03 §5, 422), `rollback` (Phase 3). Abmelden und Sperrfrist: siehe „Verwalten (HKA-56)“.

**Konfiguration** (`dev/gateway.vm.yml` ist das Beispiel): 

```yaml
registry:
  refresh_seconds: 5          # Abstand, in dem der Manifest-Ordner geprüft wird (mindestens 1)
  probe: true                 # Prober an: verlangt den Abschnitt apps, schließt state_file aus
  owners_file: /var/lib/portal/registry/owners.json   # nur der Befehl benutzt die Datei
  status_file: /var/lib/portal/status/status.json     # schreibt der Prober, liest "list" (HKA-56); ohne Wert keine Datei
```

## Verwalten (HKA-56)

Drei Aufgaben nach der Registrierung, alle über denselben Befehl (`portal-deploy` auf der VM, `python -m portal.registry` lokal):

| Aufgabe | Aufruf | Ergebnis |
|---|---|---|
| Anzeigen | `list --config <yml>` | Tabelle mit Slug, Besitzer, Version, Status und letzter Prüfung, stillgelegte Apps mit Datum |
| Aktualisieren | `register --config <yml> --owner <owner/repo>` mit geändertem Manifest | „Aktualisiert“; das Portal lädt nach 5 s nach, die App beginnt wieder bei `registering` |
| Entfernen | `remove <slug> --config <yml> --owner <owner/repo>` | App wird stillgelegt und verschwindet nach 5 s aus dem Menü |

**Status für `list`** (`registry/status_file.py`): Den Status kennt nur das laufende Portal. Der Befehl läuft in einem eigenen Container
ohne Netz und kann es nicht fragen. Deshalb schreibt der Prober nach jeder Runde den Stand atomar nach `registry.status_file`, wenn sich
etwas geändert hat, sonst spätestens alle 30 s. Ist die Datei älter als 120 s oder fehlt sie, zeigt `list` den Status als „unbekannt“
mit einem Hinweis, dass das Portal vermutlich nicht läuft. Ein Fehler beim Schreiben landet im Log (`status_file_write_failed`), das
Menü läuft weiter.

**Stilllegen** (`Registrar.remove`, wie 03 §6): Unter derselben Sperre wie `register` wird `<slug>.json` gelöscht und der Zeitpunkt in
`retired.json` (neben `owners.json`, `{slug: Zeitpunkt}`) gemerkt. Die Bindung an den Besitzer bleibt.

| Fall | Ergebnis |
|---|---|
| Derselbe Besitzer registriert den Namen wieder | sofort erlaubt, der Eintrag in `retired.json` entfällt |
| Anderes Repository innerhalb von 90 Tagen | **PF-202** mit dem Datum, ab dem der Name frei ist |
| Anderes Repository nach 90 Tagen | erlaubt, der Name wird neu gebunden |
| `remove` mit fremdem `--owner` | **PF-202**, nichts ändert sich |
| `remove` mit unbekanntem oder schon stillgelegtem Namen | Exit 1, „ist nicht registriert“, nichts ändert sich |

Reihenfolge beim Stilllegen: erst das Manifest löschen, dann `retired.json` schreiben. Scheitert das Schreiben, ist die App trotzdem aus
dem Menü, und der Name bleibt an den Besitzer gebunden; nur die Sperrfrist fehlt dann.

**Abweichungen von 03 §3 bis §6:** kein Löschen nach der Sperrfrist (`purge`), keine Zuweisung durch einen Operator. Ohne
`registry.db` liegen die Daten in Dateien (Manifest-Ordner, `owners.json`, `retired.json`, Klasse `Registrar`); mit `registry.db` in SQLite
(Klasse `DbRegistrar`, nächster Abschnitt). Befehle und Fehlercodes sind in beiden Fällen gleich.

## Registry in SQLite (HKA-74)

Auf der VM hält die Registry ihre Daten in `/var/lib/portal/registry/registry.db` (Schlüssel `registry.db`, `registry/db.py`). So gehen
Registrierungen bei einem Neustart nicht verloren, und zwei gleichzeitige Registrierungen schreiben nicht übereinander. Lokal bleibt es beim
Manifest-Ordner, solange `registry.db` fehlt; neue Test-Apps also weiter als `dev/manifests/<slug>.json`.

| Thema | Umsetzung |
|---|---|
| Datei | SQLite im WAL-Modus, Fremdschlüssel an, Migrationen über `PRAGMA user_version`. Ist die Datei neuer als der Code, startet nichts. |
| Schreiben | eine Transaktion je Vorgang mit `BEGIN IMMEDIATE`. Hält ein anderer Schreiber die Sperre länger als 10 s: **PF-204**. |
| Ablehnung | Ein ungültiges Manifest (**PF-104**) wird geprüft, bevor die Datenbank geöffnet wird. Ein belegter Name (**PF-202**) bricht die Transaktion ab. Die Datenbank bleibt in beiden Fällen unverändert. |
| Nachladen | Jeder Schreibvorgang hängt eine Zeile an `audit` an. Das Portal vergleicht alle `refresh_seconds` die höchste `audit.id` und lädt bei einer Änderung neu (`SqliteSource`). |
| Stilllegen | Die Zeile bleibt mit Besitzer, Manifest und `retired_at`; Sperrfrist und Rückkehr wie oben. |
| Status | weiter beim Prober (`status.json`, `monitor.db`), nicht in der Datenbank. |

Tabellen (Migration 1):

- `apps`: `slug`, `manifest_json`, `version`, `owner_repo` (leer bei von Hand eingerichteten Apps aus dem alten Ordner),
  `registered_at`, `updated_at`, `retired_at`. `slug` mit derselben Prüfung wie in 03 §2.1.
- `audit`: `id`, `ts`, `actor`, `action` (`app_put`, `app_retire`, `roles_set`, `migrate`), `slug`, `detail`. Nur anhängbar,
  `UPDATE` und `DELETE` brechen per Trigger ab.

**Abweichung von 03 §2.1 (im Team entschieden, HKA-74):** Ohne `image_digest`, `status`, Prüffelder und Tabelle `deployments`.
`portal-deploy` kennt keinen Image-Digest, und den Status setzt der Prober im Speicher. Das kommt mit einem eigenen Ticket.

Befehle (auf der VM über `portal-deploy`, lokal mit `uv run python -m portal.registry … --config <yml>`):

| Befehl | Wirkung |
|---|---|
| `migrate` | übernimmt einmal den alten Stand: gültige Manifeste mit Besitzer aus `owners.json`, stillgelegte Namen aus `retired.json` mit Zeitpunkt. Ungültige und doppelte Dateien werden genannt und übersprungen. Was schon in der Datenbank steht, bleibt; ein zweiter Lauf ändert nichts. |
| `backup <path>` | konsistente Kopie der laufenden Datenbank (`sqlite3.Connection.backup`), geprüft mit `PRAGMA integrity_check`, erst dann unter `<path>` abgelegt. |

**Wiederherstellen:** Portal stoppen, die Kopie als `registry.db` in den Ordner legen (vorher `registry.db-wal` und `registry.db-shm`
löschen), Portal starten. Menü und Routen entstehen daraus neu.

Einrichtung auf der VM, Ablauf je App und Testanleitungen: [`extras/compose/vm/deploy/README.md`](../extras/compose/vm/deploy/README.md).

## Menü und Zugriff

- **Menü** (`AppService.find_nav_groups`): gesunde und gestörte Apps (`unhealthy`, mit „nicht verfügbar“), die mindestens eine Rolle mit dem Benutzer teilen; Kategorien in fester
  Reihenfolge (Studium, Verwaltung, Kommunikation, Sonstiges), Einträge alphabetisch (Umlaute wie Grundbuchstaben); leere
  Kategorien entfallen.
- **Zugriff auf eine App** (`AppService.find_authorized`): Reihenfolge und Fehlerseiten siehe
  [03 Service und Router](03-service-und-router.md#zugriffsentscheidung-für-apps).
- **Statusseite** `/_portal/status`: alle Apps mit Version, Status und Zeitpunkten, nur für `platform-admin`.

## Registry-Quelle austauschen

Eine Quelle erfüllt das Protocol `RegistrySource` (`registry/sources.py`):

- `load() -> dict[str, AppView]`: alle Apps laden,
- `fingerprint() -> Hashable`: ändert sich, sobald `load()` etwas anderes liefern würde.

`SqliteSource` (`registry/db.py`, mit `registry.db`) liest die SQLite-Registry, `ManifestDirectorySource` (Ordner mit JSON-Dateien plus
`state.yml`, oder mit `probe` plus Prober) den Manifest-Ordner. Eine neue Quelle wird in
`context.py` (`_build_registry`) verdrahtet; Menü, Zugriff und Statusseite ändern sich dadurch nicht.

## Snapshot

`Registry` hält den aktuellen `Snapshot` (laufende Nummer plus Apps nach Slug). Leser sperren nie; `reload()` tauscht die Referenz
unter einem Lock aus (`snapshot_swapped version=… apps=…` im Log). `refresh()` lädt nur, wenn sich der `fingerprint()` geändert hat.
Mit Prober (`keep_status`) behält eine App beim Neuladen Status und letzte Prüfung, solange ihre Registrierung (Manifest und Zeitpunkt der
Bereitstellung) gleich ist; `set_status()` tauscht den Snapshot für den Prober und ignoriert eine Prüfung, die zu einer älteren
Registrierung gehört.

## Weiterleitung an die App (`apps`)

Mit dem Abschnitt `apps` in der Konfiguration leitet das Portal `/apps/<slug>/…` selbst an den Container der App weiter
(`router/app_router.py`, `web/proxy.py`). Ohne den Abschnitt bleibt es bei der Platzhalter-Seite (nur `env: dev`).

```yaml
assertion:
  issuer: https://portal.example/          # muss PORTAL_ISSUER der Apps exakt entsprechen (auch der Schrägstrich am Ende)
  ttl_seconds: 60
  signing_key_current: secrets/jwt_current.pem   # PEM, RSA; ohne Datei erzeugt env dev einen flüchtigen Schlüssel
  signing_key_next: secrets/jwt_next.pem         # optional, wird nur im JWKS veröffentlicht
  signing_key_previous: secrets/jwt_previous.pem # optional, bleibt nach einem Wechsel im JWKS
apps:
  upstream: http://app-{slug}:8080         # {slug} wird ersetzt
  connect_timeout_seconds: 2
  read_timeout_seconds: 30
  max_body_bytes: 10485760
```

- **Ablauf:** Zugriffsentscheidung wie oben (`find_authorized`: 404, Anmeldung, 403, 503). Erst danach stellt das Portal das Token aus und
  leitet weiter. Eine abgewiesene Anfrage erreicht die App nie. Anfragen mit Seiteneffekt von einer fremden Seite
  (`Sec-Fetch-Site: cross-site`/`same-site` oder fremder `Origin`) beantwortet das Portal mit 403.
- **Pfad:** unverändert, also `/apps/<slug>/…` samt Query. Die App läuft mit `PORTAL_BASE_PATH=/apps/<slug>` auf Port 8080.
- **Eigene Adresse je App (P16, im Aufbau):** Mit `GW_APP_DOMAIN` im Gateway und `gateway.app_domain` im Portal liegt die App
  zusätzlich unter `<slug>.<app-domain>` ohne Präfix. Dort läuft sie mit leerem `PORTAL_BASE_PATH` und mit
  `PORTAL_PUBLIC_URL=<Adresse des Portals>` (z. B. `https://portal.example.org`); das SDK verlinkt dann Startseite und
  Abmelden auf das Portal. Ohne `PORTAL_PUBLIC_URL` bleiben diese Links relativ wie bisher.
- **Kopfzeilen zur App:** `X-Portal-Assertion` (ersetzt jede mitgeschickte), `X-Request-Id`, `X-Forwarded-For/-Proto/-Host`.
  `Cookie` geht nie an die App, `Set-Cookie` kommt nie zurück. `Location` auf die Adresse des Containers wird zum relativen Pfad.
- **Token** (`AssertionService.mint`): RS256, `kid` = RFC-7638-Fingerabdruck. Claims `iss`, `sub`, `name`, `roles` (nur Rollen aus
  `role_vocabulary`), `aud` = `[slug, "portal"]` (plus `"adapters"` bei Apps mit Adaptern), `azp`, `scp`, `iat`, `exp`, `jti`, `v: 1`.
  `email` fehlt noch, weil die Session keine Adresse speichert. Das Token steht weder im Log noch in der Fehlerseite.
- **JWKS:** `GET /.well-known/jwks.json` mit allen veröffentlichten Schlüsseln, `Cache-Control: public, max-age=300`. Apps setzen
  `PORTAL_API_URL` auf die Adresse des Portals.
- **Menü der App:** `GET /nav` nimmt `Authorization: Bearer <Token>` (Zielgruppe `portal`) an, übergangsweise auch `X-Portal-Assertion` (SDK bis 1.0.0-dev) und liefert das Menü für die Rollen im Token. Die Dateien
  des Kits liegen zusätzlich unter `kit.css`, `kit.js`, `icons.svg` und `<X-Portal-Kit>.js` (Cache `no-cache`).
- **Fehler:** Container nicht erreichbar oder Status `unhealthy` ergibt 503, Zeitüberschreitung 504, anderer Fehler 502, Body über
  `max_body_bytes` 413 (jeweils Fehlerseite im Portalrahmen).
- **Grenzen:** keine WebSockets, keine Lastverteilung, kein Schlüsselwechsel im Betrieb (nur `next`/`previous` vorbereitet). Prod ohne
  `signing_key_current` bricht den Start ab.

### Prüfanleitung (lokal, ohne VM)

1. App aus dem Golden Master starten, z. B. Python:
   `PORTAL_ENV=production PORTAL_SLUG=noten PORTAL_BASE_PATH=/apps/noten PORTAL_API_URL=http://localhost:8000 PORTAL_ISSUER=http://localhost:8000/ PORT=8080 uvicorn app.main:app --app-dir src --port 8080`
2. `make dev-apps`, als `alexandru` anmelden, `http://localhost:8000/apps/noten/` öffnen: Die App zeigt Name und Rollen.
3. App beenden und neu laden: Das Portal zeigt die 503-Seite.
4. Als `gast` anmelden: 403, die App bekommt keine Anfrage.

## Verwaltungsseite (`/_portal/admin`)

Für Personen mit der Rolle `platform-admin` (Link „Verwaltung“ im Kopf). Die Übersicht zeigt alle Apps als Karten mit Besitzer,
Version, Status und Rollen, auch stillgelegte; Filter (`?filter=`) und Suche (`?q=`) laufen auf dem Server. Ein Klick öffnet die Seite der
App (`/_portal/admin/apps/<slug>`). Die Seite „Personen“ (`/_portal/admin/personen`) zeigt
alle, die das Portal schon genutzt haben (`people.json`) oder eine Freigabe haben, mit Profilbild, RZ-Kürzel, Filter, Suche und 10 Personen je Seite (`PAGE_SIZE`). Andere Subjects nimmt sie nicht an
(außer ohne `docs.dir`, dann merkt sich das Portal keine Besuche). „HKA-Konto“ steht bei Subjects mit `f:` (Keycloak, LDAP ohne
Import), sonst „Lokales Konto“; haben mehrere Konten denselben Namen, ist das zuletzt benutzte markiert. Mit `registry.admin_write: true` kann sie außerdem ändern:

| Aktion | Aufruf | Wirkung |
|---|---|---|
| App entfernen | Seite der App, Button „Entfernen …“, Rückfrage im Dialog | wie `portal-deploy remove`, aber ohne `--owner` (`Registrar.remove_as_admin`): Manifest weg, Name bleibt an den Besitzer gebunden, Menü sofort aktualisiert |
| Rollen einer App | Seite der App, ein Schalter je Rolle, „Speichern“ | `roles` im Manifest wird ersetzt und erneut geprüft (`Registrar.set_roles`), mindestens eine Rolle aus `role_vocabulary`, Menü sofort aktualisiert |
| Recht „Apps anlegen“ | Personen → Person, Schalter, „Speichern“ | schreibt die Rolle `app-creator` nach `grants_file`. Das Portal liest die Freigabe bei jeder Anfrage selbst (`AppCreationService.may_create`): gilt **sofort**, ohne neue Anmeldung und unabhängig vom Anmeldesystem |
| Weitere Rollen je Person | Personen → Person, „Weitere Rollen“ aufklappen; nur mit `registry.extra_roles: true` (Standard `false`) | schreibt `grants_file`; ohne Rolle entfällt der Eintrag. Gilt erst ab der nächsten Anmeldung und nur, wenn das Anmeldesystem die Datei liest (siehe unten). Im Portal schalten diese Rollen nichts frei, auch `platform-admin` nicht |
| Recht „Dokumentation bearbeiten“ | Personen → Person, Schalter, „Speichern“ | schreibt `editors.json` im Docs-Speicher (`docs.dir`); gilt **sofort**, ohne neue Anmeldung und unabhängig von `admin_write` ([06](06-oberflaeche.md#dokumentation-_portaldocs)) |
| Person entfernen | Personen → Person, „Entfernen …“, Rückfrage im Dialog | löscht ihre Einträge in `people.json`, `grants_file` und `editors.json` sowie ihr Profilbild. Das Konto im Anmeldesystem bleibt; beim nächsten Besuch erscheint sie wieder, ohne diese Rechte |

`registry.extra_roles` erst einschalten, wenn das Security-Gateway die Datei liest (`GW_GRANTS_FILE`); ohne das hätten die Schalter keine Wirkung.

Alle Änderungen sind POST mit CSRF-Token der Session, laufen über `AdminService` (nicht in den Handlern) und stehen im Log
(`admin_action action=… admin=<sub>`). Registriert die Pipeline ein Manifest später erneut, gelten wieder die Rollen aus dem Repository
der App; eine Änderung auf der Seite ist also nur vorläufig. Die Namen und Beschreibungen der
Rollen stehen in den Texten (`role.<rolle>.name`, `role.<rolle>.desc`); fehlt der Text, zeigt die Seite den technischen Namen.
Ohne `admin_write`, ohne `owners_file` oder ohne `grants_file` zeigt die Seite
nur an (Hinweis „nur lesend“); die Grants fehlen dann ganz.

**Auf der VM** ist `admin_write: true` gesetzt (`dev/gateway.vm.yml`). Dafür bindet `extras/compose/backend/compose.yml` (über `vm/compose.yml` im Security-Gateway, Werte aus `vm/.env`) `/srv/portal/manifests` und
`/srv/portal/registry` mit `:rw` ein, und die Grants liegen in `/srv/portal/registry/grants.yml` (fehlt die Datei, gilt „keine Grants“, die erste
Änderung legt sie an). Die Ordner gehören der Benutzer-ID des Images, wie bei `portal-deploy`. `portal-deploy` und die Seite sperren dieselbe
Datei `owners.json.lock`, es gibt also keine gleichzeitigen Schreibzugriffe. Das Portal hat damit Schreibrechte auf Manifeste und Besitzerdatei;
das ist der Preis der Seite. Wer das nicht will, setzt `admin_write` auf `false` und die Mounts zurück auf `:ro`, die Seite zeigt dann nur an.

**Lokal:** `gateway.dev.yml` hat `admin_write: true` und legt `owners.json` und `retired.json` neben die Konfiguration (in `.gitignore`).
Entfernen löscht die Datei in `dev/manifests/`; `git restore dev/manifests` und das Löschen von `dev/owners.json` und `dev/retired.json` stellen den Stand wieder her.
Das Recht „Apps anlegen“ und die Maintainer der Dokumentation prüft das Portal selbst, sie wirken überall. Die weiteren Rollen wirken
nur, wo das Anmeldesystem sie liest: in dev kommen die Rollen aus `users.yml`, und das Security-Gateway liest `grants.yml` nur mit
gesetztem `GW_GRANTS_FILE` (auf der VM derzeit nicht gesetzt). Lokal schreibt die Seite nach `dev/grants.yml`;
`git restore dev/grants.yml` stellt zurück.

### Änderungsprotokoll (`/_portal/admin/protokoll`, HKA-141)

Jede erfolgreiche Änderung aus der Tabelle oben kommt ins Änderungsprotokoll: Zeitpunkt, Person (Name und Subject), Art der Änderung,
Objekt (App oder Person) sowie Wert vorher und nachher. Die Seite ist nur für `platform-admin` (Menü „Plattform“ → „Änderungsprotokoll“
und Link auf der Verwaltungsseite), zeigt die neuesten 100 Einträge und darunter „Ältere Einträge“. Andere Rollen bekommen 403.

| Art (`action`) | Objekt | Vorher | Nachher |
|---|---|---|---|
| `app_remove` | App | Rollen der App | – |
| `app_roles` | App | Rollen vorher | Rollen nachher |
| `grant_set` | Person (Subject) | zusätzliche Rollen vorher, „–“ ohne Eintrag | zusätzliche Rollen nachher |
| `grant_delete` | Person | zusätzliche Rollen vorher | – (auch beim Speichern ohne Rolle) |
| `maintainer_add` / `maintainer_remove` | Person | – / `maintainer` | `maintainer` / – |

Ändert sich nichts (gleiche Rollen gespeichert, Maintainer schon freigegeben, Fehler oder abgelehnte Eingabe), gibt es keinen Eintrag.

- **Speicher:** SQLite-Datei `registry.audit_db` (`registry/audit.py`, Klasse `AuditLog`), Schema über Migrationen mit `PRAGMA user_version`
  wie beim Monitor. Auf der VM und im Compose-Stack `/var/lib/portal/registry/audit.db` im beschreibbaren Registry-Ordner, lokal
  `dev/audit.db` (in `.gitignore`; löschen setzt das Protokoll zurück). Ohne `audit_db` sagt die Seite „nicht eingerichtet“; lässt sich
  die Datei nicht öffnen, startet das Portal trotzdem ohne Protokoll (`audit_db_unavailable` im Log).
- **Nicht änderbar:** Es gibt keine Route zum Ändern oder Löschen (POST, PUT, PATCH und DELETE auf die Seite ergeben 405), `AuditLog`
  kann nur anhängen, und Trigger in der Datenbank lehnen `UPDATE` und `DELETE` ab. Wer Zugriff auf die Datei hat, kann sie natürlich
  trotzdem löschen oder ersetzen; dagegen hilft nur die Datensicherung.
- **Schreibfehler:** Die Änderung ist dann schon geschehen und bleibt; der Eintrag steht vollständig als `audit_write_failed` im Log,
  zusätzlich zur Zeile `admin_action`.
- **Nicht im Protokoll:** Registrieren und Entfernen über `python -m portal.registry` (Pipeline, `portal-deploy`), von Hand bearbeitete
  Dateien (`grants.yml`, Manifeste, `editors.json`) und Änderungen an der Dokumentation selbst (die stehen in `changes.jsonl`, siehe
  [06](06-oberflaeche.md#dokumentation-_portaldocs)). Export und Löschfristen gibt es nicht; die Datei wächst mit jeder Änderung
  (ein Eintrag braucht etwa 200 Byte).


## Interne lesende API für den separaten Gateway

Neu: `GET /internal/apps/{slug}/access` liefert ausschließlich `slug`, `roles`,
`status`, `adapters` direkt aus dem aktuellen Snapshot. Keine zweite Registry und
keine Änderung am bisherigen Registrierungs- oder Proberverhalten. Der Endpunkt
ist ohne `PORTAL_REGISTRY_SERVICE_TOKEN_FILE` deaktiviert; Zugriff nur mit
separatem Bearer-Service-Token. Benutzer-Cookies und Assertions genügen nicht.
Öffentliches NGINX muss `/internal` und `/internal/…` sperren, bevor der Endpunkt
aktiviert wird. Secret und internes Netz `portal` (nur Gateway und Portal) richtet
`extras/compose/backend/compose.yml` ein, eingebunden vom Security-Gateway (`server/` lokal,
`vm/` auf der VM). Historischer Ablauf der Einführung:
[`internal-registry.md`](../../awp-hka-security-gateway/docs/internal-registry.md).

## Gateway-Betrieb mit Portal-Autorisierung

Mit `auth_mode: gateway` verwendet das Portal einen signierten Benutzerkontext
statt eigener OIDC-/Redis-Sessions. `POST /internal/apps/{slug}/authorize`
verlangt separates Service-Token und Portal-Assertion und verwendet den vorhandenen
`AppService.find_authorized()`. Der Gateway setzt die Entscheidung durch und
stellt anschließend die App-Assertion aus. Die Manifestsemantik bleibt gleich.
Formular-CSRF und Adminrollen bleiben geschützt. Die bisherigen Dev-/OIDC-Modi
bleiben erhalten. Details und lokale Test-App-Konfiguration:
[Gateway-Integration](../../awp-hka-security-gateway/docs/gateway-portal.md).
