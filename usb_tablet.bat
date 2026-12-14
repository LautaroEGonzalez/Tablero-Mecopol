@echo off
REM Conecta la tablet por USB: en la tablet, localhost:8765 llega a esta PC.
REM Repite cada 30 s para recuperarse si se desenchufa el cable o se reinicia la tablet.
set "ADB=%LOCALAPPDATA%\Android\platform-tools\adb.exe"
if not exist "%ADB%" set "ADB=adb"
:loop
"%ADB%" reverse tcp:8765 tcp:8765 >nul 2>&1
timeout /t 30 /nobreak >nul
goto loop
