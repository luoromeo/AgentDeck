#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成固件用的中文字型（LVGL 8.4 · lv_font_conv）。

为什么要自己生成：LVGL 自带的 Montserrat 只有拉丁字母，中文标题会渲染成空白。
任务页要显示 WorkBuddy 的会话标题、配网页要显示中文 SSID，所以必须有 CJK 字模。

字表来源不依赖网络：GB2312 一级字库（3755 常用字，覆盖现代汉语日常用字）
加上 GB2312 的符号区（全角标点、￥、° 等）。这两段用 Python 直接解码生成。

用法：
    python tools/gen_cjk_font.py            # 生成 16px，默认
    python tools/gen_cjk_font.py --size 20  # 想更大的字号
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE.parent / "src" / "fonts"
LV_FONT_CONV = HERE / "node_modules" / "lv_font_conv" / "lv_font_conv.js"

FONTS = [
    "C:/Windows/Fonts/Deng.ttf",     # 等线：小字号干净，字重均匀
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
]


def gb2312_chars() -> str:
    """GB2312 可解码的汉字与符号，按区位顺序，去重。

    区位 = 行号(1-94) + 位号(1-94)，字节 = 0xA0+行 / 0xA0+位。
    只用 1-9 区（符号）和 16-55 区（一级汉字 3755 个），
    二级汉字 56-87 区是生僻字，屏上基本用不到，白白吃掉几百 KB flash。
    """
    seen, out = set(), []

    def add(row_lo, row_hi):
        for row in range(row_lo, row_hi + 1):
            for cell in range(1, 95):
                try:
                    ch = bytes([0xA0 + row, 0xA0 + cell]).decode("gb2312")
                except UnicodeDecodeError:
                    continue
                if ch not in seen:
                    seen.add(ch)
                    out.append(ch)

    add(1, 9)      # 符号区：，。、！？：；“”‘’（）《》——……
    add(16, 55)    # 一级汉字：3755 个常用字
    return "".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=16)
    ap.add_argument("--bpp", type=int, default=4)
    ap.add_argument("--name", default="")
    ap.add_argument("--raw", action="store_true",
                    help="不压缩（读图更快，但 flash 多占两三倍）")
    args = ap.parse_args()

    name = args.name or f"cb_cjk_{args.size}"
    font_path = next((p for p in FONTS if os.path.exists(p)), None)
    if not font_path:
        print("找不到中文字体（Deng.ttf / msyh.ttc / simhei.ttf）", file=sys.stderr)
        return 1
    if not LV_FONT_CONV.exists():
        print(f"缺 lv_font_conv：先在 {HERE} 里跑 npm i lv_font_conv", file=sys.stderr)
        return 1

    # ASCII + GB2312 符号与一级汉字
    # EXTRA：GB2312 之外、但屏上真的会用到的几个字符。缺了它们 LVGL 会静默跳过，
    # 屏上就变成 “$1.00 used  resets in 4d”（少一个间隔点）或 “8.54”（少货币符号）。
    # Montserrat 只有 0x20-0x7E，所以这几个必须由中文字模提供。
    extra = "\u00b7\u00a5\u2014\u2022\u00b0"          # · ¥ — • °（时钟页的 12°C 要用）
    symbols = "".join(chr(c) for c in range(0x20, 0x7F)) + gb2312_chars() + extra
    sym_file = HERE / f"symbols_{args.size}.txt"
    sym_file.write_text(symbols, encoding="utf-8")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{name}.c"

    cmd = [
        "node", str(LV_FONT_CONV),
        "--font", font_path,
        "--size", str(args.size),
        "--bpp", str(args.bpp),
        "--format", "lvgl",
        "--lv-include", "lvgl.h",
        "--no-kerning",
        "--symbols", symbols,
        "-o", str(out),
    ]
    if args.raw:
        # 不压缩：每个字形都直接读，快，但字模文件会大两三倍
        cmd.insert(6, "--no-compress")
    print(f"[font] {os.path.basename(font_path)} {args.size}px {args.bpp}bpp · {len(symbols)} 字形")
    r = subprocess.run(cmd, cwd=str(HERE))
    if r.returncode != 0:
        print("lv_font_conv 失败", file=sys.stderr)
        return r.returncode

    kb = out.stat().st_size / 1024
    print(f"[font] {out.name}  {kb:.0f} KB")
    sym_file.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
