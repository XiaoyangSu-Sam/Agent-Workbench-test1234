@echo off
setlocal DisableDelayedExpansion
set "REPORTS=%~dp0..\.harness\windows\attempts"
if not exist "%REPORTS%\" mkdir "%REPORTS%" 2>nul
set /a TRIES=0 >nul
:reserve
set /a TRIES+=1 >nul
if %TRIES% GTR 8 (
    echo Cannot reserve a startup report. Check write access to .harness\windows\attempts.
    exit /b 1
)
set "ATTEMPT=%RANDOM%-%RANDOM%-%RANDOM%-%RANDOM%"
mkdir "%REPORTS%\%ATTEMPT%" 2>nul || goto reserve
set "AGENT_LAB_LAUNCH_ID=%ATTEMPT%"
set "REPORT=%REPORTS%\%ATTEMPT%\startup.txt"
>"%REPORT%" echo Agent Lab %~1 attempt %ATTEMPT% at %DATE% %TIME%
if errorlevel 1 (
    echo Cannot create the Agent Lab startup report. Check write access to .harness\windows\attempts.
    exit /b 1
)
echo Startup report: "%REPORT%"
>>"%REPORT%" echo stage=interpreter
set "LAUNCH_SCRIPT=%~dp0windows_launcher.py"
if not exist "%LAUNCH_SCRIPT%" (
    >>"%REPORT%" echo stage=launcher
    >>"%REPORT%" echo cause=The Windows launcher script is missing. Check the installation.
    goto missing_python
)
set "PYTHON_CHECK=import sys, sysconfig; sys.exit(not (sys.implementation.name == 'cpython' and (3, 11) <= sys.version_info[:2] <= (3, 14) and sysconfig.get_platform() == 'win-amd64' and not sysconfig.get_config_var('Py_GIL_DISABLED')))"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"

if not defined AGENT_LAB_PYTHON if exist "%~dp0..\.venv\Scripts\python.exe" set "AGENT_LAB_PYTHON=%~dp0..\.venv\Scripts\python.exe"
if defined AGENT_LAB_PYTHON goto use_configured

python.exe -E -c "%PYTHON_CHECK%" >nul 2>&1
if not errorlevel 1 (
    python.exe -I -B "%LAUNCH_SCRIPT%" "%~1"
    goto finish
)

for %%V in (3.14 3.13 3.12 3.11) do (
    py.exe -%%V -E -c "%PYTHON_CHECK%" >nul 2>&1
    if not errorlevel 1 (
        py.exe -%%V -I -B "%LAUNCH_SCRIPT%" "%~1"
        goto finish
    )
)

set "UV_PYTHONS=%UV_PYTHON_INSTALL_DIR%"
if not defined UV_PYTHONS set "UV_PYTHONS=%APPDATA%\uv\python"
for %%V in (3.14 3.13 3.12 3.11) do (
    if exist "%UV_PYTHONS%\cpython-%%V-windows-x86_64-none\python.exe" (
        "%UV_PYTHONS%\cpython-%%V-windows-x86_64-none\python.exe" -E -c "%PYTHON_CHECK%" >nul 2>&1
        if not errorlevel 1 (
            "%UV_PYTHONS%\cpython-%%V-windows-x86_64-none\python.exe" -I -B "%LAUNCH_SCRIPT%" "%~1"
            goto finish
        )
    )
)

>>"%REPORT%" echo cause=No compatible 64-bit CPython 3.11 through 3.14 found. Set AGENT_LAB_PYTHON.
goto missing_python

:use_configured
if not exist "%AGENT_LAB_PYTHON%" (
    >>"%REPORT%" echo cause=Configured Python executable not found. Check AGENT_LAB_PYTHON.
    goto missing_python
)
"%AGENT_LAB_PYTHON%" -E -c "%PYTHON_CHECK%" >nul 2>&1
if errorlevel 1 (
    >>"%REPORT%" echo cause=Configured Python failed the 64-bit CPython 3.11 through 3.14 check. probe_exit=%ERRORLEVEL%
    goto missing_python
)
"%AGENT_LAB_PYTHON%" -I -B "%LAUNCH_SCRIPT%" "%~1"

:finish
set "LAUNCH_RESULT=%ERRORLEVEL%"
>>"%REPORT%" echo launcher_exit=%LAUNCH_RESULT%
if not "%LAUNCH_RESULT%"=="0" type "%REPORT%"
exit /b %LAUNCH_RESULT%

:missing_python
>>"%REPORT%" echo launcher_exit=1
type "%REPORT%"
exit /b 1
