@echo off
rem Wikimatica installer: sets up everything this app needs, then starts it.
rem Safe to run twice - it only builds what is missing. No admin required.
title Wikimatica setup
cd /d "%~dp0"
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
