# -*- coding: utf-8 -*-
"""Lectura de los movimientos de SAP guardados en D1.

Los consumos de SAP no estan en AP1 ni en el portal: estan en la tabla sap_movimientos
de D1, que es donde los deja el extractor de MB51. Por eso esta pieza si pasa por el
worker, a diferencia del resto del reporte.

La clave sale de la variable de entorno DB_API_KEY; nunca se escribe en disco.
"""

import collections
from concurrent import futures
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://naturisa-proxy.parragajonathan965.workers.dev"
AGENTE = "naturisa-control-bodegas/1.0"

# Consumo y su anulacion. El 262 resta: lo consumido de verdad es el neto.
CONSUMO, ANULACION = "261", "262"

# El texto de cabecera trae el dia en que SE ALIMENTO, que no es la fecha contable:
# SAP contabiliza el consumo del dia D a las 23:40 del D+1. Comparar por la contable
# corre todo un dia y produce descuadres que no existen.
RX_FECHA_TEXTO = re.compile(r"(\d{2})/(\d{2})/(\d{4})")


class ErrorD1(Exception):
    pass


def _clave():
    k = os.environ.get("DB_API_KEY")
    if not k:
        raise ErrorD1("falta la variable de entorno DB_API_KEY")
    return k


def pedir(ruta, params=None, timeout=120, intentos=3):
    """Una peticion al worker, con reintentos.

    Se piden 85 materiales en paralelo, asi que un corte de conexion suelto es
    cuestion de tiempo; sin reintento tumbaba la consulta entera.
    """
    url = BASE + ruta + ("?" + urllib.parse.urlencode(params) if params else "")
    ultimo = None
    for intento in range(intentos):
        try:
            pet = urllib.request.Request(url, headers={
                "X-Api-Key": _clave(), "Accept-Encoding": "gzip", "User-Agent": AGENTE})
            with urllib.request.urlopen(pet, timeout=timeout) as r:
                crudo = r.read()
            if crudo[:2] == b"\x1f\x8b":
                crudo = gzip.decompress(crudo)
            return json.loads(crudo.decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as e:
            ultimo = e
            if intento + 1 < intentos:
                time.sleep(1.5 * (intento + 1))
    raise RuntimeError("D1 %s fallo tras %d intentos: %s" % (ruta, intentos, ultimo))


def fecha_de_alimentacion(mov):
    m = RX_FECHA_TEXTO.search(mov.get("texto_cabecera") or "")
    if m:
        return "%s-%s-%s" % (m.group(3), m.group(2), m.group(1))
    return (mov.get("fecha") or "")[:10]


def _de_un_material(material, desde, hasta):
    """Todas las filas de un material en la ventana, paginando."""
    filas, offset = [], 0
    while True:
        r = pedir("/db/sap-movimientos", {"desde": desde, "hasta": hasta,
                                          "material": material, "limite": 20000,
                                          "offset": offset})
        filas += r.get("data") or []
        if not r.get("hayMas"):
            return filas
        offset += 20000


def movimientos_consumo(materiales, fecha, dias_antes=3, dias_despues=4):
    """Movimientos CRUDOS de consumo de balanceado de un dia alimentado.

    Devuelve (filas, ultima_fecha_con_datos). Cada fila es el registro de
    sap_movimientos tal cual, con su `orden`, `almacen`, `material` y `cantidad`,
    mas la clave `_kg` ya con signo (el 262 resta) y `_dia` con la fecha alimentada.

    La ventana va mas atras y mas adelante de la fecha pedida porque lo que se
    filtra en D1 es la fecha CONTABLE: SAP contabiliza el consumo del dia D a las
    23:40 del dia D+1, asi que por fecha contable todo corre un dia.
    """
    dia = fecha if isinstance(fecha, str) else fecha.isoformat()
    import datetime as dt
    d = dt.date.fromisoformat(dia)
    desde = (d - dt.timedelta(days=dias_antes)).isoformat()
    hasta = (d + dt.timedelta(days=dias_despues)).isoformat()

    mats = sorted({str(m).strip() for m in materiales if str(m).strip()})
    crudas = []
    with futures.ThreadPoolExecutor(max_workers=8) as ex:
        for parte in ex.map(lambda m: _de_un_material(m, desde, hasta), mats):
            crudas += parte

    salida, ultima = [], ""
    for f in crudas:
        clase = (f.get("clase_movimiento") or "").strip()
        if clase not in (CONSUMO, ANULACION):
            continue
        fa = fecha_de_alimentacion(f)
        if fa > ultima:
            ultima = fa
        if fa != dia:
            continue
        f = dict(f)
        f["_dia"] = fa
        f["_kg"] = abs(float(f.get("cantidad") or 0)) * (-1 if clase == ANULACION else 1)
        f["_orden"] = (f.get("orden") or "").strip()
        f["_almacen"] = (f.get("almacen") or "").strip().upper()
        f["_material"] = (f.get("material") or "").strip()
        salida.append(f)
    return salida, ultima


def consumo_balanceado(materiales, fecha):
    """Kilos que SAP descargo por consumo, por bodega y material, en un dia alimentado.

    Devuelve ({(almacen, material): kg}, ultima_fecha_con_datos).
    """
    filas, ultima = movimientos_consumo(materiales, fecha)
    kg = collections.defaultdict(float)
    for f in filas:
        kg[(f["_almacen"], f["_material"])] += f["_kg"]
    return dict(kg), ultima


def consumo_por_dia(materiales, desde, hasta):
    """Kilos que SAP descargo por bodega y dia alimentado, en un rango.

    Devuelve ({(almacen, dia): kg}, ultima_fecha_con_datos). Sirve para ir hacia
    atras buscando que dia dejo de postearse, que es lo que explica que el saldo de
    una bodega no cuadre hoy.
    """
    import datetime as dt
    d0 = dt.date.fromisoformat(desde)
    d1_ = dt.date.fromisoformat(hasta)
    # La ventana contable se abre a los lados: SAP contabiliza el dia D el D+1.
    desde_c = (d0 - dt.timedelta(days=2)).isoformat()
    hasta_c = (d1_ + dt.timedelta(days=3)).isoformat()

    mats = sorted({str(m).strip() for m in materiales if str(m).strip()})
    crudas = []
    with futures.ThreadPoolExecutor(max_workers=8) as ex:
        for parte in ex.map(lambda m: _de_un_material(m, desde_c, hasta_c), mats):
            crudas += parte

    kg = collections.defaultdict(float)
    ultima = ""
    for f in crudas:
        clase = (f.get("clase_movimiento") or "").strip()
        if clase not in (CONSUMO, ANULACION):
            continue
        fa = fecha_de_alimentacion(f)
        if fa > ultima:
            ultima = fa
        if not (desde <= fa <= hasta):
            continue
        alm = (f.get("almacen") or "").strip().upper()
        signo = -1 if clase == ANULACION else 1
        kg[(alm, fa)] += abs(float(f.get("cantidad") or 0)) * signo
    return dict(kg), ultima
