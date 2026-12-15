# -*- coding: utf-8 -*-
"""
Pruebas de la parte del extractor que NO necesita SAP: parseo del archivo exportado,
mapeo de encabezados, numeros en formato europeo, fechas, y el troceo de la carga
historica.

El export de ejemplo usa EXACTAMENTE los encabezados del layout de MB51 de Naturisa, asi
que esta prueba es tambien el contrato: si alguien cambia el layout y el mapeo deja de
cuadrar, falla aqui y no en silencio dentro de D1.

Correr:   python prueba_parseo.py
"""

import datetime as dt
import sys

import extractor_mb51 as ex

FALLOS = []


def igual(obtenido, esperado, que):
    if obtenido != esperado:
        FALLOS.append("%s\n    esperado: %r\n    obtenido: %r" % (que, esperado, obtenido))


# Export "sin convertir" con los encabezados reales del layout: marco de guiones, linea de
# subtotal al final, numeros con coma decimal y una salida en negativo.
EXPORT_ALV = """\
Lista de documentos de material
---------------------------------------------------------------------------------------------------------------------------------------------------
|  Material|Descripcion del material                |Ce. |Alm.|Pedido    |CMv|Aut|Doc.mat.  |Pos|Fe.contab.|FechaEntr |Hora    |     Ctd.UME|      Cantidad|UMB|  Importe ML|Usuario   |Txt.cab.doc.|Orden       |Ce.coste  |ImputMulti|EjMat|
---------------------------------------------------------------------------------------------------------------------------------------------------
|          |Deposito De Peso Santiago               |1000|    |4700006550|101|   |5000087430|  1|11.12.2026|11.12.2026|09:43:22|       1,00 |              |   |     350,00 |USRV_SAP  |            |1200000462  |1011207005|          | 2026|
|100000456 |Balanceado 35% Proteina                 |1000|0001|          |261|   |5000087431|  2|12.12.2026|12.12.2026|14:02:10|   -400,500 |     -400,500 |KG |  -1.000,00 |MLOPEZ    |Consumo ciclo|1200000463  |1011207006|          | 2026|
|100000456 |Balanceado 35% Proteina                 |1000|0001|          |262|   |5000087432|  1|13.12.2026|13.12.2026|08:15:00|    400,500 |      400,500 |KG |   1.000,00 |MLOPEZ    |Anulacion   |1200000463  |1011207006|          | 2025|
---------------------------------------------------------------------------------------------------------------------------------------------------
|*         |                                        |    |    |          |   |   |          |   |          |          |        |            |              |   |            |          |            |            |          |          |     |
---------------------------------------------------------------------------------------------------------------------------------------------------
"""

CFG = {"separador_decimal": ",", "formato_fecha_sap": "%d.%m.%Y",
       "omitir_sin_almacen": False}
CFG_SIN_ALMACEN = dict(CFG, omitir_sin_almacen=True)


# -- normalizacion de encabezados -------------------------------------------------------
igual(ex.normalizar("Fe.contab."), "fecontab", "normalizar quita puntos")
igual(ex.normalizar("Centro coste"), "centrocoste", "normalizar quita espacios")
igual(ex.normalizar("Descripcion del material"), "descripciondelmaterial", "varias palabras")
igual(ex.normalizar("Txt.cab.doc."), "txtcabdoc", "abreviatura con puntos")


# -- numeros ----------------------------------------------------------------------------
igual(ex.a_numero("1.250,500", ","), 1250.5, "miles con punto, decimal con coma")
igual(ex.a_numero("350,00", ","), 350.0, "importe simple")
igual(ex.a_numero("240,75-", ","), -240.75, "signo detras (convencion SAP)")
igual(ex.a_numero("-1.000,00", ","), -1000.0, "signo delante con miles")
igual(ex.a_numero("1,234.56", "."), 1234.56, "formato anglosajon")
igual(ex.a_numero("", ","), None, "vacio es None, no cero")
igual(ex.a_numero("Total", ","), None, "texto no numerico es None")


