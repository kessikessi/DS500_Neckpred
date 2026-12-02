# Betrieb

Wie die Pipeline mit Datenbank und Dashboard lokal und auf dem Server läuft. Vorausgesetzt wird nur Docker mit dem Compose-Plugin.

## Aufbau

| Dienst | Aufgabe |
|---|---|
| `db` | PostgreSQL 16, Daten im Volume `pgdata` |
| `migrate` | läuft bei jedem Start einmal, legt Datenbankbenutzer an oder aktualisiert ihre Passwörter und spielt neue Migrationen aus `db/migrations/` ein |
| `scheduler` | startet die Jobs aus `docker/schedule.txt` (Zeiten in UTC) |
| `dashboard` | Dash-Oberfläche, liest Prognosen und darf nur Feedback schreiben |
| `caddy` | nur auf dem Server, HTTPS mit automatischem Zertifikat |
| `backup` | nur auf dem Server, nächtlicher `pg_dump`, 14 Tage aufbewahrt |

Datenbankbenutzer

| Benutzer | Rechte |
|---|---|
| `neckar_admin` (Name aus `.env`) | Superuser, nur für `migrate` und Backups |
| `neckar_pipeline` | besitzt alle Tabellen, wird von allen Jobs genutzt |
| `neckar_dashboard` | liest `core`, `ml` und Job-Läufe, schreibt nur `ops.feedback` |
| `betreuer` (Name aus `.env`) | liest alles außer den E-Mail-Adressen im Feedback |

## Lokal

```bash
cp .env.example .env        # Passwörter eintragen
docker compose up -d --build
docker compose logs -f migrate scheduler
```

Das Dashboard läuft dann unter http://127.0.0.1:8050, die Datenbank unter `127.0.0.1:5432`. Beides ist nur auf dem eigenen Rechner erreichbar.

Tests mit Datenbank laufen gegen einen beliebigen PostgreSQL-16-Server.

```bash
pip install -r requirements-dev.txt && pip install -e .
NECKAR_TEST_DB_HOST=localhost NECKAR_TEST_DB_ADMIN_USER=neckar_admin \
NECKAR_TEST_DB_ADMIN_PASSWORD=<aus .env> pytest
```

## Server (erste Einrichtung)

Auf dem Server liegen nur drei Dateien, kein Repository.

```bash
mkdir ~/neckar && cd ~/neckar
# compose.yaml und compose.prod.yaml aus dem Repo hierher kopieren, z. B. per scp
cp .env.example .env        # oder neu anlegen
```

In der `.env` auf dem Server zusätzlich setzen

```
COMPOSE_FILE=compose.yaml:compose.prod.yaml
NECKAR_DOMAIN=<hostname>
NECKAR_ACME_EMAIL=<adresse>
```

Als Hostname reicht ohne eigene Domain `<IP mit Bindestrichen>.sslip.io`, also zum Beispiel `130-61-1-2.sslip.io` für die IP 130.61.1.2. Alternativ ein kostenloser Name bei DuckDNS.

Die Images liegen in der GitHub Container Registry. Neue Pakete sind dort zunächst privat. Entweder unter github.com, Packages, jeweils `neckar-pipeline` und `neckar-dashboard`, Package settings, die Sichtbarkeit auf **Public** stellen. Oder auf dem Server einmal mit einem Token anmelden, das nur `read:packages` darf.

```bash
docker login ghcr.io -u <github-name>
```

Dann starten.

```bash
docker compose pull
docker compose up -d
docker compose ps
```

Ports 80 und 443 müssen in der Oracle Security List und in der iptables-Firewall der VM offen sein. Port 5432 bleibt geschlossen.

## Aktualisieren

Nach jedem Merge auf `main` baut GitHub Actions neue Images mit den Tags `latest` und `sha-<commit>`.

```bash
docker compose pull && docker compose up -d
```

`migrate` spielt dabei neue Migrationen automatisch ein. Für einen festen Stand `NECKAR_IMAGE_TAG=sha-<commit>` in der `.env` setzen.

## Alltag

```bash
docker compose logs -f scheduler              # Job-Ausgaben
docker compose run --rm scheduler neckar status    # letzte Job-Läufe
docker compose run --rm scheduler neckar heartbeat # Job von Hand starten
```

## Zugang für die Betreuer

Die Datenbank ist von außen nicht erreichbar. Die Betreuer bekommen einen SSH-Zugang zur VM (ihren öffentlichen Schlüssel in `~/.ssh/authorized_keys` eintragen) und verbinden sich über einen Tunnel. Dafür muss der Datenbankport auf der VM lokal erreichbar sein, zum Beispiel mit diesem Zusatz in `compose.prod.yaml` unter `db`.

```yaml
    ports:
      - "127.0.0.1:5432:5432"
```

Auf dem Rechner der Betreuer

```bash
ssh -N -L 5432:127.0.0.1:5432 ubuntu@<server>
psql -h localhost -U betreuer -d neckar
```

## Passwörter ändern

Neues Passwort in der `.env` eintragen und `docker compose up -d` ausführen. `migrate` setzt die Passwörter von Pipeline, Dashboard und Betreuern neu. Das Superuser-Passwort lässt sich so nicht ändern, weil es nur beim allerersten Start der Datenbank gilt.

## Backups

Der Dienst `backup` schreibt jede Nacht `neckar_<datum>.dump` in das Volume `backups`. Eine Kopie gehört zusätzlich außerhalb der VM, denn gescrapte Live-Daten lassen sich später nicht nachholen.

```bash
docker compose cp backup:/backups ./backups      # auf der VM
scp -r ubuntu@<server>:~/neckar/backups .        # vom eigenen Rechner
```

Wiederherstellen

```bash
docker compose exec -T db pg_restore --clean --if-exists -U neckar_admin -d neckar < neckar_<datum>.dump
```
