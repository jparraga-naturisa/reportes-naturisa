# -*- coding: utf-8 -*-
"""Control de bodegas de produccion: saldo SAP contra muro, tolva y voleo de AP1.

Por cada finca y cada material de balanceado:

    SAP      saldo EN VIVO de la bodega de produccion (XX09) en el portal de SAP
    MURO     Saldo Muro      del reporte general de AP1, del dia pedido
    TOLVA    Saldo Tolva     idem
    VOLEO    Consumo Voleo   idem
    CONSUMO  lo alimentado el DIA ANTERIOR, que SAP aun no ha descontado
    DIFERENCIA = SAP - (MURO + TOLVA + VOLEO + CONSUMO)

El consumo del dia anterior entra en la resta porque, cuando se mira el saldo, SAP
todavia no lo ha dado de baja: sigue contado como existencia en la bodega. Comprobado
el 2026-12-21 sobre las 30 fincas: con esa columna 20 cierran en cero exacto.

Todo sale directo de AP1 y del portal; no pasa por el worker ni por D1.

UNA ADVERTENCIA QUE IMPORTA: el saldo de SAP no tiene fecha, es el de este instante.
Las otras tres columnas si son del dia que se pida. Pedir un dia pasado compara el
stock de hoy contra los movimientos de entonces, y la diferencia no significa nada.
Por eso el reporte avisa cuando la fecha no es la de hoy.

  python control_bodegas.py                      # hoy, todas las fincas
  python control_bodegas.py --fecha 2026-12-20
  python control_bodegas.py --finca A1,A2,BF
"""

import argparse
import datetime as dt
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import ap1
import d1
import piscinas

AQUI = os.path.dirname(os.path.abspath(__file__))
DIR_SALIDA = os.path.join(AQUI, "reportes")
log = logging.getLogger("bodegas")

MESES = ["ENE","FEB","MAR","ABR","MAY","JUN","JUL","AGO","SEP","OCT","NOV","DIC"]

# Fincas que no van en el control de bodegas: existen en AP1 y tienen bodega 09, pero no
# operan balanceado propio y salen siempre en cero, que es ruido en una hoja que se mira
# buscando diferencias. Nombrarlas en --finca las vuelve a traer.
FINCAS_EXCLUIDAS = {
    "NF": "Naturisa Biofina",
    "NS": "Naturisa Biosuper",
    "NC": "Coaque NC",
}


def preparar_logging():
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%H:%M:%S"))
    log.setLevel(logging.INFO)
    log.addHandler(h)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def fecha_larga(f):
    d = dt.date.fromisoformat(f)
    return "%02d-%s-%d" % (d.day, MESES[d.month - 1], d.year)


def recolectar(token, fecha, filtro_fincas=None, incluir_todas=False):
    """Una fila por finca y material, con las cuatro cantidades."""
    subs = ap1.sucursales(token)
    bods = ap1.bodegas(token)
    items = ap1.items_balanceado(token)
    por_item = {i["idItem"]: i for i in items}
    ids_item = [i["idItem"] for i in items]
    log.info("%d fincas, %d bodegas, %d materiales de balanceado.",
             len(subs), len(bods), len(items))

    destino = []
    for s in subs:
        cod = (s.get("codeSubsidiary") or "").strip().upper()
        if not cod or (s.get("type") or "").upper() != "FINCA":
            continue
        if filtro_fincas and cod not in filtro_fincas:
            continue
        # La exclusion no se aplica si la piden por nombre: pedirla explicitamente es
        # una decision, y el reporte no deberia discutirla.
        if cod in FINCAS_EXCLUIDAS and not incluir_todas and not filtro_fincas:
            continue
        bod = ap1.bodega_de_finca(bods, cod)
        if not bod:
            log.warning("  %-4s %-22s sin bodega %s09: se omite", cod, s.get("name"), cod)
            continue
        destino.append((s, bod))
    destino.sort(key=lambda x: (x[0].get("name") or ""))
    omitidas = sorted(FINCAS_EXCLUIDAS.values()) if not (incluir_todas or filtro_fincas) else []
    log.info("%d fincas con bodega de produccion.%s", len(destino),
             ("  (fuera: %s)" % ", ".join(omitidas)) if omitidas else "")

    ayer = (dt.date.fromisoformat(fecha) - dt.timedelta(days=1)).isoformat()
    desde = (dt.date.fromisoformat(ayer) - dt.timedelta(days=DIAS_ATRAS - 1)).isoformat()

    # Que dia dejo de postearse. El saldo de SAP no baja hasta que el consumo se
    # contabiliza, asi que una bodega que hoy no cuadra lo arrastra de algun dia
    # concreto: se compara dia a dia, AP1 contra SAP, hacia atras.
    codigos_sap = sorted({i["codeSap"] for i in items if i.get("codeSap")})
    try:
        sap_dia, ultima_sap = d1.consumo_por_dia(codigos_sap, desde, ayer)
    except Exception as e:
        log.warning("No se pudo leer el consumo de SAP en D1: %s", e)
        sap_dia, ultima_sap = {}, ""
    try:
        ap1_dia = ap1.consumo_rango(token, [s for s, _ in destino], desde, ayer,
                                    ids_item=ids_item)
    except Exception as e:
        log.warning("No se pudo leer el consumo por dia de AP1: %s", e)
        ap1_dia = {}
    log.info("Consumo dia a dia del %s al %s. D1 llega hasta el %s.",
             desde, ayer, ultima_sap or "?")

    def una(par):
        s, bod = par
        try:
            rep = ap1.reporte_general(token, s["idSubsidiary"], fecha)
            con = ap1.consumo_dia(token, s["idSubsidiary"], ayer)
            stk = ap1.stock_sap(token, bod, ids_item)
            return s, bod, rep, stk, con, None
        except Exception as e:
            return s, bod, {}, {}, {}, str(e)

    grupos = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for s, bod, rep, stk, con, err in pool.map(una, destino):
            cod = (s.get("codeSubsidiary") or "").strip().upper()
            alm = (bod.get("code") or "").strip().upper()
            if err:
                log.error("  %-4s %-22s %s", cod, s.get("name"), err)
            filas = []
            for iid in set(list(rep.keys()) + list(con.keys())
                           + [i for i, v in stk.items() if v]):
                r = rep.get(iid, {})
                cat = por_item.get(iid, {})
                sap = round(float(stk.get(iid, 0.0)), 2)
                muro = round(r.get(ap1.MURO, 0.0), 2)
                tolva = round(r.get(ap1.TOLVA, 0.0), 2)
                voleo = round(r.get(ap1.VOLEO, 0.0), 2)
                consumo = round(float(con.get(iid, 0.0)), 2)
                cod_sap = cat.get("codeSap") or ""
                if not (sap or muro or tolva or voleo or consumo):
                    continue
                filas.append({
                    "codigo": cod_sap,
                    "producto": cat.get("name") or r.get("nombre") or "(%s)" % iid,
                    "idItem": iid, "um": cat.get("um") or "Kg",
                    "sap": sap, "muro": muro, "tolva": tolva, "voleo": voleo,
                    "consumo": consumo,
                    "diferencia": round(sap - (muro + tolva + voleo + consumo), 2),
                })
            filas.sort(key=lambda x: (x["codigo"] or "zzz", x["producto"]))
            grupos.append({
                "codigo": cod, "nombre": s.get("name") or cod,
                "bodega": bod.get("code"), "idBodega": bod.get("idWarehouse"),
                "error": err, "filas": filas,
                "totales": {k: round(sum(f[k] for f in filas), 2) for k in
                            ("sap", "muro", "tolva", "voleo", "consumo", "diferencia")},
            })
    grupos.sort(key=lambda g: g["nombre"])
    for g in grupos:
        g["ayer"] = ayer
        g["desde"] = desde
        g["ultimaSap"] = ultima_sap
        g["dias"] = dias_descuadrados(g["codigo"], g["bodega"], desde, ayer,
                                      ap1_dia, sap_dia, ultima_sap)
    return grupos


