-- MIGRACION DE UN SOLO USO - 2026-12-11
--
-- Reemplaza la primera version de sap_movimientos (28 columnas genericas de MSEG) por la
-- definitiva, que tiene EXACTAMENTE las columnas del layout de MB51 que se usa aqui.
--
-- SE PUEDE CORRER SIN MIEDO SOLO PORQUE LA TABLA ESTA VACIA: se verifico con
--     wrangler d1 execute naturisa-db --remote --command "SELECT COUNT(*) FROM sap_movimientos"
-- y devolvio 0 filas. ESTE ARCHIVO BORRA DATOS. Si alguna vez hay movimientos cargados,
-- NO lo corras: haz un ALTER TABLE ... ADD COLUMN, o respalda primero.
--
-- Correr una vez:
--     wrangler d1 execute naturisa-db --remote --file=migracion_sap_movimientos_v2.sql
--     wrangler d1 execute naturisa-db --remote --file=schema_sap_movimientos.sql
--
-- sap_sync_control NO se toca: su estructura no cambio.

DROP INDEX IF EXISTS idx_sap_mov_fecha;
DROP INDEX IF EXISTS idx_sap_mov_centro_costo;
DROP INDEX IF EXISTS idx_sap_mov_material;
DROP INDEX IF EXISTS idx_sap_mov_clase;
DROP INDEX IF EXISTS idx_sap_mov_orden;
DROP INDEX IF EXISTS idx_sap_mov_documento;
DROP INDEX IF EXISTS idx_sap_mov_almacen;

DROP TABLE IF EXISTS sap_movimientos;
