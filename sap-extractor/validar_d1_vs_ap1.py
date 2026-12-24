# -*- coding: utf-8 -*-
"""Valida que lo que hay en D1 sea igual y completo frente a AP1 (SAP ECC, MB51).

Compara tres cosas y las deja en un Excel:

  1. sap_movimientos (D1)      vs  los movimientos que AP1 devuelve por MB51
  2. consumo_insumos (D1)      vs  lo que esas mismas reglas dan sobre los datos de AP1
  3. consumo_combustible (D1)  vs  idem, con el neteo de anulaciones

El lado de AP1 sale de un export de MB51. Hay dos formas de conseguirlo:

  --extraer        corre extractor_mb51.py con --sin-enviar, o sea baja de SAP a raw/
                   SIN tocar D1. Es la validacion de verdad: pregunta a AP1 hoy.
  (por defecto)    reusa los export que ya estan en raw/. No necesita SAP ni abrir
                   sesion, pero solo vale hasta donde llegan esos archivos, y un export
                   viejo no sabe de lo que se contabilizo despues.

Para cada fecha se usa UN solo archivo raw: el mas reciente de los que la cubren. Asi
un export incompleto (como los del 12 y 14 de diciembre de 2026) queda desplazado solo
por el barrido posterior, en vez de mezclarse. Las fechas que ningun archivo cubre se
reportan como "sin cobertura": no se puede opinar de ellas.

Uso:
    python validar_d1_vs_ap1.py --desde 2026-12-01 --hasta 2026-12-20
    python validar_d1_vs_ap1.py --desde 2026-12-15 --hasta 2026-12-20 --extraer
    python validar_d1_vs_ap1.py --mes 2026-11

No escribe nada en D1 ni en SAP. Solo lee.
"""

import argparse
import datetime as dt
import glob
import json
import logging
import os
import subprocess
import sys
import urllib.parse
import urllib.request

import extractor_mb51 as ex

AQUI = os.path.dirname(os.path.abspath(__file__))
DIR_RAW = os.path.join(AQUI, "raw")
DIR_SALIDA = os.path.join(AQUI, "validaciones")
AGENTE = "naturisa-validador-d1/1.0"

log = logging.getLogger("validador")

# Campos que se comparan fila a fila. Son los mismos de la huella del extractor: todos
# menos la clave, que ya identifica la fila.
CAMPOS = ex.CAMPOS_HUELLA

# Como se llama cada campo en D1 (snake) y en el parseo del extractor (camel).
D1_A_CAMPO = {
    "material": "material", "descripcion": "descripcion", "centro": "centro",
    "almacen": "almacen", "pedido": "pedido", "clase_movimiento": "claseMovimiento",
    "fecha": "fecha", "fecha_registro": "fechaRegistro", "hora": "hora",
    "cantidad": "cantidad", "cantidad_ume": "cantidadUme", "unidad": "unidad",
    "importe": "importe", "usuario": "usuario", "texto_cabecera": "textoCabecera",
    "orden": "orden", "centro_costo": "centroCosto",
    "documento_material": "documentoMaterial", "anio_documento": "anioDocumento",
    "posicion": "posicion",
}

NUMERICOS = ("cantidad", "cantidadUme", "importe")
# Tolerancia al comparar numeros: MB51 exporta con 3 decimales, D1 guarda REAL.
EPS = 0.001

# Reglas de los consumos. Copiadas de worker.js (refrescarConsumoInsumosDesdeSap y
# refrescarConsumoCombustibleDesdeSap). Si alguna vez cambian alla, hay que cambiarlas
# aqui: este script es un segundo par de ojos, no comparte codigo con el worker a
# proposito, porque un bug compartido no lo cazaria nadie.
COMB_MATERIALES = ("12000030", "12000031", "12000032", "12000033", "12000034")
NETEO_DIAS = 60


# --------------------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------------------

def preparar_logging():
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.setLevel(logging.INFO)
    log.addHandler(sh)
    # El extractor tambien habla (cuantas filas omitio por no tener almacen, etc.).
    # Se le engancha la misma salida, pero no su archivo de log: esto no es una corrida.
    ex.log.setLevel(logging.INFO)
    ex.log.addHandler(sh)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def texto(v):
    """Normaliza para comparar: None y '' son lo mismo, y los espacios no cuentan."""
    if v is None:
        return ""
    return str(v).strip()


def igual(campo, a, b):
    if campo in NUMERICOS:
        na, nb = a, b
        if na is None and nb is None:
            return True
        try:
            return abs(float(na or 0) - float(nb or 0)) <= EPS
        except (TypeError, ValueError):
            return texto(na) == texto(nb)
    return texto(a) == texto(b)


