-- Ha sembradas por sucursal y mes: fuente unica para la web y la app movil.
-- El mes en curso lo refresca snapshotHaMensual() en cada cron liviano (6h) a
-- partir de las piscinas activas; los meses pasados quedan congelados (el sync
-- del frontend usa DO NOTHING salvo que se pida overwrite=1).
-- Usable via GET /db/historial-ha?anio=<yyyy>

CREATE TABLE IF NOT EXISTS historial_ha (
  codigo_sucursal TEXT NOT NULL,
  id_sucursal     INTEGER,
  anio            INTEGER NOT NULL,
  mes             INTEGER NOT NULL,
  ha              REAL,
  actualizado_en  TEXT,
  PRIMARY KEY (codigo_sucursal, anio, mes)
);

CREATE INDEX IF NOT EXISTS idx_historial_ha_anio ON historial_ha(anio, mes);
