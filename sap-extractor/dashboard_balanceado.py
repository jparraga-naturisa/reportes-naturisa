# -*- coding: utf-8 -*-
"""Dashboard de cuadre de balanceado AP1 vs SAP.

Genera un HTML autocontenido (los datos van dentro del archivo, no hace falta red
para abrirlo) con tres niveles de lectura:

  1. Cuadre general: cuanto alimento AP1, cuanto descargo SAP y en que se va la
     diferencia, por motivo.
  2. Por finca y por dia: donde y cuando se rompe el cuadre.
  3. Por piscina: el detalle dia-piscina, que es el grano con el que se reclama.

Reusa el cruce de validar_balanceado_sap.py; aqui no se vuelve a decidir nada sobre
los datos, solo se arma la vista. Si cambia la regla de cruce, cambia alli y este
dashboard la hereda.

  python dashboard_balanceado.py                 # desde 2026-11-01 hasta hoy
  python dashboard_balanceado.py --cache         # sin volver a bajar de D1
  python dashboard_balanceado.py --abrir         # y lo abre en el navegador
"""

import argparse
import collections
import datetime as dt
import json
import logging
import os
import sys
import webbrowser

import extractor_mb51 as ex
import validar_balanceado_sap as vb

AQUI = os.path.dirname(os.path.abspath(__file__))
PLANTILLA = os.path.join(AQUI, "plantilla_dashboard.html")
DIR_SALIDA = os.path.join(AQUI, "validaciones")

# preparar_logging() del validador cablea su propio logger y solo ese: si usara uno
# propio, estas lineas no saldrian por ningun lado.
log = vb.log

MARCA = "/*__DATOS_AQUI__*/"


class Indice:
    """Diccionario de valores unicos -> posicion, para no repetir strings en el JSON.

    47.000 filas con el nombre de la finca y de la piscina escritos enteros son varios
    MB de HTML; con indices son unos cientos de KB y el navegador los rearma al vuelo."""

    def __init__(self):
        self.valores = []
        self.pos = {}

    def __call__(self, v):
        v = "" if v is None else str(v)
        if v not in self.pos:
            self.pos[v] = len(self.valores)
            self.valores.append(v)
        return self.pos[v]


def construir_payload(cfg, desde, hasta, usar_cache):
    log.info("Catalogos...")
    tipos = vb.pedir(cfg, "/db/balanceado-tipos")["data"]
    materiales = sorted({t["codigo_sap"] for t in tipos if t.get("codigo_sap")})
    ordenes = {o["orden_control"]: o for o in vb.pedir(cfg, "/db/orden-control")["data"]}
    ciclos = {c["id_ciclo"]: c for c in vb.pedir(cfg, "/db/ciclos")["data"]}
    log.info("  %d productos (%d con material SAP), %d ordenes, %d ciclos.",
             len(tipos), len(materiales), len(ordenes), len(ciclos))

    ap1_filas = vb.balanceado_de_ap1(cfg, usar_cache)
    log.info("AP1: %d filas de consumo_balanceado.", len(ap1_filas))
    sap_filas = vb.balanceado_de_sap(cfg, materiales, desde - dt.timedelta(days=10),
                                     hasta, usar_cache)
    log.info("SAP: %d movimientos de balanceado.", len(sap_filas))

    detalle, extras = vb.cruzar(ap1_filas, sap_filas, tipos, ordenes, ciclos,
                                desde, hasta)
    dias = vb.por_dia_piscina(detalle)
    dias_flojos = vb.marcar_dias_incompletos(dias, detalle)
    cortes, dia_referencia = vb.cortes_por_sucursal(sap_filas, dias, desde, hasta)
    noches = vb.noches_sin_posteo(dias)

    i_fecha, i_suc, i_pis, i_ciclo, i_ord, i_prod = (Indice() for _ in range(6))
    estados = ["CUADRA", "FALTA EN SAP", "DIFIERE", "SOLO EN SAP",
               "SIN ORDEN DE CONTROL", "DIA SIN BAJAR A D1"]
    i_estado = {e: n for n, e in enumerate(estados)}

    filas = []
    for f in sorted(dias, key=lambda x: (x["fecha"], x["sucursal"] or "",
                                         x["piscina"] or "")):
        filas.append([
            i_fecha(f["fecha"]),
            i_suc(f["sucursal"] or "?"),
            i_pis(f["piscina"] or "?"),
            i_ciclo(f["codigo_ciclo"] or ""),
            i_estado.get(f["estado"], 0),
            round(f["kg_ap1"], 1),
            round(f["kg_sap"], 1),
            i_ord(f["ordenes"] or ""),
            i_prod(f["productos"] or ""),
        ])

    log.info("%d filas dia-piscina, %d fechas, %d fincas, %d piscinas.",
             len(filas), len(i_fecha.valores), len(i_suc.valores), len(i_pis.valores))

    return {
        "generado": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "diaReferencia": dia_referencia,
        "materiales": len(materiales),
        "toleranciaKg": vb.TOLERANCIA_KG,
        "estados": estados,
        "fechas": i_fecha.valores,
        "sucursales": i_suc.valores,
        "piscinas": i_pis.valores,
        "ciclos": i_ciclo.valores,
        "ordenes": i_ord.valores,
        "productos": i_prod.valores,
        "filas": filas,
        "cortes": cortes,
        "noches": noches,
        "diasFlojos": dias_flojos,
        "sinOrdenConocida": sorted(
            extras["orden_desconocida"], key=lambda x: -abs(x["kg"]))[:300],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--desde", default="2026-11-01")
    ap.add_argument("--hasta", help="por defecto, hoy")
    ap.add_argument("--cache", action="store_true",
                    help="reusa lo ya descargado en estado/cache_balanceado")
    ap.add_argument("--salida")
    ap.add_argument("--abrir", action="store_true", help="abrirlo al terminar")
    args = ap.parse_args()

    vb.preparar_logging()
    cfg = ex.cargar_config(exigir_envio=True)
    desde = dt.date.fromisoformat(args.desde)
    hasta = dt.date.fromisoformat(args.hasta) if args.hasta else dt.date.today()
    log.info("Dashboard de balanceado: %s .. %s", desde, hasta)

    payload = construir_payload(cfg, desde, hasta, args.cache)

    with open(PLANTILLA, "r", encoding="utf-8") as f:
        plantilla = f.read()
    if MARCA not in plantilla:
        log.error("La plantilla no tiene la marca %s", MARCA)
        return 1

    # </script> dentro del JSON cerraria la etiqueta antes de tiempo.
    datos = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    datos = datos.replace("</", "<\\/")
    html = plantilla.replace(MARCA, datos)

    os.makedirs(DIR_SALIDA, exist_ok=True)
    salida = args.salida or os.path.join(DIR_SALIDA, "dashboard_balanceado.html")
    with open(salida, "w", encoding="utf-8") as f:
        f.write(html)

    kb = os.path.getsize(salida) / 1024.0
    log.info("Dashboard: %s  (%.0f KB)", os.path.abspath(salida), kb)
    if args.abrir:
        webbrowser.open("file:///" + os.path.abspath(salida).replace("\\", "/"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
