@echo off
rem 打包 Deck 桌面端为目录版 exe：dist\Deck\Deck.exe
rem 用 onedir 而不是 onefile：避免解到 %%TEMP%%\_MEI* 失败（见 AgentDeck.spec）。
setlocal
cd /d "%~dp0"

where pyinstaller >nul 2>&1
if errorlevel 1 (
  echo [pack] 安装 PyInstaller...
  python -m pip install -U pyinstaller
  if errorlevel 1 exit /b 1
)

echo [pack] 清理旧产物...
if exist build rmdir /s /q build
if exist dist\Deck rmdir /s /q dist\Deck
if exist dist\AgentDeck rmdir /s /q dist\AgentDeck

echo [pack] PyInstaller AgentDeck.spec ...
python -m PyInstaller --noconfirm AgentDeck.spec
if errorlevel 1 exit /b 1

rem 再在 exe 旁放一份 virtual_screen.html + assets：改预览不用重打包
copy /y virtual_screen.html dist\Deck\virtual_screen.html >nul
if not exist dist\Deck\assets mkdir dist\Deck\assets
copy /y assets\*.png dist\Deck\assets\ >nul
if exist assets\app_icon.ico copy /y assets\app_icon.ico dist\Deck\assets\app_icon.ico >nul

echo.
echo [ok] %cd%\dist\Deck\Deck.exe
echo      整个 dist\Deck 文件夹一起拷贝即可分发。
endlocal
