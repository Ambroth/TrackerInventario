@echo off
cd /d "%~dp0"
py -3 demo\generar_demo.py
py -3 tracker.py --config demo\config.ini
pause