# -- fechas -----------------------------------------------------------------------------
igual(ex.a_fecha("11.12.2026", "%d.%m.%Y"), "2026-12-11", "fecha alemana a ISO")
igual(ex.a_fecha("2026-12-01", "%d.%m.%Y"), "2026-12-01", "ya venia en ISO")
igual(ex.a_fecha("", "%d.%m.%Y"), None, "fecha vacia")


# -- parseo de la lista -----------------------------------------------------------------
encabezados, crudas = ex.parsear_lista(EXPORT_ALV)
igual(len(encabezados), 22, "las 22 columnas del export (21 + EjMat)")
igual(encabezados[0], "Material", "primera columna")
igual(encabezados[7], "Doc.mat.", "columna del documento de material")
igual(encabezados[20], "ImputMulti", "columna que queda sin mapear a proposito")
igual(encabezados[21], "EjMat", "Ejercicio del documento de material, agregado al layout")
igual(len(crudas), 4, "3 movimientos + 1 linea de total")


# -- mapeo de columnas: el contrato con el layout ---------------------------------------
mapa = ex.mapear_columnas(encabezados)
esperado = {
    "material": 0, "descripcion": 1, "centro": 2, "almacen": 3, "pedido": 4,
    "claseMovimiento": 5, "documentoMaterial": 7, "posicion": 8, "fecha": 9,
    "fechaRegistro": 10, "hora": 11, "cantidadUme": 12, "cantidad": 13, "unidad": 14,
    "importe": 15, "usuario": 16, "textoCabecera": 17, "orden": 18, "centroCosto": 19,
    "anioDocumento": 21,
}
for campo, indice in esperado.items():
    igual(mapa.get(campo), indice, "mapeo de '%s'" % campo)

# El choque que ya cazo esta prueba una vez: "Centro coste" empieza con "centro", asi que
# una sola pasada de prefijos se lo robaba al campo 'centro' y dejaba centroCosto sin columna.
igual(mapa["centro"] != mapa["centroCosto"], True, "Ce. y Ce.coste no se pisan")
igual(sorted(set(range(22)) - set(mapa.values())), [6, 20],
      "Aut e ImputMulti quedan fuera a proposito; ninguna otra se escapa")
# "Txt.cab.doc." es como sale abreviado en /NATURISA. El layout anterior lo exportaba
# como "Texto cab.documento" y llego vacio a D1 durante una corrida entera: los dos
# nombres tienen que seguir mapeando.
igual(ex.mapear_columnas(["Doc.mat.", "Pos", "Texto cab.documento"]).get("textoCabecera"),
      2, "el nombre largo del texto de cabecera sigue mapeando")
igual(ex.mapear_columnas(["Doc.mat.", "Pos", "Ejerc.documento mat."]).get("anioDocumento"),
      2, "el nombre largo del ejercicio tambien mapea")
# "Ctd.UME" y "Cantidad" son columnas distintas y no pueden terminar en el mismo campo:
# si se confunden, los movimientos contra pedido de servicio quedan sin cantidad.
igual(mapa["cantidad"] != mapa["cantidadUme"], True, "las dos cantidades no se pisan")


# -- valvula de escape: forzar columnas desde config.json -------------------------------
# Caso real: si la columna esta angosta en el layout, SAP exporta "P" en vez de "Pos.".
enc_recortado = list(encabezados)
enc_recortado[8] = "P"
mapa_roto = ex.mapear_columnas(enc_recortado)
igual("posicion" in mapa_roto, False, "un encabezado de 1 letra no se adivina solo")
mapa_forzado = ex.mapear_columnas(enc_recortado, {"posicion": "P"})
igual(mapa_forzado.get("posicion"), 8, "config.json -> columnas rescata el caso")
igual(ex.mapear_columnas(encabezados, {"posicion": 8}).get("posicion"), 8,
      "tambien se puede forzar por numero de columna")


# -- armado de filas --------------------------------------------------------------------
filas = ex.construir_filas(encabezados, crudas, CFG)
igual(len(filas), 3, "la linea de Total se descarta por no traer documento")

