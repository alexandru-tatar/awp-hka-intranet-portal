# ILIAS (`portal.adapters.ilias`)

Lokaler Prototyp (Branch `ilias-lokal`), nicht freigegeben.

## Wozu

ILIAS **der angemeldeten Person**, nur lesend: Kurse, Inhalt von Kursen, Gruppen und Ordnern, neue Dateien,
Datei-Infos und Download. Die Person bestimmt der Adapter aus der Anmeldung, nie die App. Grenze ist das Leserecht
der Person in ILIAS: Was sie dort nicht lesen darf, liefert auch der Adapter nicht.

## Voraussetzungen

- Recht in `manifest.json` → `adapters`: `ilias:read`.
- Im Entwicklungsmodus (`make dev`, ohne Adapter) gibt es keine Testdaten: jeder Aufruf endet mit `not-implemented`.
  Für Tests den Fake nehmen (Abschnitt „Tests“), zum Ausprobieren den Gateway-Testbetrieb.

## Aufrufe

| Python | JavaScript | Recht | Rückgabe |
|---|---|---|---|
| `await portal.adapters.ilias.courses()` | `await portal.adapters.ilias.courses(req)` | read | `CourseList`, nach Titel sortiert |
| `await portal.adapters.ilias.overview(days=7)` | `await portal.adapters.ilias.overview(req, { days: 7 })` | read | `Overview`: alle eigenen Kurse mit ihren neuen Dateien in einem Aufruf |
| `await portal.adapters.ilias.new_files(ref_id, days=7)` | `await portal.adapters.ilias.newFiles(req, refId, { days: 7 })` | read | `NewFiles`, neueste zuerst (nur eigene Kurse) |
| `await portal.adapters.ilias.contents(ref_id)` | `await portal.adapters.ilias.contents(req, refId)` | read | `ObjectList`: Inhalt eines Kurses, einer Gruppe oder eines Ordners, eine Ebene |
| `await portal.adapters.ilias.recent_files(ref_id, days=7)` | `await portal.adapters.ilias.recentFiles(req, refId, { days: 7 })` | read | `RecentFiles`: neue Dateien unterhalb eines Kurses, einer Gruppe oder eines Ordners |
| `await portal.adapters.ilias.file_info(ref_id)` | `await portal.adapters.ilias.fileInfo(req, refId)` | read | `FileInfo`: Name, Größe, Typ, Version, ohne Inhalt |
| `await portal.adapters.ilias.download(ref_id, max_bytes=10485760)` | `await portal.adapters.ilias.download(req, refId, { maxBytes })` | read | Inhalt als `bytes` (JavaScript: `Buffer`) |

`ref_id` ist eine positive ganze Zahl (aus `courses()`, `contents()` oder einer Dateiliste), `days` liegt zwischen 1
und 90 (sonst `ValueError` bzw. `TypeError`/`RangeError`, ohne Aufruf des Adapters).

**Übersicht:** Für eine Startseite mit allen Kursen und ihren neuen Dateien reicht `overview()`: ein Aufruf statt
`courses()` und je Kurs `new_files()`. Scheitert nur ein Kurs, gelingt der Aufruf trotzdem; der Kurs hat dann
`problem` und keine Dateien. Die App zeigt dann nur bei diesem Kurs einen kurzen Hinweis, der Rest bleibt sichtbar.
Scheitert die Kursliste selbst, kommt ein Fehler wie bei `courses()`.

**Download:** wie `bwsync.download` nur die Bytes. Dateiname und Typ kommen aus `file_info`; die App antwortet mit
`download_headers(info.filename)` aus `platform_sdk.common.downloads` und `media_type=info.media_type`. Der Adapter
liefert höchstens 10 MB (größer: `ilias-too-large`) und nur die veröffentlichte Version, nie einen Entwurf.

## Daten

`CourseList`: `items` (Liste `Course`, höchstens 500).

`Course`: `ref_id` (int ≥ 1), `title` (str, höchstens 255 Zeichen), `link` (https-Adresse nach ILIAS, baut der
Adapter).