# Cuantos dias hacia atras se busca el descuadre. Tres semanas cubren de sobra el
# tiempo que un posteo tarda en reclamarse, sin encarecer la consulta.
DIAS_ATRAS = 30


# Un saco son 25 kg. Un resto menor que eso, despues de compensar, es ruido de redondeo.
SACO_KG = 25.0
# Cuantos dias alrededor se busca la contrapartida de un posteo mal fechado.
VECINDAD = 5


def dias_descuadrados(cod_finca, bodega, desde, hasta, ap1_dia, sap_dia, ultima_sap):
    """Los dias en que SAP no descargo lo que AP1 alimento, del mas reciente al mas viejo.

    Hay dos cosas que se parecen y no son lo mismo, y confundirlas llena el reporte de
    falsas alarmas:

      * Un dia **mal fechado**: a Roblemar le faltaban 13.725 kg el 24/11 y le sobraban
        13.675 el 25/11. No falta nada; el posteo quedo con fecha del dia siguiente.
        Por eso un sobrante compensa a un faltante de los dias de al lado.
      * Un dia **sin postear**: Roblemar del 13/12 en adelante, con SAP en cero limpio y
        sin sobrante que lo compense en ningun lado. Esto si hay que reclamarlo.

    Y aparte, los dias que D1 todavia no alcanza: de esos no se sabe nada aun, asi que
    van en `sinBajar` y no se suman a lo que falta.
    """
    alm = (bodega or "").strip().upper()
    dias = []
    d = dt.date.fromisoformat(desde)
    tope = dt.date.fromisoformat(hasta)
    while d <= tope:
        dias.append(d.isoformat())
        d += dt.timedelta(days=1)

    # hueco positivo = SAP descargo de menos; negativo = descargo de mas
    hueco, sobra = {}, {}
    sin_bajar = []
    for dia in dias:
        a = round(ap1_dia.get((cod_finca, dia), 0.0), 2)
        b = round(sap_dia.get((alm, dia), 0.0), 2)
        if a <= 0 and b <= 0:
            continue
        if ultima_sap and dia > ultima_sap:
            if a - b >= 1:
                sin_bajar.append({"dia": dia, "ap1": a, "sap": b, "falta": round(a - b, 2)})
            continue
        g = round(a - b, 2)
        if g >= 1:
            hueco[dia] = {"dia": dia, "ap1": a, "sap": b, "falta": g}
        elif g <= -1:
            sobra[dia] = -g

    # Cada faltante se cancela con los sobrantes de los dias vecinos, empezando por el
    # dia siguiente, que es donde cae un posteo fechado tarde.
    for dia in sorted(hueco):
        h = hueco[dia]
        base = dt.date.fromisoformat(dia)
        vecinos = []
        for k in range(1, VECINDAD + 1):
            vecinos.append((base + dt.timedelta(days=k)).isoformat())
            vecinos.append((base - dt.timedelta(days=k)).isoformat())
        for v in vecinos:
            if h["falta"] < SACO_KG:
                break
            disponible = sobra.get(v, 0.0)
            if disponible <= 0:
                continue
            usado = min(disponible, h["falta"])
            sobra[v] = round(disponible - usado, 2)
            h["falta"] = round(h["falta"] - usado, 2)
            h["compensado"] = round(h.get("compensado", 0.0) + usado, 2)

    faltan = [h for h in hueco.values() if h["falta"] >= SACO_KG]
    faltan.sort(key=lambda x: x["dia"], reverse=True)
    sin_bajar.sort(key=lambda x: x["dia"], reverse=True)
    return {"faltan": faltan, "sinBajar": sin_bajar,
            "kgFaltan": round(sum(x["falta"] for x in faltan), 2),
            "kgSinBajar": round(sum(x["falta"] for x in sin_bajar), 2)}


# --------------------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------------------

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

NEGRO = PatternFill("solid", fgColor="1A1A1A")
GRIS  = PatternFill("solid", fgColor="F2F2F2")
FINA  = Side(style="thin", color="BFBFBF")
BORDE = Border(left=FINA, right=FINA, top=FINA, bottom=FINA)
MILES = "#,##0"


def ddmm(dia):
    """2026-12-18 -> 18/12."""
    return "%s/%s" % (dia[8:10], dia[5:7])


def texto_dias(g, tope=4):
    """Que dias explican el descuadre de esta bodega, en una linea.

    Es la respuesta a "la diferencia me dice cuanto, pero no de que dia".
    """
    d = g.get("dias") or {}
    faltan, sin_bajar = d.get("faltan") or [], d.get("sinBajar") or []
    dif = g["totales"]["diferencia"]
    partes = []

    if faltan:
        dias = [ddmm(x["dia"]) for x in faltan[:tope]]
        if len(faltan) > tope:
            dias.append("y %d más" % (len(faltan) - tope))
        partes.append("%s (%s kg)" % (", ".join(dias),
                                      "{:,.0f}".format(d["kgFaltan"]).replace(",", ".")))

    # Lo que la diferencia tiene de mas y los dias no explican. Solo se dice cuando
    # sobra saldo en SAP, que es lo que deja un posteo sin hacer; si falta saldo el
    # problema es otro y llamarlo "sin explicar" despistaria.
    resto = round(dif - d.get("kgFaltan", 0.0), 2)
    if resto >= SACO_KG and faltan:
        partes.append("quedan %s kg sin explicar" % "{:,.0f}".format(resto).replace(",", "."))
    elif dif <= -SACO_KG:
        partes.append("SAP descargó %s kg de más" %
                      "{:,.0f}".format(-dif).replace(",", "."))
    elif not faltan and abs(dif) >= SACO_KG:
        partes.append("la diferencia no viene de un posteo")

    # Los dias que D1 aun no alcanza solo importan si hay algo que explicar: decirlo en
    # las 27 bodegas, cuadren o no, solo llena la columna de ruido.
    if sin_bajar and (faltan or abs(dif) >= SACO_KG):
        partes.append("falta bajar de SAP: %s" %
                      ", ".join(ddmm(x["dia"]) for x in sin_bajar[:3]))

    return " · ".join(partes) if partes else "ninguno"