f0, f1, f2 = filas
igual(f0["documentoMaterial"], "5000087430", "documento de material")
igual(f0["anioDocumento"], "2026", "ejercicio leido de la columna EjMat")
igual(f0["posicion"], "1", "posicion sin ceros a la izquierda")
igual(f0["descripcion"], "Deposito De Peso Santiago", "descripcion")
igual(f0["material"], "", "los pedidos de servicio no traen material, y eso es normal")
igual(f0["centro"], "1000", "centro")
igual(f0["almacen"], "", "almacen vacio queda vacio, no None")
igual(f0["pedido"], "4700006550", "pedido")
igual(f0["claseMovimiento"], "101", "CMv")
igual(f0["fecha"], "2026-12-11", "fecha contab. en ISO")
igual(f0["fechaRegistro"], "2026-12-11", "registrado el")
igual(f0["hora"], "09:43:22", "hora")
# El caso que motivo agregar cantidad_ume: en servicios, "Cantidad" viene vacia y el
# valor real esta en "Ctd.UME". Mapear solo una perdia 151 filas de cada 11117, sin aviso.
igual(f0["cantidad"], None, "en servicios la cantidad en UMB viene vacia")
igual(f0["cantidadUme"], 1.0, "...y el valor real esta en Ctd.UME")
igual(f0["unidad"], "", "en servicios tampoco hay UMB")
igual(f0["importe"], 350.0, "importe")
igual(f0["usuario"], "USRV_SAP", "usuario")
igual(f0["orden"], "1200000462", "orden")
igual(f0["centroCosto"], "1011207005", "centro de costo, el que cruza con D1")

# El consumo viene negativo desde SAP y debe quedarse negativo.
igual(f1["claseMovimiento"], "261", "consumo")
igual(f1["cantidad"], -400.5, "el signo de SAP se respeta tal cual")
igual(f1["cantidadUme"], -400.5, "en materiales de stock vienen las dos cantidades")
igual(f1["importe"], -1000.0, "importe negativo del consumo")
igual(f1["textoCabecera"], "Consumo ciclo", "texto de cabecera (Txt.cab.doc.)")

# Y su anulacion es un movimiento mas, con signo contrario: por eso no hace falta
# una columna 'anulado' para que las sumas den el neto correcto.
igual(f2["claseMovimiento"], "262", "anulacion del consumo")
igual(f2["cantidad"], 400.5, "la anulacion viene positiva")
igual(round(f1["cantidad"] + f2["cantidad"], 6), 0.0, "consumo + anulacion netea a cero")
igual(round(f1["importe"] + f2["importe"], 6), 0.0, "los importes tambien netean")

# Las claves que arma el worker tienen que ser unicas.
claves = ["%s-%s-%s" % (f["documentoMaterial"], f["anioDocumento"], f["posicion"])
          for f in filas]
igual(len(set(claves)), 3, "las tres claves son distintas")
igual(claves[0], "5000087430-2026-1", "formato de la clave")
# La tercera fila trae EjMat=2025 con Fe.contab. de 2026: el ejercicio real manda.
# Si alguien quita la columna del layout, esta clave cambia sola y la prueba lo grita.
igual(f2["anioDocumento"], "2025",
      "EjMat gana sobre el anio de la fecha (documento de 2025 contabilizado en 2026)")
igual(claves[2], "5000087432-2025-1", "la clave usa el ejercicio real, no el de la fecha")

# Ningun campo de mas ni de menos: debe calzar exacto con el INSERT del worker.
igual(sorted(f0.keys()), sorted([
    "documentoMaterial", "anioDocumento", "posicion", "material", "descripcion",
    "centro", "almacen", "pedido", "claseMovimiento", "fecha", "fechaRegistro",
    "hora", "cantidad", "cantidadUme", "unidad", "importe", "usuario", "textoCabecera",
    "orden", "centroCosto",
]), "el juego de campos calza con el INSERT del worker")


# -- omitir_sin_almacen: las compras de servicio no tocan bodega -----------------------
# La fila de "Deposito De Peso Santiago" es un pedido de servicio: no tiene almacen.
filas_filtradas = ex.construir_filas(encabezados, crudas, CFG_SIN_ALMACEN)
igual(len(filas_filtradas), 2, "con el filtro queda fuera la fila sin almacen")
igual([f["claseMovimiento"] for f in filas_filtradas], ["261", "262"],
      "sobreviven los movimientos de bodega, no el servicio")
