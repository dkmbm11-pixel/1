@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
if not exist ".venv\Scripts\python.exe" (
  echo Chua cai dat. Hay chay INSTALL_AND_RUN.bat truoc.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u lightshot_github.py
if errorlevel 1 (
  echo.
  echo Ung dung gap loi. Gui anh loi hoac chay CHECK_ENV.bat.
  pause
)
