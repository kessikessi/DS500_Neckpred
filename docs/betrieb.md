# Betrieb

Wie die Pipeline mit Datenbank und Dashboard lokal und auf dem Server läuft. Vorausgesetzt wird nur Docker mit dem Compose-Plugin.

## Aufbau

| Dienst | Aufgabe |
|---|---|
| `db` | PostgreSQL 16, Daten im Volume `pgdata` |
| `migrate` | läuft bei jedem Start einmal, legt Datenbankbenutzer an oder aktualisiert ihre Passwörter und spielt neue Migrationen aus `db/migrations/` ein |
| `scheduler` | startet die Jobs aus `docker/schedule.txt` (Zeiten in UTC), unter anderem `ingest` alle 15 Minuten |
| `sensor` | läuft dauerhaft, empfängt die Messwerte des Sensors am Steg von The Things Network (MQTT) und schreibt sie in die Datenbank. Wartet nur, solange `NECKAR_TTN_API_KEY` leer ist. |
| `dashboard` | Webseite (FastAPI und JavaScript), liest Messwerte, Prognosen und Wetter und darf nur Feedback schreiben |
| `caddy` | nur auf dem Server, HTTPS mit automatischem Zertifikat |
| `backup` | nur auf dem Server, nächtlicher `pg_dump`, 14 Tage aufbewahrt |

Datenbankbenutzer

| Benutzer | Rechte |
|---|---|
| `neckar_admin` (Name aus `.env`) | Superuser, nur für `migrate` und Backups |
| `neckar_pipeline` | besitzt alle Tabellen, wird von allen Jobs genutzt |
| `neckar_dashboard` | liest `core`, `ml`, die Wettervorhersagen und Job-Läufe, schreibt nur `ops.feedback` |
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

## Datenquellen

Der Job `ingest` läuft alle 15 Minuten (7, 22, 37 und 52 Minuten nach der vollen Stunde) und holt neue Werte aus drei Quellen. Jede Quelle ist ein eigener Eintrag in `ops.job_run` (`ingest_lubw`, `ingest_dwd`, `ingest_open_meteo`). Fällt eine aus, laufen die anderen weiter.

| Quelle | Was | Woher | Takt beim Anbieter |
|---|---|---|---|
| LUBW-Pegel | Wasserstand und Abfluss von Kirchentellinsfurt, Horb, Oberndorf, Rottweil, Pfäffingen (Ammer), Tübingen (Steinlach) | Datei `js/hvz-data-peg-db.js` der Hochwasservorhersagezentrale, immer nur der neueste Wert | alle 15 Minuten |
| DWD | Niederschlag und Lufttemperatur der Stationen 02074, 03278, 03402, 04931, 06275 | 10-Minuten-Dateien `now` auf opendata.dwd.de, zu Stundenwerten zusammengefasst | mehrmals pro Stunde |
| DWD stündlich | dieselben Größen als offizielle Stundenwerte, etwa 500 Tage zurück | `hourly/.../recent` auf opendata.dwd.de, täglich um 09:41 UTC mit `ingest --only dwd_recent` | einmal am Tag |
| Open-Meteo | Temperatur, Niederschlag, Niederschlagswahrscheinlichkeit, Wind (Geschwindigkeit, Richtung, Böen), Sichtweite und Wettercode für den Gitterpunkt Tübingen, 2 Tage zurück und 4 Tage voraus | api.open-meteo.com | stündlich |
| DWD Warnungen | Amtliche Wetterwarnungen auf Deutsch und Englisch für die Warnzellen Stadt Tübingen und Kirchentellinsfurt (andere über `NECKAR_DWD_WARNCELLS`), ersetzt jeweils den Inhalt von `raw.weather_alert` | opendata.dwd.de, CAP-Dateien COMMUNEUNION | alle 15 Minuten mit `ingest` |

Welche Stationen abgefragt werden, steht in `core.station` (Migration `V002`). Eine neue Station kommt über eine neue Migration dazu, nicht über Code.

