@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
  if not exist "engine\lc0.exe" (
    echo Engine not installed yet. Running setup...
    ".venv\Scripts\python.exe" setup_engines.py || (pause & exit /b 1)
  )
  start "" ".venv\Scripts\pythonw.exe" "%~dp0web_app.py" --open
  exit /b
)
if not exist "engine\lc0.exe" (
  echo Engine not installed yet. Running setup...
  py setup_engines.py || (pause & exit /b 1)
)
start "" pyw "%~dp0web_app.py" --open
