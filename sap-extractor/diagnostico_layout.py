# -*- coding: utf-8 -*-
"""Vuelca la estructura del dialogo 'Modificar disposicion' del ALV de MB51.

Solo mira: no cambia ni guarda nada. Sirve para saber con que objetos hay que hablar
antes de intentar agregar una columna por scripting."""

import datetime as dt
import sys
import time

import extractor_mb51 as ex


def arbol(nodo, prof=0, max_prof=6):
    pad = "  " * prof
    try:
        tipo = nodo.Type
        ident = nodo.Id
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
    print("%s%-22s %s%s" % (pad, tipo, corto, texto))
    if prof >= max_prof:
        return
    try:
        hijos = nodo.Children
    except Exception:
        return
    try:
        n = hijos.Count
    except Exception:
        return
    for i in range(n):
        try:
            arbol(hijos(i), prof + 1, max_prof)
        except Exception:
            continue


def main():
    ex.preparar_logging()
    cfg = ex.cargar_config(exigir_envio=False)
    cfg["sesion_nueva"] = True
    sesion = ex.conectar_sap(cfg)
    try:
        hoy = dt.date.today()
        ex.abrir_transaccion(sesion, cfg["transaccion"])
        ex.llenar_seleccion(sesion, cfg, hoy, hoy)
        if not ex.ejecutar(sesion, int(cfg["espera_sap"])):
            print("MB51 no devolvio filas hoy; se prueba con ayer.")
            ex.abrir_transaccion(sesion, cfg["transaccion"])
            ex.llenar_seleccion(sesion, cfg, hoy - dt.timedelta(days=1), hoy)
            if not ex.ejecutar(sesion, int(cfg["espera_sap"])):
                print("Sin resultados: no se puede abrir el dialogo de disposicion.")
                return 1

        print("\n=== MENU 'Configuracion' COMPLETO ===")
        menu = ex.buscar_menu(sesion.findById("wnd[0]/mbar"),
                              ["configuraci", "settings", "opciones"])
        if menu is None:
            print("NO se encontro el menu Configuracion.")
            return 1
        arbol(menu, max_prof=3)

        print("\n=== GRID DEL RESULTADO ===")
        grid = ex.buscar_grid(sesion)
        print("grid ->", grid.Id if grid is not None else "NO ENCONTRADO")
        if grid is not None:
            try:
                print("tipo: %s / columnas: %s" % (grid.Type, grid.ColumnCount))
            except Exception as e:
                print("no se pudo leer ColumnCount: %s" % e)

        # Aqui el menu se llama "Variante de visualizacion", no "Disposicion".
        disp = ex.buscar_menu(menu, ["variante", "disposici", "layout"])
        print("\nentrada 'Variante de visualizacion' ->", disp.Id if disp else "NO ENCONTRADA")
        if disp is None:
            return 1
        actuales = ex.buscar_menu(disp, ["actuales", "current", "modificar"])
        print("entrada 'Actuales' ->", actuales.Id if actuales else "NO ENCONTRADA")
        if actuales is None:
            return 1
        actuales.select()
        time.sleep(2)

        if ex.obtener(sesion, "wnd[1]") is None:
            print("\nNo se abrio el dialogo.")
            return 1
        try:
            print("\nTitulo de wnd[1]: %s" % sesion.findById("wnd[1]").Text)
        except Exception:
            pass
        print("\n=== ARBOL DE wnd[1] ===")
        arbol(sesion.findById("wnd[1]"), max_prof=9)

        print("\n=== CERRANDO SIN GUARDAR ===")
        sesion.findById("wnd[1]").close()
        time.sleep(1)
        return 0
    finally:
        ex.cerrar_modo_propio(sesion)


if __name__ == "__main__":
    sys.exit(main())
