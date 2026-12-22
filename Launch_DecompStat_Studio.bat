@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "BOKEH_RESOURCES=server"
set "PORT=5071"
if not "%~1"=="" set "PORT=%~1"
echo ============================================================
echo   DecompStat Studio v0.3.0rc10 (Offline Token-Protected Local Server)
echo   Loopback port: %PORT%  (use Stop_DecompStat_Studio.bat %PORT% to stop)
echo ============================================================
if exist "%ROOT%\.venv\Scripts\python.exe" (
    "%ROOT%\.venv\Scripts\python.exe" -m decompstat_studio.cli --host 127.0.0.1 --port %PORT% --cache-mb 512 --show
) else (
    decompstat-studio --host 127.0.0.1 --port %PORT% --cache-mb 512 --show
)
if errorlevel 1 (
    echo.
    echo [ERROR] DecompStat Studio exited with an error. Press any key to close.
    pause >nul
)
endlocal
