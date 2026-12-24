# -*- coding: utf-8 -*-
"""Cliente directo de AP1 / portal, sin pasar por el worker de Cloudflare.

Las credenciales salen de cloudflare-worker\\.dev.vars (AP1_USER / AP1_PASS). Nunca
se escriben en disco ni se imprimen: solo viajan en el login.
"""

import datetime as dt
import gzip
import json
import logging
from concurrent import futures
import re
import os
import time
import urllib.error
import urllib.parse
import urllib.request

GATEWAY  = "https://gateway.naturisa.com.ec"
AUTH_URL = GATEWAY + "/bff/web/ap1/security/api/auth"
CODE_APP = "55ab9cb4-c887-4f42-98ec-b90470be6613"
API_BASE = GATEWAY + "/bff/web/ap1/backoffice/api"
FEEDING  = GATEWAY + "/bff/mobile/feedcontrol/balanceado/api/report/feeding_general"
PORTAL   = GATEWAY + "/bff/web/portal/backoffice/api"

AGENTE = "naturisa-control-bodegas/1.0"
AQUI = os.path.dirname(os.path.abspath(__file__))
DIR_CACHE = os.path.join(AQUI, "cache")
RUTA_SECRETOS = os.path.join(AQUI, "..", "cloudflare-worker", ".dev.vars")

# Los materiales de balanceado son los items de este tipo en el catalogo del portal.
# Comprobado contra los 8 codigos que salen en el reporte a mano: todos caen aqui.
TIPO_ITEM_BALANCEADO = 1

# La bodega de produccion de cada finca es la que termina en 09 Y es de este tipo.
# Ojo: hay DOS bodegas con el mismo codigo (p. ej. A109 es "AL1 Produccion" tipo 10 y
# "BM Acualit 1" tipo 31). La de tipo 31 responde stock 0 para todo; la buena es la 10.
TIPO_BODEGA_PRODUCCION = 10


log = logging.getLogger("bodegas")


class ErrorAp1(Exception):
    pass


def _secretos(ruta=None):
    ruta = ruta or RUTA_SECRETOS
    if not os.path.exists(ruta):
        raise ErrorAp1("no encuentro %s: ahi viven AP1_USER y AP1_PASS" % ruta)
    d = {}
    with open(ruta, encoding="utf-8") as f:
        for linea in f:
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                k, v = linea.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    # Una variable de entorno, si esta, manda sobre el archivo.
    for k in ("AP1_USER", "AP1_PASS"):
        if os.environ.get(k):
            d[k] = os.environ[k]
    if not d.get("AP1_USER") or not d.get("AP1_PASS"):
        raise ErrorAp1("faltan AP1_USER o AP1_PASS")
    return d


def _http(url, token=None, metodo="GET", cuerpo=None, timeout=120, intentos=3):
    datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
    cab = {"Accept": "application/json", "User-Agent": AGENTE, "Accept-Encoding": "gzip"}
    if datos:
        cab["Content-Type"] = "application/json"
    if token:
        cab["Authorization"] = "Bearer " + token
    ultimo = None
    for intento in range(1, intentos + 1):
        try:
            pet = urllib.request.Request(url, data=datos, headers=cab, method=metodo)
            with urllib.request.urlopen(pet, timeout=timeout) as r:
                crudo = r.read()
            if crudo[:2] == b"\x1f\x8b":
                crudo = gzip.decompress(crudo)
            return json.loads(crudo.decode("utf-8"))
        except Exception as e:
            ultimo = e
            if intento < intentos:
                time.sleep(1.5 * intento)
    raise ErrorAp1("%s %s fallo tras %d intentos: %s" % (metodo, url.split("?")[0],
                                                         intentos, ultimo))


def login():
    s = _secretos()
    j = _http(AUTH_URL, metodo="POST", cuerpo={
        "userName": s["AP1_USER"], "password": s["AP1_PASS"],
        "codeApplication": CODE_APP, "includeUserInfo": True})
    if j.get("code") != 200 or not (j.get("data") or {}).get("token"):
        raise ErrorAp1("login AP1 rechazado (code=%s)" % j.get("code"))
    return j["data"]["token"]


def _lista(j):
    """Las respuestas vienen como {data:[...]} o {data:{data:[...]}} segun el endpoint."""
    d = j.get("data")
    if isinstance(d, dict):
        d = d.get("data")
    return d or []


def get(token, url, params=None):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    return _http(url, token)


