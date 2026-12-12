@echo off
REM ---------------------------------------------------------------------------
REM  Arranca el vigilante: se queda mirando y dispara el extractor en cuanto
REM  detecta que SAP quedo abierto y con login hecho.
REM
REM  Normalmente no hace falta ejecutarlo a mano: la tarea "SAP MB51 vigilante"
REM  lo levanta al iniciar sesion en Windows. Esto es para arrancarlo a mano
REM  despues de pararlo, o para probar.
REM
REM  Usa pythonw.exe (sin ventana de consola) para que no quede una ventana
REM  negra abierta todo el dia.
REM ---------------------------------------------------------------------------

cd /d "%~dp0"

if "%DB_API_KEY%"=="" (
  echo [ERROR] Falta la variable de entorno DB_API_KEY.
  echo         Define: setx DB_API_KEY "..."  y vuelve a iniciar sesion.
  exit /b 1
)

start "" pythonw vigilante_sap.py
echo Vigilante arrancado. Revisa logs\vigilante_AAAAMM.log
exit /b 0
