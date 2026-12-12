# -*- coding: utf-8 -*-
"""Agrega la columna 'Ejercicio' al layout de MB51 y lo guarda como variante propia.

Por que hace falta: sin esa columna, el extractor deduce el anio del documento de
material (MJAHR) a partir del anio de la fecha de contabilizacion. Acierta casi siempre,
pero es una suposicion, y la clave primaria en D1 depende de ella.

    python layout_ejercicio.py --ver        solo mira y reporta: no cambia nada
    python layout_ejercicio.py --aplicar    agrega la columna y guarda la variante
"""

import argparse
import datetime as dt
import sys
import time

import extractor_mb51 as ex

TAB = ("wnd[1]/usr/tabsG_TS_ALV/tabpALV_M_R1/"
       "ssubSUB_CONFIGURATION:SAPLSALV_CUL_COLUMN_SELECTION:0620")
GRID_POOL  = TAB + "/cntlCONTAINER1_LAYO/shellcont/shell"   # campos ocultos (47)
GRID_VISIB = TAB + "/cntlCONTAINER2_LAYO/shellcont/shell"   # columnas que salen (21)
BTN_MOSTRAR = TAB + "/btnAPP_WL_SING"      # "Visual.cmpo.seleccionados"
# Texto exacto del campo en el pool, leido del propio dialogo.
CAMPO = "Ejerc.documento mat."
# Un layout propio, no el del usuario. Guardar encima de "JPARRAGA ( centro de costo )"
# le cambiaria la pantalla a quien use MB51 a mano, y ese layout no es nuestro.
# Global (empieza por "/") para que siga valiendo si esto se mueve a otro usuario;
# si Basis no da permiso de layouts globales, se cae al de usuario.
LAYOUT_GLOBAL = "/NATURISA"
LAYOUT_USUARIO = "MB51EXTR"
DESCRIPCION = "Extractor MB51 a D1"
SAVE = ("wnd[1]/usr/tabsG_TS_ALV/tabpALV_M_R8/"
        "ssubSUB_CONFIGURATION:SAPLSALV_CUL_LAYOUT_SAVE_AS:0501")


def arbol(nodo, prof=0, max_prof=6):
    pad = "  " * prof
    try:
        tipo, ident = nodo.Type, nodo.Id
    except Exception:
        return
    corto = ident.split("ses[0]")[-1] if "ses[0]" in ident else ident
    texto = ""
    for attr in ("Text", "Tooltip"):
        try:
            v = getattr(nodo, attr)
            if v:
                texto = " | %s" % v[:60]
                break
        except Exception:
            pass
    print("%s%-20s %s%s" % (pad, tipo, corto.split("/wnd[2]")[-1] or corto, texto))
    if prof >= max_prof:
        return
    try:
        hijos = nodo.Children
        n = hijos.Count
    except Exception:
        return
    for i in range(n):
        try:
            arbol(hijos(i), prof + 1, max_prof)
        except Exception:
            continue


def columnas_de(grid):
    """Nombres tecnicos de las columnas del grid del dialogo."""
    try:
        return [c for c in grid.ColumnOrder]
    except Exception:
        return []


def filas_de(grid, etiqueta):
    """Lee todas las filas. El grid es perezoso: solo entrega lo visible, asi que hay
    que ir desplazandolo a mano."""
    try:
        total = grid.RowCount
    except Exception as e:
        print("  %s: no se pudo leer RowCount (%s)" % (etiqueta, e))
        return []
    cols = columnas_de(grid)
    if not cols:
        print("  %s: sin columnas legibles" % etiqueta)
        return []
    # La columna con el texto del campo suele llamarse asi; si no, se usa la primera.
    col = None
    for candidata in ("SELTEXT", "TEXT", "FIELDTEXT", "SCRTEXT_L"):
        if candidata in cols:
            col = candidata
            break
    if col is None:
        col = cols[0]

    filas = []
    i = 0
    while i < total:
        try:
            grid.firstVisibleRow = i
        except Exception:
            pass
        leidas = 0
        for j in range(i, total):
            try:
                filas.append((j, grid.GetCellValue(j, col)))
                leidas += 1
            except Exception:
                break
        if leidas == 0:
            break
        i += leidas
    return filas


