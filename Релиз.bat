@echo off
cd /d "%~dp0"
echo ============================================
echo    SMETA-WEB - RELEASE
echo ============================================
echo.
set /p VERSION="Version (e.g. 1.1.0): "
if "%VERSION%"=="" (
    echo No version - cancelled.
    pause
    exit /b
)
set /p MESSAGE="Change description: "
if "%MESSAGE%"=="" set MESSAGE=Release %VERSION%
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0release.ps1" -Version %VERSION% -Message "%MESSAGE%"
echo.
pause
