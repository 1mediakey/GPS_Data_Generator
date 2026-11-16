"""
Azure Function (Timer Trigger): Synthetic Vehicle Data Generator
=================================================================
Erzeugt synthetische Fahrzeugdaten (CSV) und schreibt sie in einen
Azure Blob Storage (ADLS Gen2) in den Raw/Bronze Layer.

Architektur:
    [Diese Function] --> raw/vehicle/points/run_<seed>/points_raw.csv
                              |
                              v
                   Synapse Spark Pipeline (später)
                              |
                              v
                   Azure SQL DB --> Power BI

Voraussetzungen in Azure:
  - Managed Identity der Function App besitzt Rolle
    "Storage Blob Data Contributor" auf dem Ziel-Container.
  - App Settings (Platzhalter eintragen):
        STORAGE_ACCOUNT_NAME
        CONTAINER_NAME
        FUNCTION_NAME
        SIM_SEED, NUM_VEHICLES, NUM_DAYS, TRIPS_PER_DAY (optional)
  - Fallback (optional): AZURE_STORAGE_CONNECTION_STRING
"""

import os

# Wichtig: matplotlib braucht ein beschreibbares Konfig-Verzeichnis
os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl")

import gc
import io
import math
import shutil
import time
import logging
import random
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Tuple

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import azure.functions as func
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient


# ===========================================================================
# PLACEHOLDER / KONFIGURATION
# ===========================================================================
STORAGE_ACCOUNT_NAME = os.environ.get("STORAGE_ACCOUNT_NAME", "mhstorage1337")
CONTAINER_NAME       = os.environ.get("CONTAINER_NAME",       "datalakecars")
FUNCTION_NAME        = os.environ.get("FUNCTION_NAME",        "VehicleDataGenerator")

# Optionaler Fallback, falls keine Managed Identity verfügbar ist:
CONNECTION_STRING    = os.environ.get("AZURE_STORAGE_CONNECTION_STRING", "")

# Simulationsparameter (können in main() überschrieben werden)
DEFAULT_SEED          = int(os.environ.get("SIM_SEED", "42"))
DEFAULT_NUM_VEHICLES  = int(os.environ.get("NUM_VEHICLES", "5"))
DEFAULT_NUM_DAYS      = int(os.environ.get("NUM_DAYS", "1"))
DEFAULT_TRIPS_PER_DAY = int(os.environ.get("TRIPS_PER_DAY", "3"))
# Anzahl Läufe pro Ausführung (Seeds SIM_SEED, SIM_SEED+1, ...) und Zeitbudget
DEFAULT_NUM_RUNS     = int(os.environ.get("NUM_RUNS", "1"))
TIME_BUDGET_S        = int(os.environ.get("TIME_BUDGET_S", "420"))


# ===========================================================================
# DOMÄNENMODELLE
# ===========================================================================
@dataclass
class Route:
    """Geschlossene Rundstrecke als Polyline (lokales X-Y in Metern)."""
    route_id: str
    name: str
    waypoints: List[Tuple[float, float]]
    limits: List[float]  # km/h pro Segment (Segment i: wp[i] -> wp[i+1])

    def __post_init__(self):
        n = len(self.waypoints)
        assert len(self.limits) == n, "limits müssen zu waypoints passen"

        self.lengths: List[float] = []
        self.headings: List[float] = []
        for i in range(n):
            x0, y0 = self.waypoints[i]
            x1, y1 = self.waypoints[(i + 1) % n]
            self.lengths.append(math.hypot(x1 - x0, y1 - y0))
            self.headings.append(math.atan2(y1 - y0, x1 - x0))

        self.turn_angles: List[float] = []
        for i in range(n):
            h_prev = self.headings[(i - 1) % n]
            h_curr = self.headings[i]
            d = h_curr - h_prev
            while d > math.pi:
                d -= 2 * math.pi
            while d < -math.pi:
                d += 2 * math.pi
            self.turn_angles.append(abs(d))

        self.total_length = sum(self.lengths)


@dataclass
class DriverProfile:
    """Fahrerprofil nach Spezifikation."""
    name: str
    speed_factor: float       # Multiplikator auf Tempolimit
    a_max: float              # max. Beschleunigung [m/s²]
    brake_comfort: float      # Komfortbremsung [m/s²]
    brake_max: float          # max. Bremsung [m/s²]
    p_emergency: float        # P(mind. eine Vollbremsung pro Fahrt)


