# -*- coding: utf-8 -*-
"""Busca consumos de balanceado que AP1 registro y SAP no tiene (o al reves), por dia y piscina.

El problema que resuelve: los saldos de balanceado no cuadran. AP1 anota lo que se
alimento cada dia en cada piscina; SAP lo descarga del inventario con un movimiento 261.
Si un dia-piscina esta en AP1 y no llego a SAP, el stock de SAP queda alto para siempre y
el costo nunca se carga al ciclo.

COMO SE CRUZAN LAS DOS PUNTAS. No comparten clave: AP1 habla de ciclos y piscinas, SAP
habla de ordenes de control y materiales. El puente son tres tablas que ya estan en D1:

    consumo_balanceado        (AP1)   id_ciclo + fecha + id_producto -> kilogramos
    orden_control             (puente) orden_control -> id_ciclo, sucursal, piscina
    balanceado_tipos          (puente) id_producto  -> codigo_sap (material)
    sap_movimientos           (SAP)   orden + material + fecha -> cantidad

Y la fecha: el movimiento de SAP NO se compara por su fecha de contabilizacion, sino por
la que trae en el texto de cabecera, "AP1 Bal dd/mm/aaaa", que es el dia que de verdad se
alimento. Comprobado sobre noviembre y diciembre de 2026: los 43.920 movimientos 261/262
de balanceado traen ese texto, y en 69 de ellos la contabilizacion entro un dia o mas
tarde que la alimentacion. Comparar por fecha contable inventaria 69 descuadres que no
existen.

Las anulaciones (262) se restan del 261 del mismo dia-piscina-producto: no se cuentan
aparte, se netean.

Uso:
    python validar_balanceado_sap.py                          (noviembre y diciembre)
    python validar_balanceado_sap.py --desde 2026-11-01 --hasta 2026-11-30
    python validar_balanceado_sap.py --cache                  (reusa lo ya descargado)

Solo lee: no escribe en D1, no toca SAP.
"""

import argparse
import collections
import datetime as dt
import gzip
import json
import logging
import os
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import extractor_mb51 as ex
from validar_d1_vs_ap1 import hoja, AZUL, ROJO, AMBAR, VERDE, BLANCO

AQUI = os.path.dirname(os.path.abspath(__file__))
DIR_SALIDA = os.path.join(AQUI, "validaciones")
DIR_CACHE = os.path.join(AQUI, "estado", "cache_balanceado")
AGENTE = "naturisa-validador-balanceado/1.0"

log = logging.getLogger("balanceado")

# Diferencia en kg a partir de la cual un dia-piscina se considera descuadrado. Un saco
# son 25 kg; medio kilo es ruido de redondeo, no un consumo que falte.
TOLERANCIA_KG = 1.0

# Clases de movimiento del consumo de balanceado contra orden de control.
CONSUMO, ANULACION = "261", "262"

RX_FECHA_TEXTO = re.compile(r"(\d{2})/(\d{2})/(\d{4})")


def preparar_logging():
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.setLevel(logging.INFO)
    log.addHandler(sh)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# --------------------------------------------------------------------------------------
# Acceso a D1
# --------------------------------------------------------------------------------------

def base_url(cfg):
    return cfg["url_sync"].replace("/db/sap-movimientos/sync", "")


