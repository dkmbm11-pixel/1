@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1

echo ==========================================
echo   LIGHTSHOT GITHUB - INSTALL AND RUN
echo ==========================================

where py >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Khong tim thay Python Launcher (py).
  echo Cai Python 3.10+ tu python.org va chon "Install launcher".
  echo Sau do dong cua so nay, mo lai INSTALL_AND_RUN.bat.
  pause
  exit /b 1
)

REM Prefer Python 3.13 when installed; otherwise use the default Python 3.
py -3.13 --version >nul 2>nul
if not errorlevel 1 (
  set "PY=py -3.13"
) else (
  set "PY=py -3"
)

echo [1/3] Kiem tra Python...
%PY% -c "import sys; print(sys.version)"
if errorlevel 1 goto :error

if not exist ".venv\Scripts\python.exe" (
  echo [2/3] Tao moi truong Python...
  %PY% -m venv .venv
  if errorlevel 1 goto :error
) else (
  echo [2/3] Da co moi truong Python .venv.
)

echo [3/3] Cai thu vien...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo.
echo Dang khoi dong Lightshot GitHub...
".venv\Scripts\python.exe" -u lightshot_github.py
if errorlevel 1 goto :error
exit /b 0

:error
echo.
echo ==========================================
echo   KHOI DONG THAT BAI
echo ==========================================
echo Hay chup anh man hinh loi o tren hoac gui noi dung loi cho ChatGPT.
echo Neu khong co loi Python cu the, chay CHECK_ENV.bat va gui file diagnostic.txt.
pause
exit /b 1
