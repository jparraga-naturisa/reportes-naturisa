@echo off
REM ---------------------------------------------------------------------------
REM  Lanzador del extractor MB51 para el Programador de tareas de Windows.
REM
REM  IMPORTANTE: en el Programador hay que elegir "Ejecutar SOLO cuando el
REM  usuario haya iniciado sesion". SAP GUI Scripting necesita una sesion de
REM  Windows con escritorio activo; con "aunque el usuario no haya iniciado
REM  sesion" la tarea falla todas las noches sin decir por que.
REM
REM  Los secretos se ponen una sola vez como variables de entorno del usuario:
REM     setx DB_API_KEY "la-misma-key-del-worker"
REM     setx SAP_PASS   "clave-sap"      (solo si modo_conexion = "abrir")
REM  Despues de un setx hay que cerrar y abrir la sesion de Windows.
REM ---------------------------------------------------------------------------

cd /d "%~dp0"

if "%DB_API_KEY%"=="" (
  echo [ERROR] Falta la variable de entorno DB_API_KEY.
  echo         Define: setx DB_API_KEY "..."  y vuelve a iniciar sesion.
  exit /b 1
)

python extractor_mb51.py %*
set CODIGO=%ERRORLEVEL%

if not "%CODIGO%"=="0" (
  echo [ERROR] El extractor termino con codigo %CODIGO%. Revisa logs\
)

exit /b %CODIGO%
