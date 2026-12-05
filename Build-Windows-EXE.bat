@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem The GitHub release workflow supplies PPA_APP_VERSION from the pushed tag.
rem Local builds default to the version recorded in VERSION.
if not defined PPA_APP_VERSION (
  if exist "VERSION" for /f "usebackq delims=" %%V in ("VERSION") do set "PPA_APP_VERSION=%%V"
)
if not defined PPA_APP_VERSION set "PPA_APP_VERSION=0.7.12"
echo Building PressPlayAnime Media Studio version %PPA_APP_VERSION%

rem Resolve the application icon from the repository root. PyInstaller stores
rem the --icon value in its generated spec file; relative values are then
rem resolved against build\pyinstaller\spec, not the repository root.
set "APP_ICON=%CD%\assets\logo.ico"
if not exist "%APP_ICON%" (
  echo ERROR: The application icon is missing: %APP_ICON%
  echo Ensure assets\logo.ico is committed to the repository before building.
  goto failed
)

rem Use a project-local, pinned Go SDK. No machine-wide Go installation is needed.
set "GO_ROOT=%~dp0.build-tools\go1.27.4"
set "GO_EXE=%GO_ROOT%\bin\go.exe"

if not exist "%GO_EXE%" (
  echo Preparing the portable Go 1.27.4 build dependency...
  echo Go will be downloaded and cached inside this project. You do not need to install it.
  powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Ensure-Go.ps1"
  if errorlevel 1 goto go_failed
)

if not exist "%GO_EXE%" (
  echo ERROR: The portable Go compiler was not created.
  goto go_failed
)

for /f "tokens=3" %%V in ('"%GO_EXE%" version 2^>nul') do set "GO_COMPILER_VERSION=%%V"
if not defined GO_COMPILER_VERSION (
  echo ERROR: The portable Go compiler could not be started.
  goto go_failed
)
echo Using project-local Go compiler: %GO_COMPILER_VERSION%

where py >nul 2>nul
if errorlevel 1 (
  echo Python 3.13 x64 and the Python Launcher are required to build the native WebView host.
  echo Install Python 3.13 x64 from https://www.python.org/downloads/windows/
  if not defined CI pause
  exit /b 1
)
py -3.13 -c "import struct,sys; print(sys.version); sys.exit(0 if struct.calcsize('P') == 8 else 1)"
if errorlevel 1 (
  echo Python 3.13 x64 was not found. Install the 64-bit build of Python 3.13.
  if not defined CI pause
  exit /b 1
)

if not exist ".build-venv\Scripts\python.exe" (
  echo Creating an isolated PyInstaller build environment...
  py -3.13 -m venv .build-venv
  if errorlevel 1 goto failed
)
set "BUILD_PY=.build-venv\Scripts\python.exe"

echo Installing pinned PyInstaller and pywebview build dependencies...
%BUILD_PY% -m pip install --disable-pip-version-check --upgrade pip
if errorlevel 1 goto failed
%BUILD_PY% -m pip install --disable-pip-version-check -r requirements-build.txt
if errorlevel 1 goto failed
%BUILD_PY% -m pip check
if errorlevel 1 goto failed

rem Write the PyInstaller onedir bundle directly into the Go embed payload.
rem This avoids a separate xcopy step, which can fail on some Windows paths
rem even after PyInstaller has completed successfully.
if exist "build\pyinstaller" rmdir /s /q "build\pyinstaller"
if exist "launcher\payload\desktop_host" rmdir /s /q "launcher\payload\desktop_host"
if exist "launcher\payload\desktop_host" (
  echo ERROR: Could not remove the previous launcher\payload\desktop_host directory.
  goto failed
)
mkdir "build\pyinstaller"
if errorlevel 1 goto failed

echo Packaging the native Edge WebView2 host directly into launcher\payload (PyInstaller onedir)...
%BUILD_PY% -m PyInstaller --noconfirm --clean --onedir --windowed --icon "%APP_ICON%" --name desktop_host --distpath launcher\payload --workpath build\pyinstaller\work --specpath build\pyinstaller\spec --collect-all webview --collect-all clr_loader --collect-all pythonnet --hidden-import=clr desktop_host.py
if errorlevel 1 goto failed

set "HOST_DIST=launcher\payload\desktop_host"
if not exist "%HOST_DIST%\desktop_host.exe" (
  echo ERROR: PyInstaller completed but launcher\payload\desktop_host\desktop_host.exe is missing.
  echo Expected output directory: %CD%\%HOST_DIST%
  goto failed
)
if not exist "%HOST_DIST%\_internal\python313.dll" (
  echo ERROR: PyInstaller did not produce the expected _internal\python313.dll runtime.
  echo The Go launcher requires this file and all other files under _internal.
  goto failed
)
copy /y VERSION "launcher\payload\VERSION" >nul
if errorlevel 1 goto failed
if not exist "launcher\payload\windows_picker.py" (
  echo ERROR: The unified Windows Explorer picker module is missing from launcher\payload.
  echo Expected file: launcher\payload\windows_picker.py
  goto failed
)

echo Verified PyInstaller runtime: %HOST_DIST%\_internal\python313.dll
echo Generating the Windows executable icon resource...
%BUILD_PY% scripts\Build-Windows-Icon.py --ico "%APP_ICON%" --output launcher\appicon_windows_amd64.syso
if errorlevel 1 goto failed

echo Building the Go bootstrapper with the complete PyInstaller WebView host and PressPlayAnime icon embedded...
set "GOOS=windows"
set "GOARCH=amd64"
set "CGO_ENABLED=0"
set "GOTOOLCHAIN=local"
set "GOPROXY=off"
pushd launcher
"%GO_EXE%" build -trimpath -ldflags="-s -w -H=windowsgui -X main.appVersion=%PPA_APP_VERSION%" -o ..\PressPlayAnimeMediaStudio.exe .
if errorlevel 1 (
  popd
  goto failed
)
popd

certutil -hashfile PressPlayAnimeMediaStudio.exe SHA256 > PressPlayAnimeMediaStudio.exe.sha256
if errorlevel 1 goto failed

echo.
echo Build complete: PressPlayAnimeMediaStudio.exe
echo The application opens in a native Windows window with no browser tabs or address bar.
echo Go was provisioned privately under .build-tools; no Go installation was required.
echo End users do not need Python or Go. Microsoft Edge WebView2 Runtime is required.
echo.
if not defined CI pause
exit /b 0

:go_failed
echo.
echo Could not prepare the portable Go build dependency.
echo Check your internet connection and try again. No system-wide Go installation is needed.
echo.
if not defined CI pause
exit /b 1

:failed
cd /d "%~dp0"
echo.
echo The native WebView host or Go launcher build failed. Review the error above.
if not defined CI pause
exit /b 1
