@echo off
REM Apaga TabletDeck cuando corre oculto
wmic process where "name='pythonw.exe' and commandline like '%%server.py%%'" call terminate >nul 2>&1
echo TabletDeck detenido.
pause
