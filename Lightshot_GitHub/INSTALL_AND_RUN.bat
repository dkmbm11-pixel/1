@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo   LIGHTSHOT GITHUB - INSTALL AND RUN
echo ==========================================

where py >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Khong tim thay Python Launcher (py).
  echo Cai Python 3.10+ va chon Add Python to PATH.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Tao moi truong Python...
  py -3 -m venv .venv
  if errorlevel 1 goto :error
)

echo [2/3] Cai thu vien...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo [3/3] Khoi dong Lightshot GitHub...
".venv\Scripts\python.exe" lightshot_github.py
if errorlevel 1 goto :error
exit /b 0

:error
echo.
echo Co loi trong qua trinh cai dat/khoi dong. Kiem tra Python va ket noi Internet.
pause
exit /b 1
