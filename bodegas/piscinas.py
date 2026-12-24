# -*- coding: utf-8 -*-
"""Cruce por piscina del consumo de balanceado: AP1 contra SAP.

El puente es la ORDEN DE CONTROL:

    AP1 consumptions  ->  cycleCode             "RN-0011-0049"  (finca-piscina-ciclo)
    AP1 cycles        ->  controlOrderDocument  "200000000859"
    SAP (D1)          ->  sap_movimientos.orden "200000000859"

Dos caminos que parecen servir y no sirven:

  * El campo `order` del reporte de consumos de AP1 vale 454 para la piscina
    "A1-0454": es el numero de piscina, no la orden de SAP.
  * El catalogo control_order de Data Maestra va por detras de la realidad. El
    22/12/2026 le faltaba justo la orden del ciclo RN-0011-0049, que AP1 ya ensenaba
    y que SAP usaba desde el 19, y con el salian 149 filas "sin orden de control"
    que si la tenian. La orden la tiene el propio ciclo, y la tienen todos.

El dia se toma del texto de cabecera del movimiento ("AP1 Bal dd/mm/aaaa"), no de
la fecha contable: SAP contabiliza el consumo del dia D a las 23:40 del dia D+1.
"""
import collections
import logging

import ap1
import d1

log = logging.getLogger("bodegas")

TOLERANCIA_KG = 1.0

# Los estados, en el orden en que importan.
CUADRA = "cuadra"
SIN_POSTEO = "sin_posteo"
SIN_ORDEN = "sin_orden"
SOLO_SAP = "solo_sap"

ETIQUETAS = {
    CUADRA: "Cuadra",
    SIN_POSTEO: "SAP no lo descargo",
    SIN_ORDEN: "Ciclo sin orden de control",
    SOLO_SAP: "Solo en SAP",
}


def recolectar(token, fecha, filtro_fincas=None, incluir_todas=False, excluidas=None):
    """Una fila por piscina, ciclo y producto, con los kilos de los dos lados.

    Devuelve (filas, resumen). `resumen` trae los totales por estado y por finca,
    mas la ultima fecha que D1 alcanza, que es lo que decide si un cero de SAP
    significa "no se posteo" o solo "todavia no se ha bajado".
    """
    excluidas = set(excluidas or ())
    if filtro_fincas or incluir_todas:
        excluidas = set()

    subs = [s for s in ap1.sucursales(token) if s.get("codeSubsidiary")]
    if filtro_fincas:
        quiere = {f.strip().upper() for f in filtro_fincas}
        subs = [s for s in subs
                if str(s.get("codeSubsidiary") or "").upper() in quiere]
    elif excluidas:
        subs = [s for s in subs
                if str(s.get("codeSubsidiary") or "").upper() not in excluidas]

    items = ap1.items_balanceado(token)
    mat_de_item = {i.get("idItem"): str(i.get("codeSap") or "").strip() for i in items}
    nombre_de_mat = {}
    for i in items:
        c = str(i.get("codeSap") or "").strip()
        if c and c not in nombre_de_mat:
            nombre_de_mat[c] = (i.get("name") or "").strip()
    materiales = {m for m in mat_de_item.values() if m}

    # --- lado AP1: lo que se alimento ---
    crudas = ap1.consumos_piscina(token, subs, fecha)
    ap1_kg = collections.defaultdict(float)
    ficha = {}
    for f in crudas:
        mat = mat_de_item.get(f.get("productId"))
        if not mat:
            continue
        clave = (str(f.get("cycleCode") or "").strip(), mat)
        ap1_kg[clave] += float(f.get("kilograms") or 0)
        ficha.setdefault(clave, f)

    # --- la orden de control de cada ciclo ---
    # Se saca del propio ciclo, no del catalogo de Data Maestra, que va por detras.
    # Y si algun ciclo del dia no esta en lo guardado, se vuelve a pedir entero: mas
    # vale medio minuto que dar por "sin orden" un ciclo que si la tiene.
    orden_de_ciclo, ciclo_de_orden = ap1.ordenes_de_ciclo(token, subs)
    faltan = {c for c, _ in ap1_kg if c and c not in orden_de_ciclo}
    if faltan:
        log.info("%d ciclo(s) sin orden en lo guardado (%s…); pidiendo los ciclos de nuevo.",
                 len(faltan), ", ".join(sorted(faltan)[:3]))
        orden_de_ciclo, ciclo_de_orden = ap1.ordenes_de_ciclo(token, subs, forzar=True)
        faltan = {c for c, _ in ap1_kg if c and c not in orden_de_ciclo}
        if faltan:
            log.warning("Siguen sin orden %d ciclo(s): %s",
                        len(faltan), ", ".join(sorted(faltan)[:5]))

    # --- lado SAP: lo que se descargo ---
    movs, ultima_sap = d1.movimientos_consumo(materiales, fecha)
    sap_kg = collections.defaultdict(float)
    sap_docs = collections.defaultdict(set)
    huerfanos = collections.defaultdict(float)   # orden que no esta en el catalogo
    for m in movs:
        o = ciclo_de_orden.get(m["_orden"])
        if not o:
            huerfanos[(m["_almacen"], m["_orden"])] += m["_kg"]
            continue
        clave = (o["ciclo"], m["_material"])
        sap_kg[clave] += m["_kg"]
        sap_docs[clave].add(str(m.get("documento_material") or "").strip())

    fincas_pedidas = {str(s.get("codeSubsidiary") or "").upper() for s in subs}
    nombre_finca = {str(s.get("codeSubsidiary") or "").upper(): s.get("name") or ""
                    for s in subs}

    filas = []
    for clave in set(ap1_kg) | set(sap_kg):
        ciclo, mat = clave
        finca = ciclo.split("-")[0].upper() if ciclo else ""
        if finca not in fincas_pedidas:
            continue
        kg_ap1 = round(ap1_kg.get(clave, 0.0), 2)
        kg_sap = round(sap_kg.get(clave, 0.0), 2)
        orden = orden_de_ciclo.get(ciclo, "")
        f = ficha.get(clave) or {}

        if kg_ap1 == 0 and kg_sap != 0:
            estado = SOLO_SAP
        elif abs(kg_sap - kg_ap1) < TOLERANCIA_KG:
            estado = CUADRA
        elif not orden:
            estado = SIN_ORDEN
        else:
            estado = SIN_POSTEO

        partes = ciclo.split("-")
        filas.append({
            "finca": finca,
            "fincaNombre": nombre_finca.get(finca, finca),
            "piscina": f.get("poolCode") or ("-".join(partes[:2]) if len(partes) > 1 else ciclo),
            "ciclo": ciclo,
            "numeroCiclo": partes[2] if len(partes) > 2 else "",
            "orden": orden,
            "material": mat,
            "producto": (f.get("productName") or nombre_de_mat.get(mat, "") or "").strip(),
            "ap1": kg_ap1,
            "sap": kg_sap,
            "diferencia": round(kg_sap - kg_ap1, 2),
            "sacos": f.get("sacks") or 0,
            "ha": f.get("cycleHa") or 0,
            "documentos": sorted(x for x in sap_docs.get(clave, ()) if x)[:3],
            "estado": estado,
        })

    filas.sort(key=lambda r: (r["diferencia"], r["finca"], r["piscina"], r["producto"]))

    resumen = _resumir(filas, ultima_sap, fecha, huerfanos, nombre_finca)
    return filas, resumen