def escribir_excel(ruta, grupos, fecha, generado, avisos):
    ayer = (dt.date.fromisoformat(fecha) - dt.timedelta(days=1))
    dm = "%02d/%02d" % (ayer.day, ayer.month)
    rot_ap1 = "CONSUMO AP1 " + dm
    wb = Workbook()
    ws = wb.active
    ws.title = "Control de bodegas"
    anchos = [11, 40, 12, 12, 12, 11, 16, 13, 34]
    for i, a in enumerate(anchos, start=1):
        ws.column_dimensions[get_column_letter(i)].width = a

    def titulo(texto, fila, alto=20):
        ws.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=9)
        c = ws.cell(row=fila, column=1, value=texto)
        c.fill = NEGRO
        c.font = Font(bold=True, color="FFFFFF", size=12)
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[fila].height = alto
        for col in range(1, 10):
            ws.cell(row=fila, column=col).fill = NEGRO

    f = 1
    titulo("CONTROL DE BODEGAS DE PRODUCCIÓN", f); f += 1
    titulo(fecha_larga(fecha), f, 18); f += 1

    ws.merge_cells(start_row=f, start_column=1, end_row=f, end_column=2)
    for col, txt in ((1, "PRODUCTO"), (3, "SAP"), (4, "MURO"), (5, "TOLVA"),
                     (6, "VOLEO"), (7, rot_ap1), (8, "DIFERENCIA"),
                     (9, "DÍAS SIN POSTEAR")):
        c = ws.cell(row=f, column=col, value=txt)
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BORDE
        c.fill = GRIS
    ws.cell(row=f, column=2).border = BORDE
    ws.row_dimensions[f].height = 20
    f += 1
    ws.freeze_panes = ws.cell(row=f, column=1)

    for g in grupos:
        ws.merge_cells(start_row=f, start_column=1, end_row=f, end_column=9)
        c = ws.cell(row=f, column=1, value=g["nombre"] + ("   (sin datos: %s)" % g["error"]
                                                          if g["error"] else ""))
        c.font = Font(bold=True)
        c.alignment = Alignment(vertical="center")
        for col in range(1, 9):
            ws.cell(row=f, column=col).border = BORDE
        f += 1

        for fila in g["filas"]:
            ws.cell(row=f, column=1, value=fila["codigo"]).alignment = Alignment(horizontal="left")
            ws.cell(row=f, column=2, value=fila["producto"])
            for col, k in ((3, "sap"), (4, "muro"), (5, "tolva"), (6, "voleo"),
                           (7, "consumo"), (8, "diferencia")):
                cc = ws.cell(row=f, column=col, value=fila[k])
                cc.number_format = MILES
                if k == "diferencia" and abs(fila[k]) >= 1:
                    cc.font = Font(bold=True, color="C00000")
            for col in range(1, 10):
                ws.cell(row=f, column=col).border = BORDE
            f += 1

        ws.merge_cells(start_row=f, start_column=1, end_row=f, end_column=2)
        c = ws.cell(row=f, column=1, value="TOTALES:")
        c.font = Font(bold=True)
        for col, k in ((3, "sap"), (4, "muro"), (5, "tolva"), (6, "voleo"),
                       (7, "consumo"), (8, "diferencia")):
            cc = ws.cell(row=f, column=col, value=g["totales"][k])
            cc.number_format = MILES
            cc.font = Font(bold=True, color="C00000" if (k == "diferencia" and
                           abs(g["totales"][k]) >= 1) else "000000")
        cd = ws.cell(row=f, column=9, value=texto_dias(g))
        cd.font = Font(bold=True, color="C00000" if g["dias"]["faltan"] else "666666")
        cd.alignment = Alignment(horizontal="left", vertical="center")
        for col in range(1, 10):
            ws.cell(row=f, column=col).border = BORDE
            ws.cell(row=f, column=col).fill = GRIS
        f += 2
    f -= 1

    tg = totales_generales(grupos)
    ws.merge_cells(start_row=f, start_column=1, end_row=f, end_column=2)
    c = ws.cell(row=f, column=1, value="TOTAL GENERAL (%d bodegas)" % len(grupos))
    c.font = Font(bold=True, size=11)
    for col, k in ((3, "sap"), (4, "muro"), (5, "tolva"), (6, "voleo"),
                   (7, "consumo"), (8, "diferencia")):
        cc = ws.cell(row=f, column=col, value=tg[k])
        cc.number_format = MILES
        cc.font = Font(bold=True, size=11,
                       color="C00000" if (k == "diferencia" and abs(tg[k]) >= 1) else "000000")
    for col in range(1, 10):
        ws.cell(row=f, column=col).border = BORDE
        ws.cell(row=f, column=col).fill = NEGRO if False else GRIS
    f += 2

    for linea in avisos:
        ws.cell(row=f, column=1, value=linea).font = Font(size=9, color="666666")
        f += 1
    ws.cell(row=f, column=1, value="Generado el " + generado).font = Font(size=9, color="666666")

    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    wb.save(ruta)


# --------------------------------------------------------------------------------------
# HTML (para consultarlo sin abrir Excel; se imprime igual que la hoja)
# --------------------------------------------------------------------------------------

import html as _html
import json as _json


def escribir_html(ruta, grupos, fecha, generado, avisos, pisc=None, dia=None):
    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(render_html(grupos, fecha, generado, avisos, pisc=pisc, dia=dia))


MARCAS = {
    "cuadra": ("ok", "Cuadra"),
    "sin_posteo": ("falta", "SAP no lo descargó"),
    "sin_orden": ("mapeo", "Sin orden de control"),
    "solo_sap": ("extra", "Solo en SAP"),
}


