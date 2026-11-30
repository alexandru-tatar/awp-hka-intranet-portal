# Raumzeit (`portal.adapters.raumzeit`)

## Wozu

Räume, Belegung und freie Räume aus dem Stundenplansystem Raumzeit der HKA, **nur lesend**. Die Daten gehören keiner
Person: Jede angemeldete Person sieht dieselben Räume und Termine. Personen (Lehrende, Kontakte) kommen nie an die
App; Sprechstunden heißen nur „Sprechstunde“, Buchungen von Studierenden „Reserviert“. Räume buchen geht nicht.

## Voraussetzungen

- Recht in `manifest.json` → `adapters`: `raumzeit:read`.
- Im Entwicklungsmodus (`make dev`, ohne Adapter) kommen feste Testdaten aus `fixtures/testdaten.json` (für alle
  Personen gleich, Belegung jede Woche gleich). Im Gateway-Testbetrieb liest der Adapter die Raumzeit-Simulation
  (Adapter-Repository, `sim/raumzeit`) oder Raumzeit selbst; die App merkt davon nichts.

## Aufrufe

Python `await portal.adapters.raumzeit.<aufruf>(…)`, JavaScript `await portal.adapters.raumzeit.<aufruf>(req, …)`.

| Python | JavaScript | Recht | Rückgabe, Grenzen |
|---|---|---|---|
| `rooms(gebaeude)` | `rooms(req, gebaeude)` | read | `RoomList`: alle Räume des Gebäudes, nach Namen |
| `bookings(raum, datum)` | `bookings(req, raum, datum)` | read | `BookingList`: Termine des Raums an diesem Tag, nach Beginn |
| `free_rooms(gebaeude, datum, von, bis)` | `freeRooms(req, gebaeude, datum, von, bis)` | read | `FreeRooms`: Räume des Gebäudes ohne Termin im Zeitraum |

Formate der Eingaben:

- `gebaeude`: 1–4 Buchstaben, z. B. `"E"`, `"LI"` (groß oder klein).
- `raum`: Gebäude, Bindestrich, Raum, z. B. `"E-103"`, `"LI-U16"`.
- `datum`: Python `datetime.date`, JavaScript `"JJJJ-MM-TT"`.
- `von`, `bis`: `"HH:MM"` (24 Stunden). Ein Termin, der genau bei `von` endet oder bei `bis` beginnt, stört nicht.

Falsch geformte Eingaben lehnt der Client vor dem Senden ab (Python `ValueError`, JavaScript `TypeError`). Eingaben
der Person prüft die App vorher selbst. `von` nicht vor `bis` ist richtig geformt und kommt als `raumzeit-invalid`
vom Adapter.

## Daten

`RoomList`: `gebaeude` (str, groß), `raeume` (Liste `Room`, höchstens 2000).

`Room`: `name` (str, z. B. `"E-103"`), `bezeichnung` (str bis 200 Zeichen oder `None`/`null`, z. B.
`"Seminarraum E-103"`), `kapazitaet` (int ≥ 0 oder `None`/`null`: Plätze), `art` (str bis 200 Zeichen oder
`None`/`null`, z. B. `"Hörsaal"`).

`BookingList`: `raum` (str), `datum` (str `"JJJJ-MM-TT"`), `belegungen` (Liste `Booking`, höchstens 500). Abgesagte
und in andere Räume verlegte Termine fehlen.

`Booking`: `beginn`, `ende` (str `"HH:MM"`), `veranstaltung` (str, 1–200 Zeichen, nie ein Personenname).

`FreeRooms`: `gebaeude` (str, groß), `datum` (str `"JJJJ-MM-TT"`), `von`, `bis` (str `"HH:MM"`), `raeume` (Liste
`Room`).

## Fehler

Alle Fehler sind `AdapterError`. Entscheiden nach `type` (Konstante aus `errors` bzw. `transport`), Text schreibt die
App. Einteilung und Standardbehandlung nicht abgefangener Fehler: `sdk/README.md`, Abschnitt „Fehler: Standard“.

Fachlich (Raumzeit):

