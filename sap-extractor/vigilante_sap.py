# -*- coding: utf-8 -*-
"""Vigilante: dispara el extractor de MB51 cuando detecta que SAP quedo abierto.

Arranca con la sesion de Windows y se queda mirando. En cuanto hay una sesion de SAP
con login hecho, y todavia no se corrio la extraccion de hoy, lanza el extractor en un
modo propio de SAP (sin tocar la ventana donde este trabajando el usuario).

Por que un vigilante y no una hora fija: SAP GUI Scripting necesita una sesion de SAP
abierta. Una tarea a las 05:00 falla si esa manana nadie la abrio todavia. Atarse a
"cuando el usuario abre SAP" es atarse a la unica condicion que realmente hace falta.

Uso:
    python vigilante_sap.py              # se queda corriendo
    python vigilante_sap.py --una-vez    # revisa una sola vez y sale (para probar)
    python vigilante_sap.py --estado     # muestra que se corrio y que falta
"""

import argparse
import datetime as dt
import json
import logging
import os
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
DIR_LOGS = os.path.join(AQUI, "logs")
DIR_ESTADO = os.path.join(AQUI, "estado")
ARCHIVO_ESTADO = os.path.join(DIR_ESTADO, "vigilante.json")
EXTRACTOR = os.path.join(AQUI, "extractor_mb51.py")

# Segundos entre vistazos. Un minuto es suficiente: nadie nota la diferencia entre que
# la carga arranque al abrir SAP o un minuto despues, y consultar COM mas seguido solo
# molesta a SAP sin ganar nada.
INTERVALO = 60
# Cuanto esperar desde que aparece la sesion de SAP hasta disparar. El usuario acaba de
# entrar: conviene dejarlo llegar a donde iba antes de abrirle un modo nuevo.
GRACIA = 90
# Si una corrida falla, no reintentar antes de esto. Sin el freno, un error permanente
# (la key mal, el layout borrado) reintentaria cada minuto hasta llenar el log.
ESPERA_TRAS_FALLO = 30 * 60
# Dia del mes a partir del cual se corre el barrido de cierre del mes anterior. No el 1:
# un documento del dia 30 que alguien graba el 2 no existe todavia si se barre el 31.
DIA_CIERRE = 3

log = logging.getLogger("vigilante")