def dias(desde, hasta):
    d = desde
    while d <= hasta:
        yield d
        d += dt.timedelta(days=1)


def correr_dias(fecha, n):
    return fecha + dt.timedelta(days=n)


# --------------------------------------------------------------------------------------
# Lado AP1: los export de MB51
# --------------------------------------------------------------------------------------

def rango_de_archivo(ruta):
    """mb51_20261101_20261110.txt -> (date(2026,11,1), date(2026,11,10)). None si no cuadra."""
    nombre = os.path.basename(ruta)
    partes = os.path.splitext(nombre)[0].split("_")
    if len(partes) != 3 or partes[0] != "mb51":
        return None
    try:
        return (dt.datetime.strptime(partes[1], "%Y%m%d").date(),
                dt.datetime.strptime(partes[2], "%Y%m%d").date())
    except ValueError:
        return None


def elegir_archivos(rutas, desde, hasta):
    """Para cada fecha del rango, el export mas reciente que la cubre.

    Devuelve (asignacion {fecha: ruta}, sin_cobertura [fechas]).

    Por que el mas reciente y no la union: un export es una foto de AP1 en el momento en
    que se corrio. Si el del dia 12 no trae un documento que el del dia 15 si trae, no es
    que D1 tenga de mas: es que ese documento se contabilizo despues. Mezclarlos daria
    falsos 'sobran en D1'. Con el mas reciente, la comparacion es contra la foto mas nueva
    que tenemos de cada dia."""
    candidatos = []
    for r in rutas:
        rango = rango_de_archivo(r)
        if not rango:
            log.warning("Me salto %s: el nombre no dice que rango cubre.", os.path.basename(r))
            continue
        candidatos.append((rango[0], rango[1], os.path.getmtime(r), r))

    asignacion = {}
    sin_cobertura = []
    for d in dias(desde, hasta):
        cubren = [c for c in candidatos if c[0] <= d <= c[1]]
        if not cubren:
            sin_cobertura.append(d)
            continue
        asignacion[d] = max(cubren, key=lambda c: c[2])[3]
    return asignacion, sin_cobertura


def leer_raw(ruta, cfg):
    encabezados, crudas = ex.parsear_lista(ex.leer_archivo(ruta))
    filas = ex.construir_filas(encabezados, crudas, cfg)
    return filas


def filas_ap1(cfg, desde, hasta, rutas):
    """{clave: fila} de AP1, mas el detalle de que archivo cubrio cada fecha."""
    asignacion, sin_cobertura = elegir_archivos(rutas, desde, hasta)
    if not asignacion:
        raise SystemExit(
            "Ningun export de raw/ cubre %s..%s. Corre con --extraer para preguntarle a "
            "AP1 ahora mismo, o ajusta el rango." % (desde, hasta))

    # Un archivo puede cubrir varias fechas: se lee una sola vez.
    por_archivo = {}
    for fecha, ruta in asignacion.items():
        por_archivo.setdefault(ruta, set()).add(fecha.isoformat())

    filas = {}
    for ruta, fechas in sorted(por_archivo.items()):
        log.info("Leyendo %s (cubre %d fecha(s))...", os.path.basename(ruta), len(fechas))
        leidas = leer_raw(ruta, cfg)
        usadas = 0
        for f in leidas:
            if f.get("fecha") in fechas:
                filas[ex.clave_de(f)] = f
                usadas += 1
        log.info("  %d filas en el archivo, %d dentro de las fechas que le tocan.",
                 len(leidas), usadas)

    return filas, asignacion, sin_cobertura


def extraer_de_sap(desde, hasta, inicial):
    """Corre el extractor en modo solo-lectura (--sin-enviar) y devuelve los raw nuevos.

    Se llama al extractor como proceso aparte, no se importa su main(): asi la validacion
    usa exactamente el mismo camino que la carga de produccion, con sus defensas, y no una
    copia parecida."""
    cmd = [sys.executable, os.path.join(AQUI, "extractor_mb51.py"),
           "--desde", desde.isoformat(), "--hasta", hasta.isoformat(), "--sin-enviar"]
    if inicial:
        cmd.append("--inicial")
    log.info("Extrayendo de AP1 (no se envia nada a D1): %s", " ".join(cmd[1:]))
    antes = {r: os.path.getmtime(r) for r in glob.glob(os.path.join(DIR_RAW, "*.txt"))}
    res = subprocess.run(cmd, cwd=AQUI)
    if res.returncode != 0:
        raise SystemExit(
            "El extractor termino con codigo %d: no hay con que comparar. Revisa el log "
            "en logs/. Si fue 'Extraccion sospechosamente pobre', es justo lo que esta "
            "validacion busca: MB51 corrio con algun filtro heredado." % res.returncode)
    nuevos = [r for r in glob.glob(os.path.join(DIR_RAW, "*.txt"))
              if r not in antes or os.path.getmtime(r) > antes[r]]
    if not nuevos:
        raise SystemExit("El extractor no dejo ningun archivo nuevo en raw/.")
    log.info("AP1 respondio en %d archivo(s): %s", len(nuevos),
             ", ".join(os.path.basename(n) for n in nuevos))
    return nuevos