def _cache(nombre, horas, produce):
    os.makedirs(DIR_CACHE, exist_ok=True)
    ruta = os.path.join(DIR_CACHE, nombre)
    if os.path.exists(ruta) and (time.time() - os.path.getmtime(ruta)) < horas * 3600:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    datos = produce()
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False)
    return datos


# ---------------------------------------------------------------- catalogos

def sucursales(token):
    """Las fincas de AP1, con su codigo de dos letras (A1, BF, GO...)."""
    def bajar():
        return _lista(get(token, API_BASE + "/subsidiaries", [("pageSize", "200")]))
    return _cache("sucursales.json", 24, bajar)


def bodegas(token):
    """Todas las bodegas del portal."""
    def bajar():
        return _lista(get(token, PORTAL + "/warehouse", [("PageSize", "1000")]))
    return _cache("bodegas.json", 24, bajar)


def items_balanceado(token):
    """Catalogo de balanceado: idItem -> codigo SAP, nombre y unidad.

    El catalogo entero son ~20.000 items y unos 12 MB, asi que se guarda en disco:
    cambia de mes en mes, no de hora en hora."""
    def bajar():
        todos = _lista(get(token, PORTAL + "/item", [("companyId", "1"), ("PageSize", "50000")]))
        return [{"idItem": i["idItem"], "codeSap": str(i.get("codeSap") or "").strip(),
                 "name": i.get("name") or "", "um": i.get("baseUnitMsrAb") or ""}
                for i in todos if i.get("itemTypeId") == TIPO_ITEM_BALANCEADO]
    return _cache("items_balanceado.json", 24, bajar)


def bodega_de_finca(bods, codigo_finca):
    """La bodega de produccion (XX09, tipo 10) de una finca. None si no tiene."""
    code = (codigo_finca or "").strip().upper() + "09"
    iguales = [b for b in bods if str(b.get("code") or "").upper() == code]
    if not iguales:
        return None
    exactas = [b for b in iguales if b.get("warehouseTypeId") == TIPO_BODEGA_PRODUCCION]
    return (exactas or iguales)[0]


# ---------------------------------------------------------------- datos del dia

# Como los nombra AP1 en el reporte general; el nombre es el que viaja, no el codigo.
MURO, TOLVA, VOLEO = "Saldo Muro", "Saldo Tolva", "Consumo Voleo"
CONSUMO = "Consumo"
TIPOS_NEGOCIO = ("WallBalance", "HopperBalance", "VoleoConsumption")


def reporte_general(token, id_sucursal, fecha):
    """Saldo Muro, Saldo Tolva y Consumo Voleo de una finca, por producto, en un dia.

    groupBy=product devuelve groupKey = idItem del portal, que es lo que permite
    atarlo al codigo SAP. Un groupBy que el API no conoce NO da error: contesta un
    unico total, asi que no vale pasarle cualquier cosa."""
    sp = [("subsidiaryIds", str(id_sucursal))]
    sp += [("businessTypes", b) for b in TIPOS_NEGOCIO]
    sp += [("initDate", fecha), ("endDate", fecha), ("timeGranularity", "day"),
           ("valueOptions", "kg"), ("groupBy", "product"), ("PageSize", "500")]
    filas = _lista(get(token, FEEDING, sp))
    salida = {}
    for f in filas:
        clave = f.get("groupKey")
        if clave is None:
            continue
        celda = salida.setdefault(int(clave), {MURO: 0.0, TOLVA: 0.0, VOLEO: 0.0,
                                               "nombre": f.get("groupValue") or ""})
        tipo = f.get("businessType")
        if tipo in celda:
            celda[tipo] += float(f.get("kilograms") or 0)
    return salida


def consumo_dia(token, id_sucursal, fecha):
    """Kilos alimentados por una finca en un dia, por producto (businessType Consumption).

    Es la pieza que cierra el cuadre: SAP todavia no ha descontado el consumo del dia
    anterior cuando se mira el saldo, asi que ese consumo sigue contado como existencia.
    Comprobado el 2026-12-21 contra las 30 fincas: con esta columna, 20 dan diferencia
    exactamente cero; sin ella, ninguna."""
    sp = [("subsidiaryIds", str(id_sucursal)), ("businessTypes", "Consumption"),
          ("initDate", fecha), ("endDate", fecha), ("timeGranularity", "day"),
          ("valueOptions", "kg"), ("groupBy", "product"), ("PageSize", "500")]
    salida = {}
    for f in _lista(get(token, FEEDING, sp)):
        clave = f.get("groupKey")
        if clave is None:
            continue
        salida[int(clave)] = salida.get(int(clave), 0.0) + float(f.get("kilograms") or 0)
    return salida


