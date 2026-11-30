# Testlauf Sichern und Wiederherstellen (HKA-85, AK2 und AK3)

## 1. Lokal mit Docker (30.11.2026)

Aufbau wie auf der VM: echtes Docker-Volume `app-e2e-data`, eine „App“ als UID 10001, die laufend in eine
SQLite-Datenbank im WAL-Modus schreibt (alle 10 ms eine Zeile), Portal-Image mit `portal.backup`, Skript
`hka-app-backup` mit Testeinstellungen.

| Schritt | Ergebnis |
|---|---|
| `hka-app-backup now e2e`, während die App schreibt | `ok: true`, 2 Dateien, 1 Datenbank, `integrity: ok` |
| Archiv geprüft | `app.db` mit 245 Zeilen, `PRAGMA integrity_check` = `ok`; keine `-wal`/`-shm` im Archiv; Besitzer 10001 |
| Volume nach der Sicherung | `app.db`, `app.db-wal`, `app.db-shm` gehören weiter UID 10001, App läuft weiter |
| `hka-app-backup verify` | `Prüfsumme ok, app.db: ok` |
| `hka-app-backup check-secrets` | `0 Treffer` |
| Datenverlust: Volume geleert, `app.db` überschrieben, App stürzt ab | Container `Exited (1)` |
| `hka-app-backup restore e2e --yes` | `PRAGMA integrity_check app.db: ok`, Container wieder gestartet |
| Nach dem Wiederherstellen | 245 Zeilen zurück, Besitzer 10001; die App schreibt weiter (540 Zeilen nach 4 s) |
| Anforderung aus dem Portal (`requests/e2e`), dann `hka-app-backup requests` | Datei gelöscht, Lauf mit `trigger: request`, `ok: true` |

Automatisierte Tests: `tests/test_backup.py` (Kern, u. a. Kopie während des Schreibens, kaputte Datenbank,
Aufbewahrung, Prüfsumme) und `tests/test_backup_script.py` (Skript: nur App-Volumes, keine Secrets, feste Argumente).

## 2. Auf der Test-VM (noch offen)

Nach dem Einrichten (README.md) mit einer echten App ausführen und die Ausgaben hier eintragen:

```bash
sudo hka-app-backup now <slug>
sudo hka-app-backup verify                    # AK3
sudo hka-app-backup check-secrets             # AK4
sudo hka-app-backup restore <slug>            # AK2
systemctl list-timers hka-app-backup.timer    # AK1
sudo journalctl -u hka-app-backup -n 30       # AK1 nach dem ersten nächtlichen Lauf
```

| Schritt | Datum, Person | Ausgabe / Ergebnis |
|---|---|---|
| Sichern | | |
| verify | | |
| check-secrets | | |
| Wiederherstellen, App zeigt die Daten | | |
| Nächtlicher Lauf und Löschen nach `KEEP_DAYS` | | |