igual(all(f["almacen"] for f in filas_filtradas), True, "ninguna superviviente sin almacen")
# Y con el flag apagado vuelven todas: el filtro tiene que ser reversible sin tocar codigo.
igual(len(ex.construir_filas(encabezados, crudas, CFG)), 3, "sin filtro vuelven las 3")


# -- huellas: que se reenvia y que no --------------------------------------------------
# Es la pieza que hace barato el barrido de cierre de mes, asi que conviene fijarla:
# misma fila -> misma huella; un solo valor distinto -> huella distinta.
base = filas[1]
igual(ex.huella_de(base), ex.huella_de(dict(base)), "misma fila, misma huella")
igual(ex.clave_de(base), "5000087431-2026-2", "la clave sale de documento+ejercicio+posicion")

cambiada = dict(base)
cambiada["cantidad"] = -400.6
igual(ex.huella_de(base) != ex.huella_de(cambiada), True,
      "una cantidad corregida cambia la huella, asi que se reenvia")

reimputada = dict(base)
reimputada["centroCosto"] = "OTRO-CC"
igual(ex.huella_de(base) != ex.huella_de(reimputada), True,
      "una reimputacion de centro de costo tambien se detecta")

# None y "" no son lo mismo: si se confundieran, una columna que pasa de vacia a nula
# (o al reves) no se reenviaria nunca.
a, b = dict(base), dict(base)
a["textoCabecera"], b["textoCabecera"] = None, ""
igual(ex.huella_de(a) != ex.huella_de(b), True, "None y cadena vacia dan huellas distintas")

# La clave NO entra en la huella: identifica la fila, no su contenido.
igual(ex.huella_de(base), ex.huella_de(dict(base, documentoMaterial="999")),
      "cambiar la clave no cambia la huella del contenido")


# -- export separado por tabuladores (el otro formato que escupe SAP) -------------------
EXPORT_TAB = (
    "Doc.mat.\tPos\tFe.contab.\tMaterial\tCantidad\tCMv\n"
    "5000099999\t3\t05.12.2026\t100000789\t12,000\t101\n"
)
enc_t, crudas_t = ex.parsear_lista(EXPORT_TAB)
igual(enc_t[0], "Doc.mat.", "encabezado del export por tabuladores")
filas_t = ex.construir_filas(enc_t, crudas_t, CFG)
igual(len(filas_t), 1, "una fila")
igual(filas_t[0]["cantidad"], 12.0, "cantidad del export por tabuladores")
igual(filas_t[0]["anioDocumento"], "2026", "ejercicio deducido")


# -- si el layout trae Ejercicio, se usa en vez de deducirlo ---------------------------
EXPORT_EJ = (
    "Doc.mat.\tEjercicio\tPos\tFe.contab.\tMaterial\tCantidad\n"
    "5000088888\t2025\t1\t02.01.2026\t100000111\t5,000\n"
)
enc_e, crudas_e = ex.parsear_lista(EXPORT_EJ)
filas_e = ex.construir_filas(enc_e, crudas_e, CFG)
igual(filas_e[0]["anioDocumento"], "2025", "el Ejercicio real gana sobre el anio de la fecha")


# -- tramos de la carga historica -------------------------------------------------------
partes = ex.tramos(dt.date(2026, 11, 1), dt.date(2027, 1, 10), True)
igual(len(partes), 3, "nov + dic + ene")
igual(partes[0], (dt.date(2026, 11, 1), dt.date(2026, 11, 30)), "noviembre completo")
igual(partes[1], (dt.date(2026, 12, 1), dt.date(2026, 12, 31)), "diciembre completo")
igual(partes[2], (dt.date(2027, 1, 1), dt.date(2027, 1, 10)), "cruce de anio")
igual(ex.tramos(dt.date(2026, 12, 1), dt.date(2026, 12, 8), False),
      [(dt.date(2026, 12, 1), dt.date(2026, 12, 8))], "sin --inicial va de un tiron")

