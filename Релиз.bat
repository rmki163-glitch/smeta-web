@echo off
cd /d "%~dp0"
echo ============================================
echo    SMETA-WEB - RELEASE
echo ============================================
echo.
echo Released versions:
git tag -l "v*" --sort=v:refname
echo.
set /p VERSION="New version: "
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
