@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3.13 and the Python Launcher were not found.
  echo Install Python 3.13 from https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
py -3.13 --version >nul 2>nul
if errorlevel 1 (
  echo Python 3.13 was not found. Install Python 3.13 and try again.
  pause
  exit /b 1
)
if exist "VERSION" for /f "usebackq delims=" %%V in ("VERSION") do set "PPA_APP_VERSION=%%V"
if not exist ".venv\Scripts\python.exe" (
  echo Creating the local application environment...
  py -3.13 -m venv .venv
  if errorlevel 1 goto failed
)
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements-desktop.txt
if errorlevel 1 goto failed
.venv\Scripts\python.exe app.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo.
echo PressPlayAnime Media Studio could not start. Review the error above.
pause
exit /b 1
