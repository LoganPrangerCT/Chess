@echo off
setlocal
cd /d "%~dp0"
echo Chess Workspace setup
echo.

py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 set "CHESS_PY=py -3.12"
if not defined CHESS_PY if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "CHESS_PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if not defined CHESS_PY (
  where winget >nul 2>&1
  if errorlevel 1 (
    echo Python 3.12 is required. Install it from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
  )
  echo Installing Python 3.12 using Windows Package Manager...
  winget install --id Python.Python.3.12 --exact --scope user --accept-package-agreements --accept-source-agreements
  if errorlevel 1 (
    echo Python installation failed. Install Python 3.12 from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
  )
  if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "CHESS_PY=%LocalAppData%\Programs\Python\Python312\python.exe"
  if not defined CHESS_PY set "CHESS_PY=py -3.12"
)

echo Creating the local Python environment...
if not exist ".venv\Scripts\python.exe" (
  if "%CHESS_PY%"=="py -3.12" (py -3.12 -m venv .venv) else ("%CHESS_PY%" -m venv .venv)
  if errorlevel 1 goto failed
)
echo Installing Python packages...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
echo Installing chess engines and networks. This may take a while...
".venv\Scripts\python.exe" setup_engines.py
if errorlevel 1 goto failed
echo.
echo Setup complete! Double-click Launch Chess.cmd to play.
pause
exit /b 0

:failed
echo.
echo Setup failed. Check the message above and run Install Chess.cmd again.
pause
exit /b 1
