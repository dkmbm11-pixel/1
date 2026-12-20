@echo off
setlocal
cd /d "%~dp0"
title Lightshot GitHub - Portable

set "APP_EXE=%~dp0LightshotGitHub\LightshotGitHub.exe"

if not exist "%APP_EXE%" (
    echo [ERROR] Khong tim thay LightshotGitHub.exe.
    echo Hay giai nen TOAN BO file trong goi LightshotGitHub-Portable-Windows.zip
    echo va de RUN_PORTABLE.bat nam cung cap voi thu muc LightshotGitHub.
    echo.
    pause
    exit /b 1
)

start "" "%APP_EXE%"
if errorlevel 1 (
    echo [ERROR] Khong the khoi dong ung dung.
    pause
    exit /b 1
)
exit /b 0