def abrir_dialogo(sesion, cfg):
    hoy = dt.date.today()
    ex.abrir_transaccion(sesion, cfg["transaccion"])
    ex.llenar_seleccion(sesion, cfg, hoy - dt.timedelta(days=1), hoy)
    if not ex.ejecutar(sesion, int(cfg["espera_sap"])):
        raise SystemExit("MB51 no devolvio filas: sin resultado no se abre el layout.")
    menu = ex.buscar_menu(sesion.findById("wnd[0]/mbar"), ["opciones", "configuraci"])
    disp = ex.buscar_menu(menu, ["variante", "disposici", "layout"])
    actuales = ex.buscar_menu(disp, ["actuales", "current"])
    actuales.select()
    time.sleep(2)
    if ex.obtener(sesion, "wnd[1]") is None:
        raise SystemExit("No se abrio el dialogo 'Modificar layout'.")
    return sesion.findById("wnd[1]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ver", action="store_true", help="solo reportar, no tocar nada")
    ap.add_argument("--aplicar", action="store_true", help="agregar la columna")
    ap.add_argument("--confirmar", action="store_true",
                    help="con --aplicar: llega hasta guardar de verdad")
    args = ap.parse_args()
    if not (args.ver or args.aplicar):
        ap.error("elige --ver o --aplicar")

    ex.preparar_logging()
    cfg = ex.cargar_config(exigir_envio=False)
    cfg["sesion_nueva"] = True
    sesion = ex.conectar_sap(cfg)
    try:
        abrir_dialogo(sesion, cfg)
        try:
            actual = sesion.findById("wnd[1]/usr/txtGS_SCREEN-LAYOUT_TITLE").Text
        except Exception:
            actual = "(no legible)"
        print("\nLayout actual: %s" % actual)

        for ident, etiqueta in ((GRID_POOL, "POOL (ocultas)"), (GRID_VISIB, "VISIBLES")):
            grid = ex.obtener(sesion, ident)
            if grid is None:
                print("\n%s: NO ENCONTRADO" % etiqueta)
                continue
            print("\n--- %s  (columnas tecnicas: %s) ---"
                  % (etiqueta, ", ".join(columnas_de(grid)) or "?"))
            filas = filas_de(grid, etiqueta)
            print("  %d filas" % len(filas))
            for i, texto in filas:
                marca = "  <<<" if "jercic" in (texto or "") else ""
                print("   [%3d] %s%s" % (i, texto, marca))

        if args.ver:
            print("\n=== CERRANDO SIN GUARDAR (modo --ver) ===")
            sesion.findById("wnd[1]/tbar[0]/btn[12]").press()
            time.sleep(1)
            return 0

        # --- aplicar -------------------------------------------------------------------
        pool = ex.obtener(sesion, GRID_POOL)
        fila = None
        for i, texto in filas_de(pool, "pool"):
            if (texto or "").strip() == CAMPO:
                fila = i
                break
        if fila is None:
            raise SystemExit("No encontre '%s' entre los campos ocultos." % CAMPO)
        print("\n'%s' esta en la fila %d del pool. Seleccionando..." % (CAMPO, fila))

        pool.setCurrentCell(fila, "SELTEXT")
        pool.selectedRows = str(fila)
        time.sleep(0.5)
        sesion.findById(BTN_MOSTRAR).press()
        time.sleep(1.5)

        # Comprobar que de verdad paso al lado de las visibles antes de guardar nada.
        visibles = [t for _, t in filas_de(ex.obtener(sesion, GRID_VISIB), "visibles")]
        if CAMPO not in [v.strip() for v in visibles if v]:
            raise SystemExit("El campo no aparecio entre las visibles. No se guarda nada.")
        print("OK: ahora hay %d columnas visibles y '%s' esta entre ellas."
              % (len(visibles), CAMPO))

        # "Guardar como" desde el propio dialogo no abrio nada: se aplica el cambio con
        # "Tomar" y se graba desde el menu de la lista, que es el camino que si funciona.
        print("\nAplicando con 'Tomar'...")
        sesion.findById("wnd[1]/tbar[0]/btn[0]").press()
        time.sleep(2)

        for w in ("wnd[1]", "wnd[2]"):
            if ex.obtener(sesion, w) is not None:
                print("  quedo abierta %s: %s" % (w, sesion.findById(w).Text))

        print("\nAbriendo Opciones > Variante de visualizacion > Grabar...")
        menu = ex.buscar_menu(sesion.findById("wnd[0]/mbar"), ["opciones", "configuraci"])
        disp = ex.buscar_menu(menu, ["variante", "disposici", "layout"])
        grabar = ex.buscar_menu(disp, ["grabar", "guardar", "save"])
        if grabar is None:
            raise SystemExit("No encontre la entrada 'Grabar...' del menu.")
        grabar.select()
        time.sleep(2)

        ventana = None
        for w in ("wnd[1]", "wnd[2]"):
            if ex.obtener(sesion, w) is not None:
                ventana = w
        if ventana is None:
            raise SystemExit("No se abrio ningun dialogo de grabacion.")
        print("\nDialogo en %s: %s" % (ventana, sesion.findById(ventana).Text))
        print("\n=== ARBOL DEL DIALOGO DE GRABACION ===")
        arbol(sesion.findById(ventana), max_prof=7)

        if not args.confirmar:
            print("\n=== SIN --confirmar: se cancela, no se graba nada ===")
            try:
                sesion.findById(ventana + "/tbar[0]/btn[12]").press()
            except Exception:
                sesion.findById("wnd[0]").sendVKey(12)
            time.sleep(1)
            return 0

        # --- grabar de verdad ----------------------------------------------------------
        def intentar(nombre, usuario_especifico):
            sesion.findById(SAVE + "/txtG51_SCREEN-VARIANT").text = nombre
            sesion.findById(SAVE + "/txtG51_SCREEN-LTDXT_TEXT").text = DESCRIPCION
            sesion.findById(SAVE + "/chkG51_SCREEN-USPEC").selected = usuario_especifico
            # Nunca marcar "Param.previa": eso lo convertiria en el layout por omision
            # de MB51 para todo el mundo, que no es lo que se pidio.
            sesion.findById(SAVE + "/chkG51_SCREEN-DEFAULTVAR").selected = False
            time.sleep(0.5)
            sesion.findById("wnd[1]/tbar[0]/btn[0]").press()
            time.sleep(2)
            # Si el dialogo sigue abierto, no grabo: SAP dejo el error en la barra.
            if ex.obtener(sesion, "wnd[1]") is None:
                return True, ""
            msg = ex.leer_barra_estado(sesion)
            # Un popup de confirmacion encima tampoco es un fallo.
            if ex.obtener(sesion, "wnd[2]") is not None:
                try:
                    msg = sesion.findById("wnd[2]").Text
                except Exception:
                    pass
            return False, msg

        print("\nGrabando como layout global '%s'..." % LAYOUT_GLOBAL)
        ok, msg = intentar(LAYOUT_GLOBAL, False)
        nombre_final = LAYOUT_GLOBAL
        if not ok:
            print("  No se pudo: %s" % (msg or "(sin mensaje)"))
            print("Reintentando como layout de usuario '%s'..." % LAYOUT_USUARIO)
            ok, msg = intentar(LAYOUT_USUARIO, True)
            nombre_final = LAYOUT_USUARIO
        if not ok:
            raise SystemExit("No se pudo grabar el layout: %s" % (msg or "(sin mensaje)"))

        print("\nLAYOUT GRABADO: %s" % nombre_final)
        print("Pon esto en config.json:   \"layout\": \"%s\"" % nombre_final)
        return 0
    finally:
        ex.cerrar_modo_propio(sesion)


if __name__ == "__main__":
    sys.exit(main())