def stock_sap(token, bodega, ids_item):
    """Saldo EN VIVO de SAP en una bodega. No tiene fecha: es el de este momento."""
    if not ids_item:
        return {}
    cuerpo = [{"itemId": i, "warehouseId": bodega["idWarehouse"],
               "warehouseCode": bodega["code"]} for i in ids_item]
    j = _http(PORTAL + "/item/stock", token, metodo="POST", cuerpo=cuerpo)
    salida = {}
    for z in j.get("data") or []:
        iid = z.get("itemId")
        salida[iid] = salida.get(iid, 0.0) + float(z.get("quantity") or 0)
    return salida


CONSUMOS = GATEWAY + "/bff/mobile/feedcontrol/balanceado/api/report/consumptions"
ORDENES = GATEWAY + "/bff/web/datamaestra/backoffice/api/general/control_order"

# Un ciclo se nombra FINCA-PISCINA-CICLO, p.ej. "CR-0107-0016". Es lo que la orden
# de control guarda en su campo `description`, y el puente con SAP: el movimiento de
# SAP trae la orden (`110000006777`) y la orden trae el ciclo.
RX_CICLO = re.compile(r"^([A-Z0-9]{2})-([A-Z0-9]{3,4})-(\d{4})$")


def ordenes_control(token, horas=24):
    """Catalogo de ordenes de control de Data Maestra.

    NO SIRVE PARA EL CRUCE y esta aqui solo para consultarlo. Va por detras de la
    realidad: el 22/12/2026 le faltaba la orden 200000000859 del ciclo RN-0011-0049,
    que AP1 ya mostraba y que SAP llevaba usando desde el 19. Con el catalogo salian
    149 filas "sin orden de control" que si la tenian. La fuente buena es el propio
    ciclo: ver ordenes_de_ciclo().
    """
    def produce():
        todas, pag = [], 1
        while True:
            d = _lista(get(token, ORDENES, [("PageSize", "500"), ("PageNumber", str(pag))]))
            if not d:
                break
            todas.extend(d)
            if len(d) < 500:
                break
            pag += 1
            if pag > 80:
                break
        return todas

    crudas = _cache("ordenes_control", horas, produce)
    salida = {}
    for o in crudas:
        code = str(o.get("code") or "").strip()
        desc = str(o.get("description") or "").strip()
        if not code:
            continue
        m = RX_CICLO.match(desc)
        salida[code] = {
            "orden": code,
            "ciclo": desc if m else "",
            "finca": m.group(1) if m else "",
            "piscina": "%s-%s" % (m.group(1), m.group(2)) if m else "",
            "numeroCiclo": m.group(3) if m else "",
            "centroCosto": o.get("costCenter") or "",
            "descripcion": desc,
        }
    return salida


def ordenes_por_ciclo(ordenes):
    """Vuelta al reves: {codigo de ciclo: orden}. Si un ciclo tiene mas de una orden
    se queda con la mayor, que es la ultima emitida."""
    por = {}
    for code, o in ordenes.items():
        c = o["ciclo"]
        if c and (c not in por or code > por[c]):
            por[c] = code
    return por


def consumos_piscina(token, sucursales_, fecha):
    """Kilos alimentados por piscina y producto en un dia, segun AP1.

    Trae cycleCode, poolCode, productId y kilograms. Se pide finca por finca porque
    con todas las fincas en un solo subsidiaryIds el gateway contesta HTTP 400.
    """
    dia = fecha if isinstance(fecha, str) else fecha.isoformat()

    def una(sb):
        try:
            return _lista(get(token, CONSUMOS, [
                ("subsidiaryIds", str(sb.get("idSubsidiary"))),
                ("initDate", dia), ("endDate", dia), ("PageSize", "2000")]))
        except ErrorAp1 as e:
            log.warning("consumos de %s fallaron: %s", sb.get("codeSubsidiary"), e)
            return []

    filas = []
    with futures.ThreadPoolExecutor(max_workers=6) as ex:
        for parte in ex.map(una, sucursales_):
            filas += parte
    return filas


CICLOS = API_BASE + "/cycles"


