@echo off
rem Wikimatica launcher. Prefers the app's own .venv, falls back to system
rem Python, and if neither exists hands off to install.bat - so this file
rem works even on a machine that has never run setup.
title Wikimatica
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" run.py
    goto :done
)

where python >nul 2>nul
if not errorlevel 1 (
    python -c "import fastapi" >nul 2>nul
    if not errorlevel 1 (
        python run.py
        goto :done
    )
)

echo   No ready Python environment found - running setup first.
call install.bat
exit /b

:done
pause
