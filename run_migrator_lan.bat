@echo off
setlocal

set "SCRIPT=%~dp0migrate_vpx109.py"
set "BUNDLED_PY=%~dp0python\python.exe"
set "PY_CMD="
set "PYTHONUTF8=1"

if exist "%BUNDLED_PY%" goto :run_bundled

where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_CMD=py -3"
        goto :run
    )
)

where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_CMD=python"
        goto :run
    )
)

where python3 >nul 2>nul
if not errorlevel 1 (
    python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_CMD=python3"
        goto :run
    )
)

echo.
echo Python 3.9 or newer was not found on your PATH.
echo Download the Windows portable ZIP from GitHub Releases (includes Python),
echo or install Python from https://www.python.org/downloads/ and check
echo "Add python.exe to PATH" during installation, then run this file again.
echo.
pause
exit /b 1

:run_bundled
pushd "%~dp0"
"%BUNDLED_PY%" "%SCRIPT%" --lan %*
set "EXIT_CODE=%errorlevel%"
popd
if not "%EXIT_CODE%"=="0" (
    echo.
    pause
)
exit /b %EXIT_CODE%

:run
pushd "%~dp0"
%PY_CMD% "%SCRIPT%" --lan %*
set "EXIT_CODE=%errorlevel%"
popd
if not "%EXIT_CODE%"=="0" (
    echo.
    pause
)

exit /b %EXIT_CODE%
