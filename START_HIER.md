# Neckar – eigenständiges Projektpaket

**Alle für den offiziellen 72-h-Vergleich benötigten Projektdaten und Skripte sind enthalten.** Keine Datei von Laurens nachfordern, keine externen Datenpfade setzen, keine API abrufen. Entpacke den gesamten ZIP-Ordner auf eine lokale Festplatte. Python 3.12 (64 Bit) muss installiert sein. Für die einmalige Installation der Python-Bibliotheken ist Internet nötig. Python und seine Bibliotheken werden nicht als Windows-Binärdateien mitgeliefert. Mindestens 32 GB RAM empfohlen, mehrere GB freier Speicher. Die vollständige Hyperparametersuche ist rechenintensiv.

## Start unter Windows

- `START.bat` doppelklicken: installiert bei Bedarf die Python-Umgebung, prüft die Originaldaten, erzeugt den erweiterten Datensatz und startet die offizielle CV. Die finale Testevaluation erfolgt **nicht automatisch**.
- Nach Abschluss `out/official_bimodal_v8/leaderboard.csv` und `winner.json` prüfen. Erst dann `03_Final_Kalibrieren_Test.bat` starten und die Abfrage bestätigen.

Alternativ einzeln starten:

1. `00_Installation.bat` – virtuelle Umgebung `.venv`, Python-Pakete, synthetische Funktionstests.
2. `05_Daten_pruefen.bat` – exakte Aufteilung, 64 Laurens-Features.
3. `01_Daten_vorbereiten.bat` – erstellt `data/final/neckar_unified_moe_72h.parquet` aus der mitgelieferten Originaldatei und den Zusatzdaten.
4. `02_Training_CV.bat` – trainiert sämtliche Modelle, Hyperparameter-Tuning, gemeinsame CV und Auswahl des Gewinners.
5. `03_Final_Kalibrieren_Test.bat` – Gewinner erneut trainieren, 95%-Conformal-Intervalle kalibrieren, einmalig Testevaluation mit Persistence-Benchmark.

Die Startdateien nutzen relative Pfade zum Projektordner. Wenn die Installation fehlgeschlagen ist, `00_Installation.bat` erneut ausführen. Wenn ein CV-Lauf unterbrochen wurde, nicht mit alten Resultaten vermischen: mit `--run-name neuer_name` einen neuen Durchlauf starten. Die finale Evaluation benötigt denselben Namen und unveränderte Daten. Bei einer fehlgeschlagenen finalen Evaluation den Marker `final_started.json` nicht automatisch löschen; Ursache prüfen, bevor eine Wiederholung erwogen wird.

## Terminal (Windows PowerShell, VS Code oder Positron)

