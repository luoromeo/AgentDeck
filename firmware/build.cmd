@echo off
rem AgentDeck - firmware build
rem Usage: build.cmd                 compile (ESP32-C6)
rem        build.cmd -e amoled216s3  compile for the ESP32-S3 board
rem        build.cmd -v              verbose
rem
rem Two env vars matter:
rem   PLATFORMIO_CORE_DIR - a SEPARATE core dir holding the pioarduino platform
rem                         and the manually completed packages. Default keeps
rem                         it out of ~/.platformio so the official install is
rem                         never touched (see docs/setup.md, pitfall 2).
rem   PYTHONIOENCODING/PYTHONUTF8 - esptool prints block characters that a GBK
rem                         console cannot encode; without these the upload dies
rem                         with UnicodeEncodeError.
setlocal
if "%PLATFORMIO_CORE_DIR%"=="" set "PLATFORMIO_CORE_DIR=%USERPROFILE%\.pio-core-c3"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

rem Prefer `pio` on PATH（uv tool / pipx 装的会绑到 3.10–3.13）。
rem 系统默认若是 Python 3.14+，`python -m platformio` 会被 pioarduino
rem 直接拒绝（只要 3.10–3.13），所以顺序反过来：先 pio，再退回 python -m。
set "PIO=pio"
where pio >nul 2>nul || set "PIO=python -m platformio"

cd /d "%~dp0.."
%PIO% run -d firmware -e amoled216 %*
echo EXIT=%ERRORLEVEL%
endlocal
