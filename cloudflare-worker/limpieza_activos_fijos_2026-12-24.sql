-- Baja de Activos Fijos — 2026-12-24
--
-- La app activos-fijos ya no se usa. Se retira el maestro completo (23.989 filas) junto
-- con sus indices. Las dos tablas hijas (activos_movimientos, activos_ordenes) nunca
-- llegaron a existir en D1 y su codigo ya se saco del Worker el 2026-12-23.
--
-- Respaldo con schema + las 23.989 filas:
--   respaldo_activos_fijos/activos_fijos_2026-12-24.sql
--
-- Ademas, D1 Time Travel permite restaurar la base entera hasta 30 dias atras.

DROP INDEX IF EXISTS idx_af_finca;
DROP INDEX IF EXISTS idx_af_clase;
DROP INDEX IF EXISTS idx_af_estado;
DROP TABLE IF EXISTS activos_fijos;
