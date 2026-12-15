# -*- coding: utf-8 -*-
"""Vuelca TODOS los campos con valor de la pantalla de seleccion de MB51.

Solo mira y reporta: no ejecuta el informe ni toca nada. Sirve para ver si quedo
alguna restriccion puesta (material, centro, almacen, clase de movimiento, una
variante de seleccion...) que explique por que el informe devuelve casi nada.
"""
import sys
import extractor_mb51 as ex


def recorrer(nodo, prof=0, salida=None):
    if salida is None:
        salida = []
    try:
        hijos = nodo.Children
    except Exception:
        hijos = None
    try:
        tipo = nodo.Type
        ident = nodo.Id.split('/usr/')[-1]
    except Exception:
        return salida
    if tipo in ("GuiTextField", "GuiCTextField"):
        try:
            v = (nodo.Text or "").strip()
        except Exception:
            v = ""
        if v:
            salida.append(("CAMPO ", ident, v))
    elif tipo == "GuiCheckBox":
        try:
            if nodo.Selected:
                salida.append(("CHECK ", ident, "marcado"))
        except Exception:
            pass
    elif tipo == "GuiRadioButton":
        try:
            if nodo.Selected:
                salida.append(("RADIO ", ident, "seleccionado"))
        except Exception:
            pass
    elif tipo == "GuiButton":
        try:
            t = (nodo.Text or "").strip()
        except Exception:
            t = ""
        # El icono de "seleccion multiple" cambia de aspecto cuando hay valores dentro:
        # ese es el caso que mas cuesta ver a ojo.
        if "btn%_" in ident:
            try:
                tip = (nodo.Tooltip or "").strip()
            except Exception:
                tip = ""
            if tip:
                salida.append(("MULTI ", ident, tip))
    if hijos is not None:
        for i in range(hijos.Count):
            recorrer(hijos.ElementAt(i), prof + 1, salida)
    return salida


def main():
    ex.preparar_logging()
    cfg = ex.cargar_config(exigir_envio=False)
    sesion = ex.conectar_sap(cfg)
    try:
        ex.abrir_transaccion(sesion, cfg["transaccion"])
        import time
        time.sleep(1)
        print("\n=== Variante de seleccion activa ===")
        try:
            print("  titulo de ventana:", sesion.findById("wnd[0]").Text)
        except Exception as e:
            print("  no se pudo leer:", e)

        print("\n=== Campos CON VALOR en la pantalla de seleccion de %s ===" % cfg["transaccion"])
        filas = recorrer(sesion.findById("wnd[0]/usr"))
        if not filas:
            print("  (ninguno: la pantalla esta limpia)")
        for clase, ident, valor in filas:
            print("  %s %-46s %s" % (clase, ident, valor[:90]))
        print("\nTotal: %d controles con algo puesto." % len(filas))
    finally:
        ex.cerrar_modo_propio(sesion)
    return 0


if __name__ == "__main__":
    sys.exit(main())
