-- Espejo local de orden_control (orden SAP -> id_ciclo), que vive en la base naturisa-db.
--
-- Hace falta porque D1 NO permite JOIN entre bases distintas: la derivacion de
-- consumo_insumos desde sap_movimientos corre entera dentro de naturisa-sap-movimientos,
-- y necesita el id_ciclo ahi mismo. Sin este espejo habria que mover miles de filas por
-- JavaScript en cada refresco.
--
-- Se mantiene solo: /db/sap-movimientos/refrescar completa las ordenes que le falten de
-- la ventana que esta reconstruyendo, y el cron pesado diario reespeja la tabla entera
-- (para recoger mapeos que hayan CAMBIADO, no solo los nuevos).
CREATE TABLE IF NOT EXISTS orden_ciclo (
  orden_control  TEXT PRIMARY KEY,
  id_ciclo       INTEGER,
  actualizado_en TEXT
);
