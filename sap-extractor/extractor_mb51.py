# -*- coding: utf-8 -*-
"""
Extractor de movimientos de materiales de SAP ECC (transaccion MB51) hacia D1.

Como funciona, en una linea: maneja la SAP GUI del usuario como si fuera una persona,
ejecuta MB51 para un rango de fechas, exporta la lista a un archivo local, la parsea y
la sube por lotes a /db/sap-movimientos/sync del worker naturisa-proxy.

Dos decisiones que explican casi todo el diseno:

1. VENTANA MOVIL, no "solo ayer". Cada corrida reprocesa los ultimos N dias (7 por
   defecto). En SAP la gente anula y recontabiliza documentos dias despues, y hay
   movimientos que entran con fecha de contabilizacion retroactiva. Si solo se baja el
   dia anterior, esas correcciones no llegan nunca y D1 queda mintiendo en silencio.
   Reprocesar sale gratis porque el upsert es idempotente (ver punto 2).

2. LA CLAVE LA DA SAP. documento + ejercicio + posicion (MBLNR+MJAHR+ZEILE) identifica
   un movimiento de forma unica y estable. El worker arma la clave con eso y hace
   ON CONFLICT DO UPDATE, asi que correr esto veinte veces el mismo dia no duplica nada.

Requisitos: Windows, SAP GUI instalado, scripting habilitado (ver LEEME.md), pywin32.

Uso tipico:
    python extractor_mb51.py                                  ventana movil de 7 dias
    python extractor_mb51.py --dias 30
    python extractor_mb51.py --desde 2026-01-01 --hasta 2026-01-31
    python extractor_mb51.py --inicial --desde 2024-01-01     carga historica por meses
    python extractor_mb51.py --inspeccionar                   vuelca los IDs de MB51
"""

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
DIR_RAW = os.path.join(AQUI, "raw")
DIR_LOGS = os.path.join(AQUI, "logs")
ARCHIVO_CONFIG = os.path.join(AQUI, "config.json")

log = logging.getLogger("mb51")


# --------------------------------------------------------------------------------------
# Configuracion
# --------------------------------------------------------------------------------------

CONFIG_DEF = {
    "modo_conexion": "adjuntar",       # "adjuntar" (sesion ya abierta) | "abrir" (login automatico)
    "saplogon": r"C:\Program Files (x86)\SAP\FrontEnd\SAPgui\saplogon.exe",
    "sistema": "",                     # nombre de la entrada en SAP Logon (solo modo "abrir")
    "mandante": "",
    "usuario": "",
    "idioma": "ES",
    # La clave NO se guarda aqui: sale de la variable de entorno SAP_PASS.
    "transaccion": "MB51",
    "formato_fecha_sap": "%d.%m.%Y",   # como escribe/lee fechas tu usuario SAP
    "separador_decimal": ",",          # ","  -> 1.234,56    |    "."  -> 1,234.56
    "centros": [],                     # [] = todos. Ej: ["1000", "2000"]
    "clases_movimiento": [],           # [] = todas. Ej: ["101", "201", "261", "262"]
    "layout": "",                      # variante/disposicion ALV guardada en MB51 (recomendado)
    # Abrir un modo propio de SAP (Ctrl+N) en vez de usar la ventana donde esta el
    # usuario. Sin esto, una corrida automatica le cambia la pantalla a quien este
    # trabajando: MB51 le aparece encima de lo que sea que estuviera haciendo.
    "sesion_nueva": True,
    "forzar_lista_plana": True,        # MB51 jerarquico no se puede parsear: siempre plano
    "forzar_base_datos": True,         # sin "Base de datos" marcado, MB51 devuelve vacio
    "columnas": {},                    # forzar campo -> encabezado exacto o numero de columna
    # Los movimientos sin almacen son compras de servicio: no tocan bodega. Se omiten.
    "omitir_sin_almacen": True,
    # Piso duro: no se extrae NADA anterior a esta fecha, da igual lo que pidan los
    # argumentos. Protege de que un --dias 400 o un --desde mal tecleado se traiga anios
    # de historia que nadie pidio y engorde la D1 sin querer.
    "fecha_minima": "2026-11-01",
    # Tamano de cada pedazo de la carga historica, en dias. 0 = por mes natural.
    # 10 dias ~ 55.000 movimientos aqui: pesado pero comodo para MB51.
    "dias_por_tramo": 10,
    "dias_ventana": 7,
    "url_sync": "https://naturisa-proxy.<TU-SUBDOMINIO>.workers.dev/db/sap-movimientos/sync",
    "lote": 500,                       # filas por POST
    "timeout_http": 180,
    "reintentos_http": 3,
    "espera_sap": 600,                 # segundos maximos esperando que MB51 termine
    "refrescar_dias_atras": 45,
    # Guarda contra extracciones incompletas: si MB51 devuelve menos de esta fraccion de
    # lo que D1 ya tiene del mismo rango, la corrida se corta. 0 la desactiva.
    "umbral_merma": 0.5,
    "minimo_para_comparar": 50,
    # Dias hacia atras de la corrida diaria. Mas de uno a proposito: con el envio
    # incremental repetir un dia ya cargado no cuesta casi nada, y en cambio un dia que
    # salio pobre se vuelve a barrer solo en los siguientes.
    "dias_diario": 3,
    "conservar_raw_dias": 90,
}


def cargar_config(exigir_envio=True):
    """Lee config.json y los secretos del entorno.

    exigir_envio=False para los modos que no suben nada a D1 (--inspeccionar): ahi no
    tiene sentido exigir DB_API_KEY ni la URL, y pedirlas solo estorba en el primer
    arranque, que es justo cuando mas se usa --inspeccionar."""
    cfg = dict(CONFIG_DEF)
    if not os.path.exists(ARCHIVO_CONFIG):
        raise SystemExit(
            "Falta config.json junto al script. Copia config.ejemplo.json a config.json "
            "y completa url_sync (y sistema/usuario si usas modo_conexion='abrir')."
        )
    with open(ARCHIVO_CONFIG, "r", encoding="utf-8") as f:
        cfg.update(json.load(f))

    # Los secretos viven en variables de entorno, nunca en config.json: ese archivo se
    # copia, se comparte y termina en un respaldo cualquiera.
    cfg["api_key"] = os.environ.get("DB_API_KEY", "")
    cfg["clave_sap"] = os.environ.get("SAP_PASS", "")
    if exigir_envio:
        if not cfg["api_key"]:
            raise SystemExit(
                "Falta la variable de entorno DB_API_KEY (la misma key que ya tiene el "
                "worker como secret).\n"
                "  setx DB_API_KEY \"...\"   y ABRE UNA TERMINAL NUEVA: setx no afecta "
                "a la que ya esta abierta."
            )
        if "<TU-SUBDOMINIO>" in cfg["url_sync"] or "<sub>" in cfg["url_sync"]:
            raise SystemExit("Completa url_sync en config.json con la URL real del worker.")
    return cfg


