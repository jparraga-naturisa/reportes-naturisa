# -*- coding: utf-8 -*-
"""Sirve el control de bodegas en el navegador, con boton de actualizar.

El reporte guardado es una foto: para volver a preguntarle a AP1 hace falta algo que
corra del lado del servidor, y eso es esto. Se levanta una vez y se deja abierto:

    python servidor_bodegas.py            ->  http://localhost:8787/
    python servidor_bodegas.py --puerto 9000 --abrir

Solo escucha en localhost: no queda expuesto en la red, y las credenciales de AP1 nunca
salen de esta maquina ni llegan al navegador.
"""

import argparse
import datetime as dt
import logging
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import ap1
import control_bodegas as cb

log = logging.getLogger("bodegas")

# Una consulta completa son ~20 s y unas 90 llamadas a AP1. Se guarda la ultima de cada
# (fecha, finca) para que moverse por la pagina no vuelva a pedirlo todo; el boton de
# actualizar es el que fuerza la consulta nueva.
_cache = {}
# Reentrante a proposito: datos() toma el candado y dentro llama a token(), que vuelve a
# tomarlo. Con un Lock normal eso es un bloqueo eterno, y la pagina se queda cargando
# para siempre sin dar ni un error.
_candado = threading.RLock()
_sesion = {"token": None}


def token(renovar=False):
    with _candado:
        if renovar or not _sesion["token"]:
            _sesion["token"] = ap1.login()
            log.info("Sesion AP1 abierta.")
        return _sesion["token"]


def datos(fecha, dia, fincas, refrescar):
    clave = (fecha, dia, tuple(sorted(fincas)) if fincas else None)
    if not refrescar and clave in _cache:
        return _cache[clave]
    with _candado:
        # Otro hilo pudo haberlo traido mientras se esperaba el turno.
        if not refrescar and clave in _cache:
            return _cache[clave]
        try:
            grupos = cb.recolectar(token(), fecha, fincas)
        except Exception:
            # Lo mas comun es que el token haya caducado; se reintenta una vez.
            log.warning("Falló la consulta; renovando sesión y reintentando.")
            grupos = cb.recolectar(token(renovar=True), fecha, fincas)
        # La segunda pantalla no puede tumbar a la primera: si el cruce por piscina
        # falla, la pagina sale igual y solo se queda sin esa pestana.
        try:
            pisc = cb.recolectar_piscinas(token(), dia, fincas)
        except Exception as e:
            log.warning("El cruce por piscina falló: %s", e)
            pisc = None
        generado = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _cache[clave] = (grupos, generado, pisc)
        return _cache[clave]


class Manejador(BaseHTTPRequestHandler):
    server_version = "ControlBodegas/1.0"

    def log_message(self, formato, *args):
        log.info("%s %s", self.address_string(), formato % args)

    def _responder(self, cuerpo, codigo=200, tipo="text/html; charset=utf-8"):
        crudo = cuerpo.encode("utf-8") if isinstance(cuerpo, str) else cuerpo
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(crudo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(crudo)

    def do_GET(self):
        partes = urllib.parse.urlparse(self.path)
        if partes.path in ("/favicon.ico", "/robots.txt"):
            return self._responder(b"", 404, "text/plain")
        if partes.path == "/salud":
            return self._responder("ok", 200, "text/plain; charset=utf-8")
        if partes.path != "/":
            return self._responder("No existe.", 404, "text/plain; charset=utf-8")

        q = urllib.parse.parse_qs(partes.query)
        # El saldo de bodegas es SIEMPRE el de ahora: no se puede pedir de otro dia,
        # porque el stock que devuelve SAP no tiene fecha. Lo que el parametro elige
        # es el dia ALIMENTADO que desglosa la pantalla de piscinas.
        hoy = dt.date.today()
        fecha = hoy.isoformat()
        dia = (q.get("fecha") or [(hoy - dt.timedelta(days=1)).isoformat()])[0]
        try:
            dt.date.fromisoformat(dia)
        except ValueError:
            return self._responder("Fecha inválida: %s" % dia, 400,
                                   "text/plain; charset=utf-8")
        crudo_finca = (q.get("finca") or [""])[0]
        fincas = {x.strip().upper() for x in crudo_finca.split(",") if x.strip()} or None
        refrescar = (q.get("refrescar") or ["0"])[0] == "1"

        try:
            grupos, generado, pisc = datos(fecha, dia, fincas, refrescar)
        except Exception as e:
            log.exception("No se pudo consultar AP1")
            return self._responder("No se pudo consultar AP1: %s" % e, 502,
                                   "text/plain; charset=utf-8")

        avisos = cb.construir_avisos(fecha, generado)
        self._responder(cb.render_html(grupos, fecha, generado, avisos,
                                       servido=True, pisc=pisc, dia=dia))

    do_HEAD = do_GET


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--puerto", type=int, default=8787)
    ap.add_argument("--abrir", action="store_true", help="abrirlo en el navegador")
    args = ap.parse_args()

    cb.preparar_logging()
    url = "http://localhost:%d/" % args.puerto
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", args.puerto), Manejador)
    except OSError as e:
        log.error("No se pudo abrir el puerto %d: %s", args.puerto, e)
        log.error("Puede que ya haya un servidor corriendo. Pruebe %s", url)
        return 1

    log.info("Control de bodegas en %s   (Ctrl+C para parar)", url)
    log.info("La primera carga tarda unos 20 segundos: esta consultando AP1.")
    if args.abrir:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        log.info("Parando.")
    finally:
        servidor.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