# Troceo por numero de dias: lo que se usa de verdad en la carga historica, porque un mes
# entero de MB51 son ~165.000 filas y se pasa del tiempo de dialogo.
por_dias = ex.tramos(dt.date(2026, 11, 1), dt.date(2026, 11, 25), True, 10)
igual(por_dias, [(dt.date(2026, 11, 1), dt.date(2026, 11, 10)),
                 (dt.date(2026, 11, 11), dt.date(2026, 11, 20)),
                 (dt.date(2026, 11, 21), dt.date(2026, 11, 25))],
      "tramos de 10 dias, el ultimo parcial")
igual(ex.tramos(dt.date(2026, 11, 1), dt.date(2026, 11, 3), True, 10),
      [(dt.date(2026, 11, 1), dt.date(2026, 11, 3))], "rango menor que el tramo")
# Los tramos no pueden dejar huecos ni solaparse: un dia perdido aqui es un dia que
# nunca se carga y nadie nota.
todos = ex.tramos(dt.date(2026, 11, 1), dt.date(2026, 12, 11), True, 10)
dias = sum((f - i).days + 1 for i, f in todos)
igual(dias, 41, "los tramos cubren los 41 dias exactos, sin huecos ni solapes")


# -- sin documento de material el extractor debe negarse, no inventar -------------------
try:
    ex.construir_filas(["Material", "Cantidad"], [["100", "5,000"]], CFG)
    FALLOS.append("construir_filas deberia abortar si falta el documento de material")
except SystemExit:
    pass


# -- la logica del vigilante: que toca correr hoy ---------------------------------------
# Sin SAP ni red de por medio: pendientes() y mes_anterior() son funciones puras.
import vigilante_sap as vg

igual(vg.mes_anterior(dt.date(2026, 12, 11)), "2026-11", "mes anterior dentro del anio")
igual(vg.mes_anterior(dt.date(2027, 1, 3)), "2026-12", "mes anterior cruzando el anio")
igual(vg.mes_anterior(dt.date(2027, 3, 1)), "2027-02", "mes anterior en febrero")

HOY = dt.date(2026, 12, 11)

igual([t[0] for t in vg.pendientes({}, HOY)], [["--diario"], ["--mes-anterior"]],
      "estado vacio pasado el dia 3: toca diaria y cierre, en ese orden")

igual(vg.pendientes({"ultima_diaria": "2026-12-11", "ultimo_cierre": "2026-11"}, HOY), [],
      "ya corrio todo hoy: no se vuelve a disparar (dejar SAP abierto no repite la carga)")

igual([t[0] for t in vg.pendientes({"ultima_diaria": "2026-12-11"}, HOY)],
      [["--mes-anterior"]], "la diaria ya corrio, el cierre no")

igual([t[0] for t in vg.pendientes({}, dt.date(2027, 1, 2))], [["--diario"]],
      "antes del dia 3 no se barre el mes anterior")
igual([t[0] for t in vg.pendientes({}, dt.date(2027, 1, 3))],
      [["--diario"], ["--mes-anterior"]], "el dia 3 si se barre")

igual(vg.pendientes({}, HOY)[0][1], "corrida diaria",
      "la diaria va primero: si SAP se cae a mitad, queda cubierto lo reciente")

_claves = {t[1]: (t[2], t[3]) for t in vg.pendientes({}, HOY)}
igual(_claves.get("corrida diaria"), ("ultima_diaria", "2026-12-11"),
      "la diaria anota la fecha de hoy")
igual(_claves.get("cierre de 2026-11"), ("ultimo_cierre", "2026-11"),
      "el cierre anota el mes barrido, no el mes actual")


# ---------------------------------------------------------------------------------------
# Troceo por mes natural y ventana de refresco de los consumos.

igual(ex.meses_naturales(dt.date(2026, 11, 10), dt.date(2026, 11, 11)),
      [(dt.date(2026, 11, 10), dt.date(2026, 11, 11))],
      "un rango dentro de un mes no se parte")