# --------------------------------------------------------------------------------------
# Lado D1
# --------------------------------------------------------------------------------------

def pedir(cfg, ruta, params):
    base = cfg["url_sync"].replace("/db/sap-movimientos/sync", "")
    url = base + ruta + "?" + urllib.parse.urlencode(params)
    pet = urllib.request.Request(url, headers={"X-Api-Key": cfg["api_key"],
                                               "User-Agent": AGENTE})
    with urllib.request.urlopen(pet, timeout=int(cfg["timeout_http"])) as r:
        return json.loads(r.read().decode("utf-8"))


def filas_d1(cfg, desde, hasta):
    """{clave: fila} de sap_movimientos, paginando."""
    filas = {}
    offset, lote = 0, 20000
    while True:
        d = pedir(cfg, "/db/sap-movimientos",
                  {"desde": desde.isoformat(), "hasta": hasta.isoformat(),
                   "limite": lote, "offset": offset})
        for r in d.get("data", []):
            fila = {campo: r.get(col) for col, campo in D1_A_CAMPO.items()}
            filas[ex.clave_de(fila)] = fila
        log.info("  D1: %d filas leidas...", len(filas))
        if not d.get("hayMas"):
            break
        offset += lote
    return filas


def consumos_d1(cfg, desde, hasta):
    """consumo_insumos y consumo_combustible de D1, recortados al rango.

    El GET de insumos filtra por 'desde' pero no por 'hasta', y el de combustible solo por
    anio: el recorte fino se hace aqui."""
    ins = pedir(cfg, "/db/consumo-insumos", {"desde": desde.isoformat()}).get("data", [])
    ins = [r for r in ins if desde.isoformat() <= texto(r.get("fecha")) <= hasta.isoformat()]

    comb = []
    for anio in sorted({desde.year, hasta.year}):
        comb += pedir(cfg, "/db/consumo-combustible", {"anio": anio}).get("data", [])
    comb = [r for r in comb if desde.isoformat() <= texto(r.get("fecha")) <= hasta.isoformat()]
    return ins, comb


# --------------------------------------------------------------------------------------
# Comparacion de sap_movimientos
# --------------------------------------------------------------------------------------

def comparar(ap1, d1, fechas_validas):
    """Compara AP1 contra D1, solo en las fechas que tienen cobertura de AP1.

    Devuelve (faltan, sobran, difieren). 'faltan' es lo grave: AP1 lo tiene y D1 no.
    'sobran' es lo raro: D1 tiene un movimiento que AP1 ya no devuelve. Puede pasar
    legitimamente si el export de AP1 es mas viejo que la carga, por eso --extraer es la
    unica forma de leerlo como error de verdad."""
    ap1_en_rango = {k: f for k, f in ap1.items() if texto(f.get("fecha")) in fechas_validas}
    d1_en_rango = {k: f for k, f in d1.items() if texto(f.get("fecha")) in fechas_validas}

    faltan = [ap1_en_rango[k] for k in sorted(set(ap1_en_rango) - set(d1_en_rango))]
    sobran = [d1_en_rango[k] for k in sorted(set(d1_en_rango) - set(ap1_en_rango))]

    difieren = []
    for k in sorted(set(ap1_en_rango) & set(d1_en_rango)):
        a, b = ap1_en_rango[k], d1_en_rango[k]
        for campo in CAMPOS:
            if not igual(campo, a.get(campo), b.get(campo)):
                difieren.append({
                    "clave": k, "fecha": a.get("fecha"), "campo": campo,
                    "ap1": a.get(campo), "d1": b.get(campo),
                    "material": a.get("material"), "descripcion": a.get("descripcion"),
                    "centro": a.get("centro"), "almacen": a.get("almacen"),
                    "claseMovimiento": a.get("claseMovimiento"),
                })
    return faltan, sobran, difieren, ap1_en_rango, d1_en_rango