# ===========================================================================
# ROUTEN & PROFILE
# ===========================================================================
def build_routes() -> List[Route]:
    """5 hartkodierte Rundstrecken mit den geforderten Charakteristika."""
    return [
        Route(
            route_id="R1", name="Innenstadt",
            waypoints=[(0, 0), (400, 0), (400, 300), (700, 300),
                       (700, 500), (300, 500), (300, 200), (0, 200)],
            limits=[50, 50, 40, 40, 30, 30, 40, 40],
        ),
        Route(
            route_id="R2", name="Landstrasse",
            waypoints=[(0, 0), (500, 100), (1000, 50), (1500, 300),
                       (2000, 200), (2500, 400), (3000, 300)],
            limits=[100, 100, 80, 80, 100, 100, 90],
        ),
        Route(
            route_id="R3", name="Zubringer",
            waypoints=[(0, 0), (800, 0), (1600, 100), (2400, 100),
                       (3200, 200), (4000, 200), (4800, 400)],
            limits=[120, 120, 100, 120, 100, 100, 80],
        ),
        Route(
            route_id="R4", name="Wohngebiet",
            waypoints=[(0, 0), (150, 0), (150, 120), (350, 120),
                       (350, 0), (500, 0), (500, 200), (300, 200),
                       (300, 300), (100, 300), (100, 150), (0, 150)],
            limits=[30] * 12,
        ),
        Route(
            route_id="R5", name="Gemischt",
            waypoints=[(0, 0), (300, 0), (300, 400), (800, 400),
                       (800, 200), (1200, 200), (1200, 600), (500, 600)],
            limits=[50, 50, 80, 60, 60, 100, 80, 60],
        ),
    ]


def build_profiles() -> List[DriverProfile]:
    return [
        DriverProfile("vorsichtig", speed_factor=0.90, a_max=1.5,
                      brake_comfort=1.5, brake_max=6.0, p_emergency=0.00),
        DriverProfile("normal",     speed_factor=1.00, a_max=2.5,
                      brake_comfort=2.5, brake_max=8.0, p_emergency=0.05),
        DriverProfile("aggressiv",  speed_factor=1.15, a_max=4.0,
                      brake_comfort=3.5, brake_max=9.0, p_emergency=0.30),
    ]


# ===========================================================================
# FAHRPHYSIK
# ===========================================================================
def curve_speed_cap(turn_angle_rad: float) -> float:
    """Max. Kurvengeschwindigkeit (m/s) in Abhängigkeit vom Knickwinkel."""
    deg = math.degrees(turn_angle_rad)
    if deg < 60:
        return float("inf")
    if deg < 90:
        return 45 / 3.6
    if deg < 120:
        return 30 / 3.6
    return 15 / 3.6