Im entpackten Projektordner:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-moe.txt
.\.venv\Scripts\python.exe run_project.py smoke
.\.venv\Scripts\python.exe run_project.py check
.\.venv\Scripts\python.exe run_project.py prepare
.\.venv\Scripts\python.exe run_project.py cv --jobs 4
# Nur nach Festlegung des Gewinners:
.\.venv\Scripts\python.exe run_project.py final
```

Für einen neuen CV-Durchlauf `--run-name neuer_name` bei `cv` und `final` verwenden. Bei kompatiblem CUDA-PyTorch optional `--device cuda` für das LSTM. Unter macOS/Linux virtuelle Umgebung und `python run_project.py ...` analog verwenden.

## Daten und Aufteilung

Laurens' Originaldatei `data/final/pegel_weather_6_hourly_lags12_days_weather_lags_forecast_72h.parquet` stammt unverändert aus dem neuen Upload `data.zip`. Sie enthält auch Daten vor 2000; die Pipeline beschränkt sich auf den vereinbarten Zeitraum. Die 72 Zielpegel und Laurens' 64 Prädiktoren werden nicht verändert. Aktuelle Pegelrohdaten für Kirchentellinsfurt und Horb stammen ebenfalls aus `data.zip`. Für die zusätzlichen MoE-Features werden die mitgelieferten Abfluss-, Oberndorf-, Rottweil- und historischen Wetterdaten genutzt. Die DWD-Stationsdaten 2000–2026 stimmen für Niederschlag und Temperatur mit dem neu gelieferten DWD-Auszug überein; beide enden am 01.08.2026. Fehlende Zusatzmerkmale werden nicht mit zukünftigen Beobachtungen aufgefüllt. MoE arbeitet ohne zukünftigen Regen.

| Teil | Von | Bis | Anzahl |
|---|---|---|---:|
| Training/CV | 01.01.2000 00:00 | 19.10.2018 19:00 | 164804 |
| Kalibrierung | 22.10.2018 20:00 | 30.06.2021 15:00 | 23564 |
| Test | 03.07.2021 16:00 | 21.11.2026 11:00 | 47128 |

Prognosestarts in MEZ; jeweils 72 Zeilen Abstand. Die Pipeline prüft die exakten Grenzen und bricht bei Abweichungen ab. CV: 3 chronologische Folds, Seed 42. Bimodale Gewichtung: Spitzen bei 120 und 200 cm (Gewicht 5), gemeinsame Auswahlmetrik Weighted MSE. Randomized Search: Ridge 20, XGBoost 25, LSTM 10, MoE 25; Superlearner mit optimierten Basismodellen. Persistence und Linear Regression ebenfalls enthalten. Alle Trainingsstarts verfügbar; MoE zieht geschichtet Teilmengen der Horizonte für das Expertentraining. Die 95%-Intervalle gelten pro Horizont, nicht simultan für die gesamte Kurve.

## Ausgaben

`out/official_bimodal_v8/leaderboard.csv`, `cv_horizons.csv`, `cv_selected_horizons.csv`, `splits.csv`, `winner.json`, Suchergebnisse unter `comparison/`. Nach finaler Evaluation unter `final/`: Testmetriken, Conformal-Radien, Modellartefakt und Prognosen. Niedrig 90–130 cm, normal >130–200 cm, hoch >200 cm, gesamt alle.

## Dateien

- `code/`: integrierte Trainingspipeline, Modell und Feature Engineering.
- `original_laurens/`: ursprüngliche Modell- und Konstruktionsnotebooks und Python-Module zur Referenz. Nicht als neue Pipeline ausführen.
- `data/moe_raw/`: Zusatzdaten und Provenienz.
- `data/intermediate/`: aktuelle Pegelrohdaten und DWD-Datei aus dem neuen Upload.
- `data/final/`: unveränderte Original-Parquet; abgeleitete Parquet wird automatisch erzeugt.
- `tests/`: synthetische Funktionstests.

## Verifizierung und Grenzen

Die Original-Parquet-Datei wurde direkt aus `data.zip` extrahiert; ihr Footer enthält 516152 Zeilen insgesamt, die erforderlichen Ziel-/Zeitspalten sowie exakt 64 Laurens-Prädiktoren. Die 235640 gültigen Prognosestarts ab 2000 und die vereinbarten Set-Grenzen wurden unabhängig aus dem aktualisierten Pegel-CSV anhand der Original-Konstruktionslogik bestätigt. Die drei synthetischen Funktionstests sind bestanden. Die eigentliche Parquet-Verarbeitung mit PyArrow, Windows-Installation und das vollständige Training/Kalibrierung/Test wurden hier nicht ausgeführt (PyArrow fehlt in der Erstellungsumgebung). Deshalb erfolgt die abschließende Parquet-Prüfung automatisch auf deinem Rechner. Keine Testmetriken wurden neu berechnet. Wie in Laurens' Code werden dieselben CV-Folds für Tuning und CV-Bewertung verwendet, die CV kann daher optimistisch sein. Teile des vorgesehenen Tests wurden bei früherer Modellentwicklung betrachtet. Der integrierte MoE ist eine Anpassung von V8, kein bitgenauer Refit alter Prognosen. Für einen reinen Architekturvergleich wäre zusätzlich ein Vergleich mit identischen Eingangsvariablen erforderlich.