def preparar_logging():
    for d in (DIR_LOGS, DIR_ESTADO):
        os.makedirs(d, exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    archivo = os.path.join(DIR_LOGS, "vigilante_%s.log" % dt.date.today().strftime("%Y%m"))
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(archivo, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.setLevel(logging.INFO)
    log.addHandler(fh)
    log.addHandler(sh)


# --------------------------------------------------------------------------------------
# Estado en disco
# --------------------------------------------------------------------------------------

def leer_estado():
    try:
        with open(ARCHIVO_ESTADO, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def guardar_estado(est):
    os.makedirs(DIR_ESTADO, exist_ok=True)
    tmp = ARCHIVO_ESTADO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(est, f, indent=2, ensure_ascii=False)
    os.replace(tmp, ARCHIVO_ESTADO)


def mes_anterior(hoy):
    primero = hoy.replace(day=1)
    anterior = primero - dt.timedelta(days=1)
    return "%04d-%02d" % (anterior.year, anterior.month)


# --------------------------------------------------------------------------------------
# Deteccion de SAP
# --------------------------------------------------------------------------------------

def sap_listo():
    """True solo si hay una sesion de SAP con el login ya hecho.

    Las tres condiciones son distintas y hay que verificarlas por separado: que SAP
    Logon este corriendo no quiere decir que haya conexion, y que haya conexion no
    quiere decir que alguien haya entrado: puede estar parada en la pantalla de acceso.
    Disparar en cualquiera de esos dos casos intermedios solo produce un error."""
    try:
        import win32com.client
        engine = win32com.client.GetObject("SAPGUI").GetScriptingEngine
    except Exception:
        return False
    try:
        if engine.Children.Count == 0:
            return False
        conexion = engine.Children(0)
        if conexion.Children.Count == 0:
            return False
        sesion = conexion.Children(0)
        try:
            # Si este campo existe, estamos en la pantalla de acceso: no hay login.
            sesion.findById("wnd[0]/usr/txtRSYST-BNAME")
            return False
        except Exception:
            return True
    except Exception:
        # SAP ocupado en una transaccion larga rechaza las llamadas COM. No es que no
        # este: es que no puede atender. Se reintenta en el proximo vistazo.
        return False


# --------------------------------------------------------------------------------------
# Disparo
# --------------------------------------------------------------------------------------

def correr(args_extractor, etiqueta):
    """Lanza el extractor. Devuelve 'ok', 'ocupado' o 'error'."""
    cmd = [sys.executable, EXTRACTOR] + args_extractor + ["--requiere-modo-propio"]
    log.info("Lanzando %s: %s", etiqueta, " ".join(args_extractor))
    try:
        p = subprocess.run(cmd, cwd=AQUI, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except Exception as e:
        log.error("No se pudo lanzar el extractor: %s", e)
        return "error"

    if p.returncode == 0:
        log.info("%s termino bien.", etiqueta)
        return "ok"
    if p.returncode == 3:
        # No habia modo libre en SAP. No es un fallo: se vuelve a intentar al rato.
        log.info("SAP no tenia un modo libre. Se reintenta en el proximo vistazo.")
        return "ocupado"
    log.error("%s fallo (codigo %s). Ultimas lineas:", etiqueta, p.returncode)
    for linea in (p.stdout or "").strip().splitlines()[-6:]:
        log.error("  %s", linea)
    for linea in (p.stderr or "").strip().splitlines()[-6:]:
        log.error("  %s", linea)
    return "error"


def pendientes(est, hoy):
    """Que falta correr hoy, en orden."""
    tareas = []
    if est.get("ultima_diaria") != hoy.isoformat():
        tareas.append((["--diario"], "corrida diaria", "ultima_diaria", hoy.isoformat()))
    if hoy.day >= DIA_CIERRE:
        mes = mes_anterior(hoy)
        if est.get("ultimo_cierre") != mes:
            tareas.append((["--mes-anterior"], "cierre de %s" % mes, "ultimo_cierre", mes))
    return tareas


def vistazo(est, hoy, ahora):
    """Un ciclo. Devuelve (estado_nuevo, segundos_a_esperar)."""
    tareas = pendientes(est, hoy)
    if not tareas:
        return est, INTERVALO

    ultimo_fallo = est.get("ultimo_fallo_ts", 0)
    if ahora - ultimo_fallo < ESPERA_TRAS_FALLO:
        return est, INTERVALO

    if not sap_listo():
        est["sap_visto_ts"] = 0
        return est, INTERVALO

    # SAP acaba de aparecer: dejarlo asentarse antes de abrirle un modo encima.
    if not est.get("sap_visto_ts"):
        est["sap_visto_ts"] = ahora
        log.info("SAP abierto y con login. Esperando %d s antes de arrancar.", GRACIA)
        guardar_estado(est)
        return est, min(INTERVALO, GRACIA)
    if ahora - est["sap_visto_ts"] < GRACIA:
        return est, INTERVALO

    for argumentos, etiqueta, clave, valor in tareas:
        res = correr(argumentos, etiqueta)
        if res == "ok":
            est[clave] = valor
            est.pop("ultimo_fallo_ts", None)
            guardar_estado(est)
            continue
        if res == "ocupado":
            break
        est["ultimo_fallo_ts"] = ahora
        guardar_estado(est)
        log.warning("Se pausa %d minutos antes de reintentar.", ESPERA_TRAS_FALLO // 60)
        break
    return est, INTERVALO


def main():
    ap = argparse.ArgumentParser(description="Dispara el extractor MB51 cuando se abre SAP.")
    ap.add_argument("--una-vez", action="store_true", help="un solo vistazo y salir")
    ap.add_argument("--estado", action="store_true", help="mostrar que falta y salir")
    args = ap.parse_args()

    if args.estado:
        est = leer_estado()
        hoy = dt.date.today()
        print("Estado guardado: %s" % json.dumps(est, indent=2, ensure_ascii=False))
        print("SAP listo ahora: %s" % ("si" if sap_listo() else "no"))
        falta = pendientes(est, hoy)
        print("Pendiente hoy: %s" % (", ".join(t[1] for t in falta) or "nada"))
        return 0

    preparar_logging()

    # Una sola instancia. Dos vigilantes abririan dos modos de SAP a la vez y se
    # pisarian las huellas del envio incremental.
    try:
        import win32event, win32api, winerror
        win32event.CreateMutex(None, False, "NaturisaSapVigilante")
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            log.info("Ya hay un vigilante corriendo. Este sale.")
            return 0
    except ImportError:
        pass

    log.info("Vigilante arriba. Vistazo cada %d s.", INTERVALO)
    est = leer_estado()
    est["sap_visto_ts"] = 0
    try:
        while True:
            try:
                est, espera = vistazo(est, dt.date.today(), time.time())
            except Exception:
                log.exception("Error en el vistazo; se sigue.")
                espera = INTERVALO
            if args.una_vez:
                return 0
            time.sleep(espera)
    except KeyboardInterrupt:
        log.info("Vigilante detenido a mano.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