def simulate_trip(route: Route,
                  profile: DriverProfile,
                  rng: random.Random,
                  start_ts: datetime,
                  vehicle_id: str,
                  trip_id: str) -> List[dict]:
    """
    Simuliert eine Fahrt entlang `route` mit 1 Hz Abtastung.
    Liefert pro Sekunde einen Punkt (Wahrheit + GPS-Rauschen).
    """
    n = len(route.waypoints)
    cum = [0.0]
    for L in route.lengths:
        cum.append(cum[-1] + L)
    total_len = route.total_length

    # Spurversatz (konstant pro Fahrt)
    lane_offset = rng.uniform(-1.0, 1.0)

    # Ereignis Vollbremsung?
    has_emergency = rng.random() < profile.p_emergency
    emergency_time = rng.uniform(20.0, 180.0) if has_emergency else None
    emergency_triggered = False
    emergency_remaining = 0.0

    s = 0.0
    t = 0.0
    dt = 1.0
    v = 0.0

    points: List[dict] = []
    max_iter = 100_000
    it = 0

    while s < total_len - 0.5 and it < max_iter:
        it += 1

        # Aktuelles Segment finden
        i = 0
        while i < n and cum[i + 1] <= s:
            i += 1
        if i >= n:
            break
        seg_len = route.lengths[i]
        frac = (s - cum[i]) / seg_len if seg_len > 0 else 0.0

        # Position auf Centerline
        x0, y0 = route.waypoints[i]
        x1, y1 = route.waypoints[(i + 1) % n]
        cx = x0 + frac * (x1 - x0)
        cy = y0 + frac * (y1 - y0)

        # Spurversatz senkrecht zur Fahrtrichtung
        hdg = route.headings[i]
        ox = -math.sin(hdg) * lane_offset
        oy = math.cos(hdg) * lane_offset

        # ----- Zielgeschwindigkeit bestimmen -----
        limit_ms = route.limits[i] / 3.6
        v_target = limit_ms * profile.speed_factor

        # Vorausschau: Bremskurve vor Kurven und Limit-Wechseln
        for j in range(i + 1, n + 1):
            vj = j % n
            d = cum[j] - s
            if d < 0:
                continue

            # Constraint am Knoten j: min(Limit des Folgesegments, Kurven-Cap)
            cap = (route.limits[vj] / 3.6) * profile.speed_factor
            ta = route.turn_angles[vj]
            if ta > math.radians(60):
                cap = min(cap, curve_speed_cap(ta) * profile.speed_factor)

            # Physik: v² <= cap² + 2·a·d
            allowed = math.sqrt(cap * cap + 2 * profile.brake_comfort * max(d, 0.0))
            if allowed < v_target:
                v_target = allowed

        # ----- Beschleunigung / Verzögerung -----
        if emergency_remaining > 0:
            a = -profile.brake_max
            emergency_remaining -= dt
        else:
            # Triggern?
            if (has_emergency and not emergency_triggered
                    and emergency_time is not None and t >= emergency_time):
                emergency_triggered = True
                emergency_remaining = 2.0
                a = -profile.brake_max
            elif v < v_target - 0.1:
                a = min(profile.a_max, (v_target - v) / dt)
            elif v > v_target + 0.1:
                a = max(-profile.brake_comfort, (v_target - v) / dt)
            else:
                a = 0.0

        v_new = max(0.0, v + a * dt)
        v_new = min(v_new, limit_ms * profile.speed_factor * 1.5)

        s += v_new * dt

        # ----- Punkt erzeugen (mit Messrauschen) -----
        speed_noise = rng.gauss(0.0, 1.0) / 3.6      # ~1 km/h σ
        gps_x = rng.gauss(0.0, 2.0)                  # 2 m σ pro Achse
        gps_y = rng.gauss(0.0, 2.0)

        points.append({
            "vehicle_id": vehicle_id,
            "trip_id": trip_id,
            "route_id": route.route_id,
            "segment_id": i,
            "ts": start_ts + timedelta(seconds=t),
            "x_m": cx + ox + gps_x,
            "y_m": cy + oy + gps_y,
            "speed_kmh": max(0.0, v_new + speed_noise) * 3.6,
        })

        v = v_new
        t += dt

    return points


# ===========================================================================
# GESAMTSIMULATION
# ===========================================================================
def run_simulation(seed: int,
                   num_vehicles: int,
                   num_days: int,
                   trips_per_day: int) -> Tuple[List[dict], List[dict], List[Route]]:
    """Deterministisch bei gleichem Seed."""
    rng = random.Random(seed)
    routes = build_routes()
    profiles = build_profiles()

    base_date = datetime(2024, 1, 1, 8, 0, 0, tzinfo=timezone.utc)

    all_points: List[dict] = []
    all_trips: List[dict] = []
    trip_counter = 0

    for v in range(num_vehicles):
        vehicle_id = f"S{seed}-V{(v + 1):03d}"
        for d in range(num_days):
            for _ in range(trips_per_day):
                trip_counter += 1
                trip_id = f"S{seed}-T{trip_counter:06d}"
                route = routes[rng.randint(0, len(routes) - 1)]
                profile = profiles[rng.randint(0, len(profiles) - 1)]
                start_ts = base_date + timedelta(
                    days=d,
                    hours=rng.randint(0, 20),
                    minutes=rng.randint(0, 59),
                )

                pts = simulate_trip(route, profile, rng, start_ts, vehicle_id, trip_id)
                if not pts:
                    continue
                all_points.extend(pts)

                speeds = [p["speed_kmh"] for p in pts]
                dist_m = 0.0
                for k in range(1, len(pts)):
                    dx = pts[k]["x_m"] - pts[k - 1]["x_m"]
                    dy = pts[k]["y_m"] - pts[k - 1]["y_m"]
                    dist_m += math.hypot(dx, dy)
                duration_s = (pts[-1]["ts"] - pts[0]["ts"]).total_seconds()

                all_trips.append({
                    "trip_id": trip_id,
                    "vehicle_id": vehicle_id,
                    "route_id": route.route_id,
                    "driver_profile": profile.name,
                    "start_ts": pts[0]["ts"],
                    "end_ts": pts[-1]["ts"],
                    "duration_s": duration_s,
                    "distance_m": round(dist_m, 2),
                    "avg_speed_kmh": round(float(np.mean(speeds)), 2),
                    "max_speed_kmh": round(float(np.max(speeds)), 2),
                    "n_points": len(pts),
                })

    return all_points, all_trips, routes


