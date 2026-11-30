# Image-Tag: welcher Portal-Stand läuft

*Stand 30.11.2026 · Ticket HKA-65*

Beschreibt [`tools/build-image.sh`](../tools/build-image.sh). Das Skript ist aus den Golden Mastern übernommen
(`awp-hka-gold-js`, `awp-hka-gold-python`, dort `docs/image-tag.md`) und bis auf den Standardnamen gleich: Das Portal hat
kein `manifest.json`, der Name ist immer `hka/portal`.

## Aufbau des Tags

```text
hka/portal:<stufe>-JJJJMMTT-HHMM[-n]

hka/portal:test-20261130-1430       make docker
hka/portal:test-20261130-1430-2     zweiter Build in derselben Minute
hka/portal:prod-20261130-1512       make docker STUFE=prod
```

- **Stufe:** `test` (Standard) oder `prod`. Andere Werte lehnt das Skript ab.
- **Zeit:** Bauzeit in Europe/Berlin, im Winter MEZ, im Sommer MESZ.
- **Zähler:** Gibt es das Tag auf dem Rechner schon, hängt das Skript `-2`, `-3` usw. an. Das ältere Image bleibt erhalten.
- **Nie `latest`:** Das Skript vergibt kein `latest`. Ein eigenes Tag (`-t`, `--tag`) lehnt es ab.

Das Tag vergibt das Skript erst nach dem Build. Schlägt der Build fehl, wird kein Tag vergeben.

## Labels

| Label | Inhalt | Beispiel |
|---|---|---|
| `org.opencontainers.image.created` | Bauzeit nach RFC 3339, mit Versatz zu UTC | `2026-11-30T14:30:12+01:00` |
| `org.opencontainers.image.revision` | Git-Commit (`git rev-parse HEAD`), `-dirty` bei nicht committeten Änderungen | `3f2c9a…e91a` |

```bash
docker inspect --format '{{json .Config.Labels}}' hka/portal:test-20261130-1430
```

## Befehle

| Befehl | Ergebnis |
|---|---|
| `make docker` | `hka/portal:test-…` aus `Dockerfile` (gehärtet, `docker login dhi.io`), für `linux/amd64` (VM) |
| `make docker STUFE=prod` | `hka/portal:prod-…` |
| `make docker DOCKERFILE=Dockerfile.trixie` | ohne dhi.io-Login |
| `make docker PLATFORM=linux/arm64` | für den eigenen Mac mit Apple-Chip |
| `bash tools/build-image.sh --no-cache …` | weitere Optionen gehen an `docker build` |

Die letzte Zeile der Ausgabe nennt das Image.

## Auf die VM bringen

Auf der VM wird nicht gebaut. Das Tag aus `make docker` wird zu `PORTAL_IMAGE_TAG` in `vm/.env` des Security-Gateways
(`hka/portal:${PORTAL_IMAGE_TAG}`) und zu `PORTAL_IMAGE` in `/etc/portal/deploy.env`. Ein Umtaggen auf ein festes Tag
wie `0.4.0-gateway` ist nicht mehr nötig; das vorherige Image bleibt für das Zurücksetzen liegen.

Auf dem eigenen Rechner (Beispiel-Tag `test-20261130-1430`):

```bash
make docker
```

```bash
docker save hka/portal:test-20261130-1430 \
  | gzip > portal.tar.gz
```

```bash
scp portal.tar.gz \
  sadmin@iwi-hean-05.hs-karlsruhe.de:~/
```

Auf der VM:

```bash
gunzip -c ~/portal.tar.gz \
  | sudo docker load
```

In `~/awp/awp-hka-security-gateway/vm/.env` `PORTAL_IMAGE_TAG=test-20261130-1430` setzen, in `/etc/portal/deploy.env`
`PORTAL_IMAGE=hka/portal:test-20261130-1430`. Dann:

```bash
cd ~/awp/awp-hka-security-gateway
```

```bash
sudo docker compose -f vm/compose.yml \
  up -d --no-build --force-recreate backend
```

```bash
sudo docker ps --filter name=backend \
  --format '{{.Names}} {{.Image}}'
```

Erwartet: `hka-vm-backend-1 hka/portal:test-20261130-1430`.

**Zurücksetzen:** `PORTAL_IMAGE_TAG` (und `PORTAL_IMAGE`) auf das vorherige Tag stellen und `up -d` wiederholen.
Vorhandene Tags: `sudo docker images hka/portal`.

## Offene Punkte

- `vm/.env.example` und `make vm-images` im Security-Gateway nennen noch ein festes Tag (`0.4.0-gateway`).
- Alte Images werden auf der VM nicht aufgeräumt.
