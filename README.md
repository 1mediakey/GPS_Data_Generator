# GPS Data Generator – Pay-How-You-Drive

Azure Function (Python, Timer Trigger), die synthetische Fahrzeugdaten erzeugt und als CSV in einen Azure Blob Storage hochlädt. Die Daten sind die Rohdatenquelle für unser Semesterprojekt **Pay-How-You-Drive**: Aus den Fahrten wird später ein Fahrverhaltens-Score berechnet, der als Grundlage für einen Prämienfaktor dient.

## Architektur

```
Azure Function (dieser Generator)
        │  CSV-Dateien
        ▼
Blob Storage (Container "datalakecars", Ordner raw/)
        │
        ▼
Weiterverarbeitung (Fahrten, Scores)
        │
        ▼
Azure SQL Database ──► Power BI
```

Der Generator schreibt nur in den Raw-Bereich. Die Erkennung der Fahrten und die Score-Berechnung finden erst in der Weiterverarbeitung statt.

## Projektstruktur

```
GPS_Data_Generator/
├── VehicleDataGenerator/
│   ├── __init__.py        # Simulation + Upload (Einstiegspunkt main())
│   └── function.json      # Timer-Trigger (täglich 02:00 UTC)
├── .github/workflows/
│   └── main_gps-data-generator.yml   # Automatisches Deployment nach Azure
├── host.json              # Function-Einstellungen (Timeout 10 min)
└── requirements.txt       # Python-Abhängigkeiten
```

## Was der Generator macht

- Simuliert Fahrten auf **5 festen Rundstrecken** (Innenstadt, Landstraße, Zubringer, Wohngebiet, gemischt) in einem lokalen X-Y-Koordinatensystem in Metern. Jedes Segment hat ein eigenes Tempolimit.
- Jedes Fahrzeug bekommt eines von **3 Fahrerprofilen**: vorsichtig, normal oder aggressiv. Die Profile unterscheiden sich in Tempo, Beschleunigung, Bremsverhalten und Wahrscheinlichkeit für Vollbremsungen.
- Kurvengeschwindigkeit, GPS-Rauschen, Spurversatz und Messrauschen bei der Geschwindigkeit sorgen dafür, dass die Daten realistisch wirken.
- Es wird ein Messpunkt pro Sekunde und Fahrzeug erzeugt.
- **Reproduzierbar:** Mit gleichem Seed und gleicher Konfiguration entstehen identische Daten. Ein erneuter Lauf mit demselben Seed überschreibt die alten Dateien.

### Ausgabedateien

Alle Dateien landen im Container `datalakecars`:

| Datei | Pfad im Container | Inhalt |
|---|---|---|
| `points_raw.csv` | `raw/vehicle/points/run_<seed>/` | Rohdaten: `vehicle_id, ts, x_m, y_m, speed_kmh` |
| `points_truth.csv` | `raw/vehicle/points/run_<seed>/` | Rohdaten plus Fahrt-ID, Route und Segment (nur zur Kontrolle) |
| `trips.csv` | `raw/vehicle/points/run_<seed>/` | Kennzahlen je Fahrt: Profil, Dauer, Strecke, Ø- und Max-Tempo (nur zur Kontrolle) |
| `map.png` | `raw/vehicle/points/run_<seed>/` | Karte der Routen, eingefärbt nach Geschwindigkeit (nur erster Lauf) |
| `route_segments.csv` | `raw/vehicle/route_segments/` | Referenz: alle Segmente mit Koordinaten und `limit_kmh` |

> **Wichtig:** `points_raw.csv` enthält absichtlich keine Fahrt-ID und kein Tempolimit, denn beides soll die Weiterverarbeitung selbst ermitteln. `points_truth.csv` und `trips.csv` dienen nur dazu, die Ergebnisse zu überprüfen, und dürfen nicht in die Score-Berechnung einfließen.

---

## Schritt-für-Schritt-Anleitung

### Schritt 1: Voraussetzungen

Du brauchst:

- ein Azure-Abonnement (z. B. Azure for Students)
- [Python 3.11](https://www.python.org/downloads/)
- [Azure CLI](https://learn.microsoft.com/de-de/cli/azure/install-azure-cli)
- Git

### Schritt 2: Repository klonen

```bash
git clone https://github.com/1mediakey/GPS_Data_Generator.git
cd GPS_Data_Generator
```

### Schritt 3: Python-Umgebung einrichten

```bash
python -m venv .venv

# macOS / Linux
source .venv/bin/activate
# Windows (PowerShell)
.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### Schritt 4: Storage Account und Container anlegen

Wenn ihr schon einen Storage Account habt, kannst du diesen Schritt überspringen. Die Namen unten sind Beispiele:

```bash
az login

az group create --name rg-phyd --location westeurope

az storage account create \
  --name meinstorage123 \
  --resource-group rg-phyd \
  --location westeurope \
  --sku Standard_LRS \
  --hns true

az storage container create \
  --account-name meinstorage123 \
  --name datalakecars \
  --auth-mode login
```

`--hns true` aktiviert Data Lake Storage Gen2, also echte Ordnerstrukturen.

### Schritt 5: Zugriff auf den Storage einrichten

Der Generator meldet sich auf zwei mögliche Arten am Storage an:

**Variante A (empfohlen): Azure-Login**

Der Code verwendet `DefaultAzureCredential`. Lokal ist das dein `az login`, in Azure die Managed Identity der Function App. Dein Benutzer braucht dafür die Rolle **Storage Blob Data Contributor**:

```bash
az role assignment create \
  --assignee $(az ad signed-in-user show --query id -o tsv) \
  --role "Storage Blob Data Contributor" \
  --scope $(az storage account show -n meinstorage123 -g rg-phyd --query id -o tsv)
```

> Es kann ein paar Minuten dauern, bis die Rolle aktiv ist.

**Variante B: Connection String**

Den Connection String findest du im Azure-Portal unter Storage Account → *Zugriffsschlüssel*. Setz ihn als Umgebungsvariable `AZURE_STORAGE_CONNECTION_STRING`. Wenn die Variable gesetzt ist, verwendet der Code automatisch den Connection String.

> ⚠️ Den Connection String **niemals** in den Code oder ins Repository committen.

### Schritt 6: Generator lokal starten

Setz zuerst die wichtigsten Umgebungsvariablen. Für einen ersten Test reichen wenige Fahrzeuge:

```bash
# macOS / Linux
export STORAGE_ACCOUNT_NAME=meinstorage123
export CONTAINER_NAME=datalakecars
export NUM_VEHICLES=2

python VehicleDataGenerator/__init__.py
```

```powershell
# Windows (PowerShell)
$env:STORAGE_ACCOUNT_NAME="meinstorage123"
$env:CONTAINER_NAME="datalakecars"
$env:NUM_VEHICLES="2"

python VehicleDataGenerator/__init__.py
```

Im Terminal siehst du dann, wie viele Punkte und Fahrten simuliert wurden und welche Dateien hochgeladen werden.

### Schritt 7: Ergebnis prüfen

Öffne im Azure-Portal den Storage Account → *Container* → `datalakecars`. Unter `raw/vehicle/points/run_42/` sollten jetzt `points_raw.csv`, `points_truth.csv`, `trips.csv` und `map.png` liegen. Die `map.png` eignet sich gut für eine schnelle Sichtprüfung der Routen.

### Schritt 8: Function App in Azure anlegen

```bash
az functionapp create \
  --name GPS-Data-Generator \
  --resource-group rg-phyd \
  --storage-account meinstorage123 \
  --consumption-plan-location westeurope \
  --runtime python \
  --runtime-version 3.11 \
  --functions-version 4 \
  --os-type linux
```

Danach aktivierst du die Managed Identity und gibst ihr Schreibrechte auf den Storage:

```bash
PRINCIPAL_ID=$(az functionapp identity assign \
  --name GPS-Data-Generator --resource-group rg-phyd \
  --query principalId -o tsv)

az role assignment create \
  --assignee $PRINCIPAL_ID \
  --role "Storage Blob Data Contributor" \
  --scope $(az storage account show -n meinstorage123 -g rg-phyd --query id -o tsv)
```

### Schritt 9: App-Einstellungen eintragen

```bash
az functionapp config appsettings set \
  --name GPS-Data-Generator \
  --resource-group rg-phyd \
  --settings \
    STORAGE_ACCOUNT_NAME=meinstorage123 \
    CONTAINER_NAME=datalakecars \
    NUM_VEHICLES=5 \
    TRIPS_PER_DAY=3
```

Alternativ geht das im Portal unter Function App → *Einstellungen* → *Umgebungsvariablen*. Alle verfügbaren Variablen stehen weiter unten unter [Konfiguration](#konfiguration).

### Schritt 10: Deployment über GitHub Actions

Das Repository enthält bereits einen Workflow (`.github/workflows/main_gps-data-generator.yml`). Er baut das Projekt bei jedem Push auf `main` und deployt es automatisch in die Function App.

1. Öffne im Azure-Portal die Function App → **Bereitstellungscenter** (Deployment Center).
2. Wähle als Quelle **GitHub** und dann dein Repository und den Branch `main`.
3. Azure legt dabei die nötigen Secrets für den Login (Client-ID, Tenant-ID, Subscription-ID) automatisch im Repository an.
4. Wenn deine Function App nicht `GPS-Data-Generator` heißt, ändere im Workflow den Wert `app-name`.
5. Code auf `main` pushen und unter **Actions** im Repository verfolgen, ob Build und Deploy grün durchlaufen.

Manuell starten kannst du den Workflow über *Actions* → Workflow auswählen → **Run workflow**.

### Schritt 11: Zeitplan prüfen oder anpassen

Der Timer steht in `VehicleDataGenerator/function.json`:

```json
"schedule": "0 0 2 * * *"
```

Das Format ist NCRONTAB (`Sekunde Minute Stunde Tag Monat Wochentag`). Die Function läuft also **täglich um 02:00 UTC**. Zum Testen kannst du die Function im Portal unter Function App → *Funktionen* → `VehicleDataGenerator` → **Testen/Ausführen** auch manuell auslösen.

---

## Konfiguration

Alle Werte werden über Umgebungsvariablen gesetzt: lokal per `export` bzw. `$env:`, in Azure über die App-Einstellungen.

| Variable | Default | Bedeutung |
|---|---|---|
| `STORAGE_ACCOUNT_NAME` | `mhstorage1337` | Name des Storage Accounts |
| `CONTAINER_NAME` | `datalakecars` | Ziel-Container |
| `AZURE_STORAGE_CONNECTION_STRING` | leer | Optional, ersetzt den Login per Managed Identity bzw. `az login` |
| `FUNCTION_NAME` | `VehicleDataGenerator` | Name in den Log-Ausgaben |
| `SIM_SEED` | `42` | Start-Seed, bestimmt die Zufallsdaten |
| `NUM_VEHICLES` | `5` | Anzahl Fahrzeuge pro Lauf |
| `NUM_DAYS` | `1` | Simulierte Tage pro Lauf |
| `TRIPS_PER_DAY` | `3` | Fahrten pro Fahrzeug und Tag |
| `NUM_RUNS` | `1` | Anzahl Läufe pro Ausführung (Seeds `SIM_SEED`, `SIM_SEED+1`, …) |
| `TIME_BUDGET_S` | `420` | Zeitbudget in Sekunden. Danach wird kein neuer Lauf mehr gestartet, damit das Function-Timeout von 10 Minuten nicht gerissen wird |

**Datensatz vergrößern:** `NUM_VEHICLES`, `NUM_DAYS` oder `NUM_RUNS` erhöhen. Jeder Lauf bekommt einen eigenen Ordner `run_<seed>`, dadurch wachsen die Daten, ohne dass etwas überschrieben wird.

## Fehlerbehebung

| Problem | Lösung |
|---|---|
| `AuthorizationPermissionMismatch` beim Upload | Rolle *Storage Blob Data Contributor* fehlt oder ist noch nicht aktiv. Rolle prüfen und ein paar Minuten warten. |
| `DefaultAzureCredential failed to retrieve a token` (lokal) | `az login` ausführen oder `AZURE_STORAGE_CONNECTION_STRING` setzen. |
| `ContainerNotFound` | Container-Name in `CONTAINER_NAME` prüfen bzw. Container anlegen (Schritt 4). |
| Function bricht nach 10 Minuten ab | `NUM_VEHICLES` / `NUM_RUNS` reduzieren oder `TIME_BUDGET_S` kleiner setzen. |
| GitHub-Action scheitert beim Schritt *Login to Azure* | Secrets im Repository unter *Settings → Secrets and variables → Actions* prüfen bzw. das Bereitstellungscenter neu verbinden. |

## Sicherheit

- Keine Connection Strings, Keys oder `local.settings.json` committen. Am besten `local.settings.json` in die `.gitignore` aufnehmen.
- In Azure möglichst die Managed Identity statt eines Connection Strings verwenden.