# ===========================================================================
# VISUALISIERUNG
# ===========================================================================
def generate_map(routes: List[Route], points_df: pd.DataFrame, output_path: str) -> None:
    fig, ax = plt.subplots(figsize=(12, 10))
    for route in routes:
        xs = [wp[0] for wp in route.waypoints] + [route.waypoints[0][0]]
        ys = [wp[1] for wp in route.waypoints] + [route.waypoints[0][1]]
        ax.plot(xs, ys, "--", lw=1, color="gray", alpha=0.6,
                label=f"{route.route_id} {route.name}")
    if len(points_df) > 100_000:
        points_df = points_df.sample(100_000, random_state=0)
    if not points_df.empty:
        sc = ax.scatter(points_df["x_m"], points_df["y_m"],
                        c=points_df["speed_kmh"], cmap="viridis",
                        s=2, alpha=0.5)
        plt.colorbar(sc, ax=ax, label="Geschwindigkeit (km/h)")
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("x (m)")
    ax.set_ylabel("y (m)")
    ax.set_title("Simulierte Fahrzeugpunkte (Referenzrouten gestrichelt)")
    ax.legend(loc="best", fontsize=8)
    plt.tight_layout()
    plt.savefig(output_path, dpi=120)
    plt.close(fig)


# ===========================================================================
# UPLOAD NACH AZURE BLOB STORAGE
# ===========================================================================
def upload_to_azure(local_path: str, blob_path: str) -> None:
    """
    Lädt eine lokale Datei in den Blob Storage.
    Bevorzugt DefaultAzureCredential (Managed Identity).
    Fällt auf Connection String zurück, wenn gesetzt.
    """
    if CONNECTION_STRING:
        client = BlobServiceClient.from_connection_string(CONNECTION_STRING)
    else:
        credential = DefaultAzureCredential()
        url = f"https://{STORAGE_ACCOUNT_NAME}.blob.core.windows.net"
        client = BlobServiceClient(account_url=url, credential=credential)

    blob = client.get_blob_client(container=CONTAINER_NAME, blob=blob_path)
    with open(local_path, "rb") as f:
        blob.upload_blob(f, overwrite=True)
    logging.info(f"Uploaded {local_path} -> {CONTAINER_NAME}/{blob_path}")


# ===========================================================================
# EINEN LAUF ERZEUGEN UND HOCHLADEN
# ===========================================================================
TS_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _fmt_ts(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, utc=True).dt.strftime(TS_FMT)