def resumen_por_dia(ap1, d1, faltan, sobran, difieren, asignacion, sin_cobertura):
    por_dia = {}

    def celda(fecha):
        return por_dia.setdefault(fecha, {"ap1": 0, "d1": 0, "faltan": 0, "sobran": 0,
                                          "difieren": 0, "claves_dif": set()})

    for f in ap1.values():
        celda(texto(f.get("fecha")))["ap1"] += 1
    for f in d1.values():
        celda(texto(f.get("fecha")))["d1"] += 1
    for f in faltan:
        celda(texto(f.get("fecha")))["faltan"] += 1
    for f in sobran:
        celda(texto(f.get("fecha")))["sobran"] += 1
    for f in difieren:
        celda(texto(f.get("fecha")))["claves_dif"].add(f["clave"])

    filas = []
    todas = sorted(set(por_dia) | {d.isoformat() for d in sin_cobertura})
    for fecha in todas:
        c = por_dia.get(fecha, {"ap1": 0, "d1": 0, "faltan": 0, "sobran": 0, "claves_dif": set()})
        dia = dt.date.fromisoformat(fecha)
        ruta = asignacion.get(dia)
        filas.append({
            "fecha": fecha,
            "ap1": c["ap1"] if ruta else None,
            "d1": c["d1"],
            "diferencia": (c["d1"] - c["ap1"]) if ruta else None,
            "faltan_en_d1": c["faltan"] if ruta else None,
            "sobran_en_d1": c["sobran"] if ruta else None,
            "filas_con_diferencias": len(c["claves_dif"]) if ruta else None,
            "origen_ap1": os.path.basename(ruta) if ruta else "SIN COBERTURA",
        })
    return filas


# --------------------------------------------------------------------------------------
# Comparacion de los consumos
# --------------------------------------------------------------------------------------
#
# Las reglas estan reimplementadas aqui a partir del SQL del worker. Es a proposito: si
# este script llamara al worker para derivar, los dos se equivocarian igual y la
# validacion no diria nada.

def es_lab(almacen):
    a = texto(almacen).upper()
    return len(a) >= 2 and a[0] == "L" and a[1] in "1234"


def materiales_de_02(movs):
    """Materiales que alguna vez salen de un almacen '02' con 261/262.

    El worker lo calcula sobre TODA la tabla. Aqui solo se tiene la ventana, asi que se
    calcula sobre la union de AP1 y D1 del rango. Un material que en noviembre-diciembre
    nunca salio de un '02' pero si antes daria distinto; por eso las filas de almacen '09'
    se reportan aparte como 'depende del historico' en vez de como error."""
    mats = set()
    for f in movs:
        if (texto(f.get("claseMovimiento")) in ("261", "262")
                and texto(f.get("almacen")).endswith("02")
                and not es_lab(f.get("almacen"))):
            mats.add(texto(f.get("material")))
    return mats


def derivar_insumos(movs, mats02):
    """{clave_consumo: fila esperada} con las reglas de consumo_insumos."""
    esperado = {}
    dudosas = {}
    for f in movs:
        cm = texto(f.get("claseMovimiento"))
        alm = texto(f.get("almacen"))
        if cm not in ("261", "262") or not alm or es_lab(alm):
            continue
        por_09 = False
        if alm.endswith("02"):
            pass
        elif alm.endswith("09") and texto(f.get("material")) in mats02:
            por_09 = True
        else:
            continue
        signo = -1 if cm == "262" else 1
        fila = {
            "clave": "%s||%s" % (texto(f.get("documentoMaterial")), texto(f.get("posicion"))),
            "fecha": texto(f.get("fecha")),
            "codigo_material": texto(f.get("material")),
            "descripcion": texto(f.get("descripcion")),
            "almacen": alm,
            "tipo_movimiento": cm,
            "cantidad": signo * abs(float(f.get("cantidad") or 0)),
            "importe": signo * abs(float(f.get("importe") or 0)),
            "orden_control": texto(f.get("orden")) or None,
        }
        esperado[fila["clave"]] = fila
        if por_09:
            dudosas[fila["clave"]] = fila
    return esperado, dudosas


