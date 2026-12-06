#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓触摸诊断日志（[tp] 行）。

固件里 TP_TRACE=1 时，每次"按下/松手"都会打一行：
    [tp] t=12345 PR x=240 y=180
    [tp] t=12610 REL held=265 blank_max=34

held      —— 这次按压从按下到被判定松手，持续多少毫秒
blank_max —— 按下期间，两次真正读到坐标之间的最长空档（毫秒）

blank_max 就是"保持窗口"该取多大：只要它超过 LVGL 的读取周期（30ms），
就会在按下中途被判成松手，一次按压变成两次点击。

用法： python tp_trace.py [COM8] [秒数]
"""
from __future__ import annotations

import sys
import time

import serial

port = sys.argv[1] if len(sys.argv) > 1 else "COM8"
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 90.0

out_path = __file__.rsplit("\\", 1)[0] + "\\tp_log.txt"
out = open(out_path, "w", encoding="utf-8")

s = serial.Serial(port, 115200, timeout=0.2)
print(f"[tp_trace] {port} 打开（设备会复位），等 18 秒让界面起来…")
time.sleep(18)

t0 = time.time()
n_tp = 0
pr = rel = 0
print(f"[tp_trace] 开始记录 {secs:.0f} 秒，现在去点屏幕")
while time.time() - t0 < secs:
    line = s.readline()
    if not line:
        continue
    try:
        txt = line.decode("utf-8", "replace").rstrip()
    except Exception:
        continue
    if not txt:
        continue
    out.write(txt + "\n")
    out.flush()
    if txt.startswith("[tp]"):
        n_tp += 1
        if " PR " in txt:
            pr += 1
        elif " REL " in txt:
            rel += 1
        print(txt)

s.close()
out.close()
print(f"[tp_trace] 结束：{pr} 次按下 / {rel} 次松手（共 {n_tp} 行）→ {out_path}")