def generate_run(seed: int, num_vehicles: int, num_days: int,
                 trips_per_day: int, with_map: bool,
                 upload_reference: bool) -> int:
    """Simuliert einen Lauf (ein Seed) und lädt die Dateien nach Azure hoch."""
    points, trips, routes = run_simulation(seed, num_vehicles, num_days, trips_per_day)
    n_points, n_trips = len(points), len(trips)
    logging.info(f"Seed {seed}: {n_points} Punkte, {n_trips} Fahrten simuliert")

    tmpdir = tempfile.mkdtemp(prefix="vehsim_")
    try:
        # Wahrheitsdatei: alle Spalten; Rohdatei: nur 5 Spalten, OHNE trip_id/Limits
        full_df = pd.DataFrame(points)
        del points
        full_df["ts"] = _fmt_ts(full_df["ts"])
        raw_df = full_df[["vehicle_id", "ts", "x_m", "y_m", "speed_kmh"]].copy()
        raw_df["x_m"] = raw_df["x_m"].round(3)
        raw_df["y_m"] = raw_df["y_m"].round(3)
        raw_df["speed_kmh"] = raw_df["speed_kmh"].round(2)

        points_raw_path = os.path.join(tmpdir, "points_raw.csv")
        points_truth_path = os.path.join(tmpdir, "points_truth.csv")
        raw_df.to_csv(points_raw_path, index=False)
        full_df.to_csv(points_truth_path, index=False)

        trips_df = pd.DataFrame(trips)
        if not trips_df.empty:
            trips_df["start_ts"] = _fmt_ts(trips_df["start_ts"])
            trips_df["end_ts"] = _fmt_ts(trips_df["end_ts"])
        trips_path = os.path.join(tmpdir, "trips.csv")
        trips_df.to_csv(trips_path, index=False)

        map_path = os.path.join(tmpdir, "map.png")
        if with_map:
            try:
                generate_map(routes, raw_df, map_path)
            except Exception as e:  # pragma: no cover
                logging.warning(f"Map generation failed: {e}")
        del full_df, raw_df

        run_prefix = f"raw/vehicle/points/run_{seed}"
        uploads = [
            (points_raw_path,   f"{run_prefix}/points_raw.csv"),
            (points_truth_path, f"{run_prefix}/points_truth.csv"),
            (trips_path,        f"{run_prefix}/trips.csv"),
        ]
        if with_map and os.path.exists(map_path):
            uploads.append((map_path, f"{run_prefix}/map.png"))

        if upload_reference:
            seg_rows = []
            for r in routes:
                n = len(r.waypoints)
                for i, limit in enumerate(r.limits):
                    x0, y0 = r.waypoints[i]
                    x1, y1 = r.waypoints[(i + 1) % n]
                    seg_rows.append({
                        "route_id": r.route_id, "segment_id": i,
                        "x_start": x0, "y_start": y0,
                        "x_end": x1, "y_end": y1, "limit_kmh": limit,
                    })
            seg_path = os.path.join(tmpdir, "route_segments.csv")
            pd.DataFrame(seg_rows).to_csv(seg_path, index=False)
            uploads.append((seg_path, "raw/vehicle/route_segments/route_segments.csv"))

        failed = []
        for local, remote in uploads:
            try:
                upload_to_azure(local, remote)
            except Exception as e:
                logging.error(f"Upload failed {local} -> {remote}: {e}")
                failed.append(remote)
        if failed:
            raise RuntimeError(f"Upload fehlgeschlagen fuer: {failed}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return n_points


# ===========================================================================
# FUNCTION ENTRY POINT
# ===========================================================================
def main(myTimer: func.TimerRequest) -> None:
    started = time.time()
    logging.info(
        f"[{FUNCTION_NAME}] Start {datetime.now(timezone.utc).isoformat()} | "
        f"Seeds {DEFAULT_SEED}..{DEFAULT_SEED + DEFAULT_NUM_RUNS - 1}, "
        f"{DEFAULT_NUM_VEHICLES} Fahrzeuge x {DEFAULT_NUM_DAYS} Tage x "
        f"{DEFAULT_TRIPS_PER_DAY} Fahrten pro Lauf"
    )
    total_points, done = 0, []
    run_secs = 0.0
    for k in range(DEFAULT_NUM_RUNS):
        # Zeitbudget: keinen neuen Lauf starten, wenn er das Timeout reissen koennte
        if k > 0 and (time.time() - started) + run_secs > TIME_BUDGET_S:
            logging.warning(
                f"Zeitbudget erreicht, stoppe nach {len(done)} Laeufen. "
                f"Naechster Seed waere {DEFAULT_SEED + k}.")
            break
        seed = DEFAULT_SEED + k
        t_run = time.time()
        total_points += generate_run(
            seed, DEFAULT_NUM_VEHICLES, DEFAULT_NUM_DAYS, DEFAULT_TRIPS_PER_DAY,
            with_map=(k == 0), upload_reference=(k == 0))
        run_secs = max(run_secs, time.time() - t_run)
        done.append(seed)
        gc.collect()
    logging.info(
        f"[{FUNCTION_NAME}] Fertig: Seeds {done}, {total_points} Punkte gesamt, "
        f"{time.time() - started:.0f}s")


if __name__ == "__main__":
    # Lokaler Start im Codespace: python VehicleDataGenerator/__init__.py
    logging.basicConfig(level=logging.INFO)
    main(None)  # type: ignore[arg-type]