def derivar_combustible(movs_ventana, movs_neteo):
    """{clave: fila} con las reglas de consumo_combustible, incluido el neteo.

    movs_neteo es la ventana ensanchada +-60 dias, que es donde el worker busca las
    anulaciones cruzadas de mes."""
    def gk(f):
        return "|".join([
            texto(f.get("orden")),
            texto(f.get("descripcion")).lower(),
            texto(f.get("almacen")),
            texto(f.get("centroCosto")),
            "%.4f" % round(abs(float(f.get("cantidad") or 0)), 4),
        ])

    del_grupo = [f for f in movs_neteo
                 if texto(f.get("material")) in COMB_MATERIALES
                 and texto(f.get("claseMovimiento")) in ("201", "202", "261", "262")]

    anulaciones = {}
    for f in del_grupo:
        if texto(f.get("claseMovimiento")) in ("202", "262"):
            anulaciones[gk(f)] = anulaciones.get(gk(f), 0) + 1

    consumos = [f for f in del_grupo if texto(f.get("claseMovimiento")) in ("201", "261")]
    # Mismo orden que el ROW_NUMBER() del worker: se descarta el mas reciente.
    consumos.sort(key=lambda f: (texto(f.get("fecha")),
                                 texto(f.get("documentoMaterial")),
                                 texto(f.get("posicion"))), reverse=True)

    vistos = {}
    esperado = {}
    ambiguas = set()
    fechas_ventana = {texto(f.get("fecha")) for f in movs_ventana}
    for f in consumos:
        g = gk(f)
        vistos[g] = vistos.get(g, 0) + 1
        if vistos[g] <= anulaciones.get(g, 0):
            continue  # anulado: no entra
        if texto(f.get("fecha")) not in fechas_ventana:
            continue
        clave = "%s||%s" % (texto(f.get("documentoMaterial")), texto(f.get("posicion")))
        esperado[clave] = {
            "clave": clave,
            "fecha": texto(f.get("fecha")),
            "descripcion": texto(f.get("descripcion")),
            "almacen": texto(f.get("almacen")),
            "centro_costo": texto(f.get("centroCosto")),
            "clase_movimiento": texto(f.get("claseMovimiento")),
            "cantidad": abs(float(f.get("cantidad") or 0)),
            "importe": abs(float(f.get("importe") or 0)),
            "orden_control": texto(f.get("orden")) or None,
        }
        if anulaciones.get(g):
            ambiguas.add(clave)
    return esperado, ambiguas


def comparar_consumo(esperado, reales, campos_num, campos_txt, marcadas=()):
    """Compara un dict esperado contra las filas que tiene D1. Devuelve tres listas."""
    por_clave = {texto(r.get("clave")): r for r in reales}
    faltan = [esperado[k] for k in sorted(set(esperado) - set(por_clave))]
    sobran = [por_clave[k] for k in sorted(set(por_clave) - set(esperado))]
    difieren = []
    for k in sorted(set(esperado) & set(por_clave)):
        e, r = esperado[k], por_clave[k]
        for campo in campos_num + campos_txt:
            a, b = e.get(campo), r.get(campo)
            ok = (abs(float(a or 0) - float(b or 0)) <= EPS) if campo in campos_num \
                else texto(a) == texto(b)
            if not ok:
                difieren.append({"clave": k, "fecha": e.get("fecha"), "campo": campo,
                                 "esperado_de_ap1": a, "en_d1": b,
                                 "neteo_ambiguo": "si" if k in marcadas else ""})
    return faltan, sobran, difieren


# --------------------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------------------

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

AZUL = PatternFill("solid", fgColor="1F3864")
ROJO = PatternFill("solid", fgColor="C00000")
VERDE = PatternFill("solid", fgColor="2E7D32")
AMBAR = PatternFill("solid", fgColor="B06C00")
BLANCO = Font(color="FFFFFF", bold=True)


def hoja(wb, titulo, columnas, filas, limite=None, relleno=AZUL):
    """Vuelca filas (lista de dicts) en una hoja nueva, con filtro y encabezado fijo."""
    ws = wb.create_sheet(titulo[:31])
    recortado = False
    if limite and len(filas) > limite:
        filas = filas[:limite]
        recortado = True

    ws.append([c for c in columnas])
    for celda in ws[1]:
        celda.fill = relleno
        celda.font = BLANCO
        celda.alignment = Alignment(vertical="center")
    for f in filas:
        ws.append([f.get(c) for c in columnas])

    ws.freeze_panes = "A2"
    if filas:
        ws.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(columnas)), len(filas) + 1)
    for i, c in enumerate(columnas, start=1):
        ancho = max(len(str(c)) + 2, 12)
        if c in ("descripcion", "texto_cabecera", "textoCabecera", "origen_ap1", "detalle"):
            ancho = 34
        ws.column_dimensions[get_column_letter(i)].width = ancho
    if recortado:
        ws.append([])
        ws.append(["... recortado: hay mas filas de las que se muestran. "
                   "Usa --max-detalle para subir el tope."])
    return ws


