@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Uninstall-DramaStudio.ps1"
if errorlevel 1 pause