| `type` (Konstante) | `status` | Bedeutung | empfohlene Reaktion |
|---|---|---|---|
| `raumzeit-not-found` (`NOT_FOUND`) | 404 | Raum unbekannt oder Gebäude ohne Räume | sagen, dass es den Raum bzw. das Gebäude nicht gibt; anderes wählen lassen |
| `raumzeit-invalid` (`INVALID`) | 422 | Zeitraum ungültig: Beginn nicht vor dem Ende | Zeitraum korrigieren lassen |
| `raumzeit-not-released` (`NOT_RELEASED`) | 423 | Belegungsplan in Raumzeit noch nicht freigegeben. Bei freien Räumen: für mindestens einen Raum des Gebäudes | sagen, dass der Plan noch nicht freigegeben ist; später erneut oder anderes Gebäude |

Allgemein (Konstanten in `transport`):

| `type` (Konstante) | `status` | Bedeutung | empfohlene Reaktion |
|---|---|---|---|
| `backend-unavailable` (`transport.BACKEND_UNAVAILABLE`) | 503 u. a. | Adapter nicht erreichbar, abgestürzt, Zugang des Adapters zu Raumzeit fehlt (502) oder Antwort ohne eigenen `type` | später erneut |
| `backend-timeout` (`transport.BACKEND_TIMEOUT`) | 504 | Adapter oder Raumzeit zu langsam | später erneut |
| `contract-violation` (`transport.CONTRACT_VIOLATION`) | 502 | Antwort passt nicht zur Beschreibung | später erneut, Log prüfen |
| `no-user-context` (`transport.NO_USER_CONTEXT`) | 500 | Aufruf außerhalb einer Anfrage einer angemeldeten Person | Programmierfehler beheben |
| `scope-not-granted` (`transport.SCOPE_NOT_GRANTED`) | 403 | der App fehlt das Recht `raumzeit:read` im Manifest | Programmierfehler: Recht im Manifest ergänzen |

## Tests

`testing.FakeRaumzeit(raeume=None, belegung=None, nicht_freigegeben=None)` (JavaScript:
`new FakeRaumzeit(raeume, belegung, nichtFreigegeben)`). Ohne Angaben gelten die Testdaten aus
`fixtures/testdaten.json`. `belegung` ist eine Liste von Terminen mit `wochentag` (0 = Montag), `raum`, `beginn`,
`ende`, `veranstaltung`; sie gelten jede Woche. Räume in `nicht_freigegeben` scheitern mit 423. Dazu `install(portal)`,
`uninstall()`, `calls`, `fail = (status, type)` wie bei `FakeBwSync`. Der Fake meldet dieselben Typen wie der
Adapter.

```python
from platform_sdk.adapters.raumzeit import errors
from platform_sdk.adapters.raumzeit.testing import FakeRaumzeit

fake = FakeRaumzeit().install(portal)
fake.fail = (423, errors.NOT_RELEASED)
```

```js
const { errors } = require("../platform_sdk/adapters/raumzeit");
const { FakeRaumzeit } = require("../platform_sdk/adapters/raumzeit/testing");
const fake = new FakeRaumzeit().install(portal);
fake.fail = [423, errors.NOT_RELEASED];
```

## Beispiele

Freie Räume in Gebäude E heute von 10 bis 12 Uhr:

```python
from datetime import date

from platform_sdk import AdapterError
from platform_sdk.adapters.raumzeit import errors

try:
    frei = await portal.adapters.raumzeit.free_rooms("E", date.today(), "10:00", "12:00")
except AdapterError as err:
    if err.type == errors.NOT_RELEASED:
        return render("suche.html", {"fehler": "Der Belegungsplan ist noch nicht freigegeben."})
    raise
```

```js
const { AdapterError } = require("../platform_sdk");
const { errors } = require("../platform_sdk/adapters/raumzeit");

try {
  const frei = await portal.adapters.raumzeit.freeRooms(req, "E", "2026-12-01", "10:00", "12:00");
  res.render("suche.html", { raeume: frei.raeume });
} catch (err) {
  if (!(err instanceof AdapterError) || err.type !== errors.NOT_RELEASED) throw err;
  res.status(423).render("suche.html", { fehler: "Der Belegungsplan ist noch nicht freigegeben." });
}
```

Belegung eines Raums (unbekannter Raum: eigener Text):

```python
try:
    plan = await portal.adapters.raumzeit.bookings("E-103", date(2026, 12, 1))
except AdapterError as err:
    if err.type != errors.NOT_FOUND:
        raise
    plan = None  # Vorlage: „Diesen Raum gibt es nicht.“
```