`NewFiles`: `course_ref_id` (int), `days` (int 1–90), `items` (Liste `NewFile`, höchstens 2000): Dateien, die in den
letzten `days` Tagen angelegt oder geändert wurden.

`NewFile`: `ref_id` (int ≥ 1), `title` (str), `folder` (Liste str: Ordner unterhalb des Kurses, von oben nach unten;
leer = direkt im Kurs), `created` und `updated` (Zeit mit Zeitzone; JavaScript: `Date`), `size` (Bytes oder
`None`/`null`), `extension` (z. B. `"pdf"` oder `None`/`null`), `link` (https-Adresse nach ILIAS).

`Overview`: `days` (int 1–90), `items` (Liste `CourseNews`, höchstens 500, Kurse nach Titel).

`CourseNews`: `course` (`Course`), `files` (Liste `NewFile`, höchstens 2000, neueste zuerst), `problem` (str oder
`None`/`null`): warum es für diesen Kurs keine Liste gibt. Bekannt sind `ilias-forbidden` (kein Zugriff),
`ilias-not-found` (Kurs weg oder nicht mehr Mitglied) und `technical` (technisch nicht abrufbar, z. B. zu langsam);
Konstanten `errors.FORBIDDEN`, `errors.NOT_FOUND`, `errors.TECHNICAL`. Einen anderen Wert wie `technical` behandeln.

`RecentFiles`: `ref_id` (int), `days` (int 1–90), `items` (Liste `NewFile`, höchstens 2000); `folder` ist hier der
Pfad unterhalb des gefragten Objekts.

`ObjectList`: `ref_id` (int), `items` (Liste `IliasObject`, höchstens 2000), nach Titel sortiert.

`IliasObject`: `ref_id` (int ≥ 1), `type` (ILIAS-Typ, z. B. `fold` Ordner, `file` Datei, `grp` Gruppe, `exc` Übung,
`webr` Weblink, `itgr` Objektblock), `title`, `description` (str), `created` und `updated` (Zeit oder `None`/`null`),
`size` und `extension` (nur bei Dateien, sonst `None`/`null`), `link` (https-Adresse nach ILIAS).

`FileInfo`: `ref_id`, `title`, `filename` (ohne Pfad, nie leer), `size` (Bytes), `media_type` (aus der festen Liste
des Adapters, sonst `application/octet-stream`), `extension` (oder `None`/`null`), `version` (int ≥ 1, die
veröffentlichte), `updated` (Zeit oder `None`/`null`), `link`.

## Fehler

Eigene Typen (Konstanten in `errors`). Einteilung und Standardbehandlung nicht abgefangener Fehler: `sdk/README.md`,
Abschnitt „Fehler: Standard“.

| `type` | `status` | Bedeutung | empfohlene Reaktion |
|---|---|---|---|
| `ilias-no-account` | 404 | für diese Person ist kein ILIAS-Konto verbunden | Hinweis zeigen, keine Kursliste |
| `ilias-not-found` | 404 | Kurs, Objekt oder Datei gibt es nicht (mehr), oder keine Datei; bei `new_files`: nicht Mitglied | Liste neu laden |
| `ilias-forbidden` | 403 | ILIAS verweigert den Zugriff auf den Kurs, das Objekt oder die Datei | Hinweis „kein Zugriff“ |
| `ilias-too-large` | 413 | Datei größer als 10 MB (Grenze des Adapters) | Link nach ILIAS anbieten |
| `ilias-too-many-versions` | 413 | Datei klein genug, aber ILIAS schickt alle Versionen mit, und das ist zu viel | Link nach ILIAS anbieten |
| `download-too-large` | 413 | Datei größer als `max_bytes` der App | Grenze nennen, Link nach ILIAS |
| `backend-unavailable` | 502/503 | Adapter oder ILIAS nicht erreichbar, Anmeldung bei ILIAS gescheitert | später erneut |
| `backend-timeout` | 504 | Adapter oder ILIAS zu langsam | später erneut |
| `contract-violation` | 502 | Antwort passt nicht zur Beschreibung | später erneut, Log prüfen |
| `scope-not-granted` | 403 | der App fehlt das Recht `ilias:read` im Manifest | Programmierfehler: Recht im Manifest ergänzen |

