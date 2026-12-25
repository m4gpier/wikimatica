@echo off
rem Wikimatica installer: sets up everything this app needs, then starts it.
rem Safe to run twice - it only builds what is missing. No admin required.
title Wikimatica setup
cd /d "%~dp0"

rem --update runs the same updater the Settings buttons use. It matters most
rem when the app will not start, which is exactly when the in-app button is
rem the one thing the user cannot reach - and this audience should not be
rem talked through a manual file swap over chat.
if /I "%~1"=="--update" goto update
if /I "%~1"=="--check" goto check

echo.
echo   Setting up Wikimatica...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\bootstrap.ps1"
if errorlevel 1 (
    echo.
    echo   Setup did not finish - the message above says why.
    pause
    exit /b 1
)
echo.
echo   Starting Wikimatica...
rem By full path: a machine with NoDefaultCurrentDirectoryInExePath set does
rem not look in the current folder for a bare name, and this call then fails.
call "%~dp0start.bat"
goto :eof

:check
title Wikimatica update check
rem --check ONLY READS, so it must never build or repair the environment.
rem It used to run the whole bootstrap just to print a version number, which
rem means an impatient Ctrl-C leaves a half-installed venv and the app stops
rem starting. That happened on 2026-08-29. It now uses whatever is already
rem here and says so if there is nothing.
echo.
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m wikimatica.updater --check
) else (
    echo   No environment set up yet - checking with the system Python.
    echo   Run install.bat with no arguments to set Wikimatica up properly.
    echo.
    python -m wikimatica.updater --check
)
echo.
pause
goto :eof

:update
title Wikimatica update
echo.
echo   Checking for an update...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\bootstrap.ps1"
if errorlevel 1 (
    echo.
    echo   Setup did not finish - the message above says why.
    pause
    exit /b 1
)
echo.
".venv\Scripts\python.exe" -m wikimatica.updater --apply-latest
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\apply_update.ps1"
echo.
pause