def preparar_logging():
    for d in (DIR_RAW, DIR_LOGS):
        os.makedirs(d, exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    archivo = os.path.join(DIR_LOGS, "extractor_%s.log" % dt.date.today().strftime("%Y%m"))
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(archivo, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.setLevel(logging.INFO)
    log.addHandler(fh)
    log.addHandler(sh)


# --------------------------------------------------------------------------------------
# Conexion a SAP GUI
# --------------------------------------------------------------------------------------

# True si ESTE proceso abrio su propio modo de SAP. Se usa al final para cerrarlo, y
# es la unica salvaguarda contra cerrarle al usuario el modo en el que estaba.
SESION_CREADA = False
# Se levanta cuando se pidio modo propio y no se pudo conseguir. El vigilante lo usa
# para reintentar mas tarde en vez de robarle la pantalla a quien este trabajando.
SIN_MODO_PROPIO = False


def abrir_modo_propio(conexion):
    """Abre un modo nuevo de SAP (el equivalente a Ctrl+N) y devuelve su sesion.

    Devuelve None si no se pudo. SAP admite 6 modos por conexion; si el usuario ya los
    tiene todos abiertos, o si la sesion esta ocupada en una transaccion larga,
    createSession no prospera y hay que resolverlo mas arriba."""
    try:
        antes = conexion.Children.Count
    except Exception:
        return None
    if antes >= 6:
        log.warning("SAP ya tiene %d modos abiertos (el maximo son 6).", antes)
        return None
    try:
        conexion.Children(0).createSession()
    except Exception as e:
        log.warning("createSession fallo: %s", e)
        return None
    # createSession es asincrono: el modo nuevo tarda en aparecer en la coleccion.
    for _ in range(30):
        time.sleep(0.5)
        try:
            if conexion.Children.Count > antes:
                nueva = conexion.Children(conexion.Children.Count - 1)
                log.info("Modo propio de SAP abierto (modo %d).", conexion.Children.Count)
                return nueva
        except Exception:
            continue
    log.warning("El modo nuevo de SAP no llego a aparecer.")
    return None


def cerrar_modo_propio(sesion):
    """Cierra el modo que abrio este proceso. No toca ningun otro."""
    if not SESION_CREADA or sesion is None:
        return
    try:
        sesion.findById("wnd[0]").close()
        log.info("Modo propio de SAP cerrado.")
    except Exception as e:
        log.warning("No se pudo cerrar el modo propio (%s). Cierralo a mano si quedo abierto.", e)


def conectar_sap(cfg):
    """Devuelve una sesion de SAP GUI, adjuntandose a una abierta o abriendo una nueva."""
    try:
        import win32com.client
    except ImportError:
        raise SystemExit("Falta pywin32. Instalalo con:  pip install pywin32")

    def tomar_engine():
        return win32com.client.GetObject("SAPGUI").GetScriptingEngine

    engine = None
    try:
        engine = tomar_engine()
    except Exception:
        if cfg["modo_conexion"] != "abrir":
            raise SystemExit(
                "No hay una sesion de SAP GUI abierta. Abre SAP y entra al sistema, o pon "
                "modo_conexion='abrir' en config.json para que el script haga el login."
            )

    if engine is None:
        log.info("Lanzando SAP Logon...")
        os.startfile(cfg["saplogon"])
        for _ in range(60):
            time.sleep(1)
            try:
                engine = tomar_engine()
                break
            except Exception:
                continue
        if engine is None:
            raise SystemExit("SAP Logon no respondio. Revisa la ruta 'saplogon' en config.json.")

    # Este es el 95% de los tropiezos en la primera instalacion: de ahi el mensaje largo.
    try:
        _ = engine.Children.Count
    except Exception:
        raise SystemExit(
            "SAP GUI no expone scripting. Hay que habilitarlo en DOS lados:\n"
            "  1) Servidor (lo hace Basis): parametro sapgui/user_scripting = TRUE\n"
            "  2) Tu PC: SAP Logon > Opciones > Accesibilidad y scripting > Scripting >\n"
            "     'Habilitar scripting' marcado, y DESMARCAR las dos notificaciones\n"
            "     ('Notificar cuando un script se conecte' / '...abra una conexion'),\n"
            "     porque si no, cada corrida se queda esperando un clic que nadie dara."
        )

    if engine.Children.Count == 0:
        if cfg["modo_conexion"] != "abrir":
            raise SystemExit("SAP Logon esta abierto pero sin conexion al sistema.")
        log.info("Abriendo conexion a '%s'...", cfg["sistema"])
        engine.OpenConnection(cfg["sistema"], True)
        time.sleep(3)

    conexion = engine.Children(0)
    sesion = conexion.Children(0)

    # La pantalla de login solo se llena si realmente estamos parados en ella.
    if obtener(sesion, "wnd[0]/usr/txtRSYST-BNAME") is not None:
        if not cfg["clave_sap"]:
            raise SystemExit(
                "SAP pide login y no hay clave. Define la variable de entorno SAP_PASS, "
                "o deja una sesion ya abierta y usa modo_conexion='adjuntar'."
            )
        log.info("Haciendo login como %s...", cfg["usuario"])
        poner(sesion, "wnd[0]/usr/txtRSYST-MANDT", cfg["mandante"])
        poner(sesion, "wnd[0]/usr/txtRSYST-BNAME", cfg["usuario"])
        poner(sesion, "wnd[0]/usr/pwdRSYST-BCODE", cfg["clave_sap"])
        poner(sesion, "wnd[0]/usr/txtRSYST-LANGU", cfg["idioma"])
        sesion.findById("wnd[0]").sendVKey(0)
        time.sleep(2)
        cerrar_popups_login(sesion)

    # Recien ahora, con la sesion ya autenticada, se pide el modo propio: un modo nuevo
    # hereda el login, pero no se puede crear desde la pantalla de acceso.
    if cfg.get("sesion_nueva"):
        global SESION_CREADA, SIN_MODO_PROPIO
        propia = abrir_modo_propio(conexion)
        if propia is not None:
            sesion = propia
            SESION_CREADA = True
        else:
            SIN_MODO_PROPIO = True
            log.warning(
                "Se trabajara en el modo que ya estaba abierto: si hay alguien usando "
                "SAP, le va a cambiar la pantalla."
            )

    try:
        sesion.findById("wnd[0]").maximize()
    except Exception:
        pass
    return sesion


def cerrar_popups_login(sesion):
    """Despacha los popups tipicos de post-login (logon multiple, aviso de copyright)."""
    for _ in range(4):
        if obtener(sesion, "wnd[1]") is None:
            return
        # "Ya hay sesiones abiertas": se elige continuar con esta y cerrar las otras.
        opcion = obtener(sesion, "wnd[1]/usr/radMULTI_LOGON_OPT1")
        if opcion is not None:
            opcion.select()
            try:
                sesion.findById("wnd[1]/tbar[0]/btn[0]").press()
            except Exception:
                pass
        else:
            try:
                sesion.findById("wnd[1]").sendVKey(0)
            except Exception:
                try:
                    sesion.findById("wnd[1]").close()
                except Exception:
                    return
        time.sleep(1)


def obtener(sesion, ident):
    try:
        return sesion.findById(ident)
    except Exception:
        return None


def poner(sesion, ident, valor):
    control = obtener(sesion, ident)
    if control is None:
        return False
    try:
        control.text = valor
        return True
    except Exception:
        return False


def poner_primero(sesion, candidatos, valor, obligatorio=False, etiqueta=""):
    """Escribe en el primer ID de la lista que exista.

    Los nombres de campo de la pantalla de seleccion cambian entre releases y entre
    variantes de MB51, asi que en vez de clavar un ID unico se prueban varios. Si
    ninguno existe y el campo no es obligatorio, se sigue sin el (p.ej. el layout)."""
    for ident in candidatos:
        if poner(sesion, ident, valor):
            return ident
    if obligatorio:
        raise SystemExit(
            "No encontre el campo '%s' en la pantalla de MB51. Corre\n"
            "    python extractor_mb51.py --inspeccionar\n"
            "para ver los IDs reales de tu sistema y agregalos al diccionario CAMPOS "
            "de este archivo." % (etiqueta or candidatos[0])
        )
    log.warning("Campo opcional '%s' no existe en esta pantalla, se omite.",
                etiqueta or candidatos[0])
    return None


def buscar_por_tipo(nodo, tipos, profundidad=0):
    """Recorre el arbol de controles y devuelve el primero cuyo Type este en 'tipos'."""
    if profundidad > 12:
        return None
    try:
        if nodo.Type in tipos:
            return nodo
    except Exception:
        pass
    try:
        hijos = nodo.Children
        total = hijos.Count
    except Exception:
        return None
    for i in range(total):
        try:
            hijo = hijos.ElementAt(i)
        except Exception:
            continue
        encontrado = buscar_por_tipo(hijo, tipos, profundidad + 1)
        if encontrado is not None:
            return encontrado
    return None


def volcar_controles(nodo, profundidad=0, maximo=10):
    if profundidad > maximo:
        return
    try:
        texto = (getattr(nodo, "Text", "") or "")[:40]
        print("%s%s  [%s]  %s" % ("  " * profundidad, nodo.Id, nodo.Type, texto))
    except Exception:
        return
    try:
        hijos = nodo.Children
        total = hijos.Count
    except Exception:
        return
    for i in range(total):
        try:
            volcar_controles(hijos.ElementAt(i), profundidad + 1, maximo)
        except Exception:
            continue


# --------------------------------------------------------------------------------------
# MB51: pantalla de seleccion y ejecucion
# --------------------------------------------------------------------------------------

# Candidatos de ID por campo; se usa el primero que exista en la pantalla.
# Los primeros de cada lista estan CONFIRMADOS contra el MB51 de Naturisa con
# `python extractor_mb51.py --inspeccionar` (2026-12-11). Los demas son variantes de otros
# releases, por si la pantalla cambia.
CAMPOS = {
    "fecha_desde": ["wnd[0]/usr/ctxtBUDAT-LOW", "wnd[0]/usr/ctxtS_BUDAT-LOW",
                    "wnd[0]/usr/ctxtDATUM-LOW"],
    "fecha_hasta": ["wnd[0]/usr/ctxtBUDAT-HIGH", "wnd[0]/usr/ctxtS_BUDAT-HIGH",
                    "wnd[0]/usr/ctxtDATUM-HIGH"],
    "centro":      ["wnd[0]/usr/ctxtWERKS-LOW", "wnd[0]/usr/ctxtS_WERKS-LOW"],
    "clase_mov":   ["wnd[0]/usr/ctxtBWART-LOW", "wnd[0]/usr/ctxtS_BWART-LOW"],
    "layout":      ["wnd[0]/usr/ctxtALV_DEF", "wnd[0]/usr/ctxtP_VARI",
                    "wnd[0]/usr/ctxtLAYOUT", "wnd[0]/usr/ctxtALV-VARIANT"],
    # "Opciones de visualizacion": lista plana vs lista jerarquica.
    "lista_plana": ["wnd[0]/usr/radRFLAT_L"],
    # "Fuente de datos": si queda desmarcado, MB51 no lee la base y devuelve vacio.
    "base_datos":  ["wnd[0]/usr/chkDATABASE"],
}


def abrir_transaccion(sesion, transaccion):
    try:
        sesion.findById("wnd[0]/tbar[0]/okcd").text = "/n" + transaccion
        sesion.findById("wnd[0]").sendVKey(0)
    except Exception as e:
        raise SystemExit(
            "Perdi la ventana de SAP al abrir %s (%s).\n"
            "Lo normal es que la sesion se haya cerrado o desconectado durante la corrida.\n"
            "Con modo_conexion='adjuntar' alguien tiene que dejar SAP abierto y conectado\n"
            "mientras el extractor trabaja. Para corridas desatendidas (la tarea de las\n"
            "05:00) conviene modo_conexion='abrir' + la variable SAP_PASS, asi el script\n"
            "levanta su propia sesion y no depende de nadie." % (transaccion, e))
    time.sleep(1)


def verificar_pantalla_seleccion(sesion, cfg):
    """Confirma que de verdad estamos en la pantalla de seleccion de la transaccion.

    Existe para separar dos fallos que se parecen y se arreglan de forma muy distinta:

      a) SAP no esta donde deberia (sesion cerrada, popup encima, usuario desconectado).
      b) SAP esta en MB51 pero los IDs de los campos no son los que esperamos.

    Sin esta comprobacion, (a) se reportaba con el mensaje de (b) -- "corre
    --inspeccionar y ajusta CAMPOS" -- que manda a perseguir un problema inexistente.
    Paso de verdad el 2026-12-11: se cerro SAP y el log culpo a los IDs."""
    if any(obtener(sesion, i) is not None for i in CAMPOS["fecha_desde"]):
        return

    ventana = obtener(sesion, "wnd[0]")
    titulo = (getattr(ventana, "Text", "") or "").strip() if ventana is not None else ""
    popup = obtener(sesion, "wnd[1]")
    pista = ""
    if popup is not None:
        pista = ("\nHay una ventana emergente abierta ('%s') tapando la pantalla."
                 % ((getattr(popup, "Text", "") or "").strip() or "sin titulo"))
    elif not titulo:
        pista = "\nNi siquiera pude leer el titulo de la ventana: la sesion no responde."

    raise SystemExit(
        "SAP no esta en la pantalla de seleccion de %s.\n"
        "Titulo de la ventana actual: %r%s\n"
        "\n"
        "Causa mas probable: la sesion de SAP se cerro, se desconecto por inactividad, o\n"
        "quedo atrapada en un dialogo. NO es un problema de los IDs de los campos.\n"
        "\n"
        "Si esto pasa en la tarea programada, la solucion de fondo es no depender de que\n"
        "alguien deje SAP abierto: pon modo_conexion='abrir' en config.json y define la\n"
        "variable de entorno SAP_PASS.\n"
        "\n"
        "Solo si SAP SI estaba en MB51 y aun asi falla, entonces si cambiaron los IDs:\n"
        "    python extractor_mb51.py --inspeccionar"
        % (cfg["transaccion"], titulo, pista))


def forzar_opciones_pantalla(sesion, cfg):
    """Deja la pantalla de seleccion en el modo que el parser sabe leer.

    MB51 puede devolver LISTA JERARQUICA (filas agrupadas bajo cabeceras intermedias) o
    LISTA PLANA (tabla ALV corriente). El parser espera la plana: con la jerarquica el
    export sale agrupado y el parseo devolveria basura, sin error claro. Como la variante
    de usuario puede traer cualquiera de las dos, se fuerza en cada corrida.

    'Base de datos' es la otra trampa: si queda desmarcado, MB51 no consulta la base y
    devuelve cero filas, que desde fuera se ve igual que "no hubo movimientos"."""
    if cfg.get("forzar_lista_plana", True):
        for ident in CAMPOS["lista_plana"]:
            control = obtener(sesion, ident)
            if control is not None:
                try:
                    control.select()
                    log.info("Modo de salida forzado a lista plana.")
                except Exception:
                    log.warning("No pude marcar 'Lista plana'; revisa que el export no "
                                "salga agrupado.")
                break
        else:
            log.warning("No encontre el selector de lista plana/jerarquica en esta pantalla.")

    if cfg.get("forzar_base_datos", True):
        for ident in CAMPOS["base_datos"]:
            control = obtener(sesion, ident)
            if control is not None:
                # Antes esto era "if not control.selected: ..." dentro de un try con
                # except: pass. Dos fallos en una: solo escribia cuando le parecia que
                # hacia falta, y si leer o escribir fallaba no quedaba ni rastro. Si este
                # check queda desmarcado MB51 no consulta la base y devuelve un pu\u00f1ado de
                # filas, que desde fuera se ve igual que "ese dia hubo poco movimiento".
                # Ahora se marca siempre y se verifica que quedo marcado.
                try:
                    control.Selected = True
                except Exception as e:
                    log.error("No pude marcar 'Base de datos' (%s). MB51 va a devolver "
                              "una fraccion de los datos.", e)
                    break
                try:
                    if not control.Selected:
                        raise SystemExit(
                            "'Base de datos' no se quedo marcado en la pantalla de MB51. "
                            "Sin ese check el informe no consulta la base y devuelve solo "
                            "unas pocas filas: se corta aqui en vez de cargar datos a medias.")
                except SystemExit:
                    raise
                except Exception as e:
                    log.warning("No pude releer 'Base de datos' (%s); sigo, pero vigila el "
                                "numero de filas de esta corrida.", e)
                break
        else:
            log.warning("No encontre el check 'Base de datos' en esta pantalla.")


def volcar_restricciones(sesion):
    """Registra en el log TODA restriccion puesta en la pantalla de seleccion.

    Existe por una corrida que devolvio 11 movimientos donde habia 4.019: el log no
    guardaba con que criterios se habia ejecutado MB51, asi que reconstruirlo despues
    fue adivinar. Ahora cada corrida deja por escrito con que pidio los datos."""
    puestos = []
    for etiqueta, bases in (("fecha desde", "BUDAT-LOW"), ("fecha hasta", "BUDAT-HIGH"),
                            ("material", "MATNR-LOW"), ("centro", "WERKS-LOW"),
                            ("almacen", "LGORT-LOW"), ("clase mov.", "BWART-LOW"),
                            ("lote", "CHARG-LOW"), ("proveedor", "LIFNR-LOW"),
                            ("usuario", "USNAM-LOW"), ("documento", "MBLNR-LOW"),
                            ("layout", "ALV_DEF")):
        for pre in ("ctxt", "txt"):
            control = obtener(sesion, "wnd[0]/usr/%s%s" % (pre, bases))
            if control is None:
                continue
            try:
                v = (control.Text or "").strip()
            except Exception:
                v = ""
            if v:
                puestos.append("%s=%s" % (etiqueta, v))
            break
    # Un rango tecleado a mano vive en los campos -LOW/-HIGH y limpiar_seleccion() lo
    # borra. Pero un filtro cargado por la ventana de seleccion multiple puede no dejar
    # rastro en esos campos: SAP solo lo delata cambiando el icono del botoncito que hay
    # al final de la fila. Aqui no se toca nada, solo se mira, para que si algun dia una
    # corrida vuelve a salir corta quede escrito por que.
    activos = []

    def mirar_botones(nodo):
        try:
            hijos = nodo.Children
        except Exception:
            return
        for i in range(hijos.Count):
            try:
                hijo = hijos.ElementAt(i)
                tipo = hijo.Type
            except Exception:
                continue
            if tipo == "GuiButton":
                try:
                    icono = hijo.IconName or ""
                    nombre = hijo.Id.rsplit("/", 1)[-1]
                except Exception:
                    continue
                # El icono verde/relleno significa "esta seleccion tiene entradas".
                if "VALU_PUSH" in nombre and icono and "ICON_SELECTION" not in icono.upper() \
                        and "ENTER_MORE" not in icono.upper():
                    activos.append("%s[%s]" % (nombre, icono))
            else:
                mirar_botones(hijo)

    raiz = obtener(sesion, "wnd[0]/usr")
    if raiz is not None:
        try:
            mirar_botones(raiz)
        except Exception:
            pass
    if activos:
        log.warning("Hay selecciones multiples con entradas en la pantalla de MB51: %s. "
                    "Si esta corrida sale corta, es por ahi.", ", ".join(activos))

    log.info("MB51 se ejecuta con: %s", ", ".join(puestos) if puestos else "(sin restricciones)")


def limpiar_seleccion(sesion, conservar):
    """Vacia TODO campo de seleccion de la pantalla salvo los de 'conservar'.

    Esta es la causa de las corridas incompletas del 12 y el 14 de diciembre de 2026. El
    export de esas dos corridas traia solo materiales entre 10000015 y 10000096, cuando
    un dia normal mueve 1.309 materiales distintos repartidos de 10000015 a 20000302:
    la firma inconfundible de un rango de material puesto en la pantalla.

    De donde salia: el vigilante no abre SAP, se cuelga del que ya esta abierto y pide un
    modo nuevo. Un modo nuevo hereda la memoria de parametros del usuario (los valores
    SET/GET y los 'datos fijos'), asi que si esa persona habia estado consultando MB51
    con un filtro de material, ese filtro reaparecia solo en la pantalla del extractor.
    Lo de antes escribia las fechas encima pero no tocaba ningun otro campo, asi que el
    filtro heredado sobrevivia y MB51 devolvia un pedacito de la realidad. Sin error, sin
    popup y con subtotales: indistinguible de un dia flojo.

    Por eso aqui no se limpia una lista de campos conocidos, sino todo lo que parezca un
    campo de seleccion: cualquier filtro que no ponga el extractor es, por definicion,
    heredado."""
    limpiados = []

    def recorrer(nodo):
        try:
            hijos = nodo.Children
            cuantos = hijos.Count
        except Exception:
            return
        for i in range(cuantos):
            try:
                hijo = hijos.ElementAt(i)
            except Exception:
                continue
            try:
                tipo, ident = hijo.Type, hijo.Id
            except Exception:
                continue
            if tipo in ("GuiTextField", "GuiCTextField"):
                corto = ident.rsplit("/", 1)[-1]
                # Los campos de un rango de seleccion siempre terminan en -LOW o -HIGH.
                if ("-LOW" in corto or "-HIGH" in corto) and corto not in conservar:
                    try:
                        if (hijo.Text or "").strip():
                            limpiados.append("%s=%s" % (corto, hijo.Text.strip()))
                            hijo.Text = ""
                    except Exception:
                        pass
            else:
                recorrer(hijo)

    raiz = obtener(sesion, "wnd[0]/usr")
    if raiz is None:
        return
    recorrer(raiz)
    if limpiados:
        log.warning("Se limpiaron filtros que venian puestos en la pantalla de MB51 y que "
                    "el extractor no pidio: %s. Vienen de la memoria de parametros del "
                    "usuario de SAP; sin limpiarlos la extraccion sale incompleta.",
                    ", ".join(limpiados))


def llenar_seleccion(sesion, cfg, desde, hasta):
    # Primero confirmar DONDE estamos; recien despues culpar a los IDs.
    verificar_pantalla_seleccion(sesion, cfg)
    forzar_opciones_pantalla(sesion, cfg)

    # Antes de escribir nada: dejar la pantalla sin un solo filtro ajeno. Los unicos
    # campos que se respetan son los que el extractor esta a punto de poner el mismo.
    # Solo el nombre corto del control: SAP devuelve Id absolutos
    # (/app/con[0]/ses[0]/wnd[0]/usr/ctxtBUDAT-LOW) y CAMPOS los guarda relativos.
    def corto_de(ident):
        return ident.rsplit("/", 1)[-1]

    claves = ["fecha_desde", "fecha_hasta"]
    if cfg.get("centros"):
        claves.append("centro")
    if cfg.get("clases_movimiento"):
        claves.append("clase_mov")
    conservar = {corto_de(i) for k in claves for i in CAMPOS[k]}
    try:
        limpiar_seleccion(sesion, conservar)
    except Exception as e:
        # Limpiar es una precaucion, no el trabajo. Si falla se sigue: la guarda de
        # merma de extraccion_creible() cubre igual el caso de una extraccion a medias.
        log.warning("No pude limpiar la pantalla de seleccion (%s); sigo.", e)
    fmt = cfg["formato_fecha_sap"]
    poner_primero(sesion, CAMPOS["fecha_desde"], desde.strftime(fmt), True, "fecha contab. desde")
    poner_primero(sesion, CAMPOS["fecha_hasta"], hasta.strftime(fmt), True, "fecha contab. hasta")

    if cfg.get("layout"):
        poner_primero(sesion, CAMPOS["layout"], cfg["layout"], False, "layout")

    # Un solo valor va directo al campo; varios entran por la ventana de seleccion multiple.
    centros = cfg.get("centros") or []
    if len(centros) == 1:
        poner_primero(sesion, CAMPOS["centro"], centros[0], False, "centro")
    elif len(centros) > 1:
        cargar_seleccion_multiple(sesion, CAMPOS["centro"], centros, "centros")

    clases = cfg.get("clases_movimiento") or []
    if len(clases) == 1:
        poner_primero(sesion, CAMPOS["clase_mov"], clases[0], False, "clase de movimiento")
    elif len(clases) > 1:
        cargar_seleccion_multiple(sesion, CAMPOS["clase_mov"], clases, "clases de movimiento")


def cargar_seleccion_multiple(sesion, candidatos, valores, etiqueta):
    """Abre la seleccion multiple del campo y teclea un valor por fila.

    Es el punto mas fragil de toda la pantalla. Si tu MB51 no se deja, sale mas barato
    correr el extractor una vez por centro que pelearse con esta ventana."""
    campo = None
    for ident in candidatos:
        if obtener(sesion, ident) is not None:
            campo = ident
            break
    if campo is None:
        log.warning("No pude abrir seleccion multiple de %s; se extrae sin ese filtro.", etiqueta)
        return
    try:
        sesion.findById(campo).setFocus()
        sesion.findById("wnd[0]").sendVKey(2)   # F2 sobre el campo abre la seleccion multiple
        time.sleep(1)
    except Exception:
        log.warning("No se abrio la seleccion multiple de %s.", etiqueta)
        return
    if obtener(sesion, "wnd[1]") is None:
        log.warning("No se abrio la ventana de seleccion multiple de %s.", etiqueta)
        return
    tabla = buscar_por_tipo(sesion.findById("wnd[1]"), ("GuiTableControl",))
    if tabla is None:
        log.warning("Ventana de seleccion multiple de %s sin tabla reconocible.", etiqueta)
        try:
            sesion.findById("wnd[1]").close()
        except Exception:
            pass
        return
    for i, valor in enumerate(valores):
        try:
            tabla.getCell(i, 0).text = valor
        except Exception:
            log.warning("Solo cupieron %d valores de %s en la primera pagina.", i, etiqueta)
            break
    try:
        sesion.findById("wnd[1]/tbar[0]/btn[8]").press()   # Ejecutar / copiar
    except Exception:
        pass
    time.sleep(1)


def ejecutar(sesion, espera_max):
    try:
        volcar_restricciones(sesion)
    except Exception as e:
        log.warning("No pude registrar los criterios de la pantalla (%s); sigo.", e)
    sesion.findById("wnd[0]").sendVKey(8)   # F8
    inicio = time.time()
    while time.time() - inicio < espera_max:
        time.sleep(1)
        # Un popup aqui casi siempre es "no existen datos" o un aviso de seleccion.
        popup = obtener(sesion, "wnd[1]")
        if popup is not None:
            texto = (getattr(popup, "Text", "") or "") + " " + leer_barra_estado(sesion)
            log.warning("Popup tras ejecutar MB51: %s", texto.strip())
            try:
                popup.sendVKey(0)
            except Exception:
                try:
                    popup.close()
                except Exception:
                    pass
            return False
        if hay_resultados(sesion):
            # La barra de estado es donde SAP anuncia cuantos registros selecciono y
            # tambien donde avisa si trunco la seleccion. Antes solo se leia cuando algo
            # fallaba, asi que de las corridas que devolvieron datos a medias no quedo
            # ni una pista. Ahora se registra siempre.
            tardo = time.time() - inicio
            barra = leer_barra_estado(sesion).strip()
            log.info("MB51 termino en %.1f s. Barra de estado: %s",
                     tardo, barra if barra else "(vacia)")
            return True
    log.error("MB51 no devolvio resultados en %d s.", espera_max)
    return False


def leer_barra_estado(sesion):
    barra = obtener(sesion, "wnd[0]/sbar")
    return (getattr(barra, "Text", "") or "") if barra is not None else ""


def buscar_grid(sesion):
    """Devuelve el GuiGridView real de la pantalla, o None.

    OJO con el atajo que parece obvio: en MB51 el id 'cntlGRID1/shellcont/shell' NO es la
    grilla, es un GuiSplitterShell que la contiene (confirmado con diagnostico_grid.py el
    2026-12-11). Si se devuelve ese objeto, cualquier metodo de grilla revienta con
    AttributeError. Por eso aqui no se confia en ningun id fijo: se baja por el arbol
    hasta encontrar algo cuyo Type sea de verdad GuiGridView."""
    raiz = obtener(sesion, "wnd[0]/usr")
    if raiz is None:
        return None
    return buscar_por_tipo(raiz, ("GuiGridView",))


def hay_resultados(sesion):
    """Hay lista en pantalla? Sirve tanto para ALV como para lista clasica.

    No se exige encontrar el GuiGridView: basta con que exista el contenedor del ALV.
    Si se exigiera la grilla y el arbol tuviera una vuelta mas de contenedores, la corrida
    se quedaria esperando resultados que en realidad ya estan."""
    if buscar_grid(sesion) is not None:
        return True
    for ident in ("wnd[0]/usr/cntlGRID1", "wnd[0]/usr/cntlALV_CONTAINER_1",
                  "wnd[0]/usr/cntlCONTAINER"):
        if obtener(sesion, ident) is not None:
            return True
    # Lista clasica: no hay control ALV, pero ya hay texto pintado en el area de usuario.
    return obtener(sesion, "wnd[0]/usr/lbl[1,1]") is not None


# --------------------------------------------------------------------------------------
# Exportacion a archivo local
# --------------------------------------------------------------------------------------

def buscar_menu(nodo, patrones, profundidad=0):
    """Busca en la barra de menus una entrada cuyo texto empiece por alguno de 'patrones'."""
    if profundidad > 4:
        return None
    try:
        texto = normalizar(getattr(nodo, "Text", "") or "")
        if texto and any(texto.startswith(normalizar(p)) for p in patrones):
            return nodo
    except Exception:
        pass
    try:
        hijos = nodo.Children
        total = hijos.Count
    except Exception:
        return None
    for i in range(total):
        try:
            encontrado = buscar_menu(hijos.ElementAt(i), patrones, profundidad + 1)
        except Exception:
            continue
        if encontrado is not None:
            return encontrado
    return None


def lanzar_exportacion(sesion):
    """Abre el dialogo de exportacion a fichero local. True si lo consiguio.

    Va por la BARRA DE MENUS (Lista > Exportar > Fichero local..., F9) y no por el menu
    contextual de la grilla. Razon concreta: en MB51 el objeto que cuelga de cntlGRID1 es
    un GuiSplitterShell, no un GuiGridView, y no expone pressToolbarContextButton
    (diagnosticado el 2026-12-11). El menu ademas funciona igual con lista ALV y con lista
    clasica, asi que no hay que distinguir los dos casos.

    Se busca la entrada por TEXTO y no por posicion fija, porque los indices del menu
    cambian entre releases; la ruta fija queda solo como respaldo."""
    mbar = obtener(sesion, "wnd[0]/mbar")
    if mbar is not None:
        item = buscar_menu(mbar, ("fichero local", "archivo local", "local file",
                                  "lokale datei"))
        if item is not None:
            try:
                item.select()
                time.sleep(1)
                log.info("Exportacion lanzada por el menu (Lista > Exportar > Fichero local).")
                return True
            except Exception as e:
                log.warning("La entrada de menu no respondio (%s), pruebo la ruta fija.", e)
        respaldo = obtener(sesion, "wnd[0]/mbar/menu[0]/menu[1]/menu[2]")
        if respaldo is not None:
            try:
                respaldo.select()
                time.sleep(1)
                log.info("Exportacion lanzada por la ruta fija del menu.")
                return True
            except Exception:
                pass

    # Lista clasica sin barra de menus utilizable: queda el comando %pc.
    log.info("Sin menu de exportacion: pruebo con %%pc.")
    try:
        sesion.findById("wnd[0]/tbar[0]/okcd").text = "%pc"
        sesion.findById("wnd[0]").sendVKey(0)
        time.sleep(1)
        return True
    except Exception:
        return False


def exportar(sesion, cfg, ruta_destino):
    """Exporta la lista en pantalla a 'ruta_destino' como texto sin convertir."""
    carpeta = os.path.dirname(ruta_destino)
    nombre = os.path.basename(ruta_destino)
    if os.path.exists(ruta_destino):
        os.remove(ruta_destino)   # evita el popup de "el archivo ya existe"

    if not lanzar_exportacion(sesion):
        raise SystemExit("No pude abrir el dialogo de exportacion a fichero local.")

    elegir_formato_sin_convertir(sesion)
    guardar_en_disco(sesion, carpeta, nombre)

    for _ in range(int(cfg["espera_sap"])):
        if os.path.exists(ruta_destino) and os.path.getsize(ruta_destino) > 0:
            return ruta_destino
        time.sleep(1)
    raise SystemExit("SAP no escribio el archivo %s. Revisa permisos de esa carpeta."
                     % ruta_destino)


def elegir_formato_sin_convertir(sesion):
    """En el popup de formato marca 'texto sin convertir' y acepta."""
    if obtener(sesion, "wnd[1]") is None:
        return
    radio = buscar_radio(sesion.findById("wnd[1]"),
                         ("sin convertir", "no convertido", "unconverted", "unkonvertiert"))
    if radio is not None:
        try:
            radio.select()
        except Exception:
            pass
    else:
        # Si no se reconocio por texto, en SAP estandar la primera opcion es texto plano.
        for ident in ("wnd[1]/usr/sub:SAPLSPO5:0150/radSPOPLI-SELFLAG[0,0]",
                      "wnd[1]/usr/subSUBSCREEN_STEPLOOP:SAPLSPO5:0150/radSPOPLI-SELFLAG[0,0]"):
            control = obtener(sesion, ident)
            if control is not None:
                try:
                    control.select()
                except Exception:
                    pass
                break
    try:
        sesion.findById("wnd[1]/tbar[0]/btn[0]").press()
    except Exception:
        try:
            sesion.findById("wnd[1]").sendVKey(0)
        except Exception:
            pass
    time.sleep(1)


def buscar_radio(nodo, patrones, profundidad=0):
    if profundidad > 10:
        return None
    try:
        if nodo.Type == "GuiRadioButton":
            texto = normalizar(getattr(nodo, "Text", "") or "")
            if any(normalizar(p) in texto for p in patrones):
                return nodo
    except Exception:
        pass
    try:
        hijos = nodo.Children
        total = hijos.Count
    except Exception:
        return None
    for i in range(total):
        try:
            encontrado = buscar_radio(hijos.ElementAt(i), patrones, profundidad + 1)
        except Exception:
            continue
        if encontrado is not None:
            return encontrado
    return None


def guardar_en_disco(sesion, carpeta, nombre):
    if obtener(sesion, "wnd[1]") is None:
        raise SystemExit("SAP no abrio el dialogo de guardado. Revisa el paso de exportacion.")
    poner_primero(sesion, ["wnd[1]/usr/ctxtDY_PATH"], carpeta, True, "ruta de guardado")
    poner_primero(sesion, ["wnd[1]/usr/ctxtDY_FILENAME"], nombre, True, "nombre de archivo")
    # Codificacion del archivo: 4110 = UTF-8, cuando el dialogo ofrece ese campo.
    poner(sesion, "wnd[1]/usr/ctxtDY_FILE_ENCODING", "4110")
    for boton in ("wnd[1]/tbar[0]/btn[11]", "wnd[1]/tbar[0]/btn[0]"):
        control = obtener(sesion, boton)
        if control is not None:
            try:
                control.press()
                break
            except Exception:
                continue
    time.sleep(2)
    # Si quedo un popup de sobrescritura, se confirma.
    if obtener(sesion, "wnd[1]") is not None:
        try:
            sesion.findById("wnd[1]/tbar[0]/btn[11]").press()
        except Exception:
            try:
                sesion.findById("wnd[1]").sendVKey(0)
            except Exception:
                pass
        time.sleep(1)


# --------------------------------------------------------------------------------------
# Parseo del archivo exportado
# --------------------------------------------------------------------------------------

def normalizar(texto):
    """minusculas, sin acentos, sin puntuacion: para comparar encabezados sin sufrir."""
    texto = unicodedata.normalize("NFKD", str(texto))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", texto.lower())


# Sinonimos de encabezado por campo, ya normalizados (sin acentos, sin puntuacion, en
# minusculas). El PRIMERO de cada lista es el encabezado real del layout que se usa aqui:
#
#   Material | Descripcion del material | Centro | Almacen | Pedido | CMv | Doc.material |
#   Pos. | Fe.contab. | Registrado el | Hora | Cantidad | UMB | Importe ML | Usuario |
#   Txt.cab.doc. | Orden | Centro coste
#
# Los demas son variantes de otros releases/idiomas, por si el layout cambia de manos.
# Si agregas una columna al layout, agregala aqui, en construir_filas, en el INSERT del
# worker y en el schema. Las cuatro cosas, o se carga vacia.
ENCABEZADOS = {
    "documentoMaterial": ["docmaterial", "docmat", "documentomaterial", "matdoc",
                          "materialdocument", "documentodematerial", "nrodocmat"],
    # "ejmat" es como sale exportado desde el layout /NATURISA; el nombre largo del
    # campo en el pool de MB51 es "Ejerc.documento mat.". Van los dos explicitos: dejarlo
    # colgando del sinonimo "ej", que son dos letras, es pedir una colision futura.
    "anioDocumento":     ["ejmat", "ejercdocumentomat", "ejercicio", "ejerc", "ej",
                          "anio", "ano", "year", "matdocyear", "aniodocumentomaterial"],
    "posicion":          ["pos", "posicion", "item", "itm", "posdoc"],
    "material":          ["material", "nummaterial", "matnr"],
    "descripcion":       ["descripciondelmaterial", "textobrevedematerial", "textobreve",
                          "descripcion", "denominacion", "materialdescription"],
    "centro":            ["centro", "ce", "plnt", "plant"],
    "almacen":           ["almacen", "alm", "sloc", "storloc", "storagelocation"],
    "pedido":            ["pedido", "documentocompras", "doccompras", "purchaseorder",
                          "purchasingdocument"],
    "claseMovimiento":   ["cmv", "clasedemovimiento", "clasemovimiento", "clmov", "mvt",
                          "movementtype", "movetype"],
    "fecha":             ["fecontab", "fechacontabilizacion", "fechacontab",
                          "fechadecontabilizacion", "pstngdate", "postingdate"],
    "fechaRegistro":     ["registradoel", "fechaentrada", "feentrada", "entrydate",
                          "fechaderegistro"],
    "hora":              ["hora", "time", "horaregistro", "entrytime"],
    # OJO: el layout trae DOS columnas de cantidad y hay que distinguirlas bien.
    #   "Cantidad" = cantidad en la unidad de medida base (UMB). Llena en el 98.6% de las
    #                filas, pero VACIA en los movimientos contra pedido de servicio.
    #   "Ctd.UME"  = cantidad en la unidad de medida de entrada. Es la que llena esas.
    # Si se mapea solo una, se pierden filas en silencio; por eso van las dos.
    "cantidad":          ["cantidad", "cantidadenumb", "ctdenumb", "quantity"],
    "cantidadUme":       ["ctdume", "ctdenumentrada", "ctdenum", "ctd", "cantidadume",
                          "qtyinunofentry"],
    "unidad":            ["umb", "uneinentrada", "unidad", "um", "bun", "eun", "baseunit"],
    "importe":           ["importeml", "importeenml", "importe", "valenmonedalocal",
                          "amountinlc", "amountlc"],
    "usuario":           ["usuario", "nombreusuario", "usuarioregistro", "username"],
    # El encabezado EXPORTADO es "Texto cab.documento", que no es el que se ve en pantalla
    # ("Txt.cab.doc."). Confirmado contra el archivo real el 2026-12-11: con el sinonimo
    # viejo esta columna llegaba 100% vacia a D1 sin que nada fallara.
    "textoCabecera":     ["textocabdocumento", "txtcabdoc", "textocabecera",
                          "textocabeceradocumento", "txtcabecera", "doctext", "headertext"],
    "orden":             ["orden", "order", "numorden"],
    "centroCosto":       ["centrocoste", "centrodecoste", "centrodecosto", "cecoste",
                          "ceco", "costcenter"],
}


def leer_archivo(ruta):
    """SAP escribe en la codepage del frontend; se prueban varias antes de rendirse."""
    for codificacion in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(ruta, "r", encoding=codificacion) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    raise SystemExit("No pude leer %s con ninguna codificacion conocida." % ruta)


def es_separador(linea):
    limpia = linea.strip()
    return limpia != "" and set(limpia) <= set("-|+= ")


def parsear_lista(texto):
    """Devuelve (encabezados, filas) de un export 'sin convertir' de SAP."""
    lineas = [l.rstrip("\n\r") for l in texto.splitlines()]
    usa_pipe = any(l.count("|") >= 3 for l in lineas)

    celdas = []
    for linea in lineas:
        if not linea.strip() or es_separador(linea):
            continue
        if usa_pipe:
            if "|" not in linea:
                continue
            partes = linea.split("|")
            if partes and partes[0].strip() == "":
                partes = partes[1:]
            if partes and partes[-1].strip() == "":
                partes = partes[:-1]
        else:
            partes = linea.split("\t")
        partes = [p.strip() for p in partes]
        if any(partes):
            celdas.append(partes)

    if not celdas:
        return [], []

    # Tras el marco de guiones, SAP pone siempre primero la fila de encabezados.
    encabezados = celdas[0]
    filas = [c for c in celdas[1:] if len(c) >= max(2, len(encabezados) - 2)]
    return encabezados, filas


def mapear_columnas(encabezados, manual=None):
    """campo -> indice de columna, resolviendo por sinonimos normalizados.

    'manual' es la valvula de escape de config.json -> "columnas": permite forzar
    campo -> nombre exacto de encabezado, o campo -> numero de columna (base 0). Sirve
    sobre todo cuando SAP exporta el encabezado recortado a una o dos letras ("P" en vez
    de "Pos."), que es lo que pasa si la columna esta angosta en el layout. Lo ideal es
    ensanchar la columna en MB51; esto es para salir del paso sin tocar codigo.

    Va en dos pasadas y no en una, por un choque muy concreto: el encabezado
    "Centro de coste" empieza con "centro", asi que una pasada ingenua se lo asignaba al
    campo 'centro' (el WERKS) y dejaba 'centroCosto' sin columna. Lo mismo pasaria con
    "Documento compras" vs "Documento material".

    Pasada 1, coincidencia exacta: "ce" -> centro, "centrodecoste" -> centroCosto.
    Pasada 2, prefijos para los encabezados que SAP recorto ("Fe.contab.", "Ctd.en UM
    entr..."), resolviendo siempre por la coincidencia MAS LARGA, que es la mas especifica.
    """
    normalizados = [normalizar(h) for h in encabezados]
    mapa = {}
    usados = set()

    # Pasada 0: lo que el usuario forzo en config.json manda sobre todo lo demas.
    for campo, destino in (manual or {}).items():
        if campo not in ENCABEZADOS:
            log.warning("config.json -> columnas: '%s' no es un campo conocido, se ignora.", campo)
            continue
        indice = None
        if isinstance(destino, int):
            indice = destino
        else:
            objetivo = normalizar(destino)
            for i, h in enumerate(normalizados):
                if h == objetivo:
                    indice = i
                    break
        if indice is None or not (0 <= indice < len(encabezados)):
            log.warning("config.json -> columnas: no ubique '%s' para el campo '%s'.",
                        destino, campo)
            continue
        mapa[campo] = indice
        usados.add(indice)

    for campo, sinonimos in ENCABEZADOS.items():
        if campo in mapa:
            continue
        for i, h in enumerate(normalizados):
            if i in usados or not h:
                continue
            if h in sinonimos:
                mapa[campo] = i
                usados.add(i)
                break

    candidatos = []
    for campo, sinonimos in ENCABEZADOS.items():
        if campo in mapa:
            continue
        for i, h in enumerate(normalizados):
            if i in usados or not h:
                continue
            for sin in sinonimos:
                if h.startswith(sin):
                    candidatos.append((len(sin), campo, i))
                elif len(h) >= 2 and sin.startswith(h):
                    candidatos.append((len(h), campo, i))
    candidatos.sort(key=lambda c: -c[0])
    for _, campo, i in candidatos:
        if campo in mapa or i in usados:
            continue
        mapa[campo] = i
        usados.add(i)

    sobrantes = [encabezados[i] for i in range(len(encabezados))
                 if i not in usados and encabezados[i]]
    if sobrantes:
        log.info("Columnas del layout que no se cargan (agrega sinonimos si las necesitas): %s",
                 ", ".join(sobrantes))
    return mapa


def a_numero(valor, separador_decimal):
    if valor is None:
        return None
    texto = str(valor).strip().replace(" ", "").replace("\u00a0", "")
    if not texto:
        return None
    # SAP pone el signo detras: "1.234,56-" es negativo.
    negativo = texto.endswith("-")
    if negativo:
        texto = texto[:-1]
    if texto.startswith("-"):
        negativo = True
        texto = texto[1:]
    if separador_decimal == ",":
        texto = texto.replace(".", "").replace(",", ".")
    else:
        texto = texto.replace(",", "")
    try:
        numero = float(texto)
    except ValueError:
        return None
    return -numero if negativo else numero


def a_fecha(valor, formato):
    if not valor or not str(valor).strip():
        return None
    texto = str(valor).strip()
    for fmt in (formato, "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d.%m.%y"):
        try:
            return dt.datetime.strptime(texto, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def construir_filas(encabezados, crudas, cfg):
    mapa = mapear_columnas(encabezados, cfg.get("columnas"))

    faltan = [c for c in ("documentoMaterial", "posicion") if c not in mapa]
    if faltan:
        raise SystemExit(
            "El layout de MB51 no trae %s, y sin eso no hay clave estable: cada corrida\n"
            "duplicaria todo en D1.\n"
            "Encabezados encontrados: %s\n"
            "Arregla el layout en MB51 para que incluya documento de material, ejercicio y\n"
            "posicion, guardalo, y ponlo en config.json como 'layout'."
            % (" ni ".join(faltan), " | ".join(encabezados))
        )

    sep = cfg["separador_decimal"]
    fmt = cfg["formato_fecha_sap"]
    # Las filas sin almacen son movimientos que no tocan bodega: compras de servicios
    # (alquileres, honorarios, afiliaciones) contra pedido de servicio. Traen importe y
    # centro de costo, pero no stock. Se omiten por decision del 2026-12-11; para
    # recuperarlas basta poner omitir_sin_almacen en false y correr con --forzar.
    omitir_sin_almacen = bool(cfg.get("omitir_sin_almacen", True))
    filas = []
    sin_anio = 0
    sin_almacen = 0

    for cruda in crudas:
        def col(campo):
            i = mapa.get(campo)
            if i is None or i >= len(cruda):
                return ""
            return cruda[i].strip()

        documento = col("documentoMaterial")
        posicion = col("posicion")
        # Las lineas de subtotal del ALV no traen documento: este filtro las deja fuera.
        if not documento or not posicion:
            continue

        if omitir_sin_almacen and not col("almacen"):
            sin_almacen += 1
            continue

        fecha = a_fecha(col("fecha"), fmt)
        anio = col("anioDocumento")
        if not anio:
            # Respaldo para cuando se corre con otro layout. MJAHR casi siempre coincide
            # con el anio de contabilizacion, pero es una suposicion y la clave primaria
            # en D1 depende de ella; por eso el layout /NATURISA trae la columna real.
            anio = fecha[:4] if fecha else ""
            sin_anio += 1
        if not anio:
            continue

        # La cantidad y el importe se toman tal como los da MB51, con su signo: el ALV ya
        # muestra las salidas en negativo. El layout no trae la columna D/H, asi que no hay
        # con que corregirlo si viniera sin signo; por eso la primera corrida con
        # --sin-enviar debe revisarse a ojo (un 201 o un 261 tiene que salir negativo).
        filas.append({
            "documentoMaterial": documento,
            "anioDocumento": anio,
            "posicion": posicion.lstrip("0") or "0",
            "material": col("material"),
            "descripcion": col("descripcion"),
            "centro": col("centro"),
            "almacen": col("almacen"),
            "pedido": col("pedido"),
            "claseMovimiento": col("claseMovimiento"),
            "fecha": fecha,
            "fechaRegistro": a_fecha(col("fechaRegistro"), fmt),
            "hora": col("hora"),
            "cantidad": a_numero(col("cantidad"), sep),
            "cantidadUme": a_numero(col("cantidadUme"), sep),
            "unidad": col("unidad"),
            "importe": a_numero(col("importe"), sep),
            "usuario": col("usuario"),
            "textoCabecera": col("textoCabecera"),
            "orden": col("orden"),
            "centroCosto": col("centroCosto"),
        })

    if sin_almacen:
        log.info("%d filas omitidas por no tener almacen (movimientos que no tocan bodega).",
                 sin_almacen)
    if sin_anio:
        log.warning(
            "%d filas sin ejercicio: se dedujo del anio de contabilizacion. El layout "
            "/NATURISA ya trae esa columna ('EjMat'), asi que esto solo deberia salir si "
            "se esta usando otro layout. Revisa 'layout' en config.json.", sin_anio)
    return filas


# --------------------------------------------------------------------------------------
# Envio al worker
# --------------------------------------------------------------------------------------

# Cloudflare rechaza en el borde el User-Agent por defecto de urllib ("Python-urllib/3.x")
# con un 403 codigo 1010, antes de que la peticion llegue al worker. Comprobado el
# 2026-12-11: con ese UA da 403, con cualquier otro da 401 (o sea, si llega). Basta con
# identificarse con un nombre propio; no hace falta fingir ser un navegador.
AGENTE = "naturisa-sap-extractor/1.0"


# --------------------------------------------------------------------------------------
# Envio incremental: huellas locales
# --------------------------------------------------------------------------------------
#
# El problema que resuelve: para capturar correcciones y contabilizaciones retroactivas
# hay que volver a leer de SAP periodos ya cargados (un mes entero, al cierre). Pero
# reenviar 165.000 upserts para que cambien 20 filas es tirar tiempo y escrituras de D1.
#
# Solucion: se guarda localmente una huella (hash) de cada fila ya enviada. En la corrida
# siguiente solo se manda lo que no tiene huella (fila nueva) o cuya huella cambio (fila
# corregida). Lo que esta igual no se toca.
#
# El riesgo de todo cache es desincronizarse de la fuente. Si alguien borra filas en D1, o
# el extractor se copia a otra PC con huellas distintas, el incremental dejaria de enviar
# filas que D1 no tiene, y en silencio. Por eso antes de filtrar se compara el conteo
# local contra el de D1 (/db/sap-movimientos/conteo): si no cuadran, se manda todo.

DIR_ESTADO = os.path.join(AQUI, "estado")
ARCHIVO_HUELLAS = os.path.join(DIR_ESTADO, "huellas.sqlite")

# Campos que forman la huella. Van todos menos la clave, que ya identifica la fila: si
# cambia cualquier valor (una cantidad corregida, un centro de costo reimputado), la
# huella cambia y la fila se reenvia.
CAMPOS_HUELLA = ("material", "descripcion", "centro", "almacen", "pedido",
                 "claseMovimiento", "fecha", "fechaRegistro", "hora", "cantidad",
                 "cantidadUme", "unidad", "importe", "usuario", "textoCabecera",
                 "orden", "centroCosto")


def clave_de(fila):
    return "%s-%s-%s" % (fila["documentoMaterial"], fila["anioDocumento"], fila["posicion"])


def huella_de(fila):
    # repr() y no str(): distingue None de "" y 1.0 de "1.0", que es justo lo que no se
    # quiere confundir al comparar versiones de una misma fila.
    crudo = "\x1f".join(repr(fila.get(c)) for c in CAMPOS_HUELLA)
    return hashlib.sha1(crudo.encode("utf-8")).hexdigest()[:16]


def abrir_huellas():
    os.makedirs(DIR_ESTADO, exist_ok=True)
    con = sqlite3.connect(ARCHIVO_HUELLAS)
    con.execute("CREATE TABLE IF NOT EXISTS huellas ("
                " clave TEXT PRIMARY KEY, huella TEXT NOT NULL, fecha TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_huellas_fecha ON huellas(fecha)")
    con.commit()
    return con


def contar_en_d1(cfg, desde, hasta):
    """Filas que D1 dice tener en el rango, o None si no se pudo preguntar."""
    url = cfg["url_sync"].replace("/sync", "/conteo")
    url += "?desde=%s&hasta=%s" % (desde.isoformat(), hasta.isoformat())
    peticion = urllib.request.Request(
        url, headers={"X-Api-Key": cfg["api_key"], "User-Agent": AGENTE})
    try:
        with urllib.request.urlopen(peticion, timeout=int(cfg["timeout_http"])) as r:
            return json.loads(r.read().decode("utf-8")).get("filas")
    except Exception as e:
        log.warning("No pude consultar el conteo de D1 (%s). Por seguridad se enviara todo.", e)
        return None


def filtrar_pendientes(con, cfg, filas, desde, hasta, forzar):
    """Devuelve (lista_a_enviar, sin_cambios). Cada elemento es (fila, clave, huella)."""
    marcadas = [(f, clave_de(f), huella_de(f)) for f in filas]
    if forzar:
        log.info("--forzar: se reenvian las %d filas sin mirar huellas.", len(marcadas))
        return marcadas, 0

    cur = con.execute("SELECT clave, huella FROM huellas WHERE fecha BETWEEN ? AND ?",
                      (desde.isoformat(), hasta.isoformat()))
    previas = dict(cur.fetchall())

    # Red de seguridad: las huellas dicen que D1 ya tiene N filas de este rango. Si D1 dice
    # otra cosa, el cache miente y filtrar por el seria perder datos.
    en_d1 = contar_en_d1(cfg, desde, hasta)
    if en_d1 is None or en_d1 != len(previas):
        if previas or en_d1:
            log.warning("Huellas locales (%d) y filas en D1 (%s) no cuadran para %s..%s: "
                        "se envia todo el tramo.", len(previas), en_d1, desde, hasta)
        return marcadas, 0

    pendientes = [m for m in marcadas if previas.get(m[1]) != m[2]]
    return pendientes, len(marcadas) - len(pendientes)


def guardar_huellas(con, enviadas):
    con.executemany(
        "INSERT INTO huellas (clave, huella, fecha) VALUES (?, ?, ?)"
        " ON CONFLICT(clave) DO UPDATE SET huella = excluded.huella, fecha = excluded.fecha",
        [(c, h, f.get("fecha")) for f, c, h in enviadas])
    con.commit()


def postear(cfg, cuerpo):
    datos = json.dumps(cuerpo).encode("utf-8")
    ultimo = None
    for intento in range(1, int(cfg["reintentos_http"]) + 1):
        peticion = urllib.request.Request(
            cfg["url_sync"], data=datos, method="POST",
            headers={"Content-Type": "application/json", "X-Api-Key": cfg["api_key"],
                     "User-Agent": AGENTE},
        )
        try:
            with urllib.request.urlopen(peticion, timeout=int(cfg["timeout_http"])) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detalle = e.read().decode("utf-8", "replace")[:300]
            ultimo = "HTTP %s: %s" % (e.code, detalle)
            # Los dos 4xx que de verdad pasan en produccion tienen causas muy distintas y
            # se confunden con facilidad, asi que cada uno lleva su pista.
            if e.code == 401:
                ultimo += ("\n  La peticion SI llego al worker, pero la key no coincide.\n"
                           "  DB_API_KEY local tiene %d caracteres y no es la que el worker\n"
                           "  tiene como secret. Si no recuerdas cual es, rotala:\n"
                           "      wrangler secret put DB_API_KEY   (en cloudflare-worker)\n"
                           "      setx DB_API_KEY \"<el mismo valor>\"   y abre terminal nueva"
                           % len(cfg.get("api_key") or ""))
            elif e.code == 403 and "1010" in detalle:
                ultimo += ("\n  Esto NO es la key: Cloudflare bloqueo la peticion en el borde\n"
                           "  por el User-Agent. Revisa que AGENTE siga definido en postear().")
            # Un 4xx no se reintenta: la peticion esta mal, insistir no la arregla.
            if 400 <= e.code < 500:
                break
        except Exception as e:
            ultimo = str(e)
        espera = 2 ** intento
        log.warning("Fallo el POST (intento %d/%s): %s. Reintento en %ds.",
                    intento, cfg["reintentos_http"], ultimo, espera)
        time.sleep(espera)
    raise SystemExit("No se pudo enviar a D1: %s" % ultimo)


def refrescar_consumos(cfg, desde, hasta):
    """Pide al worker que rederive consumo_insumos y consumo_combustible del rango.

    Esas dos tablas son las que leen los dashboards de consumos-insumos y
    consumos-combustible. Antes las llenaba a mano quien subia el Excel de MB51; ahora
    se recalculan desde sap_movimientos, que es lo que acabamos de subir. Si este paso
    no corre, los movimientos llegan a D1 pero los dashboards siguen mostrando lo viejo.

    Se trocea por mes natural: una peticion por mes mantiene acotado el tiempo de CPU
    del worker, que en D1 se corta por consulta y no avisa de forma clara.
    """
    url = cfg["url_sync"].replace("/sync", "/refrescar")
    hechos = {"insumos": 0, "combustible": 0}
    for ini, fin in meses_naturales(desde, hasta):
        cuerpo = json.dumps({"desde": ini.isoformat(), "hasta": fin.isoformat()}).encode("utf-8")
        peticion = urllib.request.Request(
            url, data=cuerpo, method="POST",
            headers={"Content-Type": "application/json", "X-Api-Key": cfg["api_key"],
                     "User-Agent": AGENTE},
        )
        try:
            with urllib.request.urlopen(peticion, timeout=int(cfg["timeout_http"])) as r:
                res = json.loads(r.read().decode("utf-8"))
            if res.get("omitido"):
                log.info("Refresco %s..%s omitido: %s", ini, fin, res.get("mensaje"))
                continue
            hechos["insumos"] += res.get("insumos") or 0
            hechos["combustible"] += res.get("combustible") or 0
            log.info("Refresco %s..%s: %s filas de insumos, %s de combustible.",
                     ini, fin, res.get("insumos"), res.get("combustible"))
        except urllib.error.HTTPError as e:
            # Un refresco fallido NO invalida el envio: los movimientos ya estan en D1 y
            # el proximo refresco (o el cierre de mes) reconstruye igual. Se avisa y sigue.
            log.warning("No se pudo refrescar %s..%s (HTTP %s): %s", ini, fin, e.code,
                        e.read().decode("utf-8", "replace")[:200])
        except Exception as e:
            log.warning("No se pudo refrescar %s..%s: %s", ini, fin, e)
    return hechos


def meses_naturales(desde, hasta):
    """Parte un rango en tramos que no cruzan de mes. [(ini, fin), ...]"""
    tramos_mes = []
    ini = desde
    while ini <= hasta:
        if ini.month == 12:
            fin_mes = dt.date(ini.year, 12, 31)
        else:
            fin_mes = dt.date(ini.year, ini.month + 1, 1) - dt.timedelta(days=1)
        fin = min(fin_mes, hasta)
        tramos_mes.append((ini, fin))
        ini = fin + dt.timedelta(days=1)
    return tramos_mes


def ventana_refresco(cfg, desde, hasta):
    """Rango a rederivar: el sincronizado, ensanchado hacia atras.

    Hace falta ensancharlo porque una anulacion puede dejar sin efecto un consumo de
    semanas antes (visto: un consumo del 9-nov anulado el 4-dic). Si solo rederivamos
    los dias que acabamos de bajar, ese consumo de noviembre se queda contado para
    siempre en los dashboards.
    """
    atras = int(cfg.get("refrescar_dias_atras") or 0)
    ini = min(desde, hasta - dt.timedelta(days=atras)) if atras else desde
    if cfg.get("fecha_minima"):
        piso = dt.date.fromisoformat(cfg["fecha_minima"])
        if ini < piso:
            ini = piso
    return ini, hasta


def enviar(cfg, pendientes, desde, hasta, con_huellas):
    """Envia solo 'pendientes' (lista de (fila, clave, huella)) y anota sus huellas.

    Las huellas se guardan LOTE A LOTE, no al final: si la corrida se corta a la mitad,
    lo ya enviado queda registrado y la siguiente no lo repite. Al reves se perderia el
    trabajo hecho en cada corte."""
    lote = int(cfg["lote"])
    total_lotes = (len(pendientes) + lote - 1) // lote
    total = 0
    for i in range(0, len(pendientes), lote):
        trozo = pendientes[i:i + lote]
        respuesta = postear(cfg, {"filas": [f for f, _, _ in trozo]})
        guardadas = respuesta.get("count", 0)
        total += guardadas
        if respuesta.get("descartadas"):
            log.warning("El worker descarto %d filas del lote %d.",
                        respuesta["descartadas"], i // lote + 1)
        if con_huellas is not None:
            guardar_huellas(con_huellas, trozo)
        log.info("Lote %d/%d: %d filas guardadas.", i // lote + 1, total_lotes, guardadas)

    # El sello va al final y aparte, para que solo marque 'ok' lo que de verdad entro.
    postear(cfg, {"control": {
        "recurso": "sap_movimientos",
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "filas": total,
        "estado": "ok",
        "mensaje": None,
    }})
    return total


def marcar_error(cfg, desde, hasta, mensaje):
    """Deja el fallo escrito en D1, para poder alertar sin entrar a la PC del extractor."""
    if not cfg.get("api_key"):
        return   # modo --sin-enviar / --inspeccionar: no hay a donde avisar, y esta bien
    try:
        postear(cfg, {"control": {
            "recurso": "sap_movimientos",
            "desde": desde.isoformat() if desde else None,
            "hasta": hasta.isoformat() if hasta else None,
            "filas": 0,
            "estado": "error",
            "mensaje": str(mensaje)[:500],
        }})
    except Exception as e:
        log.error("Tampoco pude registrar el error en D1: %s", e)


# --------------------------------------------------------------------------------------
# Orquestacion
# --------------------------------------------------------------------------------------

def tramos(desde, hasta, inicial, dias_por_tramo=0):
    """Parte el rango de la carga historica en pedazos que SAP pueda devolver.

    Medido aqui: 2 dias = ~12.000 movimientos y ~28 s dentro de MB51. Un mes entero
    serian ~165.000 filas y varios minutos, con riesgo de pasarse del tiempo de dialogo
    y de cargarse el frontend. Por eso el tamano del tramo es configurable
    (dias_por_tramo) y no fijo por mes: con tramos chicos, si uno falla solo se repite
    ese, porque los anteriores ya se enviaron y el upsert los deja igual.

    dias_por_tramo = 0 vuelve al troceo por mes natural."""
    if not inicial:
        return [(desde, hasta)]

    if dias_por_tramo and dias_por_tramo > 0:
        partes = []
        cursor = desde
        while cursor <= hasta:
            fin = min(cursor + dt.timedelta(days=dias_por_tramo - 1), hasta)
            partes.append((cursor, fin))
            cursor = fin + dt.timedelta(days=1)
        return partes

    partes = []
    cursor = desde
    while cursor <= hasta:
        if cursor.month == 12:
            fin_mes = dt.date(cursor.year, 12, 31)
        else:
            fin_mes = dt.date(cursor.year, cursor.month + 1, 1) - dt.timedelta(days=1)
        partes.append((cursor, min(fin_mes, hasta)))
        cursor = fin_mes + dt.timedelta(days=1)
    return partes


def limpiar_raw(dias):
    """El CSV crudo se conserva: es lo que permite responder 'por que cambio este numero'
    sin volver a entrar a SAP. Pero no para siempre."""
    if not dias:
        return
    limite = time.time() - dias * 86400
    for nombre in os.listdir(DIR_RAW):
        ruta = os.path.join(DIR_RAW, nombre)
        try:
            if os.path.isfile(ruta) and os.path.getmtime(ruta) < limite:
                os.remove(ruta)
        except OSError:
            pass


def procesar_tramo(sesion, cfg, desde, hasta):
    log.info("--- MB51 del %s al %s ---", desde, hasta)
    abrir_transaccion(sesion, cfg["transaccion"])
    llenar_seleccion(sesion, cfg, desde, hasta)
    if not ejecutar(sesion, int(cfg["espera_sap"])):
        log.warning("Sin datos para %s..%s (%s)", desde, hasta, leer_barra_estado(sesion))
        return []

    nombre = "mb51_%s_%s.txt" % (desde.strftime("%Y%m%d"), hasta.strftime("%Y%m%d"))
    ruta = os.path.join(DIR_RAW, nombre)
    exportar(sesion, cfg, ruta)
    log.info("Exportado a %s (%d KB)", ruta, os.path.getsize(ruta) // 1024)

    encabezados, crudas = parsear_lista(leer_archivo(ruta))
    log.info("%d columnas, %d filas crudas.", len(encabezados), len(crudas))
    filas = construir_filas(encabezados, crudas, cfg)
    log.info("%d movimientos listos.", len(filas))
    return filas


def extraccion_creible(cfg, filas, ini, fin):
    """Decide si lo que MB51 acaba de devolver es creible, comparando con lo que D1 ya tiene.

    Por que existe: el 12 y el 14 de diciembre de 2026 MB51 devolvio 22 y 11 movimientos
    para rangos donde habia 4.019. No dio ningun error: el informe se ejecuto, exporto un
    archivo bien formado (con subtotales y total general) y el extractor lo subio tan
    tranquilo. El agujero solo se noto por los tableros.

    La comparacion es valida porque en SAP un documento de material no se borra: una
    anulacion es un documento nuevo. Para un rango de fechas ya cerrado, el numero de
    movimientos solo puede crecer. Que baje mucho no es un dia flojo: es una extraccion
    incompleta."""
    umbral = float(cfg.get("umbral_merma") or 0)
    if umbral <= 0:
        return True
    en_d1 = contar_en_d1(cfg, ini, fin)
    if en_d1 is None or en_d1 < int(cfg.get("minimo_para_comparar") or 50):
        # Sin una base razonable con que comparar, esta prueba no dice nada.
        return True
    if len(filas) >= en_d1 * umbral:
        return True
    raise SystemExit(
        "Extraccion sospechosamente pobre para %s..%s: MB51 devolvio %d movimientos "
        "pero D1 ya tiene %d de ese mismo rango. Como un documento de material nunca se "
        "borra, esa caida no puede ser real: lo mas probable es que el informe se haya "
        "ejecutado mal (por ejemplo sin el check 'Base de datos'). No se envia nada ni se "
        "rederivan los consumos, para no dejar los tableros a medias. Revisa el archivo "
        "en raw/ y vuelve a correr." % (ini, fin, len(filas), en_d1))


def main():
    ap = argparse.ArgumentParser(description="Extractor MB51 de SAP ECC hacia D1.")
    ap.add_argument("--desde", help="fecha inicial YYYY-MM-DD")
    ap.add_argument("--hasta", help="fecha final YYYY-MM-DD")
    ap.add_argument("--dias", type=int, help="ventana movil hacia atras (pisa dias_ventana)")
    ap.add_argument("--diario", action="store_true",
                    help="tarea diaria: solo ayer y hoy (lo minimo, rapido)")
    ap.add_argument("--mes", metavar="AAAA-MM",
                    help="barrido completo de ese mes (tarea de cierre)")
    ap.add_argument("--mes-anterior", action="store_true",
                    help="barrido completo del mes anterior; para el cron de inicio de mes")
    ap.add_argument("--inicial", action="store_true",
                    help="carga historica: parte el rango en tramos de dias_por_tramo")
    ap.add_argument("--forzar", action="store_true",
                    help="reenvia todo, ignorando las huellas del envio incremental")
    ap.add_argument("--refrescar-solo", action="store_true",
                    help="no toca SAP: solo rederiva consumo_insumos y consumo_combustible "
                         "del rango a partir de lo que ya hay en D1")
    ap.add_argument("--sin-refrescar", action="store_true",
                    help="sube los movimientos pero no rederiva los consumos")
    ap.add_argument("--sin-enviar", action="store_true",
                    help="descarga y parsea, pero no sube nada a D1")
    ap.add_argument("--inspeccionar", action="store_true",
                    help="abre MB51 y vuelca los IDs de los controles de la pantalla")
    ap.add_argument("--requiere-modo-propio", action="store_true",
                    help="aborta (codigo 3) si no consigue un modo propio de SAP, en vez "
                         "de usar la ventana del usuario. Lo usa el vigilante.")
    args = ap.parse_args()

    preparar_logging()
    # --inspeccionar y --sin-enviar no mandan nada a D1: no se les exige la key ni la URL.
    cfg = cargar_config(exigir_envio=not (args.inspeccionar or args.sin_enviar))

    hoy = dt.date.today()
    if args.mes or args.mes_anterior:
        if args.mes:
            anio, mes = (int(x) for x in args.mes.split("-"))
        else:
            primero = hoy.replace(day=1)
            anterior = primero - dt.timedelta(days=1)
            anio, mes = anterior.year, anterior.month
        desde = dt.date(anio, mes, 1)
        if mes == 12:
            hasta = dt.date(anio, 12, 31)
        else:
            hasta = dt.date(anio, mes + 1, 1) - dt.timedelta(days=1)
        # El barrido de cierre se trocea igual que la carga historica: un mes entero de
        # MB51 de un solo tiron se pasa del tiempo de dialogo.
        args.inicial = True
    elif args.diario:
        # Varios dias hacia atras, no solo ayer. Tres razones: lo contabilizado a ultima
        # hora puede entrar despues de que corrio la tarea; el envio incremental hace que
        # repetir un dia ya cargado cueste casi nada; y si una corrida sale pobre, las
        # siguientes vuelven a pasar por ese dia y lo completan solas.
        atras = max(1, int(cfg.get("dias_diario") or 1))
        desde, hasta = hoy - dt.timedelta(days=atras), hoy
    elif args.desde:
        desde = dt.date.fromisoformat(args.desde)
        hasta = dt.date.fromisoformat(args.hasta) if args.hasta else hoy
    else:
        dias = args.dias if args.dias is not None else int(cfg["dias_ventana"])
        desde = hoy - dt.timedelta(days=dias)
        hasta = hoy
    if desde > hasta:
        raise SystemExit("El rango esta al reves: --desde es posterior a --hasta.")

    # Piso duro de fecha_minima. Se aplica DESPUES de resolver el rango, para que recorte
    # tanto un --desde explicito como una ventana movil que se haya pasado de larga.
    if cfg.get("fecha_minima"):
        piso = dt.date.fromisoformat(cfg["fecha_minima"])
        if hasta < piso:
            raise SystemExit(
                "El rango pedido (%s..%s) termina antes del piso fecha_minima=%s. "
                "No hay nada que extraer." % (desde, hasta, piso)
            )
        if desde < piso:
            log.info("desde=%s es anterior al piso fecha_minima=%s: se recorta a %s.",
                     desde, piso, piso)
            desde = piso

    # --refrescar-solo no abre SAP: trabaja sobre lo que ya esta en D1. Sirve para
    # reconstruir un rango sin volver a bajarlo, y para la primera vez que se derivan
    # los consumos de un periodo que ya estaba cargado.
    if args.refrescar_solo:
        ini, fin = ventana_refresco(cfg, desde, hasta)
        log.info("Solo refresco de consumos: %s .. %s", ini, fin)
        hechos = refrescar_consumos(cfg, ini, fin)
        log.info("LISTO. Consumos rederivados: %d de insumos, %d de combustible.",
                 hechos["insumos"], hechos["combustible"])
        return 0

    sesion = conectar_sap(cfg)

    # El vigilante prefiere reintentar en diez minutos antes que quitarle la pantalla a
    # quien este trabajando en SAP. De ahi el codigo de salida propio.
    if args.requiere_modo_propio and SIN_MODO_PROPIO:
        log.warning("No se consiguio un modo propio de SAP. Se cancela esta corrida.")
        return 3

    if args.inspeccionar:
        abrir_transaccion(sesion, cfg["transaccion"])
        time.sleep(1)
        print("\n=== Controles de la pantalla de seleccion de %s ===" % cfg["transaccion"])
        volcar_controles(sesion.findById("wnd[0]/usr"))
        print("\nCopia los IDs que correspondan al diccionario CAMPOS de extractor_mb51.py.")
        cerrar_modo_propio(sesion)
        return 0

    log.info("Ventana a procesar: %s .. %s%s", desde, hasta,
             " (en tramos de %s dias)" % cfg.get("dias_por_tramo") if args.inicial else "")

    con_huellas = None if args.sin_enviar else abrir_huellas()
    total = 0
    omitidas = 0
    try:
        for ini, fin in tramos(desde, hasta, args.inicial, int(cfg.get("dias_por_tramo") or 0)):
            filas = procesar_tramo(sesion, cfg, ini, fin)
            if not filas:
                continue
            if not args.sin_enviar:
                extraccion_creible(cfg, filas, ini, fin)
            if args.sin_enviar:
                log.info("--sin-enviar: %d filas quedan solo en raw/.", len(filas))
                continue
            pendientes, iguales = filtrar_pendientes(con_huellas, cfg, filas, ini, fin,
                                                     args.forzar)
            omitidas += iguales
            if not pendientes:
                log.info("Nada que enviar en %s..%s: las %d filas ya estaban igual en D1.",
                         ini, fin, iguales)
                continue
            log.info("A enviar: %d filas (%d sin cambios, no se tocan).",
                     len(pendientes), iguales)
            total += enviar(cfg, pendientes, ini, fin, con_huellas)
    except SystemExit as e:
        marcar_error(cfg, desde, hasta, e)
        raise
    except Exception as e:
        log.exception("Error inesperado.")
        marcar_error(cfg, desde, hasta, e)
        return 1

    finally:
        if con_huellas is not None:
            con_huellas.close()
        cerrar_modo_propio(sesion)

    # Los dashboards de consumos leen consumo_insumos y consumo_combustible, no
    # sap_movimientos. Sin este paso los movimientos llegan a D1 y las pantallas siguen
    # mostrando lo de antes. Si no se envio nada, tampoco hay nada que rederivar.
    if total and not args.sin_enviar and not args.sin_refrescar:
        ini, fin = ventana_refresco(cfg, desde, hasta)
        refrescar_consumos(cfg, ini, fin)

    limpiar_raw(int(cfg.get("conservar_raw_dias") or 0))
    log.info("LISTO. %d movimientos enviados a D1, %d omitidos por no haber cambiado.",
             total, omitidas)
    return 0


if __name__ == "__main__":
    sys.exit(main())