## Tests

`testing.FakeIlias()` hält Kurse, Ordner und Dateien im Speicher und verhält sich wie der Adapter (gleiche
Fehlertypen, Person nur aus der Anmeldung). Testdaten mit `add_course(ref_id, title)`, `add_folder(parent, ref_id,
title)` und `add_file(course, ref_id, title, folder=[…], content=b"…", …)` (JavaScript: `addCourse`, `addFolder`,
`addFile`); Zeiten relativ zu `now` (fest: 08.12.2026, 12:00 UTC). Ordner erscheinen in `contents` nur, wenn sie mit
`add_folder` angelegt sind; Dateien gehören über `folder` (Namen) zu ihnen. `size` über 10 MB ergibt beim Download
`ilias-too-large`; `versions=n` (JavaScript: `versions: n`) mit zusammen zu großen Versionen (Schätzung wie im
Adapter) ergibt `ilias-too-many-versions`. Dazu `accounts` (Personen mit Konto, Standard: alle), `forbidden`
(verweigerte Kurse, Ordner oder Dateien; wie im Adapter und in ILIAS 9 nur genau diese Objekte, nicht, was darunter
liegt; in Listen fehlen sie), `broken` (Kurse, deren neue Dateien technisch scheitern: `new_files` gibt
`backend-timeout`, die Übersicht `problem = "technical"` nur bei diesen Kursen), `install(portal)`, `uninstall()`, `calls`, `fail = (status, type)` wie bei
`FakeBwSync`.

Bekannte Abweichung im Fake: `contents` sortiert in Python mit `casefold()`, in JavaScript mit `toLowerCase()`. Bei
„ß“ kann die Reihenfolge deshalb verschieden sein („Straße“/„Strasse“). Der Adapter sortiert wie Python.

```python
from platform_sdk.adapters.ilias.testing import FakeIlias

fake = FakeIlias()
fake.add_course(101, "Mathematik 1")
fake.add_file(101, 201, "Blatt 1.pdf", folder=["Übungen"], days_ago=1)
fake.install(portal)
```

```js
const { FakeIlias } = require("../platform_sdk/adapters/ilias/testing");
const fake = new FakeIlias();
fake.addCourse(101, "Mathematik 1");
fake.addFile(101, 201, "Blatt 1.pdf", { folder: ["Übungen"], daysAgo: 1 });
fake.install(portal);
```

## Beispiele

Download in einer Python-App (Fehler vorher, nicht als Datei):

```python
from fastapi.responses import Response
from platform_sdk.common.downloads import download_headers

info = await portal.adapters.ilias.file_info(ref_id)
inhalt = await portal.adapters.ilias.download(ref_id)
return Response(inhalt, media_type=info.media_type, headers=download_headers(info.filename))
```

```python
from platform_sdk import AdapterError
from platform_sdk.adapters.ilias import errors as ilias_errors

try:
    kurse = await portal.adapters.ilias.courses()
except AdapterError as exc:
    if exc.type == ilias_errors.NO_ACCOUNT:
        return render("kurse.html", {"hinweis": "Für dich ist noch kein ILIAS-Konto verbunden."})
    return render("kurse.html", {"fehler": "ILIAS ist gerade nicht erreichbar."})
```

```js
const { errors: iliasErrors } = require("../platform_sdk/adapters/ilias");

try {
  const kurse = await portal.adapters.ilias.courses(req);
  res.render("kurse.html", { kurse: kurse.items });
} catch (err) {
  if (!(err instanceof AdapterError)) throw err;
  if (err.type === iliasErrors.NO_ACCOUNT) return res.render("kurse.html", { hinweis: "Für dich ist noch kein ILIAS-Konto verbunden." });
  res.status(503).render("kurse.html", { fehler: "ILIAS ist gerade nicht erreichbar." });
}
```