def panel_piscinas(filas, res):
    """La segunda pantalla: una fila por piscina, ciclo y producto.

    El puente entre los dos sistemas es la ORDEN DE CONTROL: AP1 da el ciclo
    (finca-piscina-ciclo), Data Maestra convierte ese ciclo en la orden de SAP, y el
    movimiento de SAP lleva esa orden. Por eso la columna ORDEN va a la vista: sin
    ella la fila no se puede cruzar, y eso es por si solo un hallazgo.
    """
    # OJO: el dia de esta pantalla sale de res["fecha"], que es el dia ALIMENTADO.
    # No es el de la pagina, que es el del saldo y va un dia por delante. Se fija aqui
    # arriba porque abajo se usa en varios sitios.
    fecha = res["fecha"]

    def esc(x):
        return _html.escape(str(x if x is not None else ""))

    def n(v, mal=False):
        t = "{:,.0f}".format(v).replace(",", ".")
        return '<td class="n%s">%s</td>' % (" mal" if mal and abs(v) >= 1 else "", t)

    est = res["estados"]

    def cuenta(clave):
        return est.get(clave, {"filas": 0, "kg": 0.0})

    fichas = [
        ('<div class="ficha"><div class="v">%s</div><div class="r">CUADRAN</div>'
         '<div class="s">de %s filas piscina-producto</div></div>'
         % ("{:,}".format(cuenta("cuadra")["filas"]).replace(",", "."),
            "{:,}".format(len(filas)).replace(",", "."))),
        ('<div class="ficha malo"><div class="v">%s</div><div class="r">SAP NO LO DESCARGÓ</div>'
         '<div class="s">%s filas con orden, sin movimiento</div></div>'
         % ("{:,.0f}".format(abs(cuenta("sin_posteo")["kg"])).replace(",", "."),
            cuenta("sin_posteo")["filas"])),
        ('<div class="ficha%s"><div class="v">%s</div><div class="r">SIN ORDEN DE CONTROL</div>'
         '<div class="s">%s</div></div>'
         % (" malo" if cuenta("sin_orden")["filas"] else "",
            "{:,.0f}".format(abs(cuenta("sin_orden")["kg"])).replace(",", "."),
            ("%d filas que no se pueden cruzar" % cuenta("sin_orden")["filas"])
            if cuenta("sin_orden")["filas"] else
            "ninguna: todos los ciclos tienen orden")),
        ('<div class="ficha%s"><div class="v">%s</div><div class="r">DIFERENCIA TOTAL</div>'
         '<div class="s">AP1 %s − SAP %s kg</div></div>'
         % (" malo" if abs(res["totalDif"]) >= 1 else "",
            "{:,.0f}".format(res["totalDif"]).replace(",", "."),
            "{:,.0f}".format(res["totalAp1"]).replace(",", "."),
            "{:,.0f}".format(res["totalSap"]).replace(",", "."))),
    ]

    por_finca = {}
    for f in filas:
        por_finca.setdefault(f["finca"], []).append(f)
    orden_fincas = sorted(por_finca, key=lambda k: sum(x["diferencia"] for x in por_finca[k]))

    cuerpo = []
    for cod in orden_fincas:
        rs = sorted(por_finca[cod], key=lambda x: (x["diferencia"], x["piscina"]))
        nombre = rs[0]["fincaNombre"]
        t_ap1 = sum(x["ap1"] for x in rs)
        t_sap = sum(x["sap"] for x in rs)
        t_dif = sum(x["diferencia"] for x in rs)
        malas = sum(1 for x in rs if x["estado"] != "cuadra")
        piscinas = len({x["piscina"] for x in rs})

        trs = []
        for x in rs:
            clase, texto = MARCAS.get(x["estado"], ("", x["estado"]))
            trs.append(
                '<tr class="%s" data-estado="%s" data-ap1="%s" data-sap="%s" data-dif="%s">'
                '<td class="txt">%s</td><td class="ciclo">%s</td><td class="orden">%s</td>'
                '<td class="prod">%s</td>%s%s%s'
                '<td><span class="marca %s">%s</span></td></tr>' % (
                    x["estado"], x["estado"], x["ap1"], x["sap"], x["diferencia"],
                    esc(x["piscina"]), esc(x["numeroCiclo"]),
                    esc(x["orden"]) or "<i>sin orden</i>", esc(x["producto"]),
                    n(x["ap1"]), n(x["sap"]), n(x["diferencia"], True),
                    clase, esc(texto)))

        aviso = ('<span class="err">%d sin descargar</span>' % malas) if malas else ""
        cuerpo.append(
            '<tbody class="grupo" data-finca="%s" data-dif="%s" data-ap1="%s" '
            'data-sap="%s" data-malas="%s">'
            '<tr class="cab"><td colspan="8">%s<span class="bod">%s · %d piscinas</span>%s</td></tr>'
            '%s'
            '<tr class="tot"><td colspan="4">TOTALES %s:</td>%s%s%s<td></td></tr>'
            '</tbody>' % (
                esc(cod), t_dif, t_ap1, t_sap, malas,
                esc(nombre), esc(cod), piscinas, aviso,
                "".join(trs), esc(cod), n(t_ap1), n(t_sap), n(t_dif, True)))

    if not cuerpo:
        cuerpo = ['<tbody class="grupo"><tr><td colspan="8" class="vacio">'
                  'Sin consumos ese día.</td></tr></tbody>']

    corte = ""
    if not res["alcanza"]:
        corte = ('<li><b>Cuidado: D1 sólo llega al %s</b>, y estás mirando el %s. '
                 'Las celdas de SAP salen en cero porque el movimiento todavía no se ha '
                 'bajado, no porque no se haya posteado.</li>'
                 % (fecha_larga(res["ultimaSap"]) if res["ultimaSap"] else "—",
                    fecha_larga(fecha)))

    huerf = ""
    if res["huerfanasN"]:
        ej = ", ".join("%s (%s)" % (h["orden"], h["almacen"]) for h in res["huerfanas"][:3])
        huerf = ('<li><b>%d órdenes de SAP que no son de ninguna piscina</b>, %s kg en total '
                 '(%s…). No son faltantes: son consumos que SAP sí descargó, en tanques de '
                 'laboratorio y maduración, que no tienen ciclo de piscina al que atribuirse.</li>'
                 % (res["huerfanasN"],
                    "{:,.0f}".format(res["huerfanasKg"]).replace(",", "."), ej))

    # El titulo de la pagina lleva la fecha del SALDO, que es un dia mas que la del
    # consumo. Sin decirlo aqui, esta pantalla parece ser del dia equivocado.
    encabeza = ('<div class="subtitulo">Consumo alimentado el <b>%s</b>'
                '<span class="aclara">el saldo de la otra pantalla es del día '
                'siguiente, porque SAP todavía no ha dado de baja este consumo</span>'
                '</div>') % esc(fecha_larga(fecha))

    return ('<section class="panel" id="panelPiscinas" hidden>'
            '%s'
            '<div class="fichas">%s</div>'
            '<table class="tp">'
            '<thead><tr><th>PISCINA</th><th>CICLO</th><th>ORDEN DE CONTROL</th>'
            '<th>PRODUCTO</th><th class="ap1">AP1<br>kg</th><th class="sap">SAP<br>kg</th>'
            '<th>DIFERENCIA</th><th>ESTADO</th></tr></thead>'
            '%s'
            '<tfoot><tr class="general"><td colspan="4" id="pEtiqueta">TOTAL GENERAL</td>'
            '<td class="n" id="pAp1"></td><td class="n" id="pSap"></td>'
            '<td class="n" id="pDif"></td><td></td></tr></tfoot>'
            '</table>'
            '<div class="notas"><b>Cómo leer esto</b><ul>'
            '%s'
            '<li>El cruce va por la <b>orden de control</b>: AP1 da el ciclo '
            '<code>FINCA-PISCINA-CICLO</code>, Data Maestra traduce ese ciclo a la orden de '
            'SAP (<code>110000006777</code>) y el movimiento de SAP lleva esa orden. Una fila '
            '<b>sin orden</b> no es un faltante de alimento: es un ciclo que nadie dio de alta '
            'en Data Maestra, así que SAP no tiene cómo descargarlo.</li>'
            '<li>El día es el del texto «AP1 Bal dd/mm/aaaa» del movimiento, no la fecha '
            'contable: SAP contabiliza el consumo del día D a las 23:40 del día D+1.</li>'
            '%s'
            '</ul></div>'
            '</section>') % (encabeza, "".join(fichas), "".join(cuerpo), corte, huerf)


