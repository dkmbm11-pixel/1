@echo off
REM Relaunch inside a persistent console. Double-clicked batch files are often
REM started with cmd /c, so this creates a cmd /k window that stays open.
if /i not "%~1"=="__LIGHTSHOT_KEEP_OPEN__" (
    start "Lightshot GitHub - Console" "%ComSpec%" /k ""%~f0" __LIGHTSHOT_KEEP_OPEN__"
    exit /b
)
shift
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
set PYTHONFAULTHANDLER=1

echo ==========================================
echo   LIGHTSHOT GITHUB - INSTALL AND RUN
echo ==========================================
echo Console nay se giu mo. Log khoi dong: startup_error.log
echo.

where py >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Khong tim thay Python Launcher (py).
  echo Cai Python 3.10+ tu python.org va chon "Install launcher".
  echo.
  goto :finish_error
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
if errorlevel 1 goto :finish_error

if not exist ".venv\Scripts\python.exe" (
  echo [2/3] Tao moi truong Python...
  %PY% -m venv .venv
  if errorlevel 1 goto :finish_error
) else (
  echo [2/3] Da co moi truong Python .venv.
)

echo [3/3] Cai thu vien...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :finish_error
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :finish_error

echo.
echo Dang khoi dong Lightshot GitHub...
".venv\Scripts\python.exe" -X faulthandler -u lightshot_github.py > "%~dp0startup_error.log" 2>&1
set "APP_EXIT=%ERRORLEVEL%"

if exist "%~dp0startup_error.log" (
  for %%A in ("%~dp0startup_error.log") do if %%~zA GTR 0 (
    echo.
    echo -------- NOi DUNG startup_error.log --------
    type "%~dp0startup_error.log"
    echo -------- HET LOG --------
  )
)

if not "%APP_EXIT%"=="0" goto :finish_error

echo.
echo [INFO] Ung dung da ket thuc voi exit code 0.
echo Neu cua so Lightshot khong xuat hien, gui anh CMD va file startup_error.log.
goto :finish

:finish_error
echo.
echo ==========================================
echo   KHOI DONG THAT BAI
echo ==========================================
echo Gui anh cua so CMD va file startup_error.log neu file co noi dung.
echo.

:finish
echo.
echo ==========================================
echo   DA KET THUC - CMD SE TIEP TUC MO
echo   Dong cua so nay bang nut X khi xong.
echo ==========================================
exit /b 0
