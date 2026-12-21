@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "PORT=5071"
if not "%~1"=="" set "PORT=%~1"
if exist "%ROOT%\.venv\Scripts\python.exe" (
    "%ROOT%\.venv\Scripts\python.exe" -m decompstat_studio.cli stop --host 127.0.0.1 --port %PORT%
) else (
    decompstat-studio stop --host 127.0.0.1 --port %PORT%
)
timeout /t 2 >nul
endlocal
