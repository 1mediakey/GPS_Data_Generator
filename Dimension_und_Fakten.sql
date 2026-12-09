CREATE TABLE dbo.dim_route (
    route_id       VARCHAR(10)   NOT NULL,
    n_segments     INT           NOT NULL,
    length_m       DECIMAL(10,1) NOT NULL,
    min_limit_kmh  INT           NOT NULL,
    max_limit_kmh  INT           NOT NULL,
    CONSTRAINT PK_dim_route PRIMARY KEY (route_id)
);

CREATE TABLE dbo.dim_route_segment (
    route_id    VARCHAR(10)   NOT NULL,
    segment_id  INT           NOT NULL,
    x_start     DECIMAL(9,1)  NOT NULL,
    y_start     DECIMAL(9,1)  NOT NULL,
    x_end       DECIMAL(9,1)  NOT NULL,
    y_end       DECIMAL(9,1)  NOT NULL,
    limit_kmh   INT           NOT NULL,
    length_m    DECIMAL(10,1) NOT NULL,
    CONSTRAINT PK_dim_route_segment PRIMARY KEY (route_id, segment_id),
    CONSTRAINT FK_dim_route_segment_route FOREIGN KEY (route_id) REFERENCES dbo.dim_route (route_id)
);

/* ---------- Fakten: eine Zeile pro Fahrt ------------------------------ */

CREATE TABLE dbo.fact_trip (
    trip_id               VARCHAR(40)   NOT NULL,   -- Fahrzeug + Startzeit, z. B. V001_20240101T161500
    vehicle_id            VARCHAR(20)   NOT NULL,
    route_id              VARCHAR(10)   NULL,       -- NULL, wenn die Route nicht sicher erkannt wurde
    route_match_pct       DECIMAL(5,2)  NOT NULL,   -- Anteil der Punkte im Korridor um die Route
    start_ts_utc          DATETIME2(0)  NOT NULL,
    end_ts_utc            DATETIME2(0)  NOT NULL,
    score_date            DATE          NOT NULL,   -- UTC-Datum des Fahrtbeginns
    duration_s            INT           NOT NULL,
    distance_m            DECIMAL(10,1) NOT NULL,
    avg_speed_kmh         DECIMAL(6,2)  NOT NULL,
    max_speed_kmh         DECIMAL(6,2)  NOT NULL,
    n_points              INT           NOT NULL,
    share_over_limit_pct  DECIMAL(5,2)  NULL,       -- Zeitanteil über dem Limit
    share_speeding_pct    DECIMAL(5,2)  NULL,       -- Zeitanteil über Limit + Toleranz
    max_excess_kmh        DECIMAL(6,2)  NULL,       -- größte Überschreitung des Limits
    n_speeding_events     INT           NOT NULL,
    n_hard_brake          INT           NOT NULL,
    n_harsh_accel         INT           NOT NULL,
    penalty_speed         DECIMAL(5,2)  NULL,       -- Punktabzüge (Aufschlüsselung des Scores)
    penalty_brake         DECIMAL(5,2)  NULL,
    penalty_accel         DECIMAL(5,2)  NULL,
    trip_score            DECIMAL(4,1)  NULL,       -- 100 = perfekt, NULL = nicht bewertbar (Route unbekannt)
    processed_at_utc      DATETIME2(0)  NOT NULL,
    CONSTRAINT PK_fact_trip PRIMARY KEY (trip_id),
    CONSTRAINT FK_fact_trip_route FOREIGN KEY (route_id) REFERENCES dbo.dim_route (route_id),
    CONSTRAINT CK_fact_trip_score CHECK (trip_score BETWEEN 0 AND 100)
);
CREATE INDEX IX_fact_trip_vehicle_date ON dbo.fact_trip (vehicle_id, score_date);

/* ---------- Fakten: eine Zeile pro Ereignis --------------------------- */

CREATE TABLE dbo.fact_event (
    trip_id       VARCHAR(40)   NOT NULL,
    event_no      SMALLINT      NOT NULL,           -- Reihenfolge innerhalb der Fahrt
    event_type    VARCHAR(12)   NOT NULL,           -- SPEEDING | HARD_BRAKE | HARSH_ACCEL
    ts_start_utc  DATETIME2(0)  NOT NULL,
    duration_s    INT           NOT NULL,
    x_m           DECIMAL(9,2)  NOT NULL,           -- Ort des Beginns (lokale Meter-Koordinaten)
    y_m           DECIMAL(9,2)  NOT NULL,
    route_id      VARCHAR(10)   NULL,
    segment_id    INT           NULL,
    speed_kmh     DECIMAL(6,2)  NOT NULL,
    limit_kmh     DECIMAL(5,1)  NULL,
    peak_value    DECIMAL(6,2)  NOT NULL,           -- SPEEDING: max. km/h über Limit; Bremsen/Beschleunigen: m/s²
    CONSTRAINT PK_fact_event PRIMARY KEY (trip_id, event_no),
    CONSTRAINT FK_fact_event_trip FOREIGN KEY (trip_id) REFERENCES dbo.fact_trip (trip_id),
    CONSTRAINT FK_fact_event_segment FOREIGN KEY (route_id, segment_id)
        REFERENCES dbo.dim_route_segment (route_id, segment_id),
    CONSTRAINT CK_fact_event_type CHECK (event_type IN ('SPEEDING', 'HARD_BRAKE', 'HARSH_ACCEL'))
);

/* ---------- Fakten: eine Zeile pro Fahrer und Tag --------------------- */

CREATE TABLE dbo.fact_driver_day (
    vehicle_id          VARCHAR(20)   NOT NULL,
    score_date          DATE          NOT NULL,
    n_trips             INT           NOT NULL,
    distance_km         DECIMAL(9,2)  NOT NULL,
    duration_min        DECIMAL(9,1)  NOT NULL,
    avg_speed_kmh       DECIMAL(6,2)  NOT NULL,
    share_speeding_pct  DECIMAL(5,2)  NOT NULL,
    n_speeding_events   INT           NOT NULL,
    n_hard_brake        INT           NOT NULL,
    n_harsh_accel       INT           NOT NULL,
    day_score           DECIMAL(4,1)  NOT NULL,     -- nach Strecke gewichteter Mittelwert der Fahrt-Scores
    score_band          VARCHAR(10)   NOT NULL,     -- gut | mittel | riskant
    premium_factor      DECIMAL(4,3)  NOT NULL,     -- 0,700 = 30 % Nachlass ... 1,500 = 50 % Aufschlag
    processed_at_utc    DATETIME2(0)  NOT NULL,
    CONSTRAINT PK_fact_driver_day PRIMARY KEY (vehicle_id, score_date),
    CONSTRAINT CK_fact_driver_day_score CHECK (day_score BETWEEN 0 AND 100),
    CONSTRAINT CK_fact_driver_day_band CHECK (score_band IN ('gut', 'mittel', 'riskant'))
);