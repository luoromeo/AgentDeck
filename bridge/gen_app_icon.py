#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 bridge/assets/app_icon.png + .ico（暖彩变形 D + 柠檬黄实心芯）。

为什么单独脚本：图标是矢量路径超采样栅格化，改色/轮廓时重跑即可，
不必把绘制逻辑塞进运行时 app.py。
"""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets"

STOPS = [
    (0.00, (124, 58, 237)),   # #7c3aed
    (0.35, (236, 72, 153)),   # #ec4899
    (0.65, (249, 115, 22)),   # #f97316
    (1.00, (234, 179, 8)),    # #eab308
]
CORE = (254, 240, 138, 255)   # #fef08a


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _grad_color(t: float) -> tuple[int, int, int, int]:
    t = max(0.0, min(1.0, t))
    for i in range(len(STOPS) - 1):
        t0, c0 = STOPS[i]
        t1, c1 = STOPS[i + 1]
        if t <= t1 or i == len(STOPS) - 2:
            u = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            u = max(0.0, min(1.0, u))
            return tuple(int(_lerp(c0[j], c1[j], u)) for j in range(3)) + (255,)
    return STOPS[-1][1] + (255,)


def _bez(p0, p1, p2, p3, n: int = 24):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        x = u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0]
        y = u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1]
        pts.append((x, y))
    return pts


def _d_outer():
    pts = [(10, 8), (28, 8)]
    pts += _bez((28, 8), (46, 8), (54, 18), (54, 32))[1:]
    pts += _bez((54, 32), (54, 46), (46, 56), (28, 56))[1:]
    pts += [(10, 56), (10, 8)]
    return pts


def _d_core(*, fat: bool):
    if fat:
        pts = [(22, 18), (32, 18)]
        pts += _bez((32, 18), (40, 18), (44, 23), (44, 32))[1:]
        pts += _bez((44, 32), (44, 41), (40, 46), (32, 46))[1:]
        pts += [(22, 46), (22, 18)]
    else:
        pts = [(22, 20), (30, 20)]
        pts += _bez((30, 20), (38, 20), (42, 24), (42, 32))[1:]
        pts += _bez((42, 32), (42, 40), (38, 44), (30, 44))[1:]
        pts += [(22, 44), (22, 20)]
    return pts


def render(size: int, *, fat_core: bool = False) -> Image.Image:
    ss = 4 if size >= 32 else 8
    S = size * ss
    scale = S / 64.0

    def xf(pts):
        return [(x * scale, y * scale) for x, y in pts]

    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).polygon(xf(_d_outer()), fill=255)

    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    px = grad.load()
    inv = 1.0 / max(S - 1, 1)
    for y in range(S):
        for x in range(S):
            # 与 mock 一致：左下→右上
            t = (x * inv + (1.0 - y * inv)) * 0.5
            px[x, y] = _grad_color(t)

    body = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    body.paste(grad, (0, 0), mask)

    core_m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(core_m).polygon(xf(_d_core(fat=fat_core)), fill=255)
    body.paste(Image.new("RGBA", (S, S), CORE), (0, 0), core_m)
    return body.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    png = render(256)
    png_path = OUT / "app_icon.png"
    png.save(png_path, "PNG")
    print("wrote", png_path)

    sizes = [16, 32, 48, 64, 128, 256]
    icons = [render(s, fat_core=(s <= 16)) for s in sizes]
    ico_path = OUT / "app_icon.ico"
    icons[0].save(
        ico_path,
        format="ICO",
        sizes=[(s, s) for s in sizes],
        append_images=icons[1:],
    )
    print("wrote", ico_path)


if __name__ == "__main__":
    main()
