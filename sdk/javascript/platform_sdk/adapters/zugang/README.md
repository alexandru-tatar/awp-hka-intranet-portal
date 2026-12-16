# Zugang (Branch zugang-lokal)

Mails und Kalender (Exchange) und Kurse (ILIAS) der angemeldeten Person. Die Person setzt bei der Anmeldung das
Häkchen „Mails und Kurse verbinden“; ihr Passwort sieht weder die App noch das Portal. Das Gateway legt dazu einen
verschlüsselten `zug` in die Assertion der App, den nur der Zugangsdienst öffnen kann.

- Rechte in `manifest.json` → `adapters`: `zugang:exchange` (mails, kalender), `zugang:ilias` (kurse).
- Aufruf: Python `await portal.adapters.zugang.holen(["mails", "kalender"])`,
  JavaScript `await portal.adapters.zugang.holen(req, ["mails", "kalender"])`.
- Antwort: `{"daten": {"mails": [...], "kalender": [...]}, "fehler": {}}`. In `fehler` steht eine Art mit
  `"technisch"`, wenn ihr Fachsystem gerade nicht erreichbar war.
- Jeder `zug` gilt genau einmal: ein Aufruf je Seitenaufruf. Ein zweiter Aufruf in derselben Anfrage ergibt
  `zugang-token-used`.

## Fehler

| Typ | Status | Bedeutung | Typische Reaktion der App |
|---|---|---|---|
| `zugang-not-connected` | 404 | ohne Häkchen angemeldet oder Daten abgelaufen | Hinweis: abmelden und mit Häkchen anmelden |
| `zugang-token-missing` | 401 | Assertion ohne `zug` | wie `zugang-not-connected` |
| `zugang-token-invalid` | 401 | `zug` ungültig oder abgelaufen | Seite neu laden |
| `zugang-token-used` | 401 | `zug` schon benutzt | Programmierfehler: nur ein Aufruf je Anfrage |
| `zugang-forbidden` | 403 | `zug` gehört einer anderen Person | nichts anzeigen, Vorgang ist gemeldet |
| `zugang-locked` | 423 | Zugang für diese Person gesperrt | Hinweis: an den Service wenden |
| `zugang-rejected` | 423 | Fachsystem lehnt das gespeicherte Passwort ab | Hinweis: neu anmelden mit Häkchen |
| `scope-not-granted` | 403 | Recht fehlt im Manifest | Programmierfehler |
