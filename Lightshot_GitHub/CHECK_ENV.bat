@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo Chua co moi truong .venv.
  echo Hay chay INSTALL_AND_RUN.bat truoc.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u diagnose.py
pause
