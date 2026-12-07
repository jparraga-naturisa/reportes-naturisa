-- Schema para Control de Cambios en D1
-- Ejecutar en Cloudflare D1: wrangler d1 execute naturisa-db --file=schema_control_cambios.sql

CREATE TABLE IF NOT EXISTS cambios_registros (
  id              INTEGER PRIMARY KEY,
  fechaReporte    TEXT NOT NULL,
  sucursal        TEXT,
  area            TEXT,
  modulo          TEXT,
  descripcion     TEXT,
  accion          TEXT,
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
--   06-dic-2026  cambios_usuarios: + pass_hash, pass_sal (login contra el worker)
--   07-dic-2026  ALTER TABLE cambios_registros ADD COLUMN accion TEXT
--                (la solicitud vuelve a pedir la accion; antes solo quedaban sus causas)
-- Todos estos cambios ya estan aplicados en produccion. Respaldo de los 97 registros con
-- sus columnas viejas: cloudflare-worker/respaldos/cambios_registros_2026-12-06.json

CREATE TABLE IF NOT EXISTS cambios_config (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- La contrasena se guarda hasheada (PBKDF2-SHA256, 100k vueltas: es el tope
-- que admite Workers) en pass_hash, con su sal en pass_sal. La columna
-- password quedo solo para las claves viejas en claro: al entrar, el worker
-- las convierte a hash y la deja en blanco (es NOT NULL, no admite NULL).
-- Ningun endpoint devuelve contrasenas; el login es POST /d1/cambios/login.
CREATE TABLE IF NOT EXISTS cambios_usuarios (
  id        INTEGER PRIMARY KEY,
  username  TEXT UNIQUE NOT NULL,
  password  TEXT,
  pass_hash TEXT,
  pass_sal  TEXT,
  role      TEXT DEFAULT 'user',
  email     TEXT
);

-- Sin usuarios por defecto: las claves no se escriben en el repositorio, que es
-- publico. Para crear el primero, con una clave que elijas en el momento:
--   wrangler d1 execute naturisa-db --remote --command --     "INSERT INTO cambios_usuarios (id,username,password,role) VALUES (1,'usuario','CLAVE','admin')"
-- y entrar una vez a la aplicacion: ahi queda hasheada y password queda en blanco.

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
