-- Historia semanal de cada ciclo (tablero nativo "Historia del ciclo - Siembra"),
-- fuente: cycle_histories/production/{cycleId}. Usable via GET /db/historia-ciclo?cycleId=<id>

CREATE TABLE IF NOT EXISTS historia_ciclo (
  id_ciclo                  INTEGER NOT NULL,
  semana                    INTEGER NOT NULL,
  inicio_semana             TEXT,
  fin_semana                TEXT,
  dias_produccion           INTEGER,
  peso                      REAL,
  peso_estimado_regresion   REAL,
  crecimiento_ultima_semana REAL,
  crecimiento_2_semanas     REAL,
  crecimiento_4_semanas     REAL,
  crecimiento_desde_inicio  REAL,
  supervivencia             REAL,
  biomasa_actual            REAL,
  biomasa_semana            REAL,
  animales_por_m2           REAL,
  biomasa_cosechada         REAL,
  alimento_semana           REAL,
  alimento_acumulado        REAL,
  alimento_ha_dia           REAL,
  fca                       REAL,
  fca_bruto                 REAL,
  fca_semana                REAL,
  est_m2                    REAL,
  factor_alimento           REAL,
  actualizado_en            TEXT,
  PRIMARY KEY (id_ciclo, semana)
);

CREATE INDEX IF NOT EXISTS idx_historia_ciclo_ciclo ON historia_ciclo(id_ciclo);
