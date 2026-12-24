@echo off
setlocal
cd /d "%~dp0"
title doc-guard
if "%DOCGUARD_CMD%"=="" set "DOCGUARD_CMD=web"
fc /b requirements.txt ".venv\installed.txt" >nul 2>nul && goto run
echo Installing packages, this takes a while ...
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 12))" 2>nul
if errorlevel 1 (
  echo Python 3.12 or newer is required: https://www.python.org/downloads/
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv || goto fail
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto fail
copy /y requirements.txt ".venv\installed.txt" >nul
:run
".venv\Scripts\python.exe" -m docguard %DOCGUARD_CMD% %*
if errorlevel 1 pause
exit /b
:fail
echo Setup failed. Please check the internet connection and start again.
pause
exit /b 1