Alle Zeiten werden in UTC gespeichert. Die LUBW liefert MEZ (ganzjährig UTC+1), das wird beim Einlesen umgerechnet.

Nach jedem Lauf prüft `validate` die Werte der letzten drei Tage. Auffällige Werte landen in `core.quarantine` und verschwinden aus `core.observation`.

| Regel | Markiert |
|---|---|
| `range` | Werte außerhalb der Grenzen in `core.variable` |
| `spike` | einzelne Werte, die weiter als `max_step` von beiden Nachbarn abweichen und sofort zurückspringen. Ein echter Hochwasseranstieg bleibt stehen. |
| `flatline` | Wasserstand oder Abfluss, der mindestens 48 Stunden exakt gleich bleibt |

## Sensor am Steg

Am Steg misst ein ELV-LW-INT1 mit Ultraschallsensor DUS1 den Abstand bis zur Wasseroberfläche in mm. Er sendet per LoRaWAN an The Things Network (Anwendung `trv-pegelmessstelle`, Gerät `trv-sensor1`). Der Dienst `sensor` meldet sich beim MQTT-Server `eu1.cloud.thethings.network` (Port 8883, TLS) an und bekommt jede Nachricht sofort zugestellt. TTN speichert nichts zwischen. Was ankommt, während der Dienst nicht läuft, ist verloren.

Einrichtung auf dem Server: den API-Schlüssel (`NNSXS.…`) mit `nano .env` als `NECKAR_TTN_API_KEY` eintragen, dann `docker compose up -d`. Den Schlüssel nie committen und nicht in einen Chat kopieren.

| Wo | Was |
|---|---|
| `raw.sensor_uplink` | jede Nachricht, auch ohne brauchbaren Messwert. `error` nennt den Grund, zum Beispiel `sensor reported Overflow` oder `no measurement in Device-Info frame`. Testnachrichten aus der TTN-Konsole haben `simulated = true`. |
| `raw.observation` | brauchbare Messwerte als `sensor_distance` (mm) und `supply_voltage` (V) der Station `steg`. Sie laufen durch dieselbe Prüfung wie die Pegel. |
| `core.sensor_level` | Abstand und daraus berechneter Wasserstand in cm |

Der Wasserstand ist `(sensor_height_mm - Abstand) / 10`. `sensor_height_mm` ist die Höhe des Sensors über dem Bezugspunkt der Grenzwerte und steht in `core.station.meta`. Solange sie fehlt, ist `water_level_cm` leer. Eintragen geht mit

```
UPDATE core.station SET meta = jsonb_set(meta, '{sensor_height_mm}', '1850') WHERE station_id = 'steg';
```

Weil nur die Rohwerte gespeichert sind, gilt eine korrigierte Höhe sofort auch für alle alten Werte.

Prüfen

```
docker compose logs sensor --tail 20
docker compose exec db psql -U neckar_admin -d neckar -c \
  "SELECT received_at, frame_type, distance_mm, error, supply_voltage, rssi FROM raw.sensor_uplink ORDER BY received_at DESC LIMIT 10"
```

`Connected to eu1.cloud.thethings.network` im Log heißt, die Anmeldung hat geklappt. `TTN refused the connection: Not authorized` heißt, Schlüssel oder Anwendungsname stimmen nicht oder der Schlüssel ist abgelaufen.

## Prognose (Übergangsmodell)

Bis das trainierte Modell aus `code/` angeschlossen ist, läuft `predict` mit einem Persistenzmodell. Es nimmt den neuesten geprüften Wasserstand am Pegel Kirchentellinsfurt aus `core.observation` und schreibt ihn für die nächsten 3 Stunden in 15-Minuten-Schritten fort. Der Job läuft 2 Minuten nach jedem `ingest` (9, 24, 39 und 54 Minuten nach der vollen Stunde).

Das Unsicherheitsband zeigt für jede Vorlaufzeit die 5- und 95-Prozent-Quantile der echten Wasserstandsänderungen über so viele Stunden im letzten Jahr. Es ist eine empirische Spanne, keine kalibrierte Vorhersageunsicherheit.

