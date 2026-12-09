Protokoll der verarbeiteten Runs (Metadaten, Prozess-Ebene)

   Das Skript liest diese Tabelle, um zu wissen, welche Run-Ordner im
   Datastore schon verarbeitet sind. Es lädt dann nur die fehlenden Runs oder die Runs
   welche im result angegeben werden (als range(1 - n-1) oder als einzelnen index wert [n].

   Einmal in der Azure SQL Database ausführen, bevor das Skript zum ersten Mal läuft.
   Die Tabelle ist unabhängig von den Faktentabellen und hat keine Fremdschlüssel.
   ===================================================================== */

CREATE TABLE dbo.meta_processed_run (
    run_no            INT          NOT NULL,   -- Nummer des Run-Ordners 
    offset_days       INT          NOT NULL,   -- Verschiebung im Kalender gegenüber Run 1 (Run 11 -> 70 Tage)
    first_date        DATE         NULL,       -- erster Kalendertag des Runs nach der Verschiebung
    last_date         DATE         NULL,       -- letzter Kalendertag des Runs nach der Verschiebung
    n_points          INT          NULL,       -- Anzahl gelesener GPS-Punkte (NULL bei 'adopted')
    n_trips           INT          NULL,       -- Anzahl erkannter Fahrten (NULL bei 'adopted')
    source            VARCHAR(10)  NOT NULL,   -- 'loaded' = vom Skript verarbeitet, 'vorhanden' = war schon in der DB
    processed_at_utc  DATETIME2(0) NOT NULL,
    CONSTRAINT PK_meta_processed_run PRIMARY KEY (run_no),
    CONSTRAINT CK_meta_processed_run_source CHECK (source IN ('loaded', 'vorhanden'))
);