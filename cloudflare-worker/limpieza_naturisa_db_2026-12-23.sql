-- Limpieza de naturisa-db — 2026-12-23
--
-- Estas 10 tablas quedaron duplicadas en naturisa-db despues de la migracion del
-- 2026-12-11 a la base naturisa-sap-movimientos (binding env.sap). El worker ya
-- lee y escribe TODAS estas tablas unicamente por env.sap; en naturisa-db no queda
-- ni un SELECT, INSERT, UPDATE ni DELETE que las toque (verificado sobre worker.js).
--
-- Copias que se borran (filas en naturisa-db -> filas vivas en naturisa-sap-movimientos):
--   sap_movimientos          188.662 -> 234.943
--   consumo_balanceado       310.726 -> 322.046
--   consumo_insumos           92.205 ->  95.957
--   consumo_combustible       37.428 ->  39.302
--   centro_costo               4.897 ->   4.897
--   centro_costo_estructura    2.648 ->   2.648
--   centro_costo_reparto           0 ->       0
--   combustible_tipo_equipo        1 ->       1
--   historial_ha                 292 ->     292
--   sap_sync_control               1 ->       1
--
-- La copia de naturisa-db esta congelada el 2026-12-11; la de env.sap sigue creciendo.
--
-- Punto de restauracion antes de ejecutar (D1 Time Travel, 30 dias):
--   wrangler d1 time-travel restore naturisa-db --bookmark=000011c3-00000000-0000514a-f3e23c47ea522f03991a24f9171b6b71

DROP TABLE IF EXISTS sap_movimientos;
DROP TABLE IF EXISTS sap_sync_control;
DROP TABLE IF EXISTS consumo_balanceado;
DROP TABLE IF EXISTS consumo_insumos;
DROP TABLE IF EXISTS consumo_combustible;
DROP TABLE IF EXISTS centro_costo;
DROP TABLE IF EXISTS centro_costo_estructura;
DROP TABLE IF EXISTS centro_costo_reparto;
DROP TABLE IF EXISTS combustible_tipo_equipo;
DROP TABLE IF EXISTS historial_ha;
