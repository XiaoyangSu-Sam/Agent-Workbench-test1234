@echo off
setlocal DisableDelayedExpansion
set "PY=%AGENT_LAB_PYTHON%"
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY set "PY=python.exe"
"%PY%" -I -B -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 (
    echo Use the approved Python 3.11+ environment. Set AGENT_LAB_PYTHON to its python.exe.
    exit /b 1
)
if /i "%~1"=="--previous" goto previous
if "%~1"=="" goto choose
"%PY%" -I -B "%~dp0scripts\local_update.py" update "%~f1"
goto done
:previous
"%PY%" -I -B "%~dp0scripts\local_update.py" update --previous
goto done
:choose
"%PY%" -I -B "%~dp0scripts\local_update.py" update
:done
set "RC=%ERRORLEVEL%"
if not defined AGENT_LAB_NO_BROWSER pause
exit /b %RC%
