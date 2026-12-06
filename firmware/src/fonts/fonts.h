// 混排字型：拉丁仍用 Montserrat 的度量，缺字自动落到中文字模
//
// 为什么需要它：LVGL 的 Montserrat 只有拉丁字母，任务标题、WiFi 名字里的
// 汉字会渲染成空白；但全部换成中文字模又会让英文/数字变粗、变宽，和现有
// 版面（480 宽、按字宽排的卡片）不匹配。
// 8.4 的 lv_font_t 有 fallback 字段，拷一份 Montserrat 结构、把 fallback
// 指向对应字号的中文字模，就能"拉丁按原样、中文自动回落"。
//
// 中文字模由 tools/gen_cjk_font.py 生成（GB2312 一级字库 3755 字 + 符号区，
// 压缩存储），五种字号对应界面上实际用到的 12 / 14 / 16 / 18 / 20。
// 14 与 18 是 2026-12 字号整体放大时补的：副标题提到 14、正文行提到 18 之后，
// 带 · 或中文的字符串需要同号的回落字模，否则间隔点/汉字会静默消失。
#pragma once

#include <lvgl.h>

#ifdef __cplusplus
extern "C" {
#endif

LV_FONT_DECLARE(cb_cjk_12);
LV_FONT_DECLARE(cb_cjk_14);
LV_FONT_DECLARE(cb_cjk_16);
LV_FONT_DECLARE(cb_cjk_18);
LV_FONT_DECLARE(cb_cjk_20);

// 任何可能含中文或 · 的标签都用这五个，别直接用 lv_font_montserrat_*
const lv_font_t *font_mix_12();
const lv_font_t *font_mix_14();
const lv_font_t *font_mix_16();
const lv_font_t *font_mix_18();
const lv_font_t *font_mix_20();

#ifdef __cplusplus
}
#endif