def pedir(cfg, ruta, params=None):
    url = base_url(cfg) + ruta
    if params:
        url += "?" + urllib.parse.urlencode(params)
    pet = urllib.request.Request(url, headers={
        "X-Api-Key": cfg["api_key"], "User-Agent": AGENTE, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(pet, timeout=int(cfg["timeout_http"])) as r:
        crudo = r.read()
    if crudo[:2] == b"\x1f\x8b":
        crudo = gzip.decompress(crudo)
    return json.loads(crudo.decode("utf-8"))


def cache_json(nombre, usar_cache, produce):
    ruta = os.path.join(DIR_CACHE, nombre)
    if usar_cache and os.path.exists(ruta):
        log.info("  (de cache) %s", nombre)
        with open(ruta, "r", encoding="utf-8") as f:
            return json.load(f)
    datos = produce()
    os.makedirs(DIR_CACHE, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False)
    return datos


def balanceado_de_ap1(cfg, usar_cache):
    """consumo_balanceado entero, piscina por piscina.

    La tabla completa no se puede pedir de un tiron: son ~88 MB y el worker se queda sin
    aire a mitad de la respuesta. Por piscina son ~60 KB, asi que se pide en paralelo."""
    def bajar():
        piscinas = pedir(cfg, "/db/piscinas")["data"]
        log.info("Bajando consumo_balanceado de %d piscinas...", len(piscinas))
        filas = []

        def una(p):
            for intento in (1, 2, 3):
                try:
                    return pedir(cfg, "/db/consumo-balanceado",
                                 {"idPiscina": p["id_piscina"]})["data"]
                except Exception as e:
                    if intento == 3:
                        log.warning("Piscina %s: %s", p["id_piscina"], e)
                        return []
            return []

        with ThreadPoolExecutor(max_workers=8) as pool:
            for i, trozo in enumerate(pool.map(una, piscinas), start=1):
                filas += trozo
                if i % 300 == 0:
                    log.info("  %d/%d piscinas, %d filas...", i, len(piscinas), len(filas))
        return filas

    return cache_json("consumo_balanceado.json", usar_cache, bajar)


def balanceado_de_sap(cfg, materiales, desde, hasta, usar_cache):
    """Movimientos de SAP de los materiales de balanceado, por fecha de contabilizacion.

    La ventana va mas atras de lo pedido porque lo que se compara es la fecha de
    alimentacion del texto de cabecera, y esa puede ser anterior a la contabilizacion."""
    def bajar():
        filas = []
        for m in materiales:
            offset = 0
            while True:
                d = pedir(cfg, "/db/sap-movimientos",
                          {"desde": desde.isoformat(), "hasta": hasta.isoformat(),
                           "material": m, "limite": 20000, "offset": offset})
                filas += d["data"]
                if not d.get("hayMas"):
                    break
                offset += 20000
            log.info("  material %s: %d filas acumuladas", m, len(filas))
        return filas

    return cache_json("sap_balanceado_%s_%s.json" % (desde, hasta), usar_cache, bajar)


# --------------------------------------------------------------------------------------
# Normalizacion
# --------------------------------------------------------------------------------------

def fecha_de_alimentacion(mov):
    """La del texto 'AP1 Bal dd/mm/aaaa'. Si no viene, la de contabilizacion."""
    m = RX_FECHA_TEXTO.search(mov.get("texto_cabecera") or "")
    if m:
        return "%s-%s-%s" % (m.group(3), m.group(2), m.group(1))
    return (mov.get("fecha") or "")[:10]


def kg(valor):
    try:
        return abs(float(valor or 0))
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------------------
# El cruce
# --------------------------------------------------------------------------------------

def cruzar(ap1_filas, sap_filas, tipos, ordenes, ciclos, desde, hasta):
    """Devuelve el detalle por dia-piscina-producto y los casos que no se pueden comparar."""
    por_sap = {t["codigo_sap"]: t for t in tipos if t.get("codigo_sap")}
    por_producto = {t["id_producto"]: t for t in tipos}
    d, h = desde.isoformat(), hasta.isoformat()

    # --- AP1 ---
    ap1 = collections.defaultdict(lambda: {"kg": 0.0, "sacos": 0.0})
    sin_ciclo_ap1 = []
    for r in ap1_filas:
        fecha = (r.get("fecha") or "")[:10]
        if not (d <= fecha <= h):
            continue
        if not r.get("id_ciclo"):
            sin_ciclo_ap1.append(r)
            continue
        celda = ap1[(r["id_ciclo"], fecha, r.get("id_producto"))]
        celda["kg"] += kg(r.get("kilogramos"))
        celda["sacos"] += kg(r.get("sacos"))
        celda["piscina"] = r.get("nombre_piscina")
        celda["id_piscina"] = r.get("id_piscina")
        celda["codigo_ciclo"] = r.get("codigo_ciclo")
        celda["producto"] = r.get("nombre_producto")

    # --- SAP ---
    sap = collections.defaultdict(lambda: {"kg": 0.0, "docs": set(), "ordenes": set()})
    sin_orden_conocida = collections.defaultdict(lambda: {"kg": 0.0, "filas": 0})
    sin_orden_en_mov = []
    for r in sap_filas:
        clase = (r.get("clase_movimiento") or "").strip()
        if clase not in (CONSUMO, ANULACION):
            continue
        fecha = fecha_de_alimentacion(r)
        if not (d <= fecha <= h):
            continue
        orden = (r.get("orden") or "").strip()
        if not orden:
            sin_orden_en_mov.append(r)
            continue
        oc = ordenes.get(orden)
        if not oc:
            c = sin_orden_conocida[(orden, fecha)]
            c["kg"] += kg(r.get("cantidad")) * (-1 if clase == ANULACION else 1)
            c["filas"] += 1
            c["material"] = r.get("material")
            c["descripcion"] = r.get("descripcion")
            continue
        tipo = por_sap.get((r.get("material") or "").strip())
        id_producto = tipo["id_producto"] if tipo else None
        celda = sap[(oc["id_ciclo"], fecha, id_producto)]
        # La anulacion resta: lo que quedo consumido de verdad es el neto.
        celda["kg"] += kg(r.get("cantidad")) * (-1 if clase == ANULACION else 1)
        celda["docs"].add(r.get("documento_material"))
        celda["ordenes"].add(orden)
        celda["almacen"] = r.get("almacen")

    # Ciclos que tienen orden de control. Sin orden, SAP no puede tener ese consumo
    # atado al ciclo: es un hueco de AP1, no un consumo que falte contabilizar, y
    # mezclarlos haria ruido justo en lo que se esta buscando.
    ciclos_con_orden = {o.get("id_ciclo") for o in ordenes.values()}

    # --- union ---
    filas = []
    for clave in sorted(set(ap1) | set(sap), key=lambda c: (c[1], str(c[0]), str(c[2]))):
        id_ciclo, fecha, id_producto = clave
        a = ap1.get(clave, {})
        s = sap.get(clave, {})
        ciclo = ciclos.get(id_ciclo, {})
        kg_ap1, kg_sap = round(a.get("kg", 0.0), 2), round(s.get("kg", 0.0), 2)
        dif = round(kg_sap - kg_ap1, 2)
        tiene_orden = id_ciclo in ciclos_con_orden
        if kg_sap == 0 and kg_ap1 > 0:
            estado = "FALTA EN SAP" if tiene_orden else "SIN ORDEN DE CONTROL"
        elif kg_ap1 == 0 and kg_sap != 0:
            estado = "SOLO EN SAP"
        elif abs(dif) > TOLERANCIA_KG:
            estado = "DIFIERE"
        else:
            estado = "CUADRA"
        tipo = por_producto.get(id_producto, {})
        filas.append({
            "estado": estado, "fecha": fecha,
            "sucursal": ciclo.get("codigo_sucursal"),
            "piscina": a.get("piscina") or ciclo.get("nombre_piscina"),
            "codigo_ciclo": a.get("codigo_ciclo") or ciclo.get("codigo_ciclo"),
            "id_ciclo": id_ciclo,
            "producto": a.get("producto") or tipo.get("nombre_producto"),
            "material_sap": tipo.get("codigo_sap"),
            "kg_ap1": kg_ap1, "kg_sap": kg_sap, "diferencia_kg": dif,
            "sacos_ap1": round(a.get("sacos", 0.0), 2),
            "ordenes": ", ".join(sorted(s.get("ordenes", []))),
            "documentos": ", ".join(sorted(x for x in s.get("docs", []) if x)),
        })

    extras = {
        "sin_ciclo_ap1": sin_ciclo_ap1,
        "sin_orden_en_mov": sin_orden_en_mov,
        "orden_desconocida": [dict(v, orden_control=k[0], fecha=k[1])
                              for k, v in sorted(sin_orden_conocida.items())],
    }
    return filas, extras


def por_dia_piscina(filas):
    """Agrega el detalle por producto a dia-piscina, que es como se mira el faltante."""
    acum = collections.OrderedDict()
    for f in filas:
        clave = (f["fecha"], f["id_ciclo"])
        a = acum.setdefault(clave, {
            "fecha": f["fecha"], "sucursal": f["sucursal"], "piscina": f["piscina"],
            "codigo_ciclo": f["codigo_ciclo"], "id_ciclo": f["id_ciclo"],
            "kg_ap1": 0.0, "kg_sap": 0.0, "sacos_ap1": 0.0,
            "productos": set(), "ordenes": set(), "estados": set(),
        })
        a["kg_ap1"] += f["kg_ap1"]
        a["kg_sap"] += f["kg_sap"]
        a["sacos_ap1"] += f["sacos_ap1"]
        if f["producto"]:
            a["productos"].add(f["producto"])
        for o in (f["ordenes"] or "").split(", "):
            if o:
                a["ordenes"].add(o)
        a["estados"].add(f["estado"])

    salida = []
    for a in acum.values():
        kg_ap1, kg_sap = round(a["kg_ap1"], 2), round(a["kg_sap"], 2)
        dif = round(kg_sap - kg_ap1, 2)
        if kg_sap == 0 and kg_ap1 > 0:
            estado = "SIN ORDEN DE CONTROL" if a["estados"] == {"SIN ORDEN DE CONTROL"} \
                else "FALTA EN SAP"
        elif kg_ap1 == 0 and kg_sap != 0:
            estado = "SOLO EN SAP"
        elif abs(dif) > TOLERANCIA_KG:
            estado = "DIFIERE"
        else:
            estado = "CUADRA"
        salida.append({
            "estado": estado, "fecha": a["fecha"], "sucursal": a["sucursal"],
            "piscina": a["piscina"], "codigo_ciclo": a["codigo_ciclo"],
            "id_ciclo": a["id_ciclo"], "kg_ap1": kg_ap1, "kg_sap": kg_sap,
            "diferencia_kg": dif, "sacos_ap1": round(a["sacos_ap1"], 2),
            "productos": ", ".join(sorted(a["productos"])),
            "ordenes": ", ".join(sorted(a["ordenes"])),
        })
    return salida


def noches_sin_posteo(dias):
    """Agrupa los faltantes por sucursal y dia: es la lista que hay que mandar a reprocesar.

    Se llama 'noche' porque el consumo del dia D lo postea AP1 en SAP a las 23:40 del D+1:
    un dia-sucursal entero sin consumo es una noche en que ese posteo no corrio. Visto en
    los datos: esos dias la sucursal SI tiene sus traspasos 313/315 de balanceado, y NO hay
    ningun documento registrado la noche siguiente. O sea, falta el posteo, no la bajada."""
    acum = collections.defaultdict(lambda: {"piscinas": 0, "kg_ap1": 0.0, "kg_sap": 0.0,
                                            "piscinas_con_sap": 0})
    for f in dias:
        # Los ciclos sin orden de control NO entran: ahi SAP si contabiliza, lo que
        # falta es el mapeo orden->ciclo, y mezclarlos haria parecer que la sucursal
        # lleva meses sin postear. Tienen su propia hoja.
        if f["estado"] not in ("FALTA EN SAP", "DIFIERE"):
            continue
        a = acum[(f["sucursal"] or "?", f["fecha"])]
        a["piscinas"] += 1
        a["kg_ap1"] += f["kg_ap1"]
        a["kg_sap"] += f["kg_sap"]
        if f["kg_sap"] != 0:
            a["piscinas_con_sap"] += 1

    salida = []
    for (suc, fecha), a in sorted(acum.items(), key=lambda x: (-x[1]["kg_ap1"] + x[1]["kg_sap"],)):
        salida.append({
            "sucursal": suc, "fecha": fecha,
            "piscinas_afectadas": a["piscinas"],
            "de_ellas_con_algo_en_sap": a["piscinas_con_sap"],
            "kg_ap1": round(a["kg_ap1"], 2),
            "kg_sap": round(a["kg_sap"], 2),
            "kg_sin_contabilizar": round(a["kg_ap1"] - a["kg_sap"], 2),
            "tipo": "noche entera sin posteo" if a["piscinas_con_sap"] == 0
                    else "posteo parcial",
        })
    return salida


def cortes_por_sucursal(sap_filas, dias, desde, hasta):
    """Sucursales que dejaron de contabilizar el consumo de balanceado en SAP.

    Se mira por el prefijo del almacen (GO09 -> GO), NO por la orden de control: asi
    tambien se ven las sucursales cuyos ciclos no estan en orden_control, que son
    justamente las que el cruce por orden no puede evaluar.

    Que una sucursal deje de aparecer no se confunde con que no se haya bajado el dia:
    se comprueba que ESA sucursal si tenga otros movimientos esos dias. Si los tiene y
    el 261 de balanceado no esta, el hueco es de SAP, no de la bajada."""
    d, h = desde.isoformat(), hasta.isoformat()
    bal = collections.defaultdict(set)
    otros = collections.defaultdict(set)
    for r in sap_filas:
        alm = (r.get("almacen") or "")[:2]
        if not alm:
            continue
        fecha = fecha_de_alimentacion(r)
        if not (d <= fecha <= h):
            continue
        if (r.get("clase_movimiento") or "") == CONSUMO:
            bal[alm].add(fecha)
        else:
            otros[alm].add(r.get("fecha"))

    kg_despues = collections.defaultdict(float)
    dias_despues = collections.defaultdict(int)
    ultimo = {a: max(f) for a, f in bal.items() if f}

    for f in dias:
        suc = f["sucursal"]
        if suc and suc in ultimo and f["fecha"] > ultimo[suc] and f["kg_ap1"] > 0:
            kg_despues[suc] += f["kg_ap1"]
            dias_despues[suc] += 1

    # Hasta que dia es razonable exigir consumo. No vale 'hasta': el documento del dia D
    # lo contabiliza SAP a ultima hora del D+1, asi que los ultimos uno o dos dias estan
    # vacios para TODAS las sucursales y no significan nada. El corte se mide contra el
    # ultimo dia en que la mayoria de las sucursales si tiene consumo.
    porfecha = collections.Counter()
    for suc, fechas in bal.items():
        for f in fechas:
            porfecha[f] += 1
    if porfecha:
        tope = max(porfecha.values())
        referencia = max(f for f, n in porfecha.items() if n >= tope * 0.5)
    else:
        referencia = h

    salida = []
    for suc, ult in sorted(ultimo.items(), key=lambda x: x[1]):
        if ult >= referencia:
            continue
        otros_despues = sorted(x for x in otros.get(suc, set()) if x and x > ult)
        salida.append({
            "sucursal": suc,
            "ultimo_dia_con_consumo_en_sap": ult,
            "dias_piscina_sin_contabilizar": dias_despues.get(suc, 0),
            "kg_alimentados_despues_segun_ap1": round(kg_despues.get(suc, 0.0), 2),
            "tiene_otros_movimientos_despues":
                "si (%d dias)" % len(otros_despues) if otros_despues else "no",
            "veredicto": "SAP dejo de recibir el consumo" if otros_despues
                         else "revisar: tampoco hay otros movimientos",
        })
    return salida, referencia


def marcar_dias_incompletos(dias, detalle, umbral=0.5):
    """Separa 'este dia no bajo' de 'a esta piscina le falta el consumo'.

    Por que hace falta: el documento de balanceado del dia D lo contabiliza SAP a ultima
    hora del dia D+1 (comprobado: 43.788 de 43.920 movimientos entran con un dia de
    desfase, cerca de las 23:40). La bajada de MB51 corre a mediodia con una ventana de
    pocos dias, asi que si ningun barrido posterior vuelve a leer la fecha contable D, ese
    dia entero se queda fuera de D1 para siempre.

    Eso no es un consumo que falte en SAP: es un dia que no se bajo. Y si no se separan,
    siete dias asi aportan miles de 'faltantes' que tapan los de verdad, que son los que
    aparecen sueltos en un dia por lo demas normal."""
    pis_ap1 = collections.Counter()
    pis_sap = collections.Counter()
    for f in dias:
        if f["kg_ap1"] > 0:
            pis_ap1[f["fecha"]] += 1
        if f["kg_sap"] != 0:
            pis_sap[f["fecha"]] += 1

    sospechosos = {}
    for fecha, n in pis_ap1.items():
        cobertura = (pis_sap.get(fecha, 0) / n) if n else 1.0
        if cobertura < umbral:
            sospechosos[fecha] = cobertura

    for lista in (dias, detalle):
        for f in lista:
            if f["estado"] == "FALTA EN SAP" and f["fecha"] in sospechosos:
                f["estado"] = "DIA SIN BAJAR A D1"

    return [{"fecha": f,
             "piscinas_en_ap1": pis_ap1[f],
             "piscinas_en_sap": pis_sap.get(f, 0),
             "cobertura": round(c * 100, 1),
             "kg_ap1": round(sum(x["kg_ap1"] for x in dias if x["fecha"] == f), 2),
             "kg_sap": round(sum(x["kg_sap"] for x in dias if x["fecha"] == f), 2)}
            for f, c in sorted(sospechosos.items())]


def totales_por_dia(dias):
    acum = collections.OrderedDict()
    for f in dias:
        a = acum.setdefault(f["fecha"], {
            "fecha": f["fecha"], "kg_ap1": 0.0, "kg_sap": 0.0,
            "piscinas_ap1": 0, "piscinas_sap": 0, "faltan_en_sap": 0,
            "solo_en_sap": 0, "difieren": 0, "sin_orden": 0,
            "dia_sin_bajar": 0})
        a["kg_ap1"] += f["kg_ap1"]
        a["kg_sap"] += f["kg_sap"]
        a["piscinas_ap1"] += 1 if f["kg_ap1"] > 0 else 0
        a["piscinas_sap"] += 1 if f["kg_sap"] != 0 else 0
        if f["estado"] == "FALTA EN SAP":
            a["faltan_en_sap"] += 1
        elif f["estado"] == "SOLO EN SAP":
            a["solo_en_sap"] += 1
        elif f["estado"] == "DIFIERE":
            a["difieren"] += 1
        elif f["estado"] == "SIN ORDEN DE CONTROL":
            a["sin_orden"] += 1
        elif f["estado"] == "DIA SIN BAJAR A D1":
            a["dia_sin_bajar"] += 1
    for a in acum.values():
        a["kg_ap1"] = round(a["kg_ap1"], 2)
        a["kg_sap"] = round(a["kg_sap"], 2)
        a["diferencia_kg"] = round(a["kg_sap"] - a["kg_ap1"], 2)
    return list(acum.values())


# --------------------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------------------

from openpyxl import Workbook
from openpyxl.styles import Font

COLS_DIA = ["estado", "fecha", "sucursal", "piscina", "codigo_ciclo", "id_ciclo",
            "kg_ap1", "kg_sap", "diferencia_kg", "sacos_ap1", "productos", "ordenes"]
COLS_DET = ["estado", "fecha", "sucursal", "piscina", "codigo_ciclo", "id_ciclo",
            "producto", "material_sap", "kg_ap1", "kg_sap", "diferencia_kg",
            "sacos_ap1", "ordenes", "documentos"]


def escribir_excel(ruta, cab, dias, detalle, totales, extras, resumen,
                   dias_flojos, cortes, noches, limite):
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"
    ws.append(["Balanceado: lo que AP1 alimento vs lo que SAP descargo"])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([])
    for etiqueta, valor in cab:
        ws.append([etiqueta, valor])
    ws.append([])
    for bloque, filas_bloque in resumen:
        ws.append([bloque, "", ""])
        for celda in ws[ws.max_row]:
            celda.fill = AZUL
            celda.font = BLANCO
        for fila in filas_bloque:
            ws.append(list(fila))
            if len(fila) > 2 and fila[2] in ("revisar", "ojo"):
                ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color="C00000")
        ws.append([])
    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 16

    faltan = [f for f in dias if f["estado"] == "FALTA EN SAP"]
    sin_bajar = [f for f in dias if f["estado"] == "DIA SIN BAJAR A D1"]
    difieren = [f for f in dias if f["estado"] == "DIFIERE"]
    solo_sap = [f for f in dias if f["estado"] == "SOLO EN SAP"]
    sin_orden = [f for f in dias if f["estado"] == "SIN ORDEN DE CONTROL"]

    hoja(wb, "Noches sin posteo", ["sucursal", "fecha", "tipo", "piscinas_afectadas",
                                  "de_ellas_con_algo_en_sap", "kg_ap1", "kg_sap",
                                  "kg_sin_contabilizar"], noches, None, ROJO)
    hoja(wb, "Sucursales cortadas", ["sucursal", "ultimo_dia_con_consumo_en_sap",
                                    "dias_piscina_sin_contabilizar",
                                    "kg_alimentados_despues_segun_ap1",
                                    "tiene_otros_movimientos_despues", "veredicto"],
         cortes, None, ROJO)
    hoja(wb, "Dias que no bajaron", ["fecha", "piscinas_en_ap1", "piscinas_en_sap",
                                    "cobertura", "kg_ap1", "kg_sap"], dias_flojos,
         None, ROJO)
    hoja(wb, "Faltan en SAP", COLS_DIA, faltan, limite, ROJO)
    hoja(wb, "Detalle dias sin bajar", COLS_DIA, sin_bajar, limite, AMBAR)
    hoja(wb, "Difieren en kg", COLS_DIA, difieren, limite, AMBAR)
    hoja(wb, "Solo en SAP", COLS_DIA, solo_sap, limite, AMBAR)
    hoja(wb, "Sin orden de control", COLS_DIA, sin_orden, limite, AMBAR)
    hoja(wb, "Totales por dia", ["fecha", "kg_ap1", "kg_sap", "diferencia_kg",
                                 "piscinas_ap1", "piscinas_sap", "faltan_en_sap",
                                 "solo_en_sap", "difieren", "sin_orden"], totales)
    hoja(wb, "Todo dia y piscina", COLS_DIA, dias, limite)
    hoja(wb, "Detalle por producto", COLS_DET,
         [f for f in detalle if f["estado"] != "CUADRA"], limite)
    if extras["orden_desconocida"]:
        hoja(wb, "Orden fuera de catalogo", ["orden_control", "fecha", "kg", "filas",
                                             "material", "descripcion"],
             extras["orden_desconocida"], limite, AMBAR)

    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    wb.save(ruta)


def escribir_excel_diferencias(ruta, cab, dias):
    """Version corta: solo los dia-ciclo que no cuadran, y de cuanto es la diferencia.

    Una fila por dia y ciclo. El motivo esta porque no todas las diferencias se arreglan
    igual: el posteo que no corrio hay que reprocesarlo en AP1, y el ciclo sin orden de
    control se arregla completando el mapeo, no tocando SAP."""
    MOTIVOS = {
        "FALTA EN SAP": "SAP no tiene el consumo de ese dia",
        "DIFIERE": "los dos lo tienen, con distinta cantidad",
        "SOLO EN SAP": "SAP lo tiene y AP1 no",
        "SIN ORDEN DE CONTROL": "ciclo sin orden de control: no se puede cruzar",
        "DIA SIN BAJAR A D1": "ese dia no se bajo de SAP todavia",
    }
    filas = []
    for f in dias:
        if f["estado"] == "CUADRA":
            continue
        filas.append({
            "fecha": f["fecha"], "sucursal": f["sucursal"], "piscina": f["piscina"],
            "ciclo": f["codigo_ciclo"], "id_ciclo": f["id_ciclo"],
            "orden_control": f["ordenes"],
            "kg_ap1": f["kg_ap1"], "kg_sap": f["kg_sap"],
            "diferencia_kg": f["diferencia_kg"],
            "motivo": MOTIVOS.get(f["estado"], f["estado"]),
        })
    filas.sort(key=lambda x: (x["fecha"], x["sucursal"] or "", x["ciclo"] or ""))

    por_ciclo = collections.OrderedDict()
    for f in filas:
        a = por_ciclo.setdefault(f["id_ciclo"], {
            "sucursal": f["sucursal"], "piscina": f["piscina"], "ciclo": f["ciclo"],
            "id_ciclo": f["id_ciclo"], "dias_con_diferencia": 0,
            "primer_dia": f["fecha"], "ultimo_dia": f["fecha"],
            "kg_ap1": 0.0, "kg_sap": 0.0})
        a["dias_con_diferencia"] += 1
        a["primer_dia"] = min(a["primer_dia"], f["fecha"])
        a["ultimo_dia"] = max(a["ultimo_dia"], f["fecha"])
        a["kg_ap1"] += f["kg_ap1"]
        a["kg_sap"] += f["kg_sap"]
    resumen_ciclo = []
    for a in por_ciclo.values():
        a["kg_ap1"] = round(a["kg_ap1"], 2)
        a["kg_sap"] = round(a["kg_sap"], 2)
        a["diferencia_kg"] = round(a["kg_sap"] - a["kg_ap1"], 2)
        resumen_ciclo.append(a)
    resumen_ciclo.sort(key=lambda x: x["diferencia_kg"])

    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"
    ws.append(["Diferencias de balanceado AP1 vs SAP"])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([])
    for etiqueta, valor in cab:
        ws.append([etiqueta, valor])
    ws.append([])
    ws.append(["Dia-ciclo con diferencia", len(filas)])
    ws.append(["Ciclos afectados", len(resumen_ciclo)])
    ws.append(["Kilos de diferencia (SAP - AP1)",
               round(sum(f["diferencia_kg"] for f in filas), 2)])
    ws.column_dimensions["A"].width = 40
    ws.column_dimensions["B"].width = 26

    hoja(wb, "Diferencias por dia y ciclo",
         ["fecha", "sucursal", "piscina", "ciclo", "id_ciclo", "orden_control",
          "kg_ap1", "kg_sap", "diferencia_kg", "motivo"], filas, None, ROJO)
    hoja(wb, "Total por ciclo",
         ["sucursal", "piscina", "ciclo", "id_ciclo", "dias_con_diferencia",
          "primer_dia", "ultimo_dia", "kg_ap1", "kg_sap", "diferencia_kg"],
         resumen_ciclo, None, AMBAR)

    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    wb.save(ruta)
    return len(filas), len(resumen_ciclo)


# --------------------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Consumos de balanceado de AP1 que no estan en SAP, por dia y piscina.")
    ap.add_argument("--desde", default="2026-11-01")
    ap.add_argument("--hasta", help="por defecto, hoy")
    ap.add_argument("--cache", action="store_true",
                    help="reusa lo descargado antes en estado/cache_balanceado")
    ap.add_argument("--salida")
    ap.add_argument("--max-detalle", type=int, default=200000)
    ap.add_argument("--solo-diferencias", action="store_true",
                    help="Excel corto: una fila por dia y ciclo que no cuadra, con el "
                         "monto de la diferencia. Sin las hojas de diagnostico.")
    args = ap.parse_args()

    preparar_logging()
    cfg = ex.cargar_config(exigir_envio=True)
    desde = dt.date.fromisoformat(args.desde)
    hasta = dt.date.fromisoformat(args.hasta) if args.hasta else dt.date.today()
    log.info("Balanceado: %s .. %s", desde, hasta)

    log.info("Catalogos...")
    tipos = pedir(cfg, "/db/balanceado-tipos")["data"]
    materiales = sorted({t["codigo_sap"] for t in tipos if t.get("codigo_sap")})
    ordenes = {o["orden_control"]: o for o in pedir(cfg, "/db/orden-control")["data"]}
    ciclos = {c["id_ciclo"]: c for c in pedir(cfg, "/db/ciclos")["data"]}
    log.info("  %d productos (%d con material SAP), %d ordenes de control, %d ciclos.",
             len(tipos), len(materiales), len(ordenes), len(ciclos))

    ap1_filas = balanceado_de_ap1(cfg, args.cache)
    log.info("AP1: %d filas de consumo_balanceado en total.", len(ap1_filas))

    # Diez dias de colchon hacia atras: un consumo alimentado el 1 y contabilizado el 5
    # tiene fecha contable 5 pero fecha de alimentacion 1, y se compara por la segunda.
    sap_filas = balanceado_de_sap(cfg, materiales, desde - dt.timedelta(days=10), hasta,
                                  args.cache)
    log.info("SAP: %d movimientos de materiales de balanceado.", len(sap_filas))

    detalle, extras = cruzar(ap1_filas, sap_filas, tipos, ordenes, ciclos, desde, hasta)
    dias = por_dia_piscina(detalle)
    dias_flojos = marcar_dias_incompletos(dias, detalle)
    totales = totales_por_dia(dias)
    cortes, dia_referencia = cortes_por_sucursal(sap_filas, dias, desde, hasta)
    noches = noches_sin_posteo(dias)
    if dias_flojos:
        log.warning("%d dia(s) bajaron a medias o no bajaron: %s", len(dias_flojos),
                    ", ".join("%s (%s%% de las piscinas)" % (d["fecha"], d["cobertura"])
                              for d in dias_flojos))

    cuenta = collections.Counter(f["estado"] for f in dias)
    kg_ap1 = round(sum(f["kg_ap1"] for f in dias), 2)
    kg_sap = round(sum(f["kg_sap"] for f in dias), 2)
    kg_faltan = round(sum(f["kg_ap1"] for f in dias if f["estado"] == "FALTA EN SAP"), 2)
    kg_dif = round(sum(f["diferencia_kg"] for f in dias if f["estado"] == "DIFIERE"), 2)
    kg_sin_orden = round(sum(f["kg_ap1"] for f in dias
                             if f["estado"] == "SIN ORDEN DE CONTROL"), 2)
    kg_sin_bajar = round(sum(f["kg_ap1"] for f in dias
                             if f["estado"] == "DIA SIN BAJAR A D1"), 2)

    # Por sucursal, para saber donde mirar primero.
    por_suc = collections.defaultdict(lambda: [0, 0.0])
    for f in dias:
        if f["estado"] == "FALTA EN SAP":
            por_suc[f["sucursal"] or "?"][0] += 1
            por_suc[f["sucursal"] or "?"][1] += f["kg_ap1"]
    top = sorted(por_suc.items(), key=lambda x: -x[1][1])[:15]

    resumen = [
        ("Kilos", [
            ("Alimentado segun AP1", kg_ap1),
            ("Descargado en SAP (261 menos 262)", kg_sap),
            ("Diferencia (SAP - AP1)", round(kg_sap - kg_ap1, 2),
             "revisar" if abs(kg_sap - kg_ap1) > TOLERANCIA_KG else ""),
            ("  de los cuales, dia-piscina sin nada en SAP", kg_faltan,
             "revisar" if kg_faltan else ""),
            ("  de los cuales, diferencias de cantidad", kg_dif,
             "revisar" if kg_dif else ""),
            ("  de los cuales, dias que no bajaron a D1", kg_sin_bajar,
             "ojo" if kg_sin_bajar else ""),
            ("  de los cuales, ciclos sin orden de control", kg_sin_orden),
        ]),
        ("Dia-piscina", [
            ("Cuadran", cuenta["CUADRA"]),
            ("FALTAN EN SAP", cuenta["FALTA EN SAP"],
             "revisar" if cuenta["FALTA EN SAP"] else ""),
            ("Difieren en kg", cuenta["DIFIERE"], "revisar" if cuenta["DIFIERE"] else ""),
            ("Solo en SAP (no estan en AP1)", cuenta["SOLO EN SAP"],
             "revisar" if cuenta["SOLO EN SAP"] else ""),
            ("Sin orden de control (no comparables)", cuenta["SIN ORDEN DE CONTROL"]),
            ("En un dia que no bajo a D1 (no es faltante de SAP)",
             cuenta["DIA SIN BAJAR A D1"], "ojo" if cuenta["DIA SIN BAJAR A D1"] else ""),
        ]),
        ("Dias que no bajaron completos a D1",
         [(d["fecha"], "%s%% de las piscinas" % d["cobertura"],
           "%s kg sin bajar" % round(d["kg_ap1"] - d["kg_sap"], 2))
          for d in dias_flojos] or [("ninguno", "", "")]),
        ("Noches enteras sin posteo (sucursal, dia)",
         [(n["sucursal"] + " " + n["fecha"], "%s piscinas" % n["piscinas_afectadas"],
           "%s kg" % n["kg_sin_contabilizar"])
          for n in noches if n["tipo"] == "noche entera sin posteo"][:20]
         or [("ninguna", "", "")]),
        ("Sucursales que dejaron de contabilizar en SAP",
         [(c["sucursal"], "ultimo dia %s" % c["ultimo_dia_con_consumo_en_sap"],
           "%s kg despues" % c["kg_alimentados_despues_segun_ap1"])
          for c in cortes] or [("ninguna", "", "")]),
        ("Donde faltan mas kilos", [(suc, round(v[1], 2), "%d dia-piscina" % v[0])
                                    for suc, v in top] or [("nada", 0, "")]),
    ]

    cab = [
        ("Generado", dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
        ("Rango", "%s a %s" % (desde, hasta)),
        ("AP1", "consumo_balanceado (feedcontrol)"),
        ("SAP", "sap_movimientos 261/262 de los %d materiales de balanceado" % len(materiales)),
        ("Fecha que se compara", "la del texto 'AP1 Bal dd/mm/aaaa', no la contable"),
        ("Tolerancia", "%s kg" % TOLERANCIA_KG),
        ("Ultimo dia ya contabilizado en SAP", dia_referencia),
        ("", "SAP contabiliza el consumo del dia D a las 23:40 del D+1: "
             "los dias posteriores a ese aun no son exigibles."),
    ]

    salida = args.salida or os.path.join(
        DIR_SALIDA, ("diferencias_balanceado_%s_%s_%s.xlsx" if args.solo_diferencias
                     else "balanceado_ap1_vs_sap_%s_%s_%s.xlsx")
        % (desde.strftime("%Y%m%d"), hasta.strftime("%Y%m%d"),
           dt.datetime.now().strftime("%H%M")))
    if args.solo_diferencias:
        n_filas, n_ciclos = escribir_excel_diferencias(salida, cab, dias)
        log.info("%d dia-ciclo con diferencia, en %d ciclos.", n_filas, n_ciclos)
    else:
        escribir_excel(salida, cab, dias, detalle, totales, extras, resumen,
                       dias_flojos, cortes, noches, args.max_detalle)

    log.info("AP1 %s kg vs SAP %s kg  ->  diferencia %s kg", kg_ap1, kg_sap,
             round(kg_sap - kg_ap1, 2))
    log.info("Dia-piscina: %d cuadran | %d FALTAN EN SAP (%s kg) | %d difieren | "
             "%d solo en SAP | %d sin orden | %d en dias que no bajaron (%s kg)",
             cuenta["CUADRA"], cuenta["FALTA EN SAP"], kg_faltan, cuenta["DIFIERE"],
             cuenta["SOLO EN SAP"], cuenta["SIN ORDEN DE CONTROL"],
             cuenta["DIA SIN BAJAR A D1"], kg_sin_bajar)
    for c in cortes:
        log.warning("Sucursal %s: ultimo consumo de balanceado en SAP el %s; despues AP1 "
                    "alimento %s kg y %s", c["sucursal"],
                    c["ultimo_dia_con_consumo_en_sap"],
                    c["kg_alimentados_despues_segun_ap1"],
                    "SI hay otros movimientos suyos en SAP" if
                    c["tiene_otros_movimientos_despues"].startswith("si")
                    else "tampoco hay otros movimientos suyos")
    log.info("Excel: %s", os.path.abspath(salida))
    return 0


if __name__ == "__main__":
    sys.exit(main())
