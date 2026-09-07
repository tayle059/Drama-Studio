@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "GRADIO_ANALYTICS_ENABLED=False"
if not defined WAN2GP_ROOT set "WAN2GP_ROOT=C:\Users\tayle\Documents\Codex\LTX-Drama"
echo Open http://127.0.0.1:7862 in your browser when the studio is ready.
"%WAN2GP_ROOT%\.venv\Scripts\python.exe" cinema.py
pause
