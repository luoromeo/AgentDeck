#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本机/官方品牌图压成 LVGL 可用的 C 数组 + 网页用的 PNG。

输出：
  firmware/src/icons/icon_{cursor,workbuddy,dsh}.c / icons.h
  bridge/assets/icon_{cursor,workbuddy,dsh}.png   （48px，虚拟屏用）

LVGL 8 + COLOR_DEPTH 16：TRUE_COLOR_ALPHA = RGB565(2) + A(1)。
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    print("需要 Pillow：python -m pip install Pillow", file=sys.stderr)
    sys.exit(1)

ROOT = Path(__file__).resolve().parents[2]
OUT_FW = ROOT / "firmware" / "src" / "icons"
OUT_WEB = ROOT / "bridge" / "assets"

# 优先本机安装目录里的真实应用图标（比网上乱扒的清晰、合法）
def _wb_icons() -> list[Path]:
    root = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "WorkBuddy"
    hits = sorted(
        root.glob("versions/*/resources/app.asar.unpacked/resources/icon.png"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return hits


SOURCES = {
    "cursor": [
        Path(r"C:\Program Files\cursor\resources\app\out\media\logo.png"),
    ],
    "workbuddy": _wb_icons(),
    "dsh": [
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Programs"
        / "DeepSeek Harness"
        / "resources"
        / "icon.png",
    ],
}

SIZE_FW = 28   # Tasks 行徽章 / Quota 圆片里居中
SIZE_WEB = 48  # 虚拟屏 2x


def pick_source(name: str) -> Path:
    for p in SOURCES[name]:
        if p.is_file():
            return p
    raise FileNotFoundError("%s: 没找到本地图标，试过 %s" % (name, SOURCES[name]))


def load_rgba(path: Path) -> Image.Image:
    if path.suffix.lower() == ".exe":
        # Pillow 不直接读 exe；留给调用方，这里只处理图
        raise ValueError("exe")
    im = Image.open(path)
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    return im


def fit_square(im: Image.Image, size: int) -> Image.Image:
    """等比缩放到 size，透明底居中——别把圆角图标硬拉扁。"""
    im = im.copy()
    im.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    x = (size - im.width) // 2
    y = (size - im.height) // 2
    canvas.paste(im, (x, y), im)
    return canvas


def rgb565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def to_lvgl_c(im: Image.Image, sym: str) -> str:
    w, h = im.size
    pix = im.load()
    raw = bytearray()
    for y in range(h):
        for x in range(w):
            r, g, b, a = pix[x, y]
            c = rgb565(r, g, b)
            # LVGL little-endian RGB565
            raw.append(c & 0xFF)
            raw.append((c >> 8) & 0xFF)
            raw.append(a & 0xFF)

    lines = []
    for i in range(0, len(raw), 16):
        chunk = raw[i : i + 16]
        lines.append("  " + ", ".join("0x%02X" % b for b in chunk) + ",")

    return f"""/* 自动生成：firmware/tools/gen_brand_icons.py —— 不要手改 */
#include "lvgl.h"

#ifndef LV_ATTRIBUTE_MEM_ALIGN
#define LV_ATTRIBUTE_MEM_ALIGN
#endif

static LV_ATTRIBUTE_MEM_ALIGN const uint8_t {sym}_map[] = {{
{chr(10).join(lines)}
}};

const lv_img_dsc_t {sym} = {{
  .header.cf = LV_IMG_CF_TRUE_COLOR_ALPHA,
  .header.always_zero = 0,
  .header.reserved = 0,
  .header.w = {w},
  .header.h = {h},
  .data_size = {len(raw)},
  .data = {sym}_map,
}};
"""


def main() -> int:
    OUT_FW.mkdir(parents=True, exist_ok=True)
    OUT_WEB.mkdir(parents=True, exist_ok=True)

    decls = []
    for name in ("cursor", "workbuddy", "dsh"):
        src = pick_source(name)
        print(f"[ok] {name} <- {src}")
        im = load_rgba(src)

        fw = fit_square(im, SIZE_FW)
        sym = f"icon_{name}"
        (OUT_FW / f"{sym}.c").write_text(to_lvgl_c(fw, sym), encoding="utf-8")
        decls.append(f"extern const lv_img_dsc_t {sym};")

        web = fit_square(im, SIZE_WEB)
        web.save(OUT_WEB / f"icon_{name}.png", optimize=True)

    hdr = """/* 自动生成：firmware/tools/gen_brand_icons.py */
#pragma once
#include "lvgl.h"
""" + "\n".join(decls) + "\n"
    (OUT_FW / "icons.h").write_text(hdr, encoding="utf-8")
    print("[ok] wrote", OUT_FW)
    print("[ok] wrote", OUT_WEB)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
