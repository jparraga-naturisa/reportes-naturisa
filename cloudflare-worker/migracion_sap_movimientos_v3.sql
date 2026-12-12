-- MIGRACION - 2026-12-11 (segunda del dia)
--
-- Agrega cantidad_ume. El layout de MB51 trae DOS columnas de cantidad y hacen falta las dos:
--
--   "Cantidad" (-> cantidad)      cantidad en la unidad de medida base (UMB).
--                                 Llena en el 98.6% de las filas, pero VACIA en los
--                                 movimientos contra pedido de servicio.
--   "Ctd.UME"  (-> cantidad_ume)  cantidad en la unidad de medida de entrada. Es la que
--                                 llena justamente esas filas.
--
-- Se midio sobre un export real de 2 dias (11117 movimientos): con solo "Cantidad",
-- 151 filas de servicios quedaban sin cantidad y nada lo avisaba.
--
-- ALTER TABLE ADD COLUMN no borra nada, asi que esta migracion es segura con o sin datos.
-- Correr una vez:
--     wrangler d1 execute naturisa-db --remote --file=migracion_sap_movimientos_v3.sql

ALTER TABLE sap_movimientos ADD COLUMN cantidad_ume REAL;