def render_html(grupos, fecha, generado, avisos, servido=False, pisc=None, dia=None):
    """La pagina entera como texto, con sus dos pantallas.

    servido=True cuando la entrega el servidor local: solo entonces el boton de
    actualizar tiene a quien preguntarle. `pisc` es (filas, resumen) del cruce por
    piscina; si falta, la segunda pantalla no se dibuja."""
    def esc(x):
        return _html.escape(str(x if x is not None else ""))

    def num(v, resaltar=False):
        txt = "{:,.0f}".format(v).replace(",", ".")
        if resaltar and abs(v) >= 1:
            return '<td class="n mal">%s</td>' % txt
        return '<td class="n">%s</td>' % txt

    ayer = (dt.date.fromisoformat(fecha) - dt.timedelta(days=1))
    dm = "%02d/%02d" % (ayer.day, ayer.month)
    ultima_sap = next((g.get("ultimaSap") for g in grupos if g.get("ultimaSap")), "")
    # El selector de fecha gobierna SOLO la pantalla de piscinas. El saldo de bodegas
    # es el de ahora y no se puede pedir de otro dia, asi que no hay nada que elegir.
    dia = dia or (pisc[1]["fecha"] if pisc else ayer.isoformat())
    hoy_dia = (dt.date.today() - dt.timedelta(days=1)).isoformat()

    partes = []
    for g in grupos:
        filas = "".join(
            '<tr><td class="cod">%s</td><td>%s</td>%s%s%s%s%s%s<td></td></tr>' % (
                esc(f["codigo"]), esc(f["producto"]),
                num(f["sap"]), num(f["muro"]), num(f["tolva"]), num(f["voleo"]),
                num(f["consumo"]), num(f["diferencia"], True))
            for f in g["filas"])
        if not g["filas"]:
            filas = '<tr><td colspan="9" class="vacio">Sin saldos ni movimientos.</td></tr>'
        t = g["totales"]
        datos = " ".join('data-%s="%s"' % (k, t[k]) for k in
                         ("sap", "muro", "tolva", "voleo", "consumo", "diferencia"))
        d = g.get("dias") or {}
        hay = bool(d.get("faltan"))
        partes.append(
            '<tbody class="grupo" data-finca="%s" data-dif="%s" %s>'
            '<tr class="cab"><td colspan="9">%s<span class="bod">%s</span>%s</td></tr>'
            '%s'
            '<tr class="tot"><td colspan="2">TOTALES:</td>%s%s%s%s%s%s'
            '<td class="dias%s">%s</td></tr>'
            '</tbody>' % (
                esc(g["codigo"]), abs(t["diferencia"]), datos,
                esc(g["nombre"]), esc(g["bodega"] or ""),
                ('<span class="err">sin datos: %s</span>' % esc(g["error"])) if g["error"] else "",
                filas,
                num(t["sap"]), num(t["muro"]), num(t["tolva"]), num(t["voleo"]),
                num(t["consumo"]), num(t["diferencia"], True),
                " mal" if hay else "", esc(texto_dias(g))))

    opciones = "".join('<option value="%s">%s</option>' % (esc(g["codigo"]), esc(g["nombre"]))
                       for g in grupos)
    aviso_html = "".join("<li>%s</li>" % esc(a) for a in avisos)

    doc = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="format-detection" content="telephone=no,date=no,address=no">
