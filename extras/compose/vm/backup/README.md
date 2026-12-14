# Datensicherung der App-Volumes (HKA-85)

`hka-app-backup` sichert auf der Test-VM die Daten aller Apps: die Docker-Volumes `app-<slug>-data` (aus
`tools/deploy.sh`) und `app-<slug>_<name>` (Apps mit eigener `compose.yml`). Nicht gesichert werden Keycloak, Redis, die
Portal-Registry und `hka-adapter-data` (Ticket: nicht im Umfang; gespeicherte bwSync-Zugänge verbindet die Person neu).

| Was | Wo |
|---|---|
| Archive, je Lauf ein Ordner `JJJJMMTTTHHMMSSZ/` mit `<volume>.tar.gz` und `<volume>.json` | `/srv/backup/apps` (root, `0700`) |
| Statusdatei für den Monitor im Portal | `/srv/portal/backup/status.json` (root, `0644`) |
| Anforderungen aus dem Portal („Jetzt sichern“) | `/srv/portal/backup/requests/` (UID des Portals) |
| Einstellungen | `/etc/portal/backup.env` (Vorlage `backup.env.example`) |
| Zeitplan | `hka-app-backup.timer`: täglich 02:30 Uhr deutscher Zeit, verpasste Läufe werden nachgeholt |
| Aufbewahrung | `KEEP_DAYS` (vorläufig 14). Die neueste Sicherung jedes Volumes bleibt immer, auch wenn sie älter ist |

## So funktioniert es

- Das Skript startet für die eigentliche Arbeit das **Portal-Image** (`python -m portal.backup`), wie `portal-deploy`.
  Der Container läuft ohne Netz, mit schreibgeschütztem Dateisystem und nur mit den Capabilities `DAC_READ_SEARCH` und
  `CHOWN`. Beim Sichern kommt `DAC_OVERRIDE` dazu (SQLite legt bei einer ruhenden WAL-Datenbank `-shm` im Ordner der App an,
  den nur ihr Benutzer beschreiben darf; danach gibt `CHOWN` `-wal` und `-shm` der App zurück), beim Wiederherstellen
  `DAC_OVERRIDE` und `FOWNER`. `verify`, `list` und `check-secrets` bleiben bei den beiden ersten. Kein `--privileged`,
  weiter ohne Netz, Secrets werden nie eingehängt. Die VM braucht kein weiteres Image.
- **SQLite konsistent (AK3):** Datenbanken werden mit der Online-Backup-API von SQLite kopiert, nicht als Datei. Die
  Kopie ist auch vollständig, wenn die App gerade schreibt (WAL-Modus). Danach muss jede Kopie `PRAGMA integrity_check`
  bestehen, sonst gilt die Sicherung des Volumes als fehlgeschlagen und es entsteht kein Archiv.
- **`verify` auch für große Archive (HKA-155):** Es entpackt immer nur eine Datenbank auf einmal nach `/tmp` (tmpfs mit
  512 MiB, zählt zum Speicherlimit), prüft sie und löscht sie wieder. Alle anderen Dateien werden nur gelesen. Das Archiv
  darf also größer als 512 MiB sein; passt eine einzelne Datenbank nicht, steht „zu groß zum Prüfen“ da.
- **Keine Secrets (AK4):** Eingehängt werden nur die App-Volumes, nie `/srv/portal/gateway/secrets`.
  `hka-app-backup check-secrets` prüft das nach und gibt nur Trefferzahlen aus, nie Inhalte.
- **Portal ohne Docker:** Das Portal liest nur `status.json` und legt für „Jetzt sichern“ eine leere Datei
  `requests/<slug>` an (`_all` für alle Apps). `hka-app-backup-request.path` startet dann
  `hka-app-backup requests`. Das Skript prüft den Namen noch einmal und liest den Inhalt der Datei nicht.
- Besitzer und Rechte der Dateien bleiben im Archiv erhalten. Den Wurzelordner `/data` selbst enthält das Archiv nicht;
  sein Besitzer und seine Rechte stehen seit HKA-156 in der `<volume>.json` neben dem Archiv, und `restore` setzt sie
  wieder. So kann die App auch in einem **neu angelegten** Volume schreiben. In einem vorhandenen Volume bleibt der
  Besitzer ohnehin. Archive von vor HKA-156 haben diese Angabe nicht (siehe „Volume ganz verloren“).

## Einrichten (einmalig, als sadmin)

Die Dateien kommen mit dem Portal-Repository per scp auf die VM (`~/awp/awp-hka-intranet-portal/extras/compose/vm/backup/`).
Das Portal-Image muss `portal.backup` enthalten (ab diesem Stand).

```bash
cd ~/awp/awp-hka-intranet-portal/extras/compose/vm/backup
sudo install -m 0755 -o root -g root hka-app-backup /usr/local/sbin/hka-app-backup
sudo install -m 0644 -o root -g root backup.env.example /etc/portal/backup.env
sudo nano /etc/portal/backup.env        # PORTAL_IMAGE = Portal-Image aus vm/.env
```

Ordner anlegen. `requests/` muss der UID des Portal-Images gehören (gehärtetes Image: 65532):

