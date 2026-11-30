@echo off
cd /d "%~dp0"
if not exist "engine\lc0.exe" (
  echo Engine not installed yet. Running setup...
  py setup_engines.py || (pause & exit /b 1)
)
start "" pyw "%~dp0web_app.py" --open
