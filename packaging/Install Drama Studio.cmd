@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-DramaStudio.ps1"
if errorlevel 1 pause