```bash
PORTAL_UID=$(sudo docker image inspect --format '{{.Config.User}}' "$(sudo sed -n 's/^PORTAL_IMAGE=\([^ ]*\).*/\1/p' /etc/portal/backup.env)")
echo "$PORTAL_UID"                      # nonroot -> 65532 eintragen
sudo install -d -m 0700 -o root -g root /srv/backup/apps
sudo install -d -m 0755 -o root -g root /srv/portal/backup
sudo install -d -m 0770 -o 65532 -g root /srv/portal/backup/requests
```

systemd-Units:

```bash
sudo install -m 0644 hka-app-backup.service hka-app-backup.timer \
  hka-app-backup-request.service hka-app-backup-request.path /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hka-app-backup.timer hka-app-backup-request.path
systemctl list-timers hka-app-backup.timer   # nächster Lauf 02:30
```

Im Portal: `/srv/portal/backup` ist über `PORTAL_BACKUP_SOURCE` (in `vm/.env` des Gateways) unter
`/var/lib/portal/backup` eingehängt, `dev/gateway.vm.yml` hat den Abschnitt `backup`. Danach den Container `backend`
neu erzeugen (`docker compose -f vm/compose.yml up -d --no-build --force-recreate backend`).

## Befehle

```bash
sudo hka-app-backup now                  # alle Apps sofort sichern
sudo hka-app-backup now noten            # nur eine App
sudo hka-app-backup list                 # Läufe und Archive
sudo hka-app-backup status               # Statusdatei (wie im Portal)
sudo hka-app-backup verify               # neueste Archive: Prüfsumme + PRAGMA integrity_check (AK3)
sudo hka-app-backup check-secrets        # Archive gegen die Secrets prüfen (AK4), nur Trefferzahlen
sudo journalctl -u hka-app-backup -n 50  # Protokoll der nächtlichen Läufe (AK1)
```

## Eine App wiederherstellen (AK2)

```bash
sudo hka-app-backup list                               # Lauf aussuchen, z. B. 20261201T013000Z
sudo hka-app-backup restore noten                      # neuester Lauf; fragt nach dem Namen der App
sudo hka-app-backup restore noten --run 20261201T013000Z
```

Das Skript stoppt alle Container, die ein Volume der App benutzen (auch abgestürzte), löscht den Inhalt der
Volumes, spielt das Archiv zurück, prüft jede Datenbank mit `PRAGMA integrity_check` und startet die Container wieder.
Danach im Portal unter `/_portal/status` prüfen, ob die App wieder „in Betrieb“ ist, und die Daten in der App ansehen.

Das Archiv wird **vor** dem Löschen einmal ganz gelesen. Ist es kaputt (falsche Prüfsumme, `.json` fehlt oder ist kaputt,
Archiv abgeschnitten), bleibt das Volume unverändert, das Skript meldet den Fehler (Exit 1) und startet die App wieder.
Scheitert das Zurückspielen erst **nach** dem Löschen (zum Beispiel Platte voll), ist das Volume unvollständig: Die App
bleibt gestoppt, das Skript sagt es, und der Weg ist ein älterer Lauf:
`sudo hka-app-backup restore <slug> --run <älterer Lauf>` (Läufe mit `list`). Erst nach einem erfolgreichen Lauf startet
das Skript die App wieder.

Wiederherstellen gibt es bewusst **nicht** im Portal: Es überschreibt Daten und gehört auf die Kommandozeile mit
Bestätigung.

## Volume ganz verloren

`restore` legt weder das Volume noch den Container der App an und meldet sonst „kein Volume gefunden“. Reihenfolge:

```bash
sudo docker volume create app-noten-data                 # Name wie vorher; bei Volumes mit eigener compose.yml: app-<slug>_<name>
sudo hka-app-backup restore noten                        # fragt nach dem Namen der App
# danach den Container der App neu anlegen (tools/deploy.sh der App bzw. ihre compose.yml)
```

`restore` setzt Besitzer und Rechte von `/data` aus der `.json`, die App kann danach schreiben. Bei einem **alten Archiv**
(ohne `root_uid` in der `.json`) gehört `/data` nach dem Zurückspielen in ein neues Volume `root`, und die App meldet
„attempt to write a readonly database“. Zwei Wege: den Container der App **vor** `restore` anlegen (Docker übernimmt beim
ersten Einhängen eines leeren Volumes den Besitzer des Ordners aus dem Image, `restore` überschreibt nur den Inhalt), oder
nach `restore` den Besitzer von Hand setzen:

```bash
sudo docker run --rm -v app-noten-data:/data alpine chown 10001:10001 /data
```

## Archive außerhalb der VM (offen)

Die VM hat kein Internet, ist aber aus dem eduroam erreichbar. Vorschlag, bis das Team eine Ablage der HKA festlegt:
Ein Rechner **holt** die Archive regelmäßig ab (Pull), die VM schickt nichts. Zum Beispiel mit einem eigenen SSH-Schlüssel,
der nur lesend `rsync` auf `/srv/backup/apps` darf (`rrsync -ro`). Die Archive enthalten Personendaten der Apps: Ablage
nur auf einem Speicher der HKA, nicht auf privaten Geräten.

## Testlauf

Protokoll des Wiederherstellungs-Testlaufs (AK2, AK3): [testlauf.md](testlauf.md).