def _resumir(filas, ultima_sap, fecha, huerfanos, nombre_finca):
    por_estado = collections.defaultdict(lambda: {"filas": 0, "kg": 0.0})
    por_finca = {}
    piscinas = set()
    for r in filas:
        e = por_estado[r["estado"]]
        e["filas"] += 1
        e["kg"] += r["diferencia"]
        piscinas.add((r["finca"], r["piscina"]))

        f = por_finca.setdefault(r["finca"], {
            "finca": r["finca"], "nombre": nombre_finca.get(r["finca"], r["finca"]),
            "ap1": 0.0, "sap": 0.0, "diferencia": 0.0,
            "cuadran": 0, "descuadran": 0, "piscinas": set(),
        })
        f["ap1"] += r["ap1"]
        f["sap"] += r["sap"]
        f["diferencia"] += r["diferencia"]
        f["piscinas"].add(r["piscina"])
        if r["estado"] == CUADRA:
            f["cuadran"] += 1
        else:
            f["descuadran"] += 1

    lista = []
    for f in por_finca.values():
        f = dict(f, piscinas=len(f["piscinas"]))
        for k in ("ap1", "sap", "diferencia"):
            f[k] = round(f[k], 2)
        lista.append(f)
    lista.sort(key=lambda x: x["diferencia"])

    return {
        "fecha": fecha,
        "ultimaSap": ultima_sap,
        "alcanza": bool(ultima_sap) and ultima_sap >= fecha,
        "estados": {k: {"filas": v["filas"], "kg": round(v["kg"], 2)}
                    for k, v in por_estado.items()},
        "fincas": lista,
        "piscinas": len(piscinas),
        "totalAp1": round(sum(r["ap1"] for r in filas), 2),
        "totalSap": round(sum(r["sap"] for r in filas), 2),
        "totalDif": round(sum(r["diferencia"] for r in filas), 2),
        "huerfanas": sorted(
            ({"almacen": k[0], "orden": k[1], "kg": round(v, 2)}
             for k, v in huerfanos.items()), key=lambda x: -abs(x["kg"]))[:40],
        "huerfanasKg": round(sum(huerfanos.values()), 2),
        "huerfanasN": len(huerfanos),
    }
