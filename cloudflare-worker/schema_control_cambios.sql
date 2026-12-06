-- Schema para Control de Cambios en D1
-- Ejecutar en Cloudflare D1: wrangler d1 execute naturisa-db --file=schema_control_cambios.sql

CREATE TABLE IF NOT EXISTS cambios_registros (
  id              INTEGER PRIMARY KEY,
  fechaReporte    TEXT NOT NULL,
  sucursal        TEXT,
  area            TEXT,
  modulo          TEXT,
  descripcion     TEXT,
  causa           TEXT,
  solicitante     TEXT,
  observaciones   TEXT,
  estado          TEXT    DEFAULT 'Abierto',
  fechaResolucion TEXT,
  creadoEn        TEXT
);

-- Historial de la tabla:
--   05-dic-2026  ALTER TABLE cambios_registros ADD COLUMN observaciones TEXT
--   06-dic-2026  DROP COLUMN prioridad, departamentos, deptDone, deptDoneDates, extras
--                (la categoria y el flujo Key User / Auditoria / Desarrollo salieron
--                 de la aplicacion; los campos extras ya no se piden)
--   06-dic-2026  CREATE cambios_config y cambios_usuarios, que faltaban en D1
--                (sin ellas, Configuracion y Usuarios no guardaban nada)
-- Todos estos cambios ya estan aplicados en produccion. Respaldo de los 97 registros con
-- sus columnas viejas: cloudflare-worker/respaldos/cambios_registros_2026-12-06.json

CREATE TABLE IF NOT EXISTS cambios_config (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- email: lo escribe el POST del worker; sin la columna ese guardado da 500.
CREATE TABLE IF NOT EXISTS cambios_usuarios (
  id       INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role     TEXT DEFAULT 'user',
  email    TEXT
);

-- Usuarios por defecto: los mismos dos que trae la pantalla en su lista
-- hardcodeada, para que crear la tabla no habilite logins que hoy no existen.
-- (La lista vieja de seis se retiro el 06-dic-2026 al crear la tabla en D1.)
INSERT OR IGNORE INTO cambios_usuarios (id, username, password, role) VALUES
  (1, 'jparraga', 'Naturisa2025', 'admin'),
  (2, 'jcorozo',  'Naturisa2025', 'admin');

-- Destinatarios del correo de notificacion de cambios (GET/POST /d1/cambios-notificaciones)
CREATE TABLE IF NOT EXISTS cambios_notificaciones (
  id     INTEGER PRIMARY KEY,
  nombre TEXT,
  email  TEXT NOT NULL,
  activo INTEGER DEFAULT 1
);

-- Correo vinculado a cada usuario de Control de Cambios (GET/POST /d1/cambios-emails)
CREATE TABLE IF NOT EXISTS cambios_emails (
  username  TEXT PRIMARY KEY,
  email     TEXT,
  vinculado INTEGER DEFAULT 0
);