def escribir_excel(ruta, contexto, por_dia, faltan, sobran, difieren,
                   cons_ins, cons_comb, limite):
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"

    def linea(etiqueta, valor, relleno=None):
        ws.append([etiqueta, valor])
        if relleno:
            ws.cell(row=ws.max_row, column=2).fill = relleno
            ws.cell(row=ws.max_row, column=2).font = BLANCO

    ws.append(["Validacion D1 vs AP1 (SAP ECC / MB51)"])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([])
    for etiqueta, valor in contexto["cabecera"]:
        linea(etiqueta, valor)
    ws.append([])

    ws.append(["sap_movimientos", "filas"])
    for celda in ws[ws.max_row]:
        celda.fill = AZUL
        celda.font = BLANCO
    linea("En AP1 (fechas con cobertura)", contexto["ap1"])
    linea("En D1 (mismas fechas)", contexto["d1"])
    linea("Faltan en D1 (AP1 las tiene)", len(faltan), ROJO if faltan else VERDE)
    linea("Sobran en D1 (AP1 ya no las trae)", len(sobran), AMBAR if sobran else VERDE)
    linea("Filas con algun campo distinto", contexto["claves_dif"],
          ROJO if contexto["claves_dif"] else VERDE)
    ws.append([])

    if cons_ins is not None:
        ws.append(["consumo_insumos", "filas"])
        for celda in ws[ws.max_row]:
            celda.fill = AZUL
            celda.font = BLANCO
        linea("Esperadas segun AP1", cons_ins["esperadas"])
        linea("En D1", cons_ins["en_d1"])
        linea("Faltan en D1", len(cons_ins["faltan"]), ROJO if cons_ins["faltan"] else VERDE)
        linea("Sobran en D1", len(cons_ins["sobran"]), AMBAR if cons_ins["sobran"] else VERDE)
        linea("Con algun campo distinto", cons_ins["n_difieren"],
              ROJO if cons_ins["n_difieren"] else VERDE)
        linea("De almacen '09' (dependen del historico)", cons_ins["dudosas"])
        ws.append([])

        ws.append(["consumo_combustible", "filas"])
        for celda in ws[ws.max_row]:
            celda.fill = AZUL
            celda.font = BLANCO
        linea("Esperadas segun AP1", cons_comb["esperadas"])
        linea("En D1", cons_comb["en_d1"])
        linea("Faltan en D1", len(cons_comb["faltan"]), ROJO if cons_comb["faltan"] else VERDE)
        linea("Sobran en D1", len(cons_comb["sobran"]), AMBAR if cons_comb["sobran"] else VERDE)
        linea("Con algun campo distinto", cons_comb["n_difieren"],
              ROJO if cons_comb["n_difieren"] else VERDE)
        linea("Con neteo ambiguo", cons_comb["ambiguas"])
        ws.append([])

    ws.append(["Veredicto"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
    for texto_linea in contexto["veredicto"]:
        ws.append([texto_linea])
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 26

    COLS_MOV = ["clave", "fecha", "documentoMaterial", "anioDocumento", "posicion",
                "material", "descripcion", "centro", "almacen", "claseMovimiento",
                "cantidad", "unidad", "importe", "orden", "centroCosto", "pedido",
                "usuario", "textoCabecera", "fechaRegistro", "hora"]

    def con_clave(filas_mov):
        salida = []
        for f in filas_mov:
            d = dict(f)
            d["clave"] = ex.clave_de(f)
            salida.append(d)
        return salida

    hoja(wb, "Por dia", ["fecha", "ap1", "d1", "diferencia", "faltan_en_d1",
                         "sobran_en_d1", "filas_con_diferencias", "origen_ap1"], por_dia)
    hoja(wb, "Faltan en D1", COLS_MOV, con_clave(faltan), limite, ROJO)
    hoja(wb, "Sobran en D1", COLS_MOV, con_clave(sobran), limite, AMBAR)
    hoja(wb, "Campos distintos", ["clave", "fecha", "campo", "ap1", "d1", "material",
                                  "descripcion", "centro", "almacen", "claseMovimiento"],
         difieren, limite, ROJO)

    if cons_ins is not None:
        hoja(wb, "Consumo insumos", ["problema", "clave", "fecha", "codigo_material",
                                     "descripcion", "almacen", "tipo_movimiento",
                                     "cantidad", "importe", "orden_control", "detalle"],
             cons_ins["detalle"], limite)
        hoja(wb, "Consumo combustible", ["problema", "clave", "fecha", "descripcion",
                                         "almacen", "centro_costo", "clase_movimiento",
                                         "cantidad", "importe", "orden_control", "detalle"],
             cons_comb["detalle"], limite)

    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    wb.save(ruta)
    return ruta


# --------------------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Valida sap_movimientos y los consumos de D1 contra AP1 (MB51).")
    ap.add_argument("--desde", help="fecha inicial YYYY-MM-DD (por defecto, fecha_minima)")
    ap.add_argument("--hasta", help="fecha final YYYY-MM-DD (por defecto, hoy)")
    ap.add_argument("--mes", metavar="AAAA-MM", help="atajo: un mes natural completo")
    ap.add_argument("--extraer", action="store_true",
                    help="baja de SAP ahora con --sin-enviar en vez de usar raw/. "
                         "Es la validacion de verdad; necesita SAP GUI abierto.")
    ap.add_argument("--raw", nargs="*", help="export concretos a usar como AP1")
    ap.add_argument("--salida", help="ruta del .xlsx")
    ap.add_argument("--sin-consumos", action="store_true",
                    help="solo sap_movimientos, no revisa las dos tablas de consumo")
    ap.add_argument("--max-detalle", type=int, default=20000,
                    help="tope de filas por hoja de detalle (20000 por defecto)")
    args = ap.parse_args()

    preparar_logging()
    cfg = ex.cargar_config(exigir_envio=True)

    hoy = dt.date.today()
    if args.mes:
        anio, mes = (int(x) for x in args.mes.split("-"))
        desde = dt.date(anio, mes, 1)
        hasta = (dt.date(anio + (mes == 12), (mes % 12) + 1, 1) - dt.timedelta(days=1))
    else:
        desde = dt.date.fromisoformat(args.desde) if args.desde \
            else dt.date.fromisoformat(cfg["fecha_minima"])
        hasta = dt.date.fromisoformat(args.hasta) if args.hasta else hoy
    # Mismo piso que el extractor: antes de fecha_minima no hay nada en sap_movimientos,
    # asi que compararlo solo daria 'faltan en D1' falsos.
    piso = dt.date.fromisoformat(cfg["fecha_minima"])
    if desde < piso:
        log.info("desde=%s es anterior al piso fecha_minima=%s: se recorta.", desde, piso)
        desde = piso
    if hasta > hoy:
        hasta = hoy
    if desde > hasta:
        raise SystemExit("El rango esta al reves.")
    log.info("Rango a validar: %s .. %s", desde, hasta)

    # --- lado AP1 ---
    if args.extraer:
        rutas = extraer_de_sap(desde, hasta, inicial=(hasta - desde).days > 10)
    elif args.raw:
        rutas = []
        for patron in args.raw:
            rutas += glob.glob(patron) or [patron]
    else:
        rutas = glob.glob(os.path.join(DIR_RAW, "mb51_*.txt"))
        log.info("Sin --extraer: se usan los %d export que ya hay en raw/. "
                 "Ojo, un export viejo no sabe de lo contabilizado despues.", len(rutas))

    ap1, asignacion, sin_cobertura = filas_ap1(cfg, desde, hasta, rutas)
    fechas_validas = {d.isoformat() for d in asignacion}
    log.info("AP1: %d movimientos en %d fecha(s) con cobertura.", len(ap1), len(fechas_validas))
    if sin_cobertura:
        log.warning("%d fecha(s) sin cobertura de AP1, no se opina de ellas: %s",
                    len(sin_cobertura),
                    ", ".join(d.isoformat() for d in sin_cobertura[:10])
                    + (" ..." if len(sin_cobertura) > 10 else ""))

    # --- lado D1 ---
    log.info("Leyendo sap_movimientos de D1...")
    d1 = filas_d1(cfg, desde, hasta)
    log.info("D1: %d movimientos en el rango.", len(d1))

    faltan, sobran, difieren, ap1_rango, d1_rango = comparar(ap1, d1, fechas_validas)
    claves_dif = len({d["clave"] for d in difieren})
    log.info("Faltan en D1: %d | Sobran en D1: %d | Filas con campos distintos: %d",
             len(faltan), len(sobran), claves_dif)

    por_dia = resumen_por_dia(ap1_rango, d1_rango, faltan, sobran, difieren,
                              asignacion, sin_cobertura)

    # --- consumos ---
    cons_ins = cons_comb = None
    if not args.sin_consumos:
        log.info("Leyendo consumo_insumos y consumo_combustible de D1...")
        ins_d1, comb_d1 = consumos_d1(cfg, desde, hasta)
        ins_d1 = [r for r in ins_d1 if texto(r.get("fecha")) in fechas_validas]
        comb_d1 = [r for r in comb_d1 if texto(r.get("fecha")) in fechas_validas]
        log.info("D1: %d filas de insumos, %d de combustible.", len(ins_d1), len(comb_d1))

        movs_ap1 = list(ap1_rango.values())
        mats02 = materiales_de_02(movs_ap1 + list(d1_rango.values()))
        esp_ins, dudosas = derivar_insumos(movs_ap1, mats02)
        f_ins, s_ins, d_ins = comparar_consumo(
            esp_ins, ins_d1, ("cantidad", "importe"),
            ("codigo_material", "almacen", "tipo_movimiento", "fecha"))

        # El neteo del combustible mira 60 dias fuera de la ventana. Esos dias se traen de
        # D1: fuera del rango validado no hay export de AP1 con que mirarlos.
        log.info("Leyendo la ventana de neteo del combustible (+-%d dias)...", NETEO_DIAS)
        d1_ancho = filas_d1(cfg, correr_dias(desde, -NETEO_DIAS), correr_dias(hasta, NETEO_DIAS))
        union = dict(d1_ancho)
        union.update(ap1_rango)   # donde hay AP1, manda AP1
        esp_comb, ambiguas = derivar_combustible(movs_ap1, list(union.values()))
        f_comb, s_comb, d_comb = comparar_consumo(
            esp_comb, comb_d1, ("cantidad", "importe"),
            ("almacen", "centro_costo", "clase_movimiento", "fecha"), ambiguas)

        def detalle(faltan_, sobran_, difieren_):
            filas = []
            for f in faltan_:
                filas.append(dict(f, problema="FALTA EN D1",
                                  detalle="AP1 la trae y la tabla de consumo no"))
            for f in sobran_:
                filas.append(dict(f, problema="SOBRA EN D1",
                                  detalle="esta en la tabla de consumo y no sale de AP1"))
            for f in difieren_:
                filas.append(dict(f, problema="CAMPO DISTINTO",
                                  detalle="%s: AP1=%s / D1=%s%s" % (
                                      f["campo"], f["esperado_de_ap1"], f["en_d1"],
                                      "  (neteo ambiguo)" if f.get("neteo_ambiguo") else "")))
            return filas

        cons_ins = {"esperadas": len(esp_ins), "en_d1": len(ins_d1), "faltan": f_ins,
                    "sobran": s_ins, "n_difieren": len({d["clave"] for d in d_ins}),
                    "dudosas": len(dudosas), "detalle": detalle(f_ins, s_ins, d_ins)}
        cons_comb = {"esperadas": len(esp_comb), "en_d1": len(comb_d1), "faltan": f_comb,
                     "sobran": s_comb, "n_difieren": len({d["clave"] for d in d_comb}),
                     "ambiguas": len(ambiguas), "detalle": detalle(f_comb, s_comb, d_comb)}
        log.info("Insumos: faltan %d, sobran %d, distintas %d | Combustible: faltan %d, "
                 "sobran %d, distintas %d", len(f_ins), len(s_ins), cons_ins["n_difieren"],
                 len(f_comb), len(s_comb), cons_comb["n_difieren"])

    # --- veredicto ---
    veredicto = []
    if not faltan and not claves_dif:
        veredicto.append("sap_movimientos: COMPLETO E IGUAL en las fechas con cobertura.")
    else:
        if faltan:
            veredicto.append("sap_movimientos: INCOMPLETO. Faltan %d movimientos que AP1 si "
                             "tiene (hoja 'Faltan en D1')." % len(faltan))
        if claves_dif:
            veredicto.append("sap_movimientos: %d filas con algun campo distinto "
                             "(hoja 'Campos distintos')." % claves_dif)
    if sobran:
        veredicto.append("%d filas estan en D1 y no en este export de AP1. Si el export es "
                         "mas viejo que la carga, es normal; con --extraer no lo seria."
                         % len(sobran))
    if sin_cobertura:
        veredicto.append("%d fecha(s) del rango no tienen export de AP1: no se validaron. "
                         "Corre con --extraer para cubrirlas." % len(sin_cobertura))
    if cons_ins is not None:
        for nombre, c in (("consumo_insumos", cons_ins), ("consumo_combustible", cons_comb)):
            if not c["faltan"] and not c["sobran"] and not c["n_difieren"]:
                veredicto.append("%s: cuadra con AP1." % nombre)
            else:
                veredicto.append("%s: faltan %d, sobran %d, %d con campos distintos."
                                 % (nombre, len(c["faltan"]), len(c["sobran"]),
                                    c["n_difieren"]))

    contexto = {
        "cabecera": [
            ("Generado", dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("Rango validado", "%s a %s" % (desde, hasta)),
            ("Fechas con cobertura de AP1", len(fechas_validas)),
            ("Fechas sin cobertura", len(sin_cobertura)),
            ("Origen del lado AP1", "extraccion de SAP ahora (--extraer)" if args.extraer
             else "export que ya estaban en raw/"),
            ("Base D1", "naturisa-sap-movimientos"),
        ],
        "ap1": len(ap1_rango), "d1": len(d1_rango), "claves_dif": claves_dif,
        "veredicto": veredicto,
    }

    salida = args.salida or os.path.join(
        DIR_SALIDA, "validacion_d1_vs_ap1_%s_%s_%s.xlsx"
        % (desde.strftime("%Y%m%d"), hasta.strftime("%Y%m%d"),
           dt.datetime.now().strftime("%H%M")))
    escribir_excel(salida, contexto, por_dia, faltan, sobran, difieren,
                   cons_ins, cons_comb, args.max_detalle)
    log.info("Excel: %s", os.path.abspath(salida))
    for v in veredicto:
        log.info("  - %s", v)
    return 0 if not faltan and not claves_dif else 2


if __name__ == "__main__":
    sys.exit(main())
