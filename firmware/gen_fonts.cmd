@echo off
rem AgentDeck - 生成固件用的中文字模
rem
rem firmware/src/fonts/*.c 不入库（约 15MB，且字模版权随 Windows 系统字体），
rem 所以换机器/新克隆之后、第一次 build 之前必须先跑这个。
rem
rem 需要两样东西：
rem   - Node.js（tools/node_modules/lv_font_conv 已随仓库提供，不用 npm i）
rem   - C:/Windows/Fonts 里的 Deng.ttf / msyh.ttc / simhei.ttf，有一个就行
rem
rem 生成的字号对应 fonts.h 里的 font_mix_12/14/16/18/20/24()，
rem 界面用到的字号全在这里，少一档链接就会报 undefined reference。
setlocal
cd /d "%~dp0"

set "PY=python"
where python >nul 2>nul || set "PY=py -3"
where node >nul 2>nul || (
  echo [fonts] 找不到 node。先装 Node.js 18+ ^(https://nodejs.org^)，再跑一次。
  exit /b 1
)
if not exist "tools\node_modules\lv_font_conv\lv_font_conv.js" (
  echo [fonts] 缺 tools\node_modules\lv_font_conv，仓库不完整。
  exit /b 1
)

for %%S in (12 14 16 18 20 24) do (
  echo [fonts] size=%%S
  %PY% tools\gen_cjk_font.py --size %%S || (
    echo [fonts] 生成 %%S px 失败
    exit /b 1
  )
)
echo [fonts] done -^> src\fonts\*.c
endlocal
