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
call start.bat
goto :eof

:check
title Wikimatica update check
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\bootstrap.ps1"
echo.
".venv\Scripts\python.exe" -m wikimatica.updater --check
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