def _ciclos_crudos(token, sucursales_):
    """Todos los ciclos de todas las fincas. Unos 45.000, y ~30 s de reloj."""
    def una(sb):
        try:
            return _lista(get(token, CICLOS, [("subsidiaryIds", str(sb.get("idSubsidiary"))),
                                              ("PageSize", "5000")]))
        except ErrorAp1 as e:
            log.warning("ciclos de %s fallaron: %s", sb.get("codeSubsidiary"), e)
            return []

    filas = []
    with futures.ThreadPoolExecutor(max_workers=6) as ex:
        for parte in ex.map(una, sucursales_):
            filas += parte
    return filas


def ordenes_de_ciclo(token, sucursales_, horas=4, forzar=False):
    """La orden de control de cada ciclo, segun el propio ciclo.

    Devuelve (por_ciclo, por_orden):
        por_ciclo  {"RN-0011-0049": "200000000859"}
        por_orden  {"200000000859": {"ciclo", "finca", "piscina", "numeroCiclo"}}

    Esta es la fuente buena. El campo es `controlOrderDocument` y lo traen los 45.179
    ciclos, sin uno solo vacio: es justo lo que la ficha del ciclo ensena en pantalla
    bajo "Control". El catalogo control_order de Data Maestra va por detras y deja
    ciclos sin resolver; ver ordenes_control().

    Se guarda en disco unas horas porque cuesta medio minuto. Quien lo use debe
    comprobar que los ciclos que le interesan estan, y volver a pedirlo con
    forzar=True si falta alguno: asi un ciclo recien creado no se da por "sin orden".
    """
    def produce():
        return _ciclos_crudos(token, sucursales_)

    crudos = produce() if forzar else _cache("ciclos", horas, produce)
    if forzar:
        try:
            with open(os.path.join(DIR_CACHE, "ciclos"), "w", encoding="utf-8") as f:
                json.dump(crudos, f, ensure_ascii=False)
        except OSError:
            pass

    por_ciclo, por_orden = {}, {}
    for c in crudos:
        cc = str(c.get("cycleCode") or "").strip()
        o = str(c.get("controlOrderDocument") or "").strip()
        if not cc or not o:
            continue
        por_ciclo[cc] = o
        m = RX_CICLO.match(cc)
        por_orden[o] = {
            "ciclo": cc,
            "finca": m.group(1) if m else cc.split("-")[0],
            "piscina": "%s-%s" % (m.group(1), m.group(2)) if m else cc,
            "numeroCiclo": m.group(3) if m else "",
        }
    return por_ciclo, por_orden


def consumo_rango(token, sucursales_, desde, hasta, ids_item=None):
    """Kilos alimentados por finca y dia, en un rango. {(codigo finca, dia): kg}.

    Una sola llamada por finca: feeding_general acepta un rango con
    timeGranularity=day, asi que no hace falta pedir dia por dia.

    `ids_item` acota a unos productos concretos, y hay que pasarlo siempre que esto
    se vaya a comparar contra SAP. Sin acotar, AP1 suma TODO lo alimentado y SAP solo
    los 85 materiales de balanceado, y la resta inventa faltantes que no existen: en
    la prueba del 22/12/2026, Inducam salia con 6.675 kg de hueco teniendo el saldo
    cuadrado en cero.
    """
    quiere = set(ids_item) if ids_item else None

    def una(sb):
        cod = str(sb.get("codeSubsidiary") or "").strip().upper()
        try:
            filas = _lista(get(token, FEEDING, [
                ("subsidiaryIds", str(sb.get("idSubsidiary"))),
                ("businessTypes", "Consumption"),
                ("initDate", desde), ("endDate", hasta),
                ("timeGranularity", "day"), ("valueOptions", "kg"),
                ("groupBy", "product"), ("PageSize", "5000")]))
        except ErrorAp1 as e:
            log.warning("consumo por dia de %s fallo: %s", cod, e)
            return cod, []
        return cod, filas

    salida = {}
    with futures.ThreadPoolExecutor(max_workers=6) as ex:
        for cod, filas in ex.map(una, sucursales_):
            for f in filas:
                dia = str(f.get("periodStart") or "")[:10]
                if not dia:
                    continue
                if quiere is not None and f.get("groupKey") not in quiere:
                    continue
                salida[(cod, dia)] = salida.get((cod, dia), 0.0) + float(
                    f.get("kilograms") or 0)
    return salida
