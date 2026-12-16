# Matrix (`portal.adapters.matrix`)

## Wozu

Räume und Nachrichten der angemeldeten Person aus Matrix, dem Messenger der Hochschule: neue Nachrichten, alle Räume,
die letzten Nachrichten eines Raums, und Text in einen Raum senden. Die Person ist immer die angemeldete; eine andere
lässt sich nicht wählen. Lesebestätigungen setzen, Nachladen älterer Nachrichten, Bilder und Dateien gibt es nicht.

Verschlüsselte Räume: Der Adapter kann Nachrichten dort nicht lesen. Er meldet den Raum mit der Zahl der ungelesenen
Nachrichten, Absender und Zeit; der Text ist leer (`None`/`null`). Den Hinweis für die Person schreibt die App, z. B.
„Verschlüsselt, nur im Messenger lesbar“. Senden in verschlüsselte Räume lehnt der Adapter ab (`matrix-encrypted`):
Er kann nicht verschlüsseln.

## Voraussetzungen

- Rechte in `manifest.json` → `adapters`: `matrix:read` zum Lesen, `matrix:send` zum Senden.
- Im Entwicklungsmodus (`make dev`, ohne Adapter) kommen feste Testdaten aus `fixtures/testdaten.json`: `student-test`
  hat vier Räume, drei mit neuen Nachrichten (einer davon verschlüsselt), zwei davon im Space „Fakultät Informatik
  (Beispiel)“; `student-empty` hat kein Matrix-Konto.
  Senden geht auch dort; das Gesendete bleibt bis zum Neustart im Speicher. Im
  Gateway-Testbetrieb liest der Adapter die Matrix-Simulation (Adapter-Repository, `sim/matrix`); die App merkt
  davon nichts.

## Aufrufe

Python `await portal.adapters.matrix.<aufruf>(…)`, JavaScript `await portal.adapters.matrix.<aufruf>(req, …)`.

| Python | JavaScript | Recht | Rückgabe |
|---|---|---|---|
| `new_messages(limit=20)` | `newMessages(req, limit)` | read | `MessageList`: Räume mit ungelesenen Nachrichten |
| `rooms()` | `rooms(req)` | read | `RoomList`: alle Räume der Person |
| `room(raum_id, limit=30)` | `room(req, raumId, limit)` | read | `RoomView`: ein Raum mit den letzten Nachrichten |
| `send(raum_id, text)` | `send(req, raumId, text)` | send | nichts (`None`/`undefined`) |

`limit`: höchstens so viele Nachrichten (je Raum), ganze Zahl von 1 bis 50 (Standard 20 bzw. 30). `raum_id`: Raum-ID
wie `"!fachschaft:hka.example"`, aus `rooms()`. `text`: 1 bis 2000 Zeichen, nicht nur Leerzeichen, nur Klartext.
Ein anderer Wert wird vor dem Senden abgelehnt (Python `ValueError`, JavaScript `TypeError`). `room()` liest nur: Die
Lesebestätigung der Person bleibt, wo sie ist.

## Daten

`MessageList`: `raeume` (Liste `Room`, zuletzt aktive zuerst). Räume ohne ungelesene Nachrichten fehlen; keine Räume:
leere Liste.

`Room`: `id` (str, Raum-ID wie `"!it-info:hka.example"`, z. B. für einen Link `https://matrix.to/#/<id>`), `name`
(str oder `None`/`null`, wenn der Raum keinen Namen hat), `ungelesen` (int, mindestens 1; vom Server gezählt, kann
größer sein als die Zahl der `nachrichten`), `verschluesselt` (bool), `nachrichten` (Liste `Message`, neueste zuerst,
höchstens `limit`).

`Message`: `absender` (str, Anzeigename im Raum, sonst die Matrix-ID), `zeit` (str, ISO 8601 mit Offset, z. B.
`"2026-12-14T10:15:00+01:00"`), `text` (str, höchstens 2000 Zeichen, nur Klartext; `None`/`null` bei verschlüsselten
Nachrichten). „Neu“ heißt: nach der Lesebestätigung der Person. Bilder, Dateien und eigene Nachrichten fehlen.

`RoomList`: `raeume` (Liste `RoomSummary`, zuletzt aktive zuerst). `RoomSummary`: `id`, `name`, `verschluesselt` wie
bei `Room`, `ungelesen` (int, 0, wenn es nichts Neues gibt), `spaces` (Liste `Space`, nach Name; leer, wenn der Raum
in keinem Space der Person liegt). `Space`: `id` (str, Raum-ID des Spaces), `name` (str oder `None`/`null`).

Spaces sind in Matrix Gruppen von Räumen, zum Beispiel je Fakultät. Ein Raum kann in mehreren Spaces liegen. Spaces
selbst sind keine Räume: Sie fehlen in `rooms()` und `new_messages()`, `room()` und `send()` mit der ID eines Spaces
ergeben `matrix-not-found`. Räume eines Spaces, in denen die Person nicht Mitglied ist, fehlen.

`RoomView`: wie `RoomSummary`, dazu `nachrichten` (Liste `ChatMessage`, neueste zuerst, höchstens `limit`).
`ChatMessage`: wie `Message`, dazu `eigene` (bool, von der angemeldeten Person selbst).

## Fehler

