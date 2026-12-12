@echo off
REM ---------------------------------------------------------------------------
REM  Detiene el vigilante. No cancela una extraccion que ya este corriendo.
REM
REM  Mata SOLO el pythonw cuya linea de comandos menciona vigilante_sap.py.
REM  Un "taskkill /IM pythonw.exe" a secas se llevaria por delante cualquier
REM  otro script de Python sin ventana que tengas corriendo.
REM ---------------------------------------------------------------------------

schtasks /End /TN "\Naturisa\SAP MB51 vigilante" >nul 2>&1

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | Where-Object { $_.CommandLine -like '*vigilante_sap.py*' };" ^
  "if ($p) { $p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; 'Vigilante detenido (' + @($p).Count + ' proceso).' } else { 'No habia vigilante corriendo.' }"

exit /b 0
