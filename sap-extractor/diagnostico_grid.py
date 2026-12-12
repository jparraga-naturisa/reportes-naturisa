# -*- coding: utf-8 -*-
"""
Diagnostico de un solo uso: mira la pantalla de resultados de MB51 que ya esta abierta y
reporta que objeto es la lista y por donde se puede exportar.

NO ejecuta MB51 ni toca nada: solo lee la sesion tal como esta. Correr con el resultado de
MB51 en pantalla:

    python diagnostico_grid.py
"""

import sys

import extractor_mb51 as ex

try:
    import win32com.client
except ImportError:
    raise SystemExit("Falta pywin32.")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sesion = win32com.client.GetObject("SAPGUI").GetScriptingEngine.Children(0).Children(0)

print("=" * 78)
print("1) QUE DEVUELVE buscar_grid()")
print("=" * 78)
grid = ex.buscar_grid(sesion)
if grid is None:
    print("  buscar_grid() devolvio None: no hay ALV reconocible en pantalla.")
else:
    for prop in ("Id", "Type", "SubType", "Name", "RowCount", "ColumnCount", "VisibleRowCount"):
        try:
            print("  %-16s = %r" % (prop, getattr(grid, prop)))
        except Exception as e:
            print("  %-16s -> no disponible (%s)" % (prop, type(e).__name__))

    print("\n  Metodos de exportacion, cual responde:")
    for metodo in ("pressToolbarContextButton", "selectContextMenuItem", "contextMenu",
                   "pressToolbarButton", "selectedRows", "getCellValue", "setCurrentCell"):
        existe = hasattr(grid, metodo)
        print("    %-28s %s" % (metodo, "SI" if existe else "no"))

    # Si el grid expone las columnas, se listan: son los encabezados REALES, sin el
    # recorte que mete la exportacion a archivo.
    try:
        cols = grid.ColumnOrder
        print("\n  ColumnOrder (%d columnas):" % cols.Count)
        for i in range(cols.Count):
            nombre = cols.ElementAt(i)
            try:
                titulo = grid.GetDisplayedColumnTitle(nombre)
            except Exception:
                titulo = "?"
            print("    %-22s %s" % (nombre, titulo))
    except Exception as e:
        print("\n  ColumnOrder no disponible (%s)" % type(e).__name__)

print()
print("=" * 78)
print("2) ARBOL DE CONTROLES DE wnd[0]/usr")
print("=" * 78)
raiz = ex.obtener(sesion, "wnd[0]/usr")
if raiz is None:
    print("  wnd[0]/usr no existe.")
else:
    ex.volcar_controles(raiz, maximo=4)

print()
print("=" * 78)
print("3) MENU 'Lista' -> por aqui se puede exportar sin el menu contextual")
print("=" * 78)


def volcar_menu(nodo, ruta="", profundidad=0):
    if profundidad > 3:
        return
    try:
        texto = (getattr(nodo, "Text", "") or "").strip()
        ident = nodo.Id
    except Exception:
        return
    if texto:
        print("  %s%s" % ("  " * profundidad, texto))
        print("  %s    %s" % ("  " * profundidad, ident.split("/ses[0]/")[-1]))
    try:
        hijos = nodo.Children
        total = hijos.Count
    except Exception:
        return
    for i in range(total):
        try:
            volcar_menu(hijos.ElementAt(i), ruta, profundidad + 1)
        except Exception:
            continue


mbar = ex.obtener(sesion, "wnd[0]/mbar")
if mbar is None:
    print("  No hay barra de menus en esta pantalla.")
else:
    volcar_menu(mbar)

print()
print("=" * 78)
print("4) BARRA DE ESTADO")
print("=" * 78)
print("  %r" % ex.leer_barra_estado(sesion))
