# -*- coding: utf-8 -*-
"""
Analiza un export crudo de MB51 que ya esta en raw/ y reporta que tan bien lo lee el
extractor: columnas, cuantas filas quedan vacias en cada campo, y filas sospechosas.

No toca SAP ni D1. Correr:   python analisis_raw.py raw\<archivo>.txt
"""

import collections
import sys

import extractor_mb51 as ex

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ruta = sys.argv[1] if len(sys.argv) > 1 else None
if not ruta:
    raise SystemExit("Uso: python analisis_raw.py raw\\mb51_AAAAMMDD_AAAAMMDD.txt")

texto = ex.leer_archivo(ruta)
CFG = {"separador_decimal": ",", "formato_fecha_sap": "%d.%m.%Y"}

# 1. Cuantas veces se repite la linea de encabezado? Si SAP la repite por pagina, esas
#    lineas entran como si fueran datos y meten basura en D1.
lineas = texto.splitlines()
repes = sum(1 for l in lineas if "Doc.mat" in l and "Fe.contab" in l)
print("Lineas de encabezado en el archivo: %d" % repes)
print("Lineas totales: %d" % len(lineas))

encabezados, crudas = ex.parsear_lista(texto)
print("\nColumnas (%d):" % len(encabezados))
mapa = ex.mapear_columnas(encabezados)
inverso = {v: k for k, v in mapa.items()}
for i, h in enumerate(encabezados):
    print("  %2d  %-26s -> %s" % (i, h, inverso.get(i, "(SIN MAPEAR)")))

filas = ex.construir_filas(encabezados, crudas, CFG)
print("\nFilas crudas: %d   |   filas armadas: %d   |   descartadas: %d"
      % (len(crudas), len(filas), len(crudas) - len(filas)))

# 2. Que tan lleno viene cada campo. Un campo 100% vacio es casi siempre un mapeo malo.
print("\nVACIOS POR CAMPO (de %d filas):" % len(filas))
campos = list(filas[0].keys()) if filas else []
for campo in campos:
    vacios = sum(1 for f in filas if f[campo] in (None, ""))
    marca = "  <-- TODO VACIO" if vacios == len(filas) else (
            "  <-- casi todo vacio" if vacios > len(filas) * 0.9 else "")
    print("  %-20s %6d vacios (%5.1f%%)%s"
          % (campo, vacios, 100.0 * vacios / max(1, len(filas)), marca))

# 3. Las clases de movimiento que aparecen, y el signo de la cantidad en cada una.
print("\nCLASES DE MOVIMIENTO y signo de la cantidad:")
por_clase = collections.defaultdict(lambda: [0, 0, 0])   # [positivas, negativas, nulas]
for f in filas:
    c = f["claseMovimiento"] or "(vacia)"
    q = f["cantidad"]
    if q is None:
        por_clase[c][2] += 1
    elif q < 0:
        por_clase[c][1] += 1
    else:
        por_clase[c][0] += 1
for clase in sorted(por_clase):
    pos, neg, nul = por_clase[clase]
    print("  CMv %-8s  positivas=%-6d negativas=%-6d sin cantidad=%-6d" % (clase, pos, neg, nul))

# 4. Claves duplicadas: si las hay, el upsert las pisaria y perderiamos filas.
claves = ["%s-%s-%s" % (f["documentoMaterial"], f["anioDocumento"], f["posicion"]) for f in filas]
repetidas = [c for c, n in collections.Counter(claves).items() if n > 1]
print("\nClaves unicas: %d de %d filas" % (len(set(claves)), len(claves)))
if repetidas:
    print("  DUPLICADAS (%d), muestra: %s" % (len(repetidas), repetidas[:5]))

# 5. Que son las filas que se cayeron. Descartar en silencio es justo lo que no se quiere:
#    si son subtotales, perfecto; si son movimientos reales, es un agujero.
i_doc = mapa.get("documentoMaterial")
i_pos = mapa.get("posicion")
caidas = [c for c in crudas
          if not (len(c) > i_doc and c[i_doc].strip())
          or not (len(c) > i_pos and c[i_pos].strip())]
print("\nFILAS DESCARTADAS (%d). Muestra de hasta 5:" % len(caidas))
for c in caidas[:5]:
    print("    %r" % (c[:8],))

# 6. Un par de filas de ejemplo para mirar a ojo.
print("\nPRIMERAS 2 FILAS ARMADAS:")
for f in filas[:2]:
    for k, v in f.items():
        print("    %-20s %r" % (k, v))
    print()
