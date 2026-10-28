@echo off
setlocal
cd /d "%~dp0"
set "QT_QPA_PLATFORM=windows"

if exist "E:\Python\Python313\pythonw.exe" (
    set "RUNWAY_PYTHONW=E:\Python\Python313\pythonw.exe"
) else (
    set "RUNWAY_PYTHONW=pythonw"
)

start "" /D "%CD%" "%RUNWAY_PYTHONW%" "%~dp0run_gui.py"
exit /b 0
