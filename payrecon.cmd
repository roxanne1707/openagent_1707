@echo off
setlocal
cd /d "%~dp0"
if not defined PAYRECON_PYTHON set "PAYRECON_PYTHON=%~dp0api\.venv\Scripts\python.exe"
if not exist "%PAYRECON_PYTHON%" set "PAYRECON_PYTHON=%~dp0..\openagent-main\api\.venv\Scripts\python.exe"
if not exist "%PAYRECON_PYTHON%" (
  echo Set PAYRECON_PYTHON to your OpenAgent Python 3.12 executable.
  pause
  exit /b 1
)
"%PAYRECON_PYTHON%" -X utf8 scripts\payrecon_demo.py %*
if errorlevel 1 (
  if "%~1"=="" pause
  exit /b 1
)
