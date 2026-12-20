@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
set PYTHONFAULTHANDLER=1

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
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo.
echo Dang khoi dong Lightshot GitHub...
".venv\Scripts\python.exe" -X faulthandler -u lightshot_github.py
set "APP_EXIT=%ERRORLEVEL%"
if not "%APP_EXIT%"=="0" goto :error

echo.
echo [INFO] Ung dung da ket thuc ma khong bao loi (exit code 0).
echo CMD se duoc giu mo de ban co the xem ket qua.
echo Neu cua so Lightshot khong xuat hien, hay chup anh man hinh CMD va gui lai.
pause
exit /b 0

:error
echo.
echo ==========================================
echo   KHOI DONG THAT BAI
echo ==========================================
echo Hay chup anh man hinh loi o tren va gui noi dung loi cho ChatGPT.
pause
exit /b 1
