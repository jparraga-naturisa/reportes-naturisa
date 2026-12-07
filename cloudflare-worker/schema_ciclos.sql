-- Tabla compartida de ciclos de produccion (desde 2025-01-01), usable desde
-- cualquier dashboard/proyecto via GET https://<tu-worker>.workers.dev/db/ciclos

CREATE TABLE IF NOT EXISTS ciclos (
  id_ciclo        INTEGER PRIMARY KEY,
  id_sucursal     INTEGER,
  codigo_sucursal TEXT,
  nombre_piscina  TEXT,
  numero_ciclo    INTEGER,
  codigo_ciclo    TEXT,
  uso_ciclo       TEXT,
  fecha_siembra   TEXT,
  tamano_piscina  REAL,
  estado          TEXT,
  dias_ciclo      INTEGER,
  dias_secos      INTEGER,
  dias_produccion INTEGER,
  fecha_inicio    TEXT,
  fecha_cosecha   TEXT,
  actualizado_en  TEXT
);

CREATE INDEX IF NOT EXISTS idx_ciclos_sucursal ON ciclos(id_sucursal);
CREATE INDEX IF NOT EXISTS idx_ciclos_estado   ON ciclos(estado);
