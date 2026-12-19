@echo off
setlocal EnableExtensions
cd /d "%~dp0"
chcp 65001 >nul
title CoinGlass Legend 1.0

set "APP=%~dp0CoinGlass_Legend_1.0.py"
set "PYEXE="

if not exist "%APP%" (
  echo [ERROR] Khong tim thay CoinGlass_Legend_1.0.py trong thu muc nay.
  echo Hay de file BAT va file PY cung mot thu muc.
  pause
  exit /b 1
)

where py >nul 2>&1
if not errorlevel 1 (
  for %%V in (3.14 3.13 3.12 3.11) do (
    if not defined PYEXE (
      py -%%V -c "import sys,struct; raise SystemExit(0 if struct.calcsize('P')==8 else 1)" >nul 2>&1
      if not errorlevel 1 (
        for /f "delims=" %%P in ('py -%%V -c "import sys;print(sys.executable)"') do set "PYEXE=%%P"
      )
    )
  )
)

REM Fallback to python.exe on PATH, but still require Python 3.11-3.14 64-bit.
if not defined PYEXE (
  where python >nul 2>&1
  if not errorlevel 1 (
    python -c "import sys,struct; v=sys.version_info; raise SystemExit(0 if struct.calcsize('P')==8 and (3,11)<=v[:2]<(3,15) else 1)" >nul 2>&1
    if not errorlevel 1 (
      for /f "delims=" %%P in ('python -c "import sys;print(sys.executable)"') do set "PYEXE=%%P"
    )
  )
)

if not defined PYEXE (
  echo [ERROR] Khong tim thay Python 3.11/3.12/3.13/3.14 64-bit.
  echo Cai Python 64-bit va chon Add Python to PATH, sau do chay lai.
  pause
  exit /b 1
)

echo ============================================================
echo                 COINGLASS LEGEND 1.0
echo ============================================================
echo Python: %PYEXE%
"%PYEXE%" --version || goto :fail
"%PYEXE%" -c "import tkinter; print('Tkinter OK')" || goto :fail

echo.
echo [1/3] Kiem tra thu vien Python...
"%PYEXE%" -c "import playwright, rapidocr, PIL, numpy, onnxruntime" >nul 2>&1
if errorlevel 1 (
  echo Thieu thu vien. Dang cai dat...
  "%PYEXE%" -m pip install --upgrade pip
  if errorlevel 1 goto :fail
  "%PYEXE%" -m pip install playwright rapidocr onnxruntime pillow numpy
  if errorlevel 1 goto :fail
)

echo.
echo [2/3] Kiem tra Chromium cua Playwright...
"%PYEXE%" -c "from playwright.sync_api import sync_playwright; import os; p=sync_playwright().start(); ok=os.path.exists(p.chromium.executable_path); p.stop(); raise SystemExit(0 if ok else 1)" >nul 2>&1
if errorlevel 1 (
  echo Chua co Chromium. Dang cai dat browser...
  "%PYEXE%" -m playwright install chromium
  if errorlevel 1 goto :fail
)

echo.
echo [3/3] Khoi dong CoinGlass Legend 1.0...
echo Chart chinh thuc: https://www.coinglass.com/legend/qnXuVckQ
echo Dong cua so app de ket thuc chuong trinh.
echo.
"%PYEXE%" "%APP%"
set "APP_EXIT=%ERRORLEVEL%"

echo.
if "%APP_EXIT%"=="0" (
  echo CoinGlass Legend 1.0 da dong. CMD se tu dong ket thuc.
  exit /b 0
)
echo [WARNING] App ket thuc voi ma loi %APP_EXIT%.
echo Giu CMD mo de xem thong bao loi; nhan phim bat ky de dong.
pause
exit /b %APP_EXIT%

:fail
echo.
echo [ERROR] Co loi khi kiem tra, cai dat hoac khoi dong.
echo Kiem tra Python, ket noi Internet va thong bao loi phia tren.
pause
exit /b 1
