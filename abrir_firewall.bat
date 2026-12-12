@echo off
REM Ejecutar como administrador (clic derecho - Ejecutar como administrador)
netsh advfirewall firewall add rule name="TabletDeck" dir=in action=allow protocol=TCP localport=8765 profile=any
echo.
echo Listo: el puerto 8765 quedo abierto para la tablet.
pause
