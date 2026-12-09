# -*- mode: python ; coding: utf-8 -*-
# 打包成「目录版」（onedir）：dist\AgentDeck\AgentDeck.exe
#
# 原来用的是 onefile（单个 35MB exe）。onefile 启动时要先把整个包解到 %TEMP%\_MEIxxxx
# 再执行，在受限环境里解压/执行临时目录会失败，表现是弹一个 "Error:
# Could not create temporary directory!" 的框，或者进程直接以 -1 退出、什么都不写日志。
# 目录版没有这个解压步骤：双击就跑，启动也更快。分发时整个 dist\AgentDeck 文件夹一起拷。


a = Analysis(
    ['app.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('virtual_screen.html', '.'),
        ('assets/icon_cursor.png', 'assets'),
        ('assets/icon_workbuddy.png', 'assets'),
        ('assets/icon_dsh.png', 'assets'),
        ('assets/app_icon.png', 'assets'),
        ('assets/app_icon.ico', 'assets'),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AgentDeck',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/app_icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='AgentDeck',
)
