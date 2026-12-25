@echo off
rem Wikimatica launcher. Prefers the app's own .venv, falls back to system
rem Python, and if neither exists hands off to install.bat - so this file
rem works even on a machine that has never run setup.
title Wikimatica
cd /d "%~dp0"

rem An environment built for an earlier version lacks what this one needs
rem (spaCy arrived with 1.0.0), and nothing says so until a chapter is read.
rem A copy updated by unzipping over the old folder lands exactly there, so
rem the launcher looks first and hands off to setup once if anything is
rem missing. WIKIMATICA_REPAIRING stops setup and this file calling each other
rem for ever when setup cannot finish.
if exist ".venv\Scripts\python.exe" (
    if not defined WIKIMATICA_REPAIRING (
        ".venv\Scripts\python.exe" scripts\check_env.py --fast >nul 2>nul
        if errorlevel 1 (
            set WIKIMATICA_REPAIRING=1
            echo   This version needs a few more packages - setting them up first.
            call "%~dp0install.bat"
            exit /b
        )
    )
    ".venv\Scripts\python.exe" run.py
    goto :done
)

where python >nul 2>nul
if not errorlevel 1 (
    python scripts\check_env.py --fast >nul 2>nul
    if not errorlevel 1 (
        python run.py
        goto :done
    )
)

echo   No ready Python environment found - running setup first.
call "%~dp0install.bat"
exit /b

:done
pause
