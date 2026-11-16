# GPS_Data_Generator
# Pay-How-You-Drive: Datengenerator

Azure Function (Python, Timer Trigger), die täglich synthetische Fahrzeugdaten erzeugt und als CSV in einen Azure Blob Storage lädt. Die Daten dienen als Rohdatenquelle für das Fahrverhalten-Scoring.

## Architektur

```
Azure Function (Generator) --CSV--> Blob Storage (Container "raw")
  --> Synapse Analytics (Transformation, Scores, Parquet)
  --> Azure SQL Database --> Power BI
```

Der Generator schreibt ausschließlich in den Raw-Bereich. Verarbeitung und Score-Berechnung passieren in Synapse.

## Funktionsweise

- Läuft täglich um 01:00 UTC und erzeugt die Daten des Vortages (1 Punkt pro Sekunde und Fahrzeug).
- 5 hartkodierte Routen auf einem X-Y-Koordinatensystem (Meter) mit Tempolimit je Segment.
- 3 Fahrerprofile (vorsichtig, normal, aggressiv), pro Fahrzeug fest zugewiesen.
- GPS-Rauschen, Spurversatz und abrupte Bremsungen sorgen für realistische Abweichungen.
- Reproduzierbar: gleiches Datum + gleiche Konfiguration ergibt identische Dateien.
- Erneuter Lauf für denselben Tag überschreibt die Blobs (keine Duplikate).

## Ausgabedateien

| Datei | Pfad im Container | Inhalt |
|---|---|---|
| `points_raw.csv` | `vehicle/points/date=YYYY-MM-DD/` | Rohpunkte: `vehicle_id, ts, x_m, y_m, speed_kmh` |
| `route_segments.csv` | `vehicle/reference/` | Segmente mit Koordinaten und `limit_kmh` |
| `points_truth.csv` | `vehicle/truth/date=YYYY-MM-DD/` | Rohpunkte plus Fahrt-ID, Route, Limit, Beschleunigung (nur zur Kontrolle) |
| `trips.csv` | `vehicle/truth/date=YYYY-MM-DD/` | Kennzahlen je Fahrt (nur zur Kontrolle) |

Die Rohdaten enthalten bewusst keine Fahrt-ID und kein Tempolimit. Beides ermittelt Synapse. Die `truth`-Dateien dürfen nicht in die Verarbeitung einfließen.

## Konfiguration

Alle Werte werden über Umgebungsvariablen (Function-App-Einstellungen bzw. `local.settings.json`) gesetzt:

| Variable | Default | Bedeutung |
|---|---|---|
| `STORAGE_CONNECTION_STRING` | Platzhalter | Connection String des Storage Accounts |
| `RAW_CONTAINER` | `raw` | Ziel-Container |
| `BLOB_PREFIX_POINTS` / `_REFERENCE` / `_TRUTH` | siehe Tabelle oben | Pfade im Container |
| `N_VEHICLES` | 50 | Anzahl Fahrzeuge |
| `TRIPS_PER_DAY` | 3 | Fahrten pro Fahrzeug und Tag |
| `DT_SECONDS` | 1.0 | Messtakt in Sekunden |
| `FLEET_SEED` | 42 | Seed für Profile und Zufallsdaten |
| `DAY_OFFSET` | 1 | 1 = Daten für den gestrigen UTC-Tag |
| `BACKFILL_DAYS` | 0 | Zusätzlich N frühere Tage nachgenerieren |
| `WRITE_TRUTH` | true | `truth`-Dateien mit erzeugen |
| `DRY_RUN` | false | Kein Upload, Ausgabe lokal nach `./output/` |

Keine Secrets ins Repository committen (`local.settings.json` in die `.gitignore`).

## Lokal testen

```bash
pip install -r requirements.txt
DRY_RUN=true python __init__.py
```

## Deployment

1. Function App (Python) in Azure anlegen.
2. Konfigurationsvariablen in den Function-App-Einstellungen eintragen.
3. Code deployen (`__init__.py`, `function.json`, `requirements.txt`).
4. Nach dem ersten Lauf prüfen, ob die Dateien im Container `raw` liegen.