<title>Control de bodegas de produccion</title>
<style>
:root{color-scheme:light;--ink:#191919;--ink2:#666;--linea:#d9d9d9;--mal:#c00000;
      --plano:#f4f4f4;--sup:#fff}
*{box-sizing:border-box}
body{margin:0;background:var(--plano);color:var(--ink);
     font:13px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif}
.hoja{max-width:1080px;margin:18px auto;background:var(--sup);
      border:1px solid var(--linea);padding:0 0 18px}
.titulo{background:#1a1a1a;color:#fff;text-align:center;padding:11px 8px;font-weight:700}
.titulo .f{font-weight:600;font-size:13px;opacity:.92;margin-top:2px}
.barra{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:11px 14px;
       border-bottom:1px solid var(--linea)}
.barra label{font-size:11.5px;color:var(--ink2);font-weight:600}
select,button{font:inherit;padding:5px 9px;border:1px solid var(--linea);
              border-radius:7px;background:#fff;color:var(--ink)}
button{cursor:pointer}
button.principal{background:#1a1a1a;color:#fff;border-color:#1a1a1a;font-weight:600}
button:disabled{opacity:.55;cursor:progress}
input[type=date]{font:inherit;padding:5px 8px;border:1px solid var(--linea);
                 border-radius:7px;background:#fff;color:var(--ink)}
.barra .resumen{margin-left:auto;color:var(--ink2);font-size:12px}
.estado{padding:9px 14px;border-bottom:1px solid var(--linea);font-size:12.5px;
        background:#fffbe6;color:#6b5400}
.estado.malo{background:#fdecec;color:#8a1f1f}
.tabla-envoltura{transition:opacity .15s}
.tabla-envoltura.cargando{opacity:.45}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{border:1px solid var(--linea);padding:5px 8px;font-size:12.5px}
thead th{background:#fff;position:sticky;top:0;text-align:center;font-size:11px;
         font-weight:700;z-index:2;line-height:1.25}
thead th.ap1{border-left:2px solid #1a1a1a}
.tb td:nth-child(7){background:#fcfcfc}
.tb tr td:nth-child(7){border-left:2px solid #1a1a1a}
.tb tr td:nth-child(9){border-left:2px solid #1a1a1a;font-size:11.5px;color:var(--ink2);
                       font-weight:600}
.tb td.dias.mal{color:var(--mal)}
tfoot tr.general td:last-child{font-size:11px;font-weight:600}
td.n{text-align:right}
td.cod{color:var(--ink2);white-space:nowrap}
td.n.mal{color:var(--mal);font-weight:700}
tr.cab td{font-weight:700;background:#fafafa}
tr.cab .bod{color:var(--ink2);font-weight:500;margin-left:8px;font-size:11.5px}
tr.cab .err{color:var(--mal);font-weight:600;margin-left:10px;font-size:11.5px}
tr.tot td{font-weight:700;background:#f2f2f2}
tfoot tr.general td{font-weight:700;background:#1a1a1a;color:#fff;font-size:13.5px;
                    border-color:#1a1a1a;position:sticky;bottom:0}
tfoot tr.general td.mal{color:#ff8a8a}
td.vacio{text-align:center;color:var(--ink2);padding:14px}
.notas{padding:12px 16px 0;color:var(--ink2);font-size:11.5px}
.notas ul{margin:6px 0 0;padding-left:18px}
.notas li{margin-bottom:3px}

/* --- las dos pantallas --- */
.pestanas{display:flex;gap:2px;padding:0 14px;background:#1a1a1a}
.pestanas button{background:transparent;border:none;border-radius:0;color:#bdbdbd;
                 font-weight:600;font-size:12.5px;padding:9px 16px;letter-spacing:.2px}
.pestanas button[aria-selected="true"]{background:var(--sup);color:var(--ink)}
.panel[hidden]{display:none}
.grupos{display:none}
.subtitulo{padding:11px 14px 0;font-size:13px}
.subtitulo .aclara{display:block;color:var(--ink2);font-size:11.5px;margin-top:2px}
/* --- fichas de resumen de la pantalla de piscinas --- */
.fichas{display:flex;gap:10px;flex-wrap:wrap;padding:13px 14px 3px}
.ficha{flex:1 1 150px;border:1px solid var(--linea);border-radius:9px;padding:9px 11px;
       background:#fcfcfc}
.ficha .v{font-size:19px;font-weight:700;font-variant-numeric:tabular-nums;
          line-height:1.15}
.ficha .r{font-size:11px;color:var(--ink2);margin-top:3px;font-weight:600}
.ficha .s{font-size:10.5px;color:var(--ink2);margin-top:1px}
.ficha.malo .v{color:var(--mal)}
/* --- tabla de piscinas --- */
.tp td.txt{white-space:nowrap}
.tp td.ciclo{color:var(--ink2);font-size:11.5px;white-space:nowrap}
.tp td.orden{color:var(--ink2);font-size:11.5px;white-space:nowrap;
             font-variant-numeric:tabular-nums}
.tp td.prod{font-size:11.5px}
.tp tr.cuadra td{color:#4a4a4a}
.marca{display:inline-block;font-size:10.5px;font-weight:700;padding:1px 7px;
       border-radius:999px;border:1px solid;white-space:nowrap}
.marca.ok{color:#1d5c2e;border-color:#b6d8be;background:#eef7f0}
.marca.falta{color:#8a1f1f;border-color:#e6bcbc;background:#fdecec}
.marca.mapeo{color:#7a5300;border-color:#e4cf9a;background:#fff8e6}
.marca.extra{color:#1f4a7a;border-color:#b9cde4;background:#eef4fb}
@media print{body{background:#fff}.hoja{border:none;margin:0;max-width:none}
             .barra{display:none}.pestanas{display:none}tbody.grupo{break-inside:avoid}}
</style></head><body>
<div class="hoja">
  <div class="titulo">CONTROL DE BODEGAS DE PRODUCCIÓN<div class="f">__FECHA__</div></div>
  <div class="pestanas" role="tablist">
    <button id="tabBodegas" role="tab" aria-selected="true"
            aria-controls="panelBodegas">Saldos por bodega</button>
    <button id="tabPiscinas" role="tab" aria-selected="false"
            aria-controls="panelPiscinas">Consumo por piscina</button>
  </div>
  <div class="barra">
    <label for="finca">Finca</label>
    <select id="finca"><option value="">Todas</option>__OPCIONES__</select>
    <span id="filtroBodegas">
      <label for="solo">Mostrar</label>
      <select id="solo">
        <option value="">Todas las bodegas</option>
        <option value="dif">Solo las que no cuadran</option>
      </select>
    </span>
    <span id="filtroPiscinas" hidden>
      <label for="fecha">Día alimentado</label>
      <input type="date" id="fecha" value="__FECHAISO__">
      <label for="estadoPisc">Mostrar</label>
      <select id="estadoPisc">
        <option value="">Todas las piscinas</option>
        <option value="dif">Solo las que no cuadran</option>
        <option value="sin_posteo">SAP no lo descargó</option>
        <option value="sin_orden">Sin orden de control</option>
        <option value="cuadra">Sólo las que cuadran</option>
      </select>
    </span>
    <button id="actualizar" class="principal">Actualizar</button>
    <button id="imprimir">Imprimir</button>
    <div class="resumen" id="resumen"></div>
  </div>
  <div class="estado" id="estado" hidden></div>
  <div class="tabla-envoltura" id="envoltura" data-fecha="__FECHAISO__" data-hoy="__HOY__">
  <section class="panel" id="panelBodegas">
  <table class="tb">
    <thead><tr><th colspan="2">PRODUCTO</th><th>SAP</th><th>MURO</th><th>TOLVA</th>
      <th>VOLEO</th><th class="ap1">CONSUMO AP1<br>__DM__</th>
      <th>DIFERENCIA</th><th class="sap">DÍAS SIN POSTEAR<br>que la explican</th>
      </tr></thead>
    __CUERPO__
    <tfoot><tr class="general">
      <td colspan="2" id="gEtiqueta">TOTAL GENERAL</td>
      <td class="n" id="gSap"></td><td class="n" id="gMuro"></td>
      <td class="n" id="gTolva"></td><td class="n" id="gVoleo"></td>
      <td class="n" id="gConsumo"></td><td class="n" id="gDif"></td>
      <td id="gDias"></td>
    </tr></tfoot>
  </table>
  <div class="notas"><b>Cómo leer esto</b><ul>__AVISOS__
    <li>Lo que SAP descargó cada día sale de la tabla <code>sap_movimientos</code> en D1
    (movimientos 261 menos 262), atado a la bodega por el campo <code>almacen</code> y al
    día por el texto «AP1 Bal dd/mm/aaaa», que es el día en que se alimentó y no la fecha
    contable. <b>D1 llega hasta el __SELLOSAP__</b>: de ahí en adelante no se sabe, y esos
    días se nombran aparte como «sin bajar».</li>
    <li>Generado el __GENERADO__.__PIE__</li></ul></div>
  </section>
  __PANELPISCINAS__
  </div>
</div>
<script>
"use strict";
const SERVIDO = __SERVIDO__;
const sel = document.getElementById("finca"), solo = document.getElementById("solo");
const estadoPisc = document.getElementById("estadoPisc");
const tabB = document.getElementById("tabBodegas"), tabP = document.getElementById("tabPiscinas");
const HAY_PISCINAS = !!document.getElementById("panelPiscinas");
const fecha = document.getElementById("fecha");
const btn = document.getElementById("actualizar");
const estado = document.getElementById("estado");
// La envoltura se REEMPLAZA en cada actualizacion, asi que no se puede guardar en una
// constante: a la segunda vuelta apuntaria a un nodo ya desprendido del documento y
// replaceWith no haria nada, sin error ninguno. Se busca fresca cada vez.
const caja = () => document.getElementById("envoltura");
// "Estoy mirando hoy" = la fecha en pantalla es la que el servidor llamaba hoy cuando
// dibujo esta pagina. Si el dia ya cambio, las dos siguen coincidiendo entre si, que es
// justo lo que hace falta para saber que hay que avanzar.
const esHoy = () => fecha.value === caja().dataset.hoy;

const COLS = ["sap","muro","tolva","voleo","consumo","diferencia"];
const miles = n => (n < 0 ? "-" : "") +
  Math.abs(Math.round(n)).toLocaleString("es-EC").replace(/,/g, ".");

// Que pantalla se esta viendo. Las pestanas viven FUERA de la envoltura, asi que
// sobreviven al refresco; los paneles no, y por eso hay que volver a aplicarles la
// eleccion cada vez que llegan nuevos.
let pantalla = "bodegas";

function aplicarPantalla(){
  const p = HAY_PISCINAS ? pantalla : "bodegas";
  const pb = document.getElementById("panelBodegas");
  const pp = document.getElementById("panelPiscinas");
  if (pb) pb.hidden = p !== "bodegas";
  if (pp) pp.hidden = p !== "piscinas";
  tabB.setAttribute("aria-selected", p === "bodegas");
  if (tabP) tabP.setAttribute("aria-selected", p === "piscinas");
  document.getElementById("filtroBodegas").hidden = p !== "bodegas";
  const fp = document.getElementById("filtroPiscinas");
  if (fp) fp.hidden = p !== "piscinas";
}

function pintar(){
  aplicarPantalla();
  if (HAY_PISCINAS && pantalla === "piscinas") { pintarPiscinas(); return; }
  let vistas = 0, malas = 0, conDias = 0;
  const suma = {sap:0, muro:0, tolva:0, voleo:0, consumo:0, diferencia:0};
  for (const g of document.querySelectorAll("#panelBodegas tbody.grupo")){
    const dif = parseFloat(g.dataset.dif) || 0;
    const ok = (!sel.value || g.dataset.finca === sel.value) &&
               (solo.value !== "dif" || dif >= 1);
    g.hidden = !ok;
    if (!ok) continue;
    vistas++;
    if (dif >= 1) malas++;
    if (g.querySelector("td.dias.mal")) conDias++;
    // El total general suma lo que se esta viendo, no siempre las 30 bodegas: si no,
    // al filtrar una finca el pie diria otra cosa que la tabla de arriba.
    for (const k of COLS) suma[k] += parseFloat(g.dataset[k]) || 0;
  }
  document.getElementById("resumen").textContent =
    vistas + " bodega(s) · " + malas + " con diferencia";
  document.getElementById("gEtiqueta").textContent =
    "TOTAL GENERAL (" + vistas + " bodega" + (vistas === 1 ? "" : "s") + ")";
  document.getElementById("gSap").textContent = miles(suma.sap);
  document.getElementById("gMuro").textContent = miles(suma.muro);
  document.getElementById("gTolva").textContent = miles(suma.tolva);
  document.getElementById("gVoleo").textContent = miles(suma.voleo);
  document.getElementById("gConsumo").textContent = miles(suma.consumo);
  document.getElementById("gDias").textContent =
    conDias ? conDias + " bodega" + (conDias === 1 ? "" : "s") + " con días sin postear" : "";
  const d = document.getElementById("gDif");
  d.textContent = miles(suma.diferencia);
  d.classList.toggle("mal", Math.abs(suma.diferencia) >= 1);
}

// La pantalla de piscinas filtra FILA a fila, no bodega a bodega: una finca puede
// tener media docena de piscinas sin descargar y el resto correctas, y esconder la
// finca entera taparia justo lo que se vino a buscar.
function pintarPiscinas(){
  const quiere = estadoPisc.value;
  let filas = 0, malas = 0, piscinas = new Set();
  let ap1 = 0, sap = 0, dif = 0;
  for (const g of document.querySelectorAll("#panelPiscinas tbody.grupo")){
    const deFinca = !sel.value || g.dataset.finca === sel.value;
    let vivas = 0, gAp1 = 0, gSap = 0, gDif = 0;
    for (const tr of g.querySelectorAll("tr[data-estado]")){
      const e = tr.dataset.estado;
      const pasa = deFinca && (
        !quiere ? true :
        quiere === "dif" ? e !== "cuadra" :
        e === quiere);
      tr.hidden = !pasa;
      if (!pasa) continue;
      vivas++;
      const a = parseFloat(tr.dataset.ap1) || 0, sp = parseFloat(tr.dataset.sap) || 0;
      gAp1 += a; gSap += sp; gDif += parseFloat(tr.dataset.dif) || 0;
      filas++;
      if (e !== "cuadra") malas++;
      piscinas.add(g.dataset.finca + "/" + tr.cells[0].textContent);
    }
    g.hidden = vivas === 0;
    ap1 += gAp1; sap += gSap; dif += gDif;
    // Los subtotales de la finca siguen al filtro: si no, sumarian filas escondidas.
    const tot = g.querySelector("tr.tot");
    if (tot && vivas){
      tot.cells[1].textContent = miles(gAp1);
      tot.cells[2].textContent = miles(gSap);
      tot.cells[3].textContent = miles(gDif);
      tot.cells[3].classList.toggle("mal", Math.abs(gDif) >= 1);
    }
  }
  document.getElementById("resumen").textContent =
    piscinas.size + " piscina(s) · " + filas + " fila(s) · " + malas + " sin cuadrar";
  document.getElementById("pEtiqueta").textContent =
    "TOTAL GENERAL (" + filas + " fila" + (filas === 1 ? "" : "s") + ")";
  document.getElementById("pAp1").textContent = miles(ap1);
  document.getElementById("pSap").textContent = miles(sap);
  const pd = document.getElementById("pDif");
  pd.textContent = miles(dif);
  pd.classList.toggle("mal", Math.abs(dif) >= 1);
}

function aviso(txt, malo){
  estado.hidden = !txt;
  estado.textContent = txt || "";
  estado.classList.toggle("malo", !!malo);
}

// Volver a consultar AP1. Solo tiene sentido con el servidor detras: un archivo suelto
// no tiene a quien preguntarle, y por eso ahi el boton no se muestra.
async function actualizar(){
  if (!SERVIDO) return;
  const antes = btn.textContent;
  btn.disabled = true; btn.textContent = "Consultando…";
  caja().classList.add("cargando");
  aviso("Consultando AP1 y el saldo de SAP. Suele tardar unos 20 segundos.");
  const anclado = esHoy();          // se decide ANTES de pedir nada
  const fechaAntes = caja().dataset.fecha;
  try {
    const u = new URL(location.href);
    // Si lo que se está viendo es el día de hoy, la fecha no se manda: así el servidor
    // contesta con SU día. Es lo que hace que una página dejada abierta de noche salte
    // sola al día siguiente en vez de quedarse clavada en el de ayer.
    if (anclado) u.searchParams.delete("fecha");
    else u.searchParams.set("fecha", fecha.value);
    u.searchParams.set("refrescar", "1");
    const r = await fetch(u, { headers: { "X-Parcial": "1" } });
    if (!r.ok) throw new Error("el servidor respondió " + r.status);
    const doc = new DOMParser().parseFromString(await r.text(), "text/html");
    const nueva = doc.querySelector("#envoltura");   // trae tabla y pie juntos
    if (!nueva) throw new Error("respuesta inesperada");
    // Se conserva lo que el usuario tenia elegido; solo cambian los datos.
    const finca = sel.value;
    caja().replaceWith(nueva);
    // Las notas de cada pantalla viajan DENTRO de la envoltura, asi que ya vienen
    // frescas: reemplazarlas aparte duplicaria la de bodegas sobre la de piscinas.
    document.querySelector(".titulo").replaceWith(doc.querySelector(".titulo"));
    sel.innerHTML = doc.querySelector("#finca").innerHTML;
    sel.value = [...sel.options].some(o => o.value === finca) ? finca : "";
    // El selector de fecha sigue al dato, no al reves: si el servidor avanzo de dia,
    // la barra tiene que decir lo mismo que la tabla.
    const ahora = caja().dataset.fecha;
    fecha.value = ahora;
    u.searchParams.delete("refrescar");
    if (anclado) u.searchParams.delete("fecha"); else u.searchParams.set("fecha", ahora);
    history.replaceState(null, "", u);
    if (ahora !== fechaAntes) {
      const [a, m, d] = ahora.split("-");
      aviso("Cambió el día: ahora se está viendo el " + d + "/" + m + "/" + a + ".");
    } else {
      aviso("");
    }
    pintar();
  } catch (e) {
    aviso("No se pudo actualizar: " + e.message +
          ". El servidor sigue mostrando los datos de la consulta anterior.", true);
  } finally {
    btn.disabled = false; btn.textContent = antes;
    caja().classList.remove("cargando");
  }
}

sel.onchange = pintar;
solo.onchange = pintar;
if (estadoPisc) estadoPisc.onchange = pintar;
fecha.onchange = () => { if (SERVIDO) actualizar(); };
document.getElementById("imprimir").onclick = () => print();
tabB.onclick = () => { pantalla = "bodegas"; guardarPantalla(); pintar(); };
if (tabP) tabP.onclick = () => { pantalla = "piscinas"; guardarPantalla(); pintar(); };
if (!HAY_PISCINAS && tabP) tabP.hidden = true;

// La pestana elegida va en la direccion para que recargar, compartir el enlace o
// cambiar de fecha no devuelva siempre a la primera pantalla.
function guardarPantalla(){
  const u = new URL(location.href);
  if (pantalla === "piscinas") u.searchParams.set("vista", "piscinas");
  else u.searchParams.delete("vista");
  history.replaceState(null, "", u);
}
if (HAY_PISCINAS && new URLSearchParams(location.search).get("vista") === "piscinas")
  pantalla = "piscinas";

if (SERVIDO) { btn.onclick = actualizar; } else { btn.hidden = true; fecha.disabled = true; }
pintar();
</script>
</body></html>"""

    doc = (doc.replace("__FECHA__", esc(fecha_larga(fecha)))
              .replace("__OPCIONES__", opciones)
              .replace("__CUERPO__", "".join(partes))
              .replace("__PANELPISCINAS__",
                       panel_piscinas(pisc[0], pisc[1]) if pisc else "")
              .replace("__AVISOS__", aviso_html)
              .replace("__DM__", esc(dm))
              .replace("__SELLOSAP__", esc(ultima_sap or "sin datos"))
              .replace("__FECHAISO__", esc(dia))
              .replace("__HOY__", hoy_dia)
              .replace("__SERVIDO__", "true" if servido else "false")
              .replace("__GENERADO__", esc(generado))
              .replace("__PIE__", "" if servido else
                       " Este es un archivo guardado: para tener el botón de actualizar, "
                       "corra <code>python servidor_bodegas.py</code> y abra "
                       "http://localhost:8787/."))
    return doc


# --------------------------------------------------------------------------------------

def totales_generales(grupos):
    claves = ("sap", "muro", "tolva", "voleo", "consumo", "diferencia")
    return {k: round(sum(g["totales"][k] for g in grupos), 2) for k in claves}



def construir_avisos(fecha, generado):
    ayer = dt.date.fromisoformat(fecha) - dt.timedelta(days=1)
    avisos = [
        "SAP es el saldo EN VIVO de la bodega de producción (código XX09) en el portal, "
        "consultado a las %s. No tiene fecha: es el de este momento." % generado[11:19],
        "MURO, TOLVA y VOLEO salen del reporte general de AP1 del %s." % fecha,
        "CONSUMO es lo alimentado el día anterior (%s). Entra en la resta porque, cuando "
        "se mira el saldo, SAP todavía no lo ha dado de baja: sigue contado como "
        "existencia en la bodega." % ayer,
        "DIFERENCIA = SAP − (MURO + TOLVA + VOLEO + CONSUMO). Cuadra en cero cuando todo "
        "el alimento que SAP tiene en la bodega está explicado.",
        "DÍAS SIN POSTEAR dice de qué día viene esa diferencia: son los días, hasta %d "
        "atrás, en que AP1 alimentó y SAP no descargó, descontados los posteos que sólo "
        "llegaron con fecha de otro día. Es lo que hay que reclamar. Los "
        "que SAP aún no ha bajado a D1 se nombran aparte, porque de esos todavía no se "
        "sabe." % DIAS_ATRAS,
        "Este reporte es siempre el de ahora: el saldo que devuelve SAP no tiene fecha, "
        "así que pedirlo de un día pasado no significaría nada. El selector de fecha "
        "elige el día que desglosa la pantalla de piscinas, no éste.",
    ]
    return avisos


def recolectar_piscinas(token, dia, filtro_fincas=None, incluir_todas=False):
    """El cruce por piscina de un dia ALIMENTADO.

    Por defecto es el mismo dia que la columna CONSUMO de la otra pantalla: la de
    bodegas mira el saldo de ahora contra el consumo de ayer, porque SAP todavia no
    ha dado de baja ese consumo.
    """
    return piscinas.recolectar(token, dia, filtro_fincas, incluir_todas,
                               excluidas=FINCAS_EXCLUIDAS)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dia", "--fecha", dest="dia",
                    help="dia ALIMENTADO que desglosa la pantalla de piscinas; "
                         "por defecto ayer. El saldo de bodegas es siempre el de ahora.")
    ap.add_argument("--finca", help="codigos separados por coma: A1,A2,BF")
    ap.add_argument("--incluir-todas", action="store_true",
                    help="no omitir %s" % ", ".join(sorted(FINCAS_EXCLUIDAS.values())))
    ap.add_argument("--salida", help="carpeta de salida")
    ap.add_argument("--abrir", action="store_true")
    args = ap.parse_args()

    preparar_logging()
    hoy = dt.date.today()
    # El saldo de SAP es el de este instante: pedirlo "de otro dia" no significa nada.
    fecha = hoy.isoformat()
    dia = args.dia or (hoy - dt.timedelta(days=1)).isoformat()
    dt.date.fromisoformat(dia)
    fincas = {x.strip().upper() for x in args.finca.split(",")} if args.finca else None

    log.info("Control de bodegas de produccion: %s", fecha)
    token = ap1.login()
    log.info("Sesion AP1 abierta.")
    grupos = recolectar(token, fecha, fincas, args.incluir_todas)
    try:
        pisc = recolectar_piscinas(token, dia, fincas, args.incluir_todas)
    except Exception as e:
        log.warning("El cruce por piscina fallo (%s); la pagina sale solo con bodegas.", e)
        pisc = None

    generado = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    avisos = construir_avisos(fecha, generado)

    carpeta = args.salida or DIR_SALIDA
    base = os.path.join(carpeta, "control_bodegas_%s" % fecha.replace("-", ""))
    escribir_excel(base + ".xlsx", grupos, fecha, generado, avisos)
    escribir_html(base + ".html", grupos, fecha, generado, avisos, pisc=pisc, dia=dia)

    if pisc:
        r = pisc[1]
        log.info("Piscinas el %s: %d filas, AP1 %.0f kg, SAP %.0f kg, dif %.0f kg.",
                 r["fecha"], len(pisc[0]), r["totalAp1"], r["totalSap"], r["totalDif"])
        for k, v in sorted(r["estados"].items(), key=lambda x: x[1]["kg"]):
            log.info("   %-28s %4d filas  %10.0f kg",
                     piscinas.ETIQUETAS.get(k, k), v["filas"], v["kg"])

    con_dif = [g for g in grupos if abs(g["totales"]["diferencia"]) >= 1]
    log.info("%d bodegas; %d cuadran, %d con diferencia.",
             len(grupos), len(grupos) - len(con_dif), len(con_dif))
    for g in sorted(con_dif, key=lambda x: -abs(x["totales"]["diferencia"])):
        t = g["totales"]
        log.info("   %-22s SAP %9.0f  muro %8.0f  tolva %8.0f  voleo %7.0f  "
                 "consumo %8.0f  dif %9.0f", g["nombre"], t["sap"], t["muro"],
                 t["tolva"], t["voleo"], t["consumo"], t["diferencia"])
    log.info("Excel: %s.xlsx", os.path.abspath(base))
    log.info("HTML : %s.html", os.path.abspath(base))
    if args.abrir:
        import webbrowser
        webbrowser.open("file:///" + os.path.abspath(base + ".html").replace("\\", "/"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
