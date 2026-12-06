@echo off
rem AgentDeck - firmware flash
rem Usage: flash.cmd COM_PORT [s3]
rem
rem Default env is C6 (env:amoled216). Pass s3 as the 2nd arg for the
rem ESP32-S3 board (env:amoled216s3). Check the silkscreen first: the two
rem boards look almost identical but the firmware is NOT interchangeable.
rem
rem Needs the board in download mode: hold BOOT, tap RESET, release BOOT.
rem If the port is busy, close any serial monitor first (Arduino IDE,
rem PlatformIO monitor, .testenv grab_dump_warm.py, or the bridge service).
setlocal
if "%~1"=="" (
  echo usage: flash.cmd COM_PORT [s3]
  echo example: flash.cmd COM7        ^(ESP32-C6 board^)
  echo example: flash.cmd COM7 s3     ^(ESP32-S3 board^)
  exit /b 1
)
set "ENV=amoled216"
if /I "%~2"=="s3" set "ENV=amoled216s3"
if "%PLATFORMIO_CORE_DIR%"=="" set "PLATFORMIO_CORE_DIR=%USERPROFILE%\.pio-core-c3"
rem esptool 的进度条用 U+2591/2588 画方块，GBK 控制台编不出来会直接抛异常，
rem 上传就卡在 "Uploading stub flasher..." 然后再也不动。这两行必须设。
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

rem Prefer `python -m platformio`; fall back to a pio on PATH (e.g. pipx).
set "PIO=python -m platformio"
where python >nul 2>nul || set "PIO=pio"

cd /d "%~dp0.."
echo [flash] env=%ENV% port=%~1
%PIO% run -d firmware -e %ENV% -t upload --upload-port %1 %3 %4
echo EXIT=%ERRORLEVEL%
endlocal
