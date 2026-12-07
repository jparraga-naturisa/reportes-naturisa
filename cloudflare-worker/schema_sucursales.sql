-- Tabla compartida de sucursales, usable desde cualquier dashboard/proyecto
-- via GET https://<tu-worker>.workers.dev/db/sucursales
--
-- La columna Cluster (agrupacion oficial de fincas) se mantiene a mano en D1:
-- no viene del API de AP1, asi que la sincronizacion de sucursales no la toca.

CREATE TABLE IF NOT EXISTS sucursales (
  id      INTEGER PRIMARY KEY,
  codigo  TEXT NOT NULL,
  nombre  TEXT NOT NULL,
  Cluster TEXT
);

INSERT INTO sucursales (id, codigo, nombre) VALUES
  (1,     'NA',  'Naturisa'),
  (2,     'PE',  'Pesjoya'),
  (3,     'MA',  'Maricultura'),
  (4,     'KA',  'Kamaclusa'),
  (5,     'JO',  'Josefina'),
  (6,     'BR',  'Biorey'),
  (7,     'CR',  'Camino Real'),
  (8,     'CA',  'Camaron'),
  (9,     'MH',  'Marchena'),
  (10,    'MG',  'Margolfo'),
  (11,    'ES',  'Esteromar'),
  (12,    'RN',  'Rio Nilo'),
  (13,    'A1',  'Acualit 1'),
  (14,    'FI',  'Fincacua'),
  (15,    'IN',  'Inducam'),
  (16,    'GR',  'Granmar'),
  (17,    'GO',  'Golfomar'),
  (18,    'LA',  'Lanconor'),
  (19,    'BO',  'Bonanza'),
  (20,    'RO',  'Roblemar'),
  (21,    'LG',  'Los Gelices'),
  (23,    'LQ1', 'Larviquest 1'),
  (24,    'LQ2', 'Larviquest 2'),
  (25,    'LQ3', 'Larviquest 3'),
  (26,    'LQ4', 'Larviquest 4'),
  (27,    'NM',  'Matriz NM'),
  (28,    'A2',  'Acualit 2'),
  (29,    'AP',  'Acopio Pesjoya'),
  (30,    'AR',  'Acopio Rio Nilo'),
  (31,    'RM',  'Matriz RM'),
  (32,    'AM',  'Matriz AM'),
  (33,    'NC',  'Coaque NC'),
  (10033, 'SC',  'Solcamaron'),
  (10034, 'CO',  'Coaque'),
  (10035, 'JU',  'Juananu'),
  (10036, 'NX',  'Matriz NX')
ON CONFLICT(id) DO UPDATE SET
  codigo = excluded.codigo, nombre = excluded.nombre;
