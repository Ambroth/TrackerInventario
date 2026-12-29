@echo off
cd /d "%~dp0"
if not exist config.ini (
  copy config.example.ini config.ini >nul
  echo Se creo config.ini. Llena las rutas y vuelve a abrir iniciar.bat.
  notepad config.ini
  exit /b
)
py -3 tracker.py
pause