Ist der neueste Messwert älter als 2 Stunden, schreibt der Job keine Prognose und meldet `failed`. Das Dashboard zeigt dann nach 45 Minuten den Hinweis auf veraltete Daten.

Das Modell steht in `ml.model` als `persistence`, Version 1, und ist aktiv. Persistenz ist zugleich der Vergleichsmaßstab für das trainierte Modell.

Damit das Dashboard die Datenbank liest statt Platzhalterdaten, muss in der `.env` auf dem Server `NECKAR_DATA_PROVIDER=database` stehen.

## Feedback

Im Dashboard können Nutzer über das Formular "Fehler melden" eine Kategorie, einen Kommentar und freiwillig eine E-Mail-Adresse schicken. Mitgespeichert wird, welche Vorhersage gerade zu sehen war. Alles landet in `ops.feedback`.

- **Spam-Schutz.** Ein unsichtbares Feld fängt einfache Bots ab. Pro Absender sind 5 Meldungen pro Stunde erlaubt, insgesamt 50. Die IP-Adresse wird nicht gespeichert, nur ein Prüfwert mit dem geheimen `NECKAR_FEEDBACK_SALT` aus der `.env`.
- **Weiterleitung.** Der Job `notify-feedback` läuft alle 15 Minuten und legt für jede neue Meldung ein GitHub Issue an, ohne E-Mail-Adresse. Ziel ist ein **privates** Repo nur für Feedback (`kessikessi/DS500_Neckpred-feedback`), denn das Formular verspricht, dass Meldungen nicht veröffentlicht werden. Dafür braucht die `.env` `NECKAR_GITHUB_REPO` und `NECKAR_GITHUB_TOKEN`. Ohne Token bleibt alles in der Datenbank und `ops.job_run` vermerkt, wie viele Meldungen warten.
- **Token anlegen.** Auf GitHub unter Settings, Developer settings, Personal access tokens, Fine-grained tokens ein Token nur für das Feedback-Repository mit der Berechtigung "Issues: Read and write" erzeugen. Wer das Repo beobachtet ("Watch"), bekommt jede neue Meldung per Mail.
- **Meldungen lesen.** `docker compose exec db psql -U neckar_admin -d neckar -c "SELECT created_at, category, comment, contact_email FROM ops.feedback ORDER BY created_at DESC"`

## Historische Daten laden (bootstrap)

Live-Daten gibt es erst ab dem ersten `ingest`. Die Vergangenheit kommt aus den CSV-Dateien des Teams (`data/intermediate` und `data/moe_raw` im Repo). `neckar bootstrap` erkennt LUBW-Exporte, DWD-Stundentabellen und Open-Meteo-Exporte am Kopf der Datei. Der Lauf ist wiederholbar und schreibt beim zweiten Mal nur geänderte Werte.

Auf dem eigenen Rechner im Repo-Ordner die Dateien auf den Server kopieren

```bash
ssh admin@<server> mkdir -p neckar/bootdata
scp -r data/intermediate data/moe_raw admin@<server>:neckar/bootdata/
```

Auf dem Server in `~/neckar`

```bash
docker compose run --rm -v ~/neckar/bootdata:/bootdata scheduler neckar bootstrap /bootdata --since 2000-01-01
```

Das dauert einige Minuten und lädt rund 4 Millionen Werte. Danach einmal die DWD-Stundenwerte der letzten Monate nachholen, denn die Dateien im Repo enden am 01.08.2026

```bash
docker compose run --rm scheduler neckar ingest --only dwd_recent
```

Zwischen dem Ende der LUBW-Exporte (24. bis 26.11.2026) und dem ersten Live-Lauf bleibt eine Lücke. Wer sie schließen will, lädt die Messwerte der sechs Pegel für die letzten Wochen erneut als CSV bei der LUBW herunter und führt `bootstrap` mit diesen Dateien noch einmal aus.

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
