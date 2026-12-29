@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0structure.ps1"
notepad "%~dp0structure.txt"
