@echo off
setlocal
title Apex Dynamics Flight Dash - bridge
cd /d "%~dp0"

rem ---- Setup.exe installs bring their own Python in the python folder ------
if exist "%~dp0python\python.exe" (
  "%~dp0python\python.exe" bridge.py %*
  echo.
  echo Apex Dynamics Flight Dash stopped.
  pause
  exit /b 0
)

rem ---- find Python 3.10+ -------------------------------------------------
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo.
  echo  Python 3.10 or newer was not found.
  echo  Install it with this command in a terminal, then run start.bat again:
  echo      winget install -e --id Python.Python.3.12
  echo  or download it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  echo.
  pause
  exit /b 1
)

rem ---- one-time setup: private virtual environment + packages -------------
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 ( echo Could not create the virtual environment. & pause & exit /b 1 )
)
if not exist ".venv\installed.ok" (
  echo Installing packages ^(first run only, about a minute^) ...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 ( echo Package install failed - check your internet connection. & pause & exit /b 1 )
  echo ok> ".venv\installed.ok"
)

rem ---- run (any arguments are passed through, e.g. start.bat --demo) -----
echo.
echo  Windows may ask whether to allow Python on your network:
echo  tick "Private networks" and click Allow, or the tablet can't connect.
echo.
".venv\Scripts\python.exe" bridge.py %*
echo.
echo Apex Dynamics Flight Dash stopped.
pause
