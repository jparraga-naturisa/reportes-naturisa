-- Movimientos de materiales de SAP ECC (MB51 / MKPF-MSEG), cargados por extractor_mb51.py.
--
-- Las columnas son EXACTAMENTE las del layout de MB51 que se usa en Naturisa:
--   Material | Descripcion del material | Centro | Almacen | Pedido | CMv | Doc.material |
--   Pos. | Fe.contab. | Registrado el | Hora | Cantidad | UMB | Importe | Usuario |
--   Txt.cab.doc. | Orden | Centro coste
-- El layout tiene dos columnas mas que NO se cargan, y es a proposito (decision 2026-12-11):
-- la columna angosta entre CMv y Doc.material, y ImputMu... al extremo derecho. El extractor
-- las lista en el log como "no se cargan"; ese aviso es esperado.
--
-- Si manana se agrega una columna al layout, hay que agregarla aqui, en el INSERT del
-- worker y en ENCABEZADOS del extractor. Las tres cosas, o la columna se carga vacia.
--
-- La clave primaria la da SAP, no nosotros: un movimiento es unico por
--   documento de material (MBLNR) + ejercicio (MJAHR) + posicion (ZEILE).
-- clave = "<documento>-<anio>-<posicion>". Como el insert va con ON CONFLICT DO UPDATE,
-- el extractor puede correr N veces sobre el mismo rango sin duplicar ni una fila: por eso
-- cada corrida reprocesa una ventana movil de varios dias hacia atras (ver LEEME).
-- Eso es lo que permite capturar documentos contabilizados con fecha retroactiva, que es
-- el modo silencioso en que estas tablas se desincronizan de SAP.
--
-- OJO con anio_documento: el layout actual NO trae la columna Ejercicio, asi que el
-- extractor lo deduce del anio de la fecha de contabilizacion. Coincide siempre que el
-- ejercicio fiscal sea el anio calendario (que es el caso). Si algun dia se agrega la
-- columna Ejercicio al layout, el extractor la usa automaticamente y deja de deducir.
--
-- cantidad e importe se guardan tal como los da MB51, CON SIGNO: las salidas y consumos
-- salen negativos. Asi un SUM() directo da el neto. Las anulaciones no necesitan marca
-- aparte: SAP las contabiliza como un movimiento mas (102 anula 101, 262 anula 261) y al
-- tener signo contrario se netean solas en cualquier suma.
--
-- centro_costo cruza con centro_costo / centro_costo_estructura / centro_costo_reparto,
-- que ya viven en esta misma D1: ahi esta el valor de tener los movimientos aca.
CREATE TABLE IF NOT EXISTS sap_movimientos (
  clave              TEXT NOT NULL PRIMARY KEY,  -- <MBLNR>-<MJAHR>-<ZEILE>
  documento_material TEXT NOT NULL,              -- MBLNR   "Doc.material"
  anio_documento     TEXT NOT NULL,              -- MJAHR   deducido de la fecha
  posicion           TEXT NOT NULL,              -- ZEILE   "Pos."
  material           TEXT,                       -- MATNR   "Material"
  descripcion        TEXT,                       -- MAKTX   "Descripcion del material"
  centro             TEXT,                       -- WERKS   "Centro"
  almacen            TEXT,                       -- LGORT   "Almacen"
  pedido             TEXT,                       -- EBELN   "Pedido"
  clase_movimiento   TEXT,                       -- BWART   "CMv"
  fecha              TEXT,                       -- BUDAT   "Fe.contab."     (YYYY-MM-DD)
  fecha_registro     TEXT,                       -- CPUDT   "Registrado el"  (YYYY-MM-DD)
  hora               TEXT,                       -- CPUTM   "Hora"           (HH:MM:SS)
  cantidad           REAL,                       -- MENGE   "Cantidad" (en UMB), con signo
  cantidad_ume       REAL,                       -- ERFMG   "Ctd.UME" (en UM entrada), con signo
  unidad             TEXT,                       -- MEINS   "UMB"
  importe            REAL,                       -- DMBTR   "Importe", con signo
  usuario            TEXT,                       -- USNAM   "Usuario"
  texto_cabecera     TEXT,                       -- BKTXT   "Txt.cab.doc."
  orden              TEXT,                       -- AUFNR   "Orden"
  centro_costo       TEXT,                       -- KOSTL   "Centro coste"
  actualizado_en     TEXT
);

-- fecha es el indice que mas se usa (ventana movil del extractor + consultas por periodo)
-- y ademas el que hara barato archivar cuando la tabla crezca.
CREATE INDEX IF NOT EXISTS idx_sap_mov_fecha        ON sap_movimientos(fecha);
CREATE INDEX IF NOT EXISTS idx_sap_mov_centro_costo ON sap_movimientos(centro_costo);
CREATE INDEX IF NOT EXISTS idx_sap_mov_material     ON sap_movimientos(material);
CREATE INDEX IF NOT EXISTS idx_sap_mov_clase        ON sap_movimientos(clase_movimiento);
CREATE INDEX IF NOT EXISTS idx_sap_mov_orden        ON sap_movimientos(orden);
CREATE INDEX IF NOT EXISTS idx_sap_mov_documento    ON sap_movimientos(documento_material, anio_documento);
CREATE INDEX IF NOT EXISTS idx_sap_mov_almacen      ON sap_movimientos(centro, almacen);

-- Sello de la ultima corrida del extractor. Lo escribe el propio /sync DESPUES de que las
-- filas entraron, nunca antes: si la carga falla a la mitad, el sello no avanza y la
-- siguiente corrida vuelve a cubrir el rango. Sirve tambien para alertar "hace N dias que
-- no corre" sin tener que entrar a la PC del extractor.
CREATE TABLE IF NOT EXISTS sap_sync_control (
  recurso        TEXT NOT NULL PRIMARY KEY,  -- 'sap_movimientos'
  ultima_corrida TEXT,                       -- fecha/hora Ecuador de la ultima carga OK
  desde          TEXT,                       -- inicio de la ventana procesada
  hasta          TEXT,                       -- fin de la ventana procesada
  filas          INTEGER,                    -- filas enviadas en esa corrida
  estado         TEXT,                       -- 'ok' | 'error'
  mensaje        TEXT
);
