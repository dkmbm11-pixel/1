@echo off
setlocal EnableExtensions
title Binance 1.0 - Top/Bottom Shadow Self-Test
pushd "%~dp0"

echo ============================================================
echo          BINANCE 1.0 - TOP/BOTTOM SHADOW SELF-TEST
echo ============================================================
echo.
echo Test folder:
echo %CD%
echo.
echo This runs deterministic local tests only.
echo It does NOT run Replay, change the database, or contact Binance.
echo.

for %%F in (SELF_TEST_top_bottom_shadow.py audit_top_bottom_shadow.py top_bottom_detector_shadow.py) do (
  if not exist "%%F" (
    echo [ERROR] Missing required file: %%F
    echo Run UPDATE_Binance_1.0.bat in this folder, then try again.
    echo.
    pause
    popd
    exit /b 2
  )
)

where py >nul 2>&1
if not errorlevel 1 goto run_py

where python >nul 2>&1
if errorlevel 1 goto no_python

echo Running with Python...
python "SELF_TEST_top_bottom_shadow.py"
set "TEST_EXIT=%ERRORLEVEL%"
goto finish

:run_py
echo Running with Python Launcher...
py -3 "SELF_TEST_top_bottom_shadow.py"
set "TEST_EXIT=%ERRORLEVEL%"
goto finish

:no_python
echo [ERROR] Python 3 was not found.
echo Install Python 3 and enable the Python Launcher or PATH option.
echo.
pause
popd
exit /b 3

:finish
echo.
if "%TEST_EXIT%"=="0" (
  echo ============================================================
  echo                 SELF-TEST PASSED
  echo ============================================================
) else (
  echo ============================================================
  echo                 SELF-TEST FAILED
  echo ============================================================
  echo Exit code: %TEST_EXIT%
  echo Check the error output above and send it for diagnosis.
)
echo.
pause
popd
exit /b %TEST_EXIT%