igual(ex.meses_naturales(dt.date(2026, 11, 20), dt.date(2027, 1, 5)),
      [(dt.date(2026, 11, 20), dt.date(2026, 11, 30)),
       (dt.date(2026, 12, 1),  dt.date(2026, 12, 31)),
       (dt.date(2027, 1, 1),   dt.date(2027, 1, 5))],
      "el rango se corta en cada fin de mes, diciembre incluido")

igual(ex.meses_naturales(dt.date(2026, 11, 5), dt.date(2026, 11, 5)),
      [(dt.date(2026, 11, 5), dt.date(2026, 11, 5))],
      "un solo dia da un solo tramo")

# La ventana de refresco se ensancha hacia atras para alcanzar anulaciones de meses
# anteriores, pero nunca baja del piso de fecha_minima.
_cfg = {"refrescar_dias_atras": 45, "fecha_minima": "2026-11-01"}
igual(ex.ventana_refresco(_cfg, dt.date(2026, 12, 10), dt.date(2026, 12, 11)),
      (dt.date(2026, 11, 1), dt.date(2026, 12, 11)),
      "45 dias atras desde el 11-dic cae en octubre: lo recorta al piso")

igual(ex.ventana_refresco(_cfg, dt.date(2027, 3, 10), dt.date(2027, 3, 11)),
      (dt.date(2027, 1, 25), dt.date(2027, 3, 11)),
      "lejos del piso, se ensancha los 45 dias completos")

igual(ex.ventana_refresco({"refrescar_dias_atras": 0}, dt.date(2027, 3, 10), dt.date(2027, 3, 11)),
      (dt.date(2027, 3, 10), dt.date(2027, 3, 11)),
      "con 0 no se ensancha nada")

igual(ex.ventana_refresco(_cfg, dt.date(2026, 11, 1), dt.date(2027, 3, 11))[0],
      dt.date(2026, 11, 1),
      "un rango ya mas ancho que los 45 dias no se encoge")

# ---------------------------------------------------------------------------------------
if FALLOS:
    print("FALLARON %d comprobaciones:\n" % len(FALLOS))
    for f in FALLOS:
        print("  - " + f)
    sys.exit(1)
# --------------------------------------------------------------------------------------
# La guarda contra extracciones incompletas
# --------------------------------------------------------------------------------------
# Se prueba sustituyendo contar_en_d1 por una funcion de mentira: lo que importa aqui es
# la decision, no la llamada HTTP.

_real_contar = ex.contar_en_d1
_d = dt.date(2026, 12, 13)

def _con_d1(n_d1, n_sap, **extra_cfg):
    cfg = {"umbral_merma": 0.5, "minimo_para_comparar": 50}
    cfg.update(extra_cfg)
    ex.contar_en_d1 = lambda *a, **k: n_d1
    try:
        return ex.extraccion_creible(cfg, [None] * n_sap, _d, _d)
    finally:
        ex.contar_en_d1 = _real_contar

# El caso real que motivo todo esto: 11 movimientos donde D1 ya tenia 2.627.
try:
    _con_d1(2627, 11)
    raise AssertionError("la guarda dejo pasar una extraccion de 11 contra 2627 en D1")
except SystemExit as e:
    assert "sospechosamente pobre" in str(e)

# Una corrida normal: SAP trae lo mismo o algo mas que lo ya cargado.
assert _con_d1(2627, 2627) is True
assert _con_d1(2627, 4445) is True

# Justo en el limite del umbral no debe saltar.
assert _con_d1(1000, 500) is True
try:
    _con_d1(1000, 499)
    raise AssertionError("la guarda no salto por debajo del umbral")
except SystemExit:
    pass

# Sin una base razonable con que comparar, la prueba no opina.
assert _con_d1(10, 1) is True        # D1 por debajo de minimo_para_comparar
assert _con_d1(None, 1) is True      # no se pudo preguntar a D1
assert _con_d1(2627, 11, umbral_merma=0) is True   # desactivada a mano

print("OK: la guarda contra extracciones incompletas se comporta como debe.")

print("OK: todas las comprobaciones de parseo pasaron.")