Alle Fehler sind `AdapterError`. Entscheiden nach `type` (Konstante aus `errors` bzw. `transport`), Text schreibt die
App. Einteilung und Standardbehandlung nicht abgefangener Fehler: `sdk/README.md`, Abschnitt „Fehler: Standard“.

Fachlich (Matrix):

| `type` (Konstante) | `status` | Bedeutung | empfohlene Reaktion |
|---|---|---|---|
| `matrix-no-account` (`NO_ACCOUNT`) | 404 | für die angemeldete Person gibt es kein Matrix-Konto | sagen, dass es für das Konto keinen Messenger gibt; keine Nachrichten zeigen |
| `matrix-not-found` (`NOT_FOUND`) | 404 | Raum unbekannt, die ID ist ein Space, oder die Person ist dort nicht (mehr) Mitglied | sagen, dass es den Raum nicht gibt; zur Raumliste |
| `matrix-encrypted` (`ENCRYPTED`) | 409 | Senden in einen verschlüsselten Raum | sagen, dass dorthin nur der Messenger senden kann; Text stehen lassen |
| `matrix-invalid` (`INVALID`) | 422 | Text fehlt oder ist zu lang (die App hat nicht vorher geprüft) | Text prüfen lassen |

Allgemein (Konstanten in `transport`):

| `type` (Konstante) | `status` | Bedeutung | empfohlene Reaktion |
|---|---|---|---|
| `backend-unavailable` (`transport.BACKEND_UNAVAILABLE`) | 503 u. a. | Adapter nicht erreichbar, abgestürzt, Matrix nicht angebunden (501) oder lehnt den Adapter ab (502), Antwort ohne eigenen `type` | später erneut |
| `backend-timeout` (`transport.BACKEND_TIMEOUT`) | 504 | Adapter oder Matrix zu langsam | später erneut |
| `contract-violation` (`transport.CONTRACT_VIOLATION`) | 502 | Antwort passt nicht zur Beschreibung | später erneut, Log prüfen |
| `no-user-context` (`transport.NO_USER_CONTEXT`) | 500 | Aufruf außerhalb einer Anfrage einer angemeldeten Person | Programmierfehler beheben |
| `scope-not-granted` (`transport.SCOPE_NOT_GRANTED`) | 403 | der App fehlt das Recht `matrix:read` oder `matrix:send` im Manifest | Programmierfehler: Recht im Manifest ergänzen |

## Tests

`testing.FakeMatrix(daten=None)` (JavaScript: `new FakeMatrix(daten)`). Ohne `daten` gelten die Testdaten aus
`fixtures/testdaten.json`; eigene `daten` haben denselben Aufbau (`personen`: `sub` → `name`, `raeume` und optional
`spaces`; ein Raum wie `RoomView`, die Nachrichten mit `eigene`; ein Space mit `id`, `name` und `raeume`, den
Raum-IDs). Neu sind die fremden unter den ersten `ungelesen` Nachrichten. Eine
Person, die dort fehlt, hat kein Matrix-Konto (404 `matrix-no-account`). Dazu `install(portal)`, `uninstall()`,
`calls`, `sent` (gesendet: Liste `(raum_id, text)`), `fail = (status, type)` wie bei `FakeBwSync`. Der Fake meldet
dieselben Typen wie der Adapter.

```python
from platform_sdk.adapters.matrix import errors
from platform_sdk.adapters.matrix.testing import FakeMatrix

fake = FakeMatrix().install(portal)
fake.fail = (404, errors.NO_ACCOUNT)
```

```js
const { errors } = require("../platform_sdk/adapters/matrix");
const { FakeMatrix } = require("../platform_sdk/adapters/matrix/testing");
const fake = new FakeMatrix().install(portal);
fake.fail = [404, errors.NO_ACCOUNT];
```

## Beispiele

Neue Nachrichten anzeigen, ohne Konto einen Hinweis:

```python
from platform_sdk import AdapterError
from platform_sdk.adapters.matrix import errors

try:
    raeume = (await portal.adapters.matrix.new_messages(limit=5)).raeume
except AdapterError as err:
    if err.type != errors.NO_ACCOUNT:
        raise
    raeume = None  # Vorlage: „Für Ihr Konto gibt es keinen Messenger.“
```

```js
const { AdapterError } = require("../platform_sdk");
const { errors } = require("../platform_sdk/adapters/matrix");

try {
  const { raeume } = await portal.adapters.matrix.newMessages(req, 5);
  res.render("nachrichten.html", { raeume });
} catch (err) {
  if (!(err instanceof AdapterError) || err.type !== errors.NO_ACCOUNT) throw err;
  res.status(404).render("nachrichten.html", { fehler: "Für Ihr Konto gibt es keinen Messenger." });
}
```

Text senden, verschlüsselte Räume abfangen:

```python
try:
    await portal.adapters.matrix.send(raum_id, text)
except AdapterError as err:
    if err.type != errors.ENCRYPTED:
        raise
    fehler = "In verschlüsselte Räume kann nur der Messenger senden."
```

```js
try {
  await portal.adapters.matrix.send(req, raumId, text);
  res.redirect(303, `raum?id=${encodeURIComponent(raumId)}`);
} catch (err) {
  if (!(err instanceof AdapterError) || err.type !== errors.ENCRYPTED) throw err;
  res.status(409).render("raum.html", { fehler: "In verschlüsselte Räume kann nur der Messenger senden." });
}
```
