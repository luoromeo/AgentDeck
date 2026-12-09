// AgentDeck · 屏上 UI
//
// 形态：一块固件，不是桌面 + 应用。所以没有 launcher、没有图标、没有返回键。
//
//   未配对   -> 全屏就是配对页（可 WiFi setup）
//   已配对无网 -> 全屏 No WiFi（Retry / Change WiFi），不进功能页
//   已配对有网 -> Quota 等滑动页
//
// 用 tileview 而不是多个 screen：左右滑动切换是这块圆角方屏最自然的交互，
// 而且 tileview 只有一个 screen，省 LVGL 内存池（DMA 帧缓冲已占了 184KB 内部 RAM）。

#include "ui.h"

#include <Arduino.h>
#include <lvgl.h>
#include <stdio.h>
#include <time.h>
#include <Preferences.h>

#include "net.h"
#include "pin_config.h"
#include "fonts/fonts.h"
#include "icons/icons.h"

// 色值：与 bridge / 虚拟屏保持同一套
static const uint32_t C_BG     = 0x000000;
static const uint32_t C_TRACK  = 0x141414;
static const uint32_t C_LINE   = 0x1F1F1F;
static const uint32_t C_TEXT   = 0xF5F5F5;
static const uint32_t C_DIM    = 0x9CA3AF;
static const uint32_t C_MUTED  = 0x6B7280;
static const uint32_t C_CARD   = 0x0E0E0E;
static const uint32_t C_ACC    = 0xF59E0B;
static const uint32_t C_OK     = 0x22C55E;

static lv_obj_t *scr;
static lv_obj_t *tv;                    // 已配对后的滑动页
static lv_obj_t *tiles[UI_V_COUNT];
static lv_obj_t *pan_pair;              // 未配对时的全屏配对页
static lv_obj_t *pan_nowifi;            // 已配对但没网：挡住功能页
static lv_obj_t *page_hold;             // 被关掉的应用页挂这里，不进滑动序列
static lv_obj_t *dot_box[UI_V_COUNT];   // 每页页脚点容器，版式变了要重画
static void ui_shell_nowifi(void);      // 定义在配网段；layout / ui_go 都要先声明

// 可见滑动序列 = 应用页（电脑序）+ SETTINGS 钉尾。UI_V_* 是内容身份，列号运行时算。
static uint8_t lay_pages[UI_V_COUNT - 1];
static uint8_t lay_n = 0;
static uint8_t lay_home = UI_V_QUOTA;
static uint8_t vis[UI_V_COUNT];
static uint8_t vis_n = 0;

static ui_bright_cb g_bright_cb = nullptr;
static int          g_bright = 180;

static void dots_paint_all(void);
static void layout_remap(bool go_home);
static int  layout_col(int view);
static int  layout_resolve(int prefer);

// ---------------------------------------------------------------------------
// 工具
// ---------------------------------------------------------------------------
static void show(lv_obj_t *o, bool on) {
  if (!o) return;
  if (on) lv_obj_clear_flag(o, LV_OBJ_FLAG_HIDDEN);
  else    lv_obj_add_flag(o, LV_OBJ_FLAG_HIDDEN);
}

static lv_obj_t *mk_page(lv_obj_t *parent) {
  lv_obj_t *p = lv_obj_create(parent);
  lv_obj_set_size(p, 480, 480);
  lv_obj_set_pos(p, 0, 0);
  lv_obj_set_style_bg_opa(p, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_pad_all(p, 0, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  return p;
}

static lv_obj_t *mk_label(lv_obj_t *parent, const lv_font_t *font, uint32_t col,
                          const char *text, int x, int y) {
  lv_obj_t *l = lv_label_create(parent);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(col), 0);
  lv_label_set_text(l, text ? text : "");
  lv_obj_set_pos(l, x, y);
  return l;
}

static lv_obj_t *mk_btn(lv_obj_t *parent, int x, int y, int w, int h, const char *text,
                        lv_event_cb_t cb, void *ud, bool ghost = false) {
  lv_obj_t *b = lv_obj_create(parent);
  lv_obj_set_size(b, w, h);
  lv_obj_set_pos(b, x, y);
  lv_obj_set_style_bg_color(b, lv_color_hex(C_CARD), 0);
  lv_obj_set_style_bg_opa(b, LV_OPA_COVER, 0);
  lv_obj_set_style_bg_color(b, lv_color_hex(0x1A1A1A), LV_STATE_PRESSED);
  lv_obj_set_style_radius(b, 14, 0);
  lv_obj_set_style_border_width(b, 1, 0);
  lv_obj_set_style_border_color(b, lv_color_hex(C_LINE), 0);
  lv_obj_set_style_pad_all(b, 0, 0);
  lv_obj_clear_flag(b, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(b, LV_OBJ_FLAG_CLICKABLE);
  if (cb) lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, ud);

  if (ghost) {
    // 忘记网络 / 重启会把人踢出当前用法，不能跟「更新固件」同一块实心卡。
    // 描边 + 次要字色：看得到，但不是这一页的主动作。
    lv_obj_set_style_bg_opa(b, LV_OPA_TRANSP, 0);
    lv_obj_set_style_bg_opa(b, LV_OPA_COVER, LV_STATE_PRESSED);
    lv_obj_set_style_border_color(b, lv_color_hex(0x4B5563), 0);
    lv_obj_set_style_border_opa(b, LV_OPA_COVER, 0);
  }

  lv_obj_t *l = lv_label_create(b);
  lv_obj_set_style_text_font(l, &lv_font_montserrat_18, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(ghost ? C_DIM : C_TEXT), 0);
  lv_label_set_text(l, text);
  lv_obj_center(l);
  return b;
}

// 页脚点：个数 = 可见序列长度，高亮 = 本页在序列里的下标（不是 UI_V_*）。
static void dots_paint_one(int view) {
  lv_obj_t *box = (view >= 0 && view < UI_V_COUNT) ? dot_box[view] : nullptr;
  if (!box) return;
  lv_obj_clean(box);
  int seq = layout_col(view);
  if (seq < 0 || vis_n <= 0) return;
  int n = vis_n;
  int gap = 13;
  int x0 = 240 - (n - 1) * gap / 2 - 3;
  for (int i = 0; i < n; i++) {
    lv_obj_t *d = lv_obj_create(box);
    lv_obj_set_size(d, 7, 7);
    lv_obj_set_pos(d, x0 + i * gap, 0);
    lv_obj_set_style_radius(d, 4, 0);
    lv_obj_set_style_border_width(d, 0, 0);
    lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(d, lv_color_hex(i == seq ? C_TEXT : 0x2E2E2E), 0);
  }
}

static void dots_paint_all(void) {
  for (int i = 0; i < vis_n; i++) dots_paint_one(vis[i]);
}

static void mk_dots(lv_obj_t *parent, int view) {
  // 容器钉在页脚：版式变了只 clean 重画子点，别重建整页。
  lv_obj_t *box = lv_obj_create(parent);
  lv_obj_set_size(box, 480, 7);
  lv_obj_set_pos(box, 0, 448);
  lv_obj_set_style_bg_opa(box, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(box, 0, 0);
  lv_obj_set_style_pad_all(box, 0, 0);
  lv_obj_clear_flag(box, LV_OBJ_FLAG_SCROLLABLE);
  if (view >= 0 && view < UI_V_COUNT) dot_box[view] = box;
  dots_paint_one(view);
}

// ---------------------------------------------------------------------------
// 页序：电脑 st.pg/ph → 重映射 tile 列；NVS 缓存最近一次，开机先用。
// ---------------------------------------------------------------------------
static int layout_col(int view) {
  for (int i = 0; i < vis_n; i++) if (vis[i] == (uint8_t)view) return i;
  return -1;
}

static int layout_resolve(int prefer) {
  if (layout_col(prefer) >= 0) return prefer;
  if (layout_col(lay_home) >= 0) return lay_home;
  return vis_n > 0 ? (int)vis[0] : UI_V_QUOTA;
}

static void layout_save_nvs(void) {
  Preferences p;
  if (!p.begin("layout", false)) return;
  p.putBytes("pg", lay_pages, lay_n);
  p.putUChar("n", lay_n);
  p.putUChar("ph", lay_home);
  p.end();
}

static void layout_default(void) {
  // 与今日写死顺序一致，SETTINGS 钉尾。
  static const uint8_t def[] = {
    UI_V_WATER, UI_V_STOCKS, UI_V_QUOTA, UI_V_TASKS, UI_V_DEVICES
  };
  lay_n = sizeof(def);
  memcpy(lay_pages, def, lay_n);
  lay_home = UI_V_QUOTA;
  vis_n = 0;
  for (uint8_t i = 0; i < lay_n; i++) vis[vis_n++] = lay_pages[i];
  vis[vis_n++] = UI_V_SETTINGS;
}

static void layout_remap(bool go_home) {
  if (!tv || !page_hold) return;
  lv_obj_update_layout(tv);
  lv_coord_t w = lv_obj_get_content_width(tv);
  if (w <= 0) w = LCD_WIDTH;

  bool on[UI_V_COUNT] = {};
  for (uint8_t i = 0; i < vis_n; i++) {
    uint8_t id = vis[i];
    if (id >= UI_V_COUNT || !tiles[id]) continue;
    on[id] = true;
    if (lv_obj_get_parent(tiles[id]) != tv) lv_obj_set_parent(tiles[id], tv);
    lv_obj_set_pos(tiles[id], (lv_coord_t)(i * w), 0);
    // 两端只许朝里滑，避免滑出空列；中间左右都行。
    lv_dir_t dir = LV_DIR_HOR;
    if (vis_n == 1) dir = (lv_dir_t)0;
    else if (i == 0) dir = LV_DIR_RIGHT;
    else if (i + 1 == vis_n) dir = LV_DIR_LEFT;
    ((lv_tileview_tile_t *)tiles[id])->dir = dir;
  }
  for (int id = 0; id < UI_V_COUNT; id++) {
    if (on[id] || !tiles[id]) continue;
    if (lv_obj_get_parent(tiles[id]) != page_hold) lv_obj_set_parent(tiles[id], page_hold);
  }
  dots_paint_all();
  if (go_home) {
    // 没 STA 时绝不能露出功能页（与 ui_go 同一条门禁）
    if (net_info() && !net_info()->sta && net_info()->paired) {
      ui_shell_nowifi();
    } else {
      int v = layout_resolve(lay_home);
      show(pan_nowifi, false);
      show(pan_pair, false);
      show(tv, true);
      if (tiles[v]) lv_obj_set_tile(tv, tiles[v], LV_ANIM_OFF);
    }
  }
}

void ui_layout_apply(const uint8_t *pages, uint8_t n, uint8_t home) {
  if (!pages || n == 0 || n > UI_V_COUNT - 1) return;

  // 去重 + 丢掉 SETTINGS / 非法 id（proto 已滤，这里再守一次）
  uint8_t tmp[UI_V_COUNT - 1];
  uint8_t tn = 0;
  bool seen[UI_V_COUNT] = {};
  for (uint8_t i = 0; i < n; i++) {
    uint8_t id = pages[i];
    if (id >= UI_V_COUNT || id == UI_V_SETTINGS) continue;
    if (seen[id]) continue;
    seen[id] = true;
    tmp[tn++] = id;
  }
  if (tn == 0) return;
  if (home >= UI_V_COUNT || !seen[home]) home = tmp[0];

  if (tn == lay_n && home == lay_home && memcmp(tmp, lay_pages, tn) == 0) return;

  memcpy(lay_pages, tmp, tn);
  lay_n = tn;
  lay_home = home;
  vis_n = 0;
  for (uint8_t i = 0; i < lay_n; i++) vis[vis_n++] = lay_pages[i];
  vis[vis_n++] = UI_V_SETTINGS;

  layout_remap(true);
  layout_save_nvs();
  Serial.printf("[ui] layout n=%u home=%u\n", (unsigned)lay_n, (unsigned)lay_home);
}

static void layout_load_nvs(void) {
  Preferences p;
  if (!p.begin("layout", true)) return;
  uint8_t n = p.getUChar("n", 0);
  uint8_t buf[UI_V_COUNT - 1];
  size_t got = 0;
  if (n > 0 && n <= UI_V_COUNT - 1) got = p.getBytes("pg", buf, n);
  uint8_t home = p.getUChar("ph", UI_V_QUOTA);
  p.end();
  if (got != n || n == 0) return;
  // 直接写入状态再 remap；不要走 apply（避免又写一遍 NVS）
  uint8_t tn = 0;
  bool seen[UI_V_COUNT] = {};
  for (uint8_t i = 0; i < n; i++) {
    uint8_t id = buf[i];
    if (id >= UI_V_COUNT || id == UI_V_SETTINGS || seen[id]) continue;
    seen[id] = true;
    lay_pages[tn++] = id;
  }
  if (tn == 0) return;
  lay_n = tn;
  lay_home = (home < UI_V_COUNT && seen[home]) ? home : lay_pages[0];
  vis_n = 0;
  for (uint8_t i = 0; i < lay_n; i++) vis[vis_n++] = lay_pages[i];
  vis[vis_n++] = UI_V_SETTINGS;
  layout_remap(false);
}

// ---------------------------------------------------------------------------
// 版面边距（原顶栏 HEAD 区已全局去掉：品牌 / 电量 / 在线胶囊 / 顶部分隔线）。
// 内容从 CONTENT_Y 起画，腾出的高度给股票指数条和各页卡片。
// ---------------------------------------------------------------------------
#define HEAD_X  34
#define HEAD_R  446
#define HEAD_W  (HEAD_R - HEAD_X)
#define HEAD_CY 62          // 历史常量：详情/时钟覆盖层仍用这条分隔线位置
#define CONTENT_Y 16        // 去顶栏后内容起点

static lv_obj_t *hdr_pill[UI_V_COUNT];
static lv_obj_t *hdr_pill_lb[UI_V_COUNT];

// 保留空实现：各页仍调 mk_head，避免漏改调用点；指针置空让 hdr_apply 跳过。
static void mk_head(lv_obj_t *p, int view) {
  (void)p;
  if (view >= 0 && view < UI_V_COUNT) {
    hdr_pill[view] = nullptr;
    hdr_pill_lb[view] = nullptr;
  }
}

// ---------------------------------------------------------------------------
// 电量：挂在 lv_layer_top() 上，六页共用一份。
//
// 为什么不写进 mk_head()：每页一套就是 5 个对象 x 6 页 = 30 个，而 LVGL 堆只剩
// 十几 KB；更要紧的是时钟页和详情页是整屏覆盖层，画在页面里的电量会被它们盖住。
// 电量恰恰是"任何时候都该看得见"的东西，所以单独放最上层，只建一次。
// 颜色沿用正文那套：充电绿、见底红、其余灰。
// ---------------------------------------------------------------------------
#define BAT_X  288          // 图标左边缘：胶囊在 368，右对齐到 352 刚好留 16px
#define BAT_Y  29
#define BAT_W  24
#define BAT_H  13
#define BAT_IN (BAT_H - 4)  // 内部填充高度（上下各 2px 描边）

static lv_obj_t *bat_box, *bat_fill, *bat_bolt, *bat_lb;
static int16_t   bat_pct = -2;   // -1 = 未知（没有电池 / PMU 没读上来）
static int8_t    bat_chg = -1;

static void build_batt(void) {
  lv_obj_t *top = lv_layer_top();

  bat_box = lv_obj_create(top);
  lv_obj_set_size(bat_box, BAT_W, BAT_H);
  lv_obj_set_pos(bat_box, BAT_X, BAT_Y);
  lv_obj_set_style_radius(bat_box, 3, 0);
  lv_obj_set_style_bg_opa(bat_box, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(bat_box, 1, 0);
  lv_obj_set_style_border_color(bat_box, lv_color_hex(0x4B5563), 0);
  lv_obj_set_style_border_opa(bat_box, LV_OPA_70, 0);
  lv_obj_set_style_pad_all(bat_box, 0, 0);
  lv_obj_clear_flag(bat_box, LV_OBJ_FLAG_SCROLLABLE);

  bat_fill = lv_obj_create(bat_box);
  lv_obj_set_pos(bat_fill, 2, 2);
  lv_obj_set_size(bat_fill, 1, BAT_IN);
  lv_obj_set_style_radius(bat_fill, 1, 0);
  lv_obj_set_style_border_width(bat_fill, 0, 0);
  lv_obj_set_style_bg_opa(bat_fill, LV_OPA_COVER, 0);
  lv_obj_clear_flag(bat_fill, LV_OBJ_FLAG_SCROLLABLE);

  // 正极凸起
  lv_obj_t *nub = lv_obj_create(top);
  lv_obj_set_size(nub, 2, 5);
  lv_obj_set_pos(nub, BAT_X + BAT_W, BAT_Y + 4);
  lv_obj_set_style_radius(nub, 1, 0);
  lv_obj_set_style_border_width(nub, 0, 0);
  lv_obj_set_style_bg_color(nub, lv_color_hex(0x4B5563), 0);
  lv_obj_set_style_bg_opa(nub, LV_OPA_70, 0);
  lv_obj_clear_flag(nub, LV_OBJ_FLAG_SCROLLABLE);

  // 充电时的闪电：直接画在电量格上（图标只有 24x13，字号撑不下一个符号）
  static lv_point_t bolt[] = {{6, 0}, {2, 5}, {5, 5}, {2, 9}};
  bat_bolt = lv_line_create(top);
  lv_obj_set_size(bat_bolt, 9, 10);
  lv_obj_set_pos(bat_bolt, BAT_X + 8, BAT_Y + 2);
  lv_obj_set_style_line_width(bat_bolt, 2, 0);
  lv_obj_set_style_line_rounded(bat_bolt, true, 0);
  lv_obj_set_style_line_color(bat_bolt, lv_color_hex(0x050505), 0);
  lv_line_set_points(bat_bolt, bolt, 4);
  lv_obj_clear_flag(bat_bolt, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_clear_flag(bat_bolt, LV_OBJ_FLAG_SCROLLABLE);

  // "78%"：右对齐到胶囊左侧 16px（352）
  bat_lb = mk_label(top, &lv_font_montserrat_14, C_DIM, "", 314, 26);
  lv_obj_set_width(bat_lb, 38);
  lv_obj_set_style_text_align(bat_lb, LV_TEXT_ALIGN_RIGHT, 0);

  bat_pct = -2;   // 强制第一次一定重画
}

static void batt_apply(void) {
  const NetInfo *ni = net_info();
  int  pct = (ni->batt == 255) ? -1 : (int)ni->batt;
  bool chg = ni->charging;
  if (pct == bat_pct && (int8_t)chg == bat_chg) return;
  bat_pct = (int16_t)pct;
  bat_chg = chg ? 1 : 0;
  if (!bat_box) return;

  uint32_t col = chg ? C_OK : (pct < 0 ? C_MUTED : (pct <= 15 ? 0xEF4444 : C_DIM));

  int wfill = pct <= 0 ? 0 : (BAT_W - 4) * pct / 100;
  if (pct > 0 && wfill < 1) wfill = 1;
  lv_obj_set_width(bat_fill, (lv_coord_t)wfill);
  lv_obj_set_style_bg_color(bat_fill, lv_color_hex(col), 0);
  show(bat_fill, wfill > 0);
  show(bat_bolt, chg);

  char b[8];
  if (pct < 0) snprintf(b, sizeof(b), "--");
  else         snprintf(b, sizeof(b), "%d%%", pct);
  lv_label_set_text(bat_lb, b);
  lv_obj_set_style_text_color(bat_lb, lv_color_hex(col), 0);
}

// 分区小标题（12 号大写）。左右同一档 C_MUTED：右边以前用 #3F444B，
// 贴黑底大约 2:1，EVERY 45 MIN / CYCLE 0 等于没写。说明性正文另走 C_DIM。
static lv_obj_t *mk_section(lv_obj_t *p, const char *text, bool right) {
  lv_obj_t *l = lv_label_create(p);
  lv_obj_set_style_text_font(l, &lv_font_montserrat_12, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(C_MUTED), 0);
  lv_label_set_text(l, text);
  if (right) {
    lv_obj_set_width(l, 220);
    lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_RIGHT, 0);
    lv_obj_set_pos(l, HEAD_R - 220, CONTENT_Y);
  } else {
    lv_obj_set_pos(l, HEAD_X, CONTENT_Y);
  }
  return l;
}

static void hdr_apply(const Buddy *m) {
  uint32_t age = m->last_rx ? (millis() - m->last_rx) : 0xFFFFFFFFUL;
  // <5s 在线，<60s 卡住（链路还在、帧变稀），否则掉线。跟会话「安静」不是一个词。
  const char *w = age < 5000 ? "在线" : (age < 60000 ? "卡住" : "掉线");
  // 掉线用红：跟行上的「安静」（灰）和圆环中间的空态分开
  uint32_t c = age < 5000 ? C_OK : (age < 60000 ? C_ACC : 0xEF4444);
  int op = age < 5000 ? LV_OPA_70 : (age < 60000 ? LV_OPA_60 : LV_OPA_30);

  for (int v = 0; v < UI_V_COUNT; v++) {
    if (!hdr_pill_lb[v]) continue;
    lv_label_set_text(hdr_pill_lb[v], w);
    lv_obj_set_style_text_color(hdr_pill_lb[v], lv_color_hex(c), 0);
    lv_obj_set_style_border_color(hdr_pill[v], lv_color_hex(c), 0);
    lv_obj_set_style_border_opa(hdr_pill[v], (lv_opa_t)op, 0);
  }
}

// 谁是谁：颜色跟 provider 绑定，跟"离上限多近"无关。图例、走势线、图标块
// 三处用同一个色，危险程度只体现在进度条上。
static bool eqi(const char *a, const char *b) {
  if (!a || !b) return false;
  while (*a && *b) {
    char x = *a, y = *b;
    if (x >= 'a' && x <= 'z') x = (char)(x - 32);
    if (y >= 'a' && y <= 'z') y = (char)(y - 32);
    if (x != y) return false;
    a++; b++;
  }
  return *a == *b;
}

static uint32_t ident_col(const char *name) {
  if (eqi(name, "CURSOR"))    return 0x60A5FA;
  if (eqi(name, "WORKBUDDY")) return 0x34D399;
  // 配额卡显示名改成 DEEPSEEK；旧帧仍可能写 DSH，两边都认
  if (eqi(name, "DEEPSEEK") || eqi(name, "DSH")) return 0xC084FC;
  return 0x94A3B8;
}

// ---------------------------------------------------------------------------
// 详情页 · 点开一条会话
// ---------------------------------------------------------------------------
// 详情页 = 迷你 console：一行一条过程日志，最新在下，可上下滑。
// FAIL/ERROR 行红色。点一下先本地打开；WiFi 回 dt 再换成完整日志。
static lv_obj_t *pan_detail;
static lv_obj_t *pan_skd;           // 自选分时/日K；与 pan_detail 互斥
static bool skd_open = false;
static void skd_close(void);
static lv_obj_t *dt_label, *dt_meta, *dt_scroll, *dt_foot;
static lv_obj_t *dt_line[BUDDY_DETAIL_LOG_N];
static uint16_t dt_seen_seq;
static bool dt_open;
static char dt_view_sid[BUDDY_SID_LEN];
static uint32_t dt_opened_at;

static const Buddy *g_m;
// want：会话详情(d+sid) 或自选图(sk+code+m/k)；一次只挂一种，后写覆盖先写。
static char g_want_kind[4];
static char g_want_id[16];
static char g_want_mode[4];
static bool g_want_on;
static uint32_t s_serial_at;

void ui_note_serial(void) { s_serial_at = millis(); }

// 把 '\n' 切开填到行标签里；FAIL/ERROR 行标红。打开后滚到最底（最新）。
static void detail_ensure_line(int i) {
  if (i < 0 || i >= BUDDY_DETAIL_LOG_N || dt_line[i] || !dt_scroll) return;
  dt_line[i] = lv_label_create(dt_scroll);
  lv_obj_set_style_text_font(dt_line[i], font_mix_14(), 0);
  lv_obj_set_style_text_color(dt_line[i], lv_color_hex(0xD6D9DE), 0);
  lv_obj_set_width(dt_line[i], HEAD_W);
  lv_label_set_long_mode(dt_line[i], LV_LABEL_LONG_CLIP);
  lv_label_set_text(dt_line[i], "");
}

static void detail_fill_log(const char *body) {
  char buf[BUDDY_DETAIL_TEXT];
  snprintf(buf, sizeof(buf), "%s", (body && body[0]) ? body : "(no log yet)");

  int n = 0;
  char *p = buf;
  while (n < BUDDY_DETAIL_LOG_N && *p) {
    char *nl = strchr(p, '\n');
    if (nl) *nl = 0;
    detail_ensure_line(n);
    if (!dt_line[n]) break;   // LVGL 堆再不够就停，别空指针写崩
    bool bad = (strstr(p, "  FAIL") != nullptr) || (strstr(p, "  ERROR") != nullptr);
    lv_label_set_text(dt_line[n], p[0] ? p : " ");
    lv_obj_set_style_text_color(dt_line[n],
        lv_color_hex(bad ? 0xEF4444 : 0xD6D9DE), 0);
    show(dt_line[n], true);
    n++;
    if (!nl) break;
    p = nl + 1;
  }
  for (int i = n; i < BUDDY_DETAIL_LOG_N; i++) {
    if (!dt_line[i]) continue;
    lv_label_set_text(dt_line[i], "");
    show(dt_line[i], false);
  }
  // 最新在下：滚到内容底部。layout 刚改完要先刷新再 scroll。
  lv_obj_update_layout(dt_scroll);
  lv_obj_scroll_to_y(dt_scroll, LV_COORD_MAX, LV_ANIM_OFF);
}

static void detail_paint(const char *label, const char *body,
                         uint8_t st, uint32_t elapsed,
                         const char *action, uint16_t step, const char *model) {
  lv_label_set_text(dt_label, (label && label[0]) ? label : "-");
  detail_fill_log(body);

  char b[64];
  snprintf(b, sizeof(b), "%s  %02u:%02u", state_word(st),
           (unsigned)(elapsed / 60), (unsigned)(elapsed % 60));
  lv_label_set_text(dt_meta, b);

  char f[96];
  snprintf(f, sizeof(f), "%s  ·  step %u%s%s",
           (action && action[0]) ? action : "-",
           (unsigned)step,
           (model && model[0]) ? "  ·  " : "",
           (model && model[0]) ? model : "");
  lv_label_set_text(dt_foot, f);
  lv_obj_move_foreground(pan_detail);
  if (bat_box) lv_obj_move_foreground(bat_box);
  if (bat_lb)  lv_obj_move_foreground(bat_lb);
  if (bat_bolt) lv_obj_move_foreground(bat_bolt);
  show(pan_detail, true);
  dt_opened_at = millis();
}

static void open_detail_local(const Session *s) {
  if (!s) return;
  if (skd_open) skd_close();
  snprintf(dt_view_sid, sizeof(dt_view_sid), "%s", s->sid);
  dt_open = true;
  char line[160];
  if (s->action[0] && s->detail[0])
    snprintf(line, sizeof(line), "%s  %s", s->action, s->detail);
  else if (s->detail[0])
    snprintf(line, sizeof(line), "%s", s->detail);
  else if (s->action[0])
    snprintf(line, sizeof(line), "%s", s->action);
  else
    snprintf(line, sizeof(line), "(no log yet)");
  detail_paint(s->label, line, s->st, s->elapsed, s->action, s->steps, s->model);
}

static void want_detail(const char *sid) {
  if (!sid || !sid[0]) return;
  snprintf(g_want_kind, sizeof(g_want_kind), "d");
  snprintf(g_want_id, sizeof(g_want_id), "%s", sid);
  g_want_mode[0] = 0;
  g_want_on = true;
}

static void want_stock(const char *code, char mode) {
  if (!code || !code[0]) return;
  snprintf(g_want_kind, sizeof(g_want_kind), "sk");
  snprintf(g_want_id, sizeof(g_want_id), "%s", code);
  snprintf(g_want_mode, sizeof(g_want_mode), "%c",
           (mode == 'k' || mode == 'K') ? 'k' : 'm');
  g_want_on = true;
}

bool ui_take_want(char *kind, unsigned kn, char *id, unsigned in,
                  char *mode, unsigned mn) {
  if (!g_want_on || !kind || kn == 0 || !id || in == 0) return false;
  snprintf(kind, kn, "%s", g_want_kind);
  snprintf(id, in, "%s", g_want_id);
  if (mode && mn) snprintf(mode, mn, "%s", g_want_mode);
  g_want_on = false;
  return true;
}

static void detail_close_cb(lv_event_t *e) {
  // 点在日志滚动区上（含其子 label）只滑动，不关页。
  lv_obj_t *t = (lv_obj_t *)lv_event_get_target(e);
  if (t == dt_scroll || (t && lv_obj_get_parent(t) == dt_scroll)) return;
  if (millis() - dt_opened_at < 400) return;
  dt_open = false;
  dt_view_sid[0] = 0;
  show(pan_detail, false);
}

// 列表按 agent 分组后，第 i 个行对象装的不一定是第 i 条会话，
// 点行时要用这张映射回查真正的那一条（apply_list 里填）。
static int g_slot_sess[BUDDY_MAX_SESSIONS];

static void row_tap_cb(lv_event_t *e) {
  int slot = (int)(intptr_t)lv_event_get_user_data(e);
  if (!g_m || slot < 0 || slot >= BUDDY_MAX_SESSIONS) return;
  int i = g_slot_sess[slot];
  if (i < 0 || i >= g_m->shown) return;
  want_detail(g_m->s[i].sid);
  open_detail_local(&g_m->s[i]);
}

static void single_tap_cb(lv_event_t *e) {
  (void)e;
  // 只有一条会话时，点空白处等于点那一行；多条时别乱猜，让用户点具体那行。
  if (g_m && g_m->shown == 1) {
    want_detail(g_m->s[0].sid);
    open_detail_local(&g_m->s[0]);
  }
}

static lv_obj_t *build_detail() {
  lv_obj_t *p = lv_obj_create(lv_layer_top());
  lv_obj_set_size(p, 480, 480);
  lv_obj_set_pos(p, 0, 0);
  lv_obj_set_style_bg_color(p, lv_color_hex(0x050505), 0);
  lv_obj_set_style_bg_opa(p, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_set_style_pad_all(p, 0, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_event_cb(p, detail_close_cb, LV_EVENT_CLICKED, NULL);

  mk_label(p, &lv_font_montserrat_14, C_MUTED, "DETAIL", HEAD_X, 26);
  dt_meta = lv_label_create(p);
  lv_obj_set_style_text_font(dt_meta, font_mix_14(), 0);
  lv_obj_set_style_text_color(dt_meta, lv_color_hex(C_DIM), 0);
  // 电量挂在 layer_top（BAT_X=288 起），详情遮罩盖不住它。
  // 状态/时长必须停在电池左边，否则 "Thinking  03:12" 会和 78% 叠成一团。
  lv_obj_set_width(dt_meta, 180);
  lv_obj_set_style_text_align(dt_meta, LV_TEXT_ALIGN_RIGHT, 0);
  lv_obj_set_pos(dt_meta, BAT_X - 12 - 180, 26);
  lv_label_set_text(dt_meta, "");

  lv_obj_t *hr = lv_obj_create(p);
  lv_obj_set_size(hr, HEAD_W, 1);
  lv_obj_set_pos(hr, HEAD_X, HEAD_CY);
  lv_obj_set_style_radius(hr, 0, 0);
  lv_obj_set_style_border_width(hr, 0, 0);
  lv_obj_set_style_pad_all(hr, 0, 0);
  lv_obj_set_style_bg_color(hr, lv_color_hex(0x1A1A1A), 0);
  lv_obj_set_style_bg_opa(hr, LV_OPA_COVER, 0);
  lv_obj_clear_flag(hr, LV_OBJ_FLAG_SCROLLABLE);

  dt_label = mk_label(p, font_mix_20(), C_TEXT, "", HEAD_X, 84);
  lv_obj_set_width(dt_label, HEAD_W);
  lv_label_set_long_mode(dt_label, LV_LABEL_LONG_DOT);

  // console 可滚动区：行 label 懒建（第一次 fill 才造），别开机就占 24 份 LVGL 堆。
  // FAIL/ERROR 在 fill 时标红；在区内滑动不关页（detail_close_cb 认 parent）。
  dt_scroll = lv_obj_create(p);
  lv_obj_set_size(dt_scroll, HEAD_W, 270);
  lv_obj_set_pos(dt_scroll, HEAD_X, 118);
  lv_obj_set_style_bg_opa(dt_scroll, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(dt_scroll, 0, 0);
  lv_obj_set_style_pad_all(dt_scroll, 0, 0);
  lv_obj_set_style_pad_row(dt_scroll, 6, 0);
  lv_obj_set_flex_flow(dt_scroll, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_scroll_dir(dt_scroll, LV_DIR_VER);
  lv_obj_set_scrollbar_mode(dt_scroll, LV_SCROLLBAR_MODE_OFF);
  for (int i = 0; i < BUDDY_DETAIL_LOG_N; i++) dt_line[i] = nullptr;

  dt_foot = mk_label(p, font_mix_14(), C_DIM, "", HEAD_X, 400);
  lv_obj_set_width(dt_foot, HEAD_W);
  lv_label_set_long_mode(dt_foot, LV_LABEL_LONG_DOT);

  lv_obj_t *hint = mk_label(p, font_mix_14(), C_DIM,
                            "tap anywhere to close", HEAD_X, 440);
  lv_obj_set_width(hint, HEAD_W);
  lv_obj_set_style_text_align(hint, LV_TEXT_ALIGN_CENTER, 0);

  show(p, false);
  return p;
}

static void detail_apply(const Buddy *m) {
  // 电脑补来的 dt：有更长正文就换上；空正文别把本地已经画好的第二行冲成 "(no detail)"
  if (m->d_seq != dt_seen_seq) {
    dt_seen_seq = m->d_seq;
    dt_open = true;
    if (m->d_sid[0]) snprintf(dt_view_sid, sizeof(dt_view_sid), "%s", m->d_sid);
    const char *body = m->d_text[0] ? m->d_text : nullptr;
    if (!body) {
      // dt 没带正文：继续用列表第二行
      for (int i = 0; i < m->shown; i++) {
        if (m->s[i].sid[0] && dt_view_sid[0] && !strcmp(m->s[i].sid, dt_view_sid)) {
          body = m->s[i].detail[0] ? m->s[i].detail
               : (m->s[i].action[0] ? m->s[i].action : nullptr);
          break;
        }
      }
    }
    detail_paint(m->d_label, body, state_from(m->d_status), m->d_elapsed,
                 m->d_action, m->d_step, m->d_model);
  }
  if (!dt_open) { show(pan_detail, false); return; }

  // 时长和状态跟着列表帧走：详情页不会自己变旧
  uint32_t el = m->d_elapsed;
  uint8_t  st = state_from(m->d_status);
  const char *action = m->d_action;
  uint16_t step = m->d_step;
  const char *model = m->d_model;
  const char *label = m->d_label[0] ? m->d_label : nullptr;
  const char *look = m->d_sid[0] ? m->d_sid : dt_view_sid;
  for (int i = 0; i < m->shown; i++) {
    if (look[0] && m->s[i].sid[0] && !strcmp(m->s[i].sid, look)) {
      el = m->s[i].elapsed;
      st = m->s[i].st;
      if (!label || !label[0]) label = m->s[i].label;
      if (!action[0]) action = m->s[i].action;
      if (!step) step = m->s[i].steps;
      if (!model[0]) model = m->s[i].model;
      break;
    }
  }

  char b[64];
  snprintf(b, sizeof(b), "%s  %02u:%02u", state_word(st),
           (unsigned)(el / 60), (unsigned)(el % 60));
  lv_label_set_text(dt_meta, b);

  char f[96];
  snprintf(f, sizeof(f), "%s  ·  step %u%s%s",
           action[0] ? action : "-", (unsigned)step,
           model[0] ? "  ·  " : "", model[0] ? model : "");
  lv_label_set_text(dt_foot, f);

  show(pan_detail, true);
}

// ---------------------------------------------------------------------------
// 离线时钟页 · 电脑不在的时候
// ---------------------------------------------------------------------------
// 电脑超过 2 分钟没推帧，整屏换成时间 + 日期 + 天气。理由：那时候列表和配额都是死的，
// 停在最后一帧只会让人以为设备卡了，还顺带把静止画面烧在屏上（AMOLED）。
// 时间和天气都由设备自己取：电脑关机了没人能替它问（net.cpp 的 wx_tick）。
//
// 盖上之后要"粘住"：桥接空闲仍每秒推空 st/hb；列表里还常挂着 DONE/IDLE 僵尸会话。
// 若见帧或 shown>0 就拆，会在时钟↔配额之间闪。拆屏只留给：点一下，或真有
// THINK/WORK/WAIT（含 needs）。
static lv_obj_t *pan_clock;
static lv_obj_t *ck_time, *ck_date, *ck_wx, *ck_meta, *ck_hint;
static uint32_t ck_snooze_to;          // 点一下之后这段时间内不再弹出来
static uint32_t ck_hide_at;            // 刚拆掉的时刻：防立刻又盖上造成闪烁
static uint32_t ck_last_s;
static bool     ck_open;
static bool     ck_latched;            // 已盖上：空心跳 / 僵尸会话不许拆

static bool clock_has_active(const Buddy *m) {
  if (!m) return false;
  if (m->needs > 0) return true;
  for (int i = 0; i < m->shown; i++) {
    uint8_t st = m->s[i].st;
    if (st == BS_THINK || st == BS_WORK || st == BS_WAIT) return true;
  }
  return false;
}

static void clock_tap_cb(lv_event_t *e) {
  (void)e;
  ck_snooze_to = millis() + BUDDY_SNOOZE_MS;
  ck_latched = false;
  ck_hide_at = millis();
  ck_open = false;
  show(pan_clock, false);
}

// WMO weather_code -> 屏上的几个词（字体只有西文，就别想着画图标了）
static const char *wmo_word(int c) {
  if (c < 0)                    return "weather n/a";
  if (c == 0)                   return "CLEAR";
  if (c <= 2)                   return "PARTLY CLOUDY";
  if (c == 3)                   return "OVERCAST";
  if (c == 45 || c == 48)       return "FOG";
  if (c <= 57)                  return "DRIZZLE";
  if (c <= 67)                  return "RAIN";
  if (c <= 77)                  return "SNOW";
  if (c <= 82)                  return "SHOWERS";
  if (c <= 86)                  return "SNOW SHOWERS";
  return "THUNDER";
}

static lv_obj_t *build_clock() {
  lv_obj_t *p = lv_obj_create(lv_layer_top());
  lv_obj_set_size(p, 480, 480);
  lv_obj_set_pos(p, 0, 0);
  lv_obj_set_style_bg_color(p, lv_color_hex(C_BG), 0);
  lv_obj_set_style_bg_opa(p, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_set_style_pad_all(p, 0, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_event_cb(p, clock_tap_cb, LV_EVENT_CLICKED, NULL);

  mk_label(p, &lv_font_montserrat_20, C_TEXT, "AgentDeck", HEAD_X, 26);

  // 右上角：不是 LIVE，是"没人连着我"
  lv_obj_t *pill = lv_obj_create(p);
  lv_obj_set_size(pill, 66, 22);
  lv_obj_set_pos(pill, HEAD_R - 66, 25);
  lv_obj_set_style_bg_opa(pill, LV_OPA_TRANSP, 0);
  lv_obj_set_style_radius(pill, 11, 0);
  lv_obj_set_style_border_width(pill, 1, 0);
  lv_obj_set_style_border_color(pill, lv_color_hex(C_ACC), 0);
  lv_obj_set_style_border_opa(pill, LV_OPA_60, 0);
  lv_obj_set_style_pad_all(pill, 0, 0);
  lv_obj_clear_flag(pill, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_t *pl = mk_label(pill, &lv_font_montserrat_12, C_ACC, "NO PC", 0, 7);
  lv_obj_set_width(pl, 66);
  lv_obj_set_style_text_align(pl, LV_TEXT_ALIGN_CENTER, 0);

  lv_obj_t *hr = lv_obj_create(p);
  lv_obj_set_size(hr, HEAD_W, 1);
  lv_obj_set_pos(hr, HEAD_X, HEAD_CY);
  lv_obj_set_style_radius(hr, 0, 0);
  lv_obj_set_style_border_width(hr, 0, 0);
  lv_obj_set_style_pad_all(hr, 0, 0);
  lv_obj_set_style_bg_color(hr, lv_color_hex(0x1A1A1A), 0);
  lv_obj_set_style_bg_opa(hr, LV_OPA_COVER, 0);

  ck_time = mk_label(p, &lv_font_montserrat_48, C_TEXT, "--:--", 0, 96);
  lv_obj_set_width(ck_time, 480);
  lv_obj_set_style_text_align(ck_time, LV_TEXT_ALIGN_CENTER, 0);

  ck_date = mk_label(p, &lv_font_montserrat_16, C_DIM, "", 0, 170);
  lv_obj_set_width(ck_date, 480);
  lv_obj_set_style_text_align(ck_date, LV_TEXT_ALIGN_CENTER, 0);

  // 天气：20 号混排字体（它带 · 和 °，纯 Montserrat 没有这些字形）
  ck_wx = mk_label(p, font_mix_20(), C_TEXT, "", 0, 232);
  lv_obj_set_width(ck_wx, 480);
  lv_obj_set_style_text_align(ck_wx, LV_TEXT_ALIGN_CENTER, 0);

  ck_meta = mk_label(p, font_mix_12(), C_DIM, "", HEAD_X, 274);
  lv_obj_set_width(ck_meta, HEAD_W);
  lv_obj_set_style_text_align(ck_meta, LV_TEXT_ALIGN_CENTER, 0);

  ck_hint = mk_label(p, font_mix_12(), C_DIM, "", HEAD_X, 440);
  lv_obj_set_width(ck_hint, HEAD_W);
  lv_obj_set_style_text_align(ck_hint, LV_TEXT_ALIGN_CENTER, 0);

  show(p, false);
  return p;
}

static bool water_open(void);          // 喝水提醒正整屏盖着：时钟页别再叠一层

static bool clock_wanted(const Buddy *m) {
  if (!net_info()->paired) return false;
  uint32_t now = millis();
  if ((int32_t)(ck_snooze_to - now) > 0) return false;
  if (water_open()) {
    if (ck_latched) { ck_latched = false; ck_hide_at = now; }
    return false;
  }

  // 已经盖着：空心跳、DONE/IDLE 僵尸都继续盖；真在跑 / 等你才拆。
  if (ck_latched) {
    if (clock_has_active(m)) {
      ck_latched = false;
      ck_hide_at = now;
      return false;
    }
    return true;
  }

  // 刚拆掉的几秒内别立刻再盖，否则 active 抖动时会时钟↔配额闪个不停。
  if (ck_hide_at && now - ck_hide_at < 10000UL) return false;

  uint32_t silent = m->last_rx ? now - m->last_rx : now;   // 从没收到帧 = 开机起算
  if (silent < BUDDY_CLOCK_MS) return false;
  // 电脑其实还在推、而且有活任务：别盖时钟抢配额页
  if (clock_has_active(m)) return false;
  return true;
}

static void clock_fill(const Buddy *m) {
  const WxInfo *w = net_wx();
  uint32_t now = millis();
  if (now / 1000 == ck_last_s) return;        // 一秒刷一次足够
  ck_last_s = now / 1000;

  static const char *WD[] = {"SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"};
  static const char *MO[] = {"JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                             "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"};

  char b[64];
  struct tm t;
  if (w->time_ok && getLocalTime(&t, 0)) {
    snprintf(b, sizeof(b), "%02d:%02d", t.tm_hour, t.tm_min);
    lv_label_set_text(ck_time, b);
    if (t.tm_wday >= 0 && t.tm_wday < 7 && t.tm_mon >= 0 && t.tm_mon < 12) {
      snprintf(b, sizeof(b), "%s %d %s", WD[t.tm_wday], t.tm_mday, MO[t.tm_mon]);
    } else {
      snprintf(b, sizeof(b), "%d / %d", t.tm_mon + 1, t.tm_mday);
    }
    lv_label_set_text(ck_date, b);
  } else {
    lv_label_set_text(ck_time, "--:--");
    lv_label_set_text(ck_date, "waiting for network time");
  }

  if (w->ok) {
    snprintf(b, sizeof(b), "%d\u00b0C  %s", (int)lroundf(w->temp), wmo_word(w->code));
    lv_label_set_text(ck_wx, b);
    char age[24];
    if (w->age_s < 120) snprintf(age, sizeof(age), "just now");
    else if (w->age_s < 3600) snprintf(age, sizeof(age), "%um ago", (unsigned)(w->age_s / 60));
    else snprintf(age, sizeof(age), "%uh ago", (unsigned)(w->age_s / 3600));
    snprintf(b, sizeof(b), "%s  \u00b7  weather %s", w->city[0] ? w->city : "\u2014", age);
    lv_label_set_text(ck_meta, b);
  } else {
    lv_label_set_text(ck_wx, net_info()->sta ? "looking for weather\u2026" : "no wifi");
    snprintf(b, sizeof(b), "%s", net_info()->sta ? "open-meteo" : "\u2014");
    lv_label_set_text(ck_meta, b);
  }

  // 粘住期间桥接可能已在推空帧：别再写 "no pc for 0m"，改成 pc idle。
  uint32_t silent = m->last_rx ? now - m->last_rx : now;
  if (silent < BUDDY_CLOCK_MS) {
    snprintf(b, sizeof(b), "pc idle  \u00b7  tap to see the last screen");
  } else {
    char ago[24];
    if (silent < 3600000UL) snprintf(ago, sizeof(ago), "%um", (unsigned)(silent / 60000));
    else snprintf(ago, sizeof(ago), "%uh", (unsigned)(silent / 3600000));
    snprintf(b, sizeof(b), "no pc for %s  \u00b7  tap to see the last screen", ago);
  }
  lv_label_set_text(ck_hint, b);
}

static void clock_tick(const Buddy *m) {
  if (!pan_clock) return;
  bool want = clock_wanted(m) && !dt_open && !skd_open;
  if (want) {
    ck_latched = true;
    clock_fill(m);
  }
  if (want != ck_open) {
    ck_open = want;
    show(pan_clock, want);
  }
}

// ---------------------------------------------------------------------------
// 页 0 · WATER（最左边那一页）
// ---------------------------------------------------------------------------
// 和番茄钟一样是设备自己的计时器——电脑在不在都该提醒。杯数落在 NVS（命名空间
// water）里，换天清零；到点就把页面滑过来，没人理就十分钟后再来，不追着人喊。
//
// 以前它是盖在 lv_layer_top() 上的整屏弹窗：不管你在看什么都会被糊一脸，而且
// "今天喝了几杯"只有弹窗那 40 秒看得到。改成普通一页之后，翻过去就能记一杯、
// 也能看到今天累计，提醒则用"滑到这一页"来表达（和番茄钟结束时同一个动作）。
#define WATER_COL         0x38BDF8
#define WATER_MIN_DEFAULT 45
#define WATER_SHOW_MS     40000UL    // 停在这一页 40 秒，没人点就退
#define WATER_RETRY_MS    600000UL   // 退了之后十分钟再来
#define WATER_QUIET_FROM  23         // 23:00-08:00 不提醒（屏幕会亮，等于半夜喊人）
#define WATER_QUIET_TO    8

static lv_obj_t *wt_cups_lb, *wt_state_lb, *wt_hint_lb;
static lv_obj_t *wt_fill, *wt_surf;              // 杯内水面：高度跟今日杯数走
static bool     wt_open;
static uint8_t  wt_every = WATER_MIN_DEFAULT;   // 分钟；0 = 关
static uint32_t wt_due;                          // 下次该提醒的时刻；0 = 还没排
static uint32_t wt_hide_at;                      // 这一屏什么时候自己退
static uint16_t wt_cups;
static uint16_t wt_day = 0xFFFF;                 // tm_yday；0xFFFF = 还没对上时间
static int16_t  wt_state_key = -999;             // 状态行上一帧的文字档位（省重复排版）

// 长按清零的状态（见下面 water_press_cb 前的注释）
#define WT_HOLD_MS   700
#define WT_HOLD_SLOP 18
static uint32_t   wt_pr_at;
static lv_point_t wt_pr_pt;
static bool       wt_pr_ok, wt_held;
static uint32_t   wt_reset_at;   // 刚清零的时刻：提示行短暂改口
static uint16_t wt_cups_shown = 0xFFFF;          // 杯数上一帧的值（同上）
static uint8_t  wt_every_shown = 0xFF;
static uint8_t  wt_hint_shown = 0xFF;
static uint16_t wt_fill_shown = 0xFFFF;          // 水面上一帧对应的杯数
static lv_point_t wt_surf_pts[2];

// 杯内可填充区（绝对坐标）。满杯按 8 杯封顶，再多只加数字不加高度。
#define WT_CUP_X    216
#define WT_CUP_W    48
#define WT_CUP_TOP  104
#define WT_CUP_BOT  184
#define WT_FILL_MAX 8

static bool water_open(void) { return wt_open; }

static bool clock_shown(void) {
  return pan_clock && !lv_obj_has_flag(pan_clock, LV_OBJ_FLAG_HIDDEN);
}

static void water_save() {
  Preferences p;
  if (!p.begin("water", false)) return;
  p.putUShort("cups", wt_cups);
  p.putUShort("day", wt_day);
  p.putUChar("every", wt_every);
  p.end();
}

static void water_load() {
  Preferences p;
  if (!p.begin("water", true)) return;
  wt_cups = p.getUShort("cups", 0);
  wt_day  = p.getUShort("day", 0xFFFF);
  uint8_t e = p.getUChar("every", 0xFF);
  if (e == 0 || e == 30 || e == 45 || e == 60) wt_every = e;
  p.end();
}

// 时间还没同步（刚开机、没网）时不做换天和静音判断：宁可照分钟数提醒
static bool water_time(int *hour, uint16_t *yday) {
  const WxInfo *w = net_wx();
  if (!w || !w->time_ok) return false;
  time_t t = time(nullptr);
  if (t < 1700000000) return false;
  struct tm ti;
  localtime_r(&t, &ti);
  if (hour) *hour = ti.tm_hour;
  if (yday) *yday = (uint16_t)ti.tm_yday;
  return true;
}

static void water_day_check() {
  uint16_t d = 0;
  if (!water_time(nullptr, &d)) return;
  if (wt_day == 0xFFFF) { wt_day = d; water_save(); return; }
  if (d != wt_day) {
    wt_day = d;
    wt_cups = 0;
    water_save();
    wt_cups_shown = 0xFFFF;   // 逼下一帧重画杯数
  }
}

static void water_fill_apply(void) {
  // 杯内水面高度跟今日杯数走：0 = 空杯，8 杯封顶。矩形近似杯腔，够扫一眼认进度。
  if (!wt_fill) return;
  if (wt_fill_shown == wt_cups) return;
  wt_fill_shown = wt_cups;
  int n = (int)wt_cups;
  if (n > WT_FILL_MAX) n = WT_FILL_MAX;
  if (n <= 0) {
    show(wt_fill, false);
    if (wt_surf) show(wt_surf, false);
    return;
  }
  int max_h = WT_CUP_BOT - WT_CUP_TOP;
  int h = max_h * n / WT_FILL_MAX;
  if (h < 8) h = 8;
  int y = WT_CUP_BOT - h;
  lv_obj_set_pos(wt_fill, WT_CUP_X, y);
  lv_obj_set_size(wt_fill, WT_CUP_W, h);
  show(wt_fill, true);
  if (wt_surf) {
    wt_surf_pts[0] = (lv_point_t){0, 0};
    wt_surf_pts[1] = (lv_point_t){(lv_coord_t)(WT_CUP_W - 2), 0};
    lv_line_set_points(wt_surf, wt_surf_pts, 2);
    lv_obj_set_pos(wt_surf, WT_CUP_X + 1, y);
    show(wt_surf, true);
  }
}

static void water_paint() {
  char b[64];
  // 这函数每 200ms 跑一次（倒计时要走字），其余字段只在值变了才 set_text

  if (wt_cups_lb && wt_cups_shown != wt_cups) {
    wt_cups_shown = wt_cups;
    snprintf(b, sizeof(b), "%u", (unsigned)wt_cups);
    lv_label_set_text(wt_cups_lb, b);
    water_fill_apply();
  }
  if (wt_every_shown != wt_every) {
    wt_every_shown = wt_every;
    // 间隔改在桥接；这里只强迫状态行按新间隔重写。
    wt_state_key = -999;
  }
  // 状态行：间隔 + 下次提醒并一行。不再单独写 WATER / EVERY / CUPS TODAY。
  int16_t key;
  if (wt_open)                    key = -1;
  else if (wt_every == 0)         key = -2;
  else if (wt_due == 0)           key = -3;
  else {
    int32_t left = (int32_t)(wt_due - millis());
    key = left <= 0 ? 0 : (int16_t)((left + 59999) / 60000);
  }

  if (wt_state_lb && key != wt_state_key) {
    wt_state_key = key;
    if (key == -1)      lv_label_set_text(wt_state_lb, "TIME TO DRINK");
    else if (key == -2) lv_label_set_text(wt_state_lb, "reminders are off");
    else if (key == -3) {
      snprintf(b, sizeof(b), "every %u min \u00b7 start counting", (unsigned)wt_every);
      lv_label_set_text(wt_state_lb, b);
    } else if (key == 0) {
      snprintf(b, sizeof(b), "every %u min \u00b7 due now", (unsigned)wt_every);
      lv_label_set_text(wt_state_lb, b);
    } else {
      snprintf(b, sizeof(b), "every %u min \u00b7 next in %dm",
               (unsigned)wt_every, (int)key);
      lv_label_set_text(wt_state_lb, b);
    }
    lv_obj_set_style_text_color(wt_state_lb,
                                lv_color_hex(wt_open ? WATER_COL : C_DIM), 0);
  }
  if (wt_hint_lb) {
    // 3 = 刚清零（1.5 秒内），2 = 提醒到点了，1 = 常态，0 = 提醒关掉了
    uint8_t hk = (wt_reset_at && millis() - wt_reset_at < 1500) ? 3
                 : (wt_open ? 2 : (wt_every ? 1 : 0));
    if (hk != wt_hint_shown) {
      wt_hint_shown = hk;
      lv_label_set_text(wt_hint_lb, hk == 3 ? "count cleared - starting over"
                                   : hk == 2 ? "tap to log a cup"
                                   : hk == 1 ? "tap to log a cup  \u00b7  hold to reset"
                                             : "give yourself a nudge: 45 min");
    }
  }
}

static void water_show() {
  wt_open = true;
  wt_hide_at = millis() + WATER_SHOW_MS;
  // 时钟页是 top layer 的整屏覆盖：不先撤掉，滑到 WATER 也还是看到时钟
  if (pan_clock) show(pan_clock, false);
  water_paint();
  ui_go(UI_V_WATER);
}

// 长按 = 把今天的杯数清零（换天是自动的，但记错了只能靠这个救）。
// 实现和番茄钟一致：tileview 会抢走滚动，LVGL 的 LONG_PRESSED 永远发不出来，
// 所以按下记起点、PRESSING 里自己比时间 + 位移。原因见 design.md §34。
static void water_reset_do() {
  wt_cups = 0;
  water_save();
  wt_open = false;
  wt_reset_at = millis();
  wt_cups_shown = 0xFFFF;     // 强迫重画杯数
  wt_state_key = -999;        // 强迫重排状态行
  if (wt_every) wt_due = millis() + (uint32_t)wt_every * 60000UL;
  water_paint();
}

static void water_press_cb(lv_event_t *e) {
  (void)e;
  wt_pr_at = millis();
  wt_held = false;
  lv_indev_t *ind = lv_indev_get_act();
  wt_pr_ok = ind != NULL;
  if (ind) lv_indev_get_point(ind, &wt_pr_pt);
}

static void water_pressing_cb(lv_event_t *e) {
  (void)e;
  if (wt_held) return;
  if (millis() - wt_pr_at < WT_HOLD_MS) return;
  if (wt_pr_ok) {
    // 手指在滑页：这次按下不算长按（否则一边翻页一边清杯数，很莫名）
    lv_indev_t *ind = lv_indev_get_act();
    lv_point_t pt;
    if (ind) {
      lv_indev_get_point(ind, &pt);
      int dx = (int)pt.x - (int)wt_pr_pt.x;
      int dy = (int)pt.y - (int)wt_pr_pt.y;
      if (dx < 0) dx = -dx;
      if (dy < 0) dy = -dy;
      if (dx > WT_HOLD_SLOP || dy > WT_HOLD_SLOP) return;
    }
  }
  wt_held = true;
  water_reset_do();
}

static void water_ack_cb(lv_event_t *e) {
  (void)e;
  // 长按清零后 LVGL 还会补一个 CLICKED，别又记上一杯
  if (wt_reset_at && millis() - wt_reset_at < 500) return;
  if (wt_cups < 999) wt_cups++;
  water_save();
  wt_state_key = -999;                 // 强迫下一帧重排状态行
  wt_open = false;
  wt_due = millis() + (uint32_t)wt_every * 60000UL;
  water_paint();
}

void ui_water_set_every(uint8_t minutes) {
  // 只认桥接那几个合法值；非法帧直接丢掉，别把 NVS 写成怪数字。
  if (!(minutes == 0 || minutes == 30 || minutes == 45 || minutes == 60)) return;
  if (wt_every == minutes) return;
  wt_every = minutes;
  wt_due = 0;                     // 改了节奏就从新的一轮重新算
  wt_state_key = -999;
  water_save();
  water_paint();
}

static void water_tick() {
  uint32_t now = millis();

  if (wt_open) {
    if ((int32_t)(wt_hide_at - now) < 0) {
      wt_open = false;                     // 没人理：不留在这一页，十分钟后再来
      wt_due = now + WATER_RETRY_MS;
      wt_state_key = -999;
      water_paint();
    }
    return;
  }

  water_day_check();
  water_paint();                        // 倒计时数字要跟着走（内部有缓存，不真重排）

  if (!net_info()->paired) return;      // 配对页不该被提醒盖住
  if (wt_every == 0) return;
  if (clock_shown()) return;            // 电脑都不在了，人大概也不在

  int hour = 0;
  if (water_time(&hour, nullptr) &&
      (hour >= WATER_QUIET_FROM || hour < WATER_QUIET_TO)) return;

  if (wt_due == 0) { wt_due = now + (uint32_t)wt_every * 60000UL; return; }
  if ((int32_t)(now - wt_due) < 0) return;
  water_show();
}

static lv_obj_t *mk_wline(lv_obj_t *parent, lv_point_t *pts, uint16_t n,
                          int w, int h, int x, int y, uint32_t col) {
  lv_obj_t *l = lv_line_create(parent);
  lv_obj_set_size(l, w, h);
  lv_obj_set_pos(l, x, y);
  lv_obj_set_style_line_width(l, 2, 0);
  lv_obj_set_style_line_rounded(l, true, 0);
  lv_obj_set_style_line_color(l, lv_color_hex(col), 0);
  lv_line_set_points(l, pts, n);
  lv_obj_clear_flag(l, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_clear_flag(l, LV_OBJ_FLAG_SCROLLABLE);
  return l;
}

static lv_obj_t *build_water(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);
  mk_head(p, UI_V_WATER);
  // 不写 WATER / EVERY / CUPS TODAY：大数字就是杯数，间隔并进状态行。

  // 点整页 = 记一杯；按住 700ms 不动 = 清零。tileview 里的 CLICKED 只在没被
  // 当成滑页时发，符合预期；长按得自己算（原因见 water_reset_do 上面的注释）。
  lv_obj_add_event_cb(p, water_press_cb, LV_EVENT_PRESSED, NULL);
  lv_obj_add_event_cb(p, water_pressing_cb, LV_EVENT_PRESSING, NULL);
  lv_obj_add_event_cb(p, water_ack_cb, LV_EVENT_CLICKED, NULL);

  // 先铺水面（后建的轮廓压在上面）。高度在 water_fill_apply 里按杯数改。
  wt_fill = lv_obj_create(p);
  lv_obj_set_size(wt_fill, WT_CUP_W, 1);
  lv_obj_set_pos(wt_fill, WT_CUP_X, WT_CUP_BOT);
  lv_obj_set_style_radius(wt_fill, 2, 0);
  lv_obj_set_style_border_width(wt_fill, 0, 0);
  lv_obj_set_style_pad_all(wt_fill, 0, 0);
  lv_obj_set_style_bg_color(wt_fill, lv_color_hex(WATER_COL), 0);
  lv_obj_set_style_bg_opa(wt_fill, LV_OPA_50, 0);
  lv_obj_clear_flag(wt_fill, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_clear_flag(wt_fill, LV_OBJ_FLAG_CLICKABLE);
  show(wt_fill, false);

  wt_surf = lv_line_create(p);
  lv_obj_set_size(wt_surf, WT_CUP_W, 4);
  lv_obj_set_style_line_width(wt_surf, 2, 0);
  lv_obj_set_style_line_rounded(wt_surf, true, 0);
  lv_obj_set_style_line_color(wt_surf, lv_color_hex(WATER_COL), 0);
  lv_obj_clear_flag(wt_surf, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_clear_flag(wt_surf, LV_OBJ_FLAG_SCROLLABLE);
  show(wt_surf, false);

  // 玻璃杯轮廓：点坐标相对 line 对象左上角
  static lv_point_t g_out[5] = {{0, 0}, {72, 0}, {62, 92}, {10, 92}, {0, 0}};
  mk_wline(p, g_out, 5, 74, 94, 203, 96, WATER_COL);

  wt_cups_lb = mk_label(p, &lv_font_montserrat_48, C_TEXT, "0", 0, 210);
  lv_obj_set_width(wt_cups_lb, 480);
  lv_obj_set_style_text_align(wt_cups_lb, LV_TEXT_ALIGN_CENTER, 0);

  wt_state_lb = mk_label(p, font_mix_20(), C_DIM, "", 0, 280);
  lv_obj_set_width(wt_state_lb, 480);
  lv_obj_set_style_text_align(wt_state_lb, LV_TEXT_ALIGN_CENTER, 0);

  // 提示抬到 16 + 正文色：整页可点，这一行是唯一 affordance，糊掉就没人知道怎么记。
  wt_hint_lb = mk_label(p, font_mix_16(), C_TEXT, "", 0, 340);
  lv_obj_set_width(wt_hint_lb, 480);
  lv_obj_set_style_text_align(wt_hint_lb, LV_TEXT_ALIGN_CENTER, 0);

  mk_dots(p, UI_V_WATER);
  water_fill_apply();
  return p;
}

// ---------------------------------------------------------------------------
// 页 · STOCKS（原番茄钟列）
// ---------------------------------------------------------------------------
// 行情只画不拉：电脑推 st.sk。
// 自选：一行 flex——名左伸展，价/% 同 mix_24 紧贴跟在右侧（避免 montserrat/CJK 基线错位）。
#define SK_IX_H     82
#define SK_ROW_H    58
#define SK_LIST_Y   90
#define SK_LIST_H   (430 - SK_LIST_Y)   // 底到 dots 上方
#define SK_UP       0xEF4444
#define SK_DN       0x22C55E
#define SK_NUM_GAP  8                   // 价与 % 间距

static lv_obj_t *sk_ix_name[2], *sk_ix_price[2], *sk_ix_pct[2];
static lv_obj_t *sk_stale_lb, *sk_empty, *sk_list;
static lv_obj_t *sk_row[BUDDY_MAX_STOCKS];
static lv_obj_t *sk_r_name[BUDDY_MAX_STOCKS], *sk_r_code[BUDDY_MAX_STOCKS];
static lv_obj_t *sk_r_price[BUDDY_MAX_STOCKS], *sk_r_pct[BUDDY_MAX_STOCKS];

static void sk_row_evt(lv_event_t *e);  // 定义在覆盖层一段；建行时就要挂

static uint32_t sk_pct_col(float pct) {
  if (isnan(pct)) return C_DIM;
  if (pct > 0.0005f) return SK_UP;
  if (pct < -0.0005f) return SK_DN;
  return C_DIM;
}

static void sk_fmt_price(char *b, size_t n, float p) {
  // 缺数用 ASCII "-"：价走 Montserrat，没有汉字/破折号字形
  // A 股指数/股价惯例两位小数；以前 >=1000 用 %.0f 把 3628.50 抹成 3629
  if (isnan(p)) { snprintf(b, n, "-"); return; }
  snprintf(b, n, "%.2f", (double)p);
}

static void sk_fmt_pct(char *b, size_t n, float pct) {
  if (isnan(pct)) { snprintf(b, n, "-"); return; }
  snprintf(b, n, "%+.2f%%", (double)pct);
}

static void stocks_paint(const Buddy *m) {
  if (!sk_list) return;
  if (!m || !m->sk_on) {
    for (int i = 0; i < 2; i++) {
      lv_label_set_text(sk_ix_name[i], i == 0 ? "上证指数" : "深证成指");
      lv_label_set_text(sk_ix_price[i], "-");   // Montserrat 无破折号
      lv_label_set_text(sk_ix_pct[i], "-");
      lv_obj_set_style_text_color(sk_ix_price[i], lv_color_hex(C_DIM), 0);
      lv_obj_set_style_text_color(sk_ix_pct[i], lv_color_hex(C_DIM), 0);
    }
    show(sk_stale_lb, false);
    show(sk_empty, true);
    for (int i = 0; i < BUDDY_MAX_STOCKS; i++) show(sk_row[i], false);
    return;
  }
  show(sk_empty, false);
  show(sk_stale_lb, m->sk_stale);
  const int col_w = HEAD_W / 2;
  for (int i = 0; i < 2; i++) {
    const StockRow *r = &m->sk_ix[i];
    int x = HEAD_X + i * col_w;
    lv_label_set_text(sk_ix_name[i], r->name[0] ? r->name : (r->code[0] ? r->code : "—"));
    char pb[24], cb[24];
    sk_fmt_price(pb, sizeof(pb), r->price);
    sk_fmt_pct(cb, sizeof(cb), r->pct);
    lv_label_set_text(sk_ix_price[i], pb);
    lv_label_set_text(sk_ix_pct[i], cb);
    uint32_t col = sk_pct_col(r->pct);
    lv_obj_set_style_text_color(sk_ix_price[i], lv_color_hex(col), 0);
    lv_obj_set_style_text_color(sk_ix_pct[i], lv_color_hex(col), 0);
    // % 紧贴金额：按价文字实际宽度定位，别再甩到半列右缘
    lv_point_t sz;
    lv_txt_get_size(&sz, pb, &lv_font_montserrat_24, 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
    lv_obj_set_x(sk_ix_pct[i], x + sz.x + 8);
  }
  uint8_t n = m->sk_wn;
  if (n > BUDDY_MAX_STOCKS) n = BUDDY_MAX_STOCKS;
  for (uint8_t i = 0; i < BUDDY_MAX_STOCKS; i++) {
    if (i >= n) { show(sk_row[i], false); continue; }
    const StockRow *r = &m->sk_w[i];
    show(sk_row[i], true);
    show(sk_r_code[i], false);   // 单行只留名；码占宽、干扰扫涨跌
    lv_label_set_text(sk_r_name[i], r->name[0] ? r->name : r->code);
    char pb[24], cb[24];
    sk_fmt_price(pb, sizeof(pb), r->price);
    sk_fmt_pct(cb, sizeof(cb), r->pct);
    lv_label_set_text(sk_r_price[i], pb);
    lv_label_set_text(sk_r_pct[i], cb);
    uint32_t col = sk_pct_col(r->pct);
    lv_obj_set_style_text_color(sk_r_price[i], lv_color_hex(col), 0);
    lv_obj_set_style_text_color(sk_r_pct[i], lv_color_hex(col), 0);
  }
  if (n == 0) show(sk_empty, true);
}

static lv_obj_t *build_stocks(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);
  mk_head(p, UI_V_STOCKS);

  // 指数两列：名在上；下行「价 %」左起紧贴（% 跟价走，不右甩）
  const int col_w = HEAD_W / 2;
  for (int i = 0; i < 2; i++) {
    int x = HEAD_X + i * col_w;
    // 指数名用正文白：灰字在深底上扫一眼不够，价/% 自己有涨跌色
    sk_ix_name[i] = mk_label(p, font_mix_16(), C_TEXT, "—", x, CONTENT_Y);
    lv_obj_set_width(sk_ix_name[i], col_w - 8);
    lv_label_set_long_mode(sk_ix_name[i], LV_LABEL_LONG_DOT);

    sk_ix_price[i] = mk_label(p, &lv_font_montserrat_24, C_TEXT, "-", x, CONTENT_Y + 28);
    lv_obj_set_width(sk_ix_price[i], col_w - 8);
    lv_label_set_long_mode(sk_ix_price[i], LV_LABEL_LONG_CLIP);

    sk_ix_pct[i] = mk_label(p, font_mix_24(), C_DIM, "-", x + 90, CONTENT_Y + 28);
    lv_obj_set_width(sk_ix_pct[i], 110);
  }

  sk_stale_lb = mk_label(p, font_mix_14(), C_ACC, "延时", HEAD_R - 52, CONTENT_Y);
  show(sk_stale_lb, false);

  lv_obj_t *hr = lv_obj_create(p);
  lv_obj_set_size(hr, HEAD_W, 1);
  lv_obj_set_pos(hr, HEAD_X, SK_IX_H);
  lv_obj_set_style_radius(hr, 0, 0);
  lv_obj_set_style_border_width(hr, 0, 0);
  lv_obj_set_style_pad_all(hr, 0, 0);
  lv_obj_set_style_bg_color(hr, lv_color_hex(0x1A1A1A), 0);
  lv_obj_set_style_bg_opa(hr, LV_OPA_COVER, 0);
  lv_obj_clear_flag(hr, LV_OBJ_FLAG_SCROLLABLE);

  sk_list = lv_obj_create(p);
  lv_obj_set_size(sk_list, HEAD_W, SK_LIST_H);
  lv_obj_set_pos(sk_list, HEAD_X, SK_LIST_Y);
  lv_obj_set_style_bg_opa(sk_list, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(sk_list, 0, 0);
  lv_obj_set_style_pad_all(sk_list, 0, 0);
  lv_obj_set_style_pad_row(sk_list, 0, 0);
  lv_obj_set_flex_flow(sk_list, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_scroll_dir(sk_list, LV_DIR_VER);
  lv_obj_set_scrollbar_mode(sk_list, LV_SCROLLBAR_MODE_OFF);
  // 竖滑自选时别被 tileview 当成横滑翻页抢走
  lv_obj_add_flag(sk_list, LV_OBJ_FLAG_SCROLLABLE);

  for (int i = 0; i < BUDDY_MAX_STOCKS; i++) {
    sk_row[i] = lv_obj_create(sk_list);
    lv_obj_set_size(sk_row[i], HEAD_W, SK_ROW_H);
    lv_obj_set_style_bg_opa(sk_row[i], LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(sk_row[i], 0, 0);
    lv_obj_set_style_pad_all(sk_row[i], 0, 0);
    lv_obj_set_style_pad_column(sk_row[i], SK_NUM_GAP, 0);
    lv_obj_clear_flag(sk_row[i], LV_OBJ_FLAG_SCROLLABLE);
    // 同行垂直居中：名 / 价 / % 基线不再各算各的
    lv_obj_set_flex_flow(sk_row[i], LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(sk_row[i], LV_FLEX_ALIGN_START,
                          LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

    sk_r_name[i] = mk_label(sk_row[i], font_mix_24(), C_TEXT, "", 0, 0);
    lv_obj_set_flex_grow(sk_r_name[i], 1);
    lv_obj_set_width(sk_r_name[i], 10);   // grow 会拉满剩余宽；初值只是占位
    lv_label_set_long_mode(sk_r_name[i], LV_LABEL_LONG_DOT);

    sk_r_code[i] = mk_label(sk_row[i], font_mix_14(), C_MUTED, "", 0, 0);
    show(sk_r_code[i], false);            // 不进 flex 可视流

    // 价也用 mix_24：和名/% 同一套度量，数字仍走 Montserrat 主字模
    sk_r_price[i] = mk_label(sk_row[i], font_mix_24(), C_TEXT, "", 0, 0);
    lv_obj_set_width(sk_r_price[i], LV_SIZE_CONTENT);
    lv_label_set_long_mode(sk_r_price[i], LV_LABEL_LONG_CLIP);

    sk_r_pct[i] = mk_label(sk_row[i], font_mix_24(), C_DIM, "", 0, 0);
    lv_obj_set_width(sk_r_pct[i], LV_SIZE_CONTENT);

    show(sk_row[i], false);
  }

  sk_empty = mk_label(p, font_mix_18(), C_DIM, "waiting for quotes…", HEAD_X, 220);
  lv_obj_set_width(sk_empty, HEAD_W);
  lv_obj_set_style_text_align(sk_empty, LV_TEXT_ALIGN_CENTER, 0);

  for (int i = 0; i < BUDDY_MAX_STOCKS; i++) {
    lv_obj_add_flag(sk_row[i], LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(sk_row[i], sk_row_evt, LV_EVENT_CLICKED, (void *)(intptr_t)i);
  }

  mk_dots(p, UI_V_STOCKS);
  return p;
}

// ---------------------------------------------------------------------------
// 自选分时 / 日K 覆盖层（点开再拉 skd，对齐任务详情 want）
// ---------------------------------------------------------------------------
static lv_obj_t *skd_name_lb, *skd_price_lb, *skd_pct_lb;
static lv_obj_t *skd_tab_m, *skd_tab_k, *skd_chart, *skd_msg;
static char skd_code_open[BUDDY_SCODE_LEN];
static char skd_mode_open = 'm';
static uint16_t skd_seq_seen = 0;
static uint16_t skd_draw_pn = 0;
static SkdPoint skd_draw_pts[BUDDY_SKD_PTS];
static uint8_t skd_draw_bn = 0;
static SkdBar skd_draw_bars[BUDDY_SKD_BARS];
static char skd_draw_mode = 'm';
static float skd_draw_prev = NAN;   // 昨收；分时 0 轴

static void skd_tab_paint() {
  if (!skd_tab_m || !skd_tab_k) return;
  bool m = (skd_mode_open != 'k');
  lv_obj_set_style_text_color(skd_tab_m, lv_color_hex(m ? C_TEXT : C_MUTED), 0);
  lv_obj_set_style_text_color(skd_tab_k, lv_color_hex(m ? C_MUTED : C_TEXT), 0);
  lv_obj_set_style_border_side(skd_tab_m, m ? LV_BORDER_SIDE_BOTTOM : LV_BORDER_SIDE_NONE, 0);
  lv_obj_set_style_border_side(skd_tab_k, m ? LV_BORDER_SIDE_NONE : LV_BORDER_SIDE_BOTTOM, 0);
}

static void skd_set_msg(const char *s) {
  if (!skd_msg) return;
  lv_label_set_text(skd_msg, s && s[0] ? s : "");
  show(skd_msg, s && s[0]);
}

static void skd_header(const char *name, float price, float pct) {
  if (skd_name_lb) lv_label_set_text(skd_name_lb, (name && name[0]) ? name : "—");
  char pb[24], cb[24];
  sk_fmt_price(pb, sizeof(pb), price);
  sk_fmt_pct(cb, sizeof(cb), pct);
  if (skd_price_lb) lv_label_set_text(skd_price_lb, pb);
  if (skd_pct_lb) {
    lv_label_set_text(skd_pct_lb, cb);
    lv_obj_set_style_text_color(skd_pct_lb, lv_color_hex(sk_pct_col(pct)), 0);
  }
}

static void skd_close() {
  skd_open = false;
  skd_code_open[0] = 0;
  if (pan_skd) show(pan_skd, false);
}

static void skd_request(char mode) {
  skd_mode_open = (mode == 'k') ? 'k' : 'm';
  skd_tab_paint();
  skd_set_msg("…");
  skd_draw_pn = 0;
  skd_draw_bn = 0;
  skd_draw_prev = NAN;
  if (skd_chart) lv_obj_invalidate(skd_chart);
  want_stock(skd_code_open, skd_mode_open);
}

static void skd_open_row(int idx) {
  if (!g_m || idx < 0 || idx >= g_m->sk_wn) return;
  const StockRow *r = &g_m->sk_w[idx];
  if (!r->code[0]) return;
  // 详情互斥：两层都在 layer_top，别叠着
  if (dt_open) {
    dt_open = false;
    if (pan_detail) show(pan_detail, false);
  }
  snprintf(skd_code_open, sizeof(skd_code_open), "%s", r->code);
  skd_open = true;
  skd_seq_seen = 0;
  skd_header(r->name[0] ? r->name : r->code, r->price, r->pct);
  if (pan_skd) {
    lv_obj_move_foreground(pan_skd);
    show(pan_skd, true);
  }
  skd_request('m');
}

static void sk_row_evt(lv_event_t *e) {
  if (lv_event_get_code(e) != LV_EVENT_CLICKED) return;
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  skd_open_row(i);
}

static void skd_close_cb(lv_event_t *e) {
  if (lv_event_get_code(e) != LV_EVENT_CLICKED) return;
  // 点到子控件（Tab/图）别关；只有点到面板自己才关
  if (lv_event_get_target(e) != lv_event_get_current_target(e)) return;
  skd_close();
}

static void skd_tab_evt(lv_event_t *e) {
  if (lv_event_get_code(e) != LV_EVENT_CLICKED) return;
  char mode = (char)(uintptr_t)lv_event_get_user_data(e);
  if (!skd_open || !skd_code_open[0]) return;
  if (mode == skd_mode_open) return;
  skd_request(mode);
}

// 同花顺惯用：分时以昨收为数据零值、左右对称；现价线白色（别用绿，A 股绿=跌）。
// 日K 仍红涨绿跌蜡烛；两边都画价格刻度 + 时间/日期轴。
static void skd_dash_h(lv_draw_ctx_t *ctx, int x1, int x2, int y, uint32_t col) {
  lv_draw_line_dsc_t ld;
  lv_draw_line_dsc_init(&ld);
  ld.color = lv_color_hex(col);
  ld.width = 1;
  ld.opa = LV_OPA_60;
  for (int x = x1; x < x2; x += 8) {
    lv_point_t p1 = { (lv_coord_t)x, (lv_coord_t)y };
    lv_point_t p2 = { (lv_coord_t)((x + 4 < x2) ? x + 4 : x2), (lv_coord_t)y };
    lv_draw_line(ctx, &ld, &p1, &p2);
  }
}

// col：价签用亮色（C_ACC），时间轴仍灰，黑底上灰价签太费眼
static void skd_label(lv_draw_ctx_t *ctx, int x, int y, const char *s, bool right,
                      uint32_t col) {
  if (!s || !s[0]) return;
  lv_draw_label_dsc_t dsc;
  lv_draw_label_dsc_init(&dsc);
  dsc.color = lv_color_hex(col);
  dsc.font = &lv_font_montserrat_12;
  dsc.align = right ? LV_TEXT_ALIGN_RIGHT : LV_TEXT_ALIGN_LEFT;
  lv_point_t sz;
  lv_txt_get_size(&sz, s, dsc.font, 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
  lv_area_t ta;
  if (right) {
    ta.x1 = (lv_coord_t)(x - sz.x);
    ta.x2 = (lv_coord_t)x;
  } else {
    ta.x1 = (lv_coord_t)x;
    ta.x2 = (lv_coord_t)(x + sz.x);
  }
  ta.y1 = (lv_coord_t)(y - sz.y / 2);
  ta.y2 = (lv_coord_t)(ta.y1 + sz.y);
  lv_draw_label(ctx, &dsc, &ta, s, NULL);
}

static void skd_fmt_px(char *b, size_t n, float v) {
  if (v >= 1000.f || v <= -1000.f) snprintf(b, n, "%.0f", (double)v);
  else if (v >= 100.f || v <= -100.f) snprintf(b, n, "%.1f", (double)v);
  else snprintf(b, n, "%.2f", (double)v);
}

static void skd_fmt_hhmm(char *b, size_t n, int t) {
  if (t < 0) t = 0;
  snprintf(b, n, "%02d:%02d", t / 100, t % 100);
}

static void skd_fmt_md(char *b, size_t n, uint32_t ymd) {
  if (ymd < 10000101u) { b[0] = 0; return; }
  unsigned m = (ymd / 100) % 100, d = ymd % 100;
  snprintf(b, n, "%u-%02u", m, d);
}

static int skd_y_of(int py2, int ph, float price, float lo, float span) {
  return py2 - (int)((price - lo) / span * (ph - 1));
}

static void skd_chart_draw(lv_event_t *e) {
  if (lv_event_get_code(e) != LV_EVENT_DRAW_MAIN) return;
  lv_obj_t *obj = lv_event_get_target(e);
  lv_draw_ctx_t *ctx = lv_event_get_draw_ctx(e);
  if (!obj || !ctx) return;
  lv_area_t a;
  lv_obj_get_coords(obj, &a);
  int W = a.x2 - a.x1 + 1;
  int H = a.y2 - a.y1 + 1;
  if (W < 40 || H < 40) return;

  const int pad_l = 50, pad_r = 10, pad_t = 10, pad_b = 22;
  int px1 = a.x1 + pad_l, px2 = a.x2 - pad_r;
  int py1 = a.y1 + pad_t, py2 = a.y2 - pad_b;
  int pw = px2 - px1, ph = py2 - py1;
  if (pw < 20 || ph < 20) return;
  (void)py1;

  if (skd_draw_mode != 'k' && skd_draw_pn >= 2) {
    float lo = skd_draw_pts[0].p, hi = skd_draw_pts[0].p;
    for (uint16_t i = 1; i < skd_draw_pn; i++) {
      if (skd_draw_pts[i].p < lo) lo = skd_draw_pts[i].p;
      if (skd_draw_pts[i].p > hi) hi = skd_draw_pts[i].p;
    }
    float prev = skd_draw_prev;
    if (!(prev > 0.f)) prev = skd_draw_pts[0].p;  // 无昨收时用首点顶上
    if (!(prev > 0.f)) prev = (lo + hi) * 0.5f;
    // 以昨收为中心对称扩展（同花顺：数据零值向两边）
    float amp = hi - prev;
    if (prev - lo > amp) amp = prev - lo;
    if (amp < 0.01f) amp = 0.01f;
    amp *= 1.08f;
    lo = prev - amp;
    hi = prev + amp;
    float span = hi - lo;

    // 分时配色（同花顺习惯）：0 轴白；轴上金额红、轴下绿；时间白
    skd_dash_h(ctx, px1, px2, skd_y_of(py2, ph, hi, lo, span), 0x374151);
    skd_dash_h(ctx, px1, px2, skd_y_of(py2, ph, lo, lo, span), 0x374151);
    {
      // 0 轴加粗一点：虚线密度更高 + 不透明白，远看也找得到
      int y0 = skd_y_of(py2, ph, prev, lo, span);
      lv_draw_line_dsc_t zd;
      lv_draw_line_dsc_init(&zd);
      zd.color = lv_color_hex(C_TEXT);
      zd.width = 2;
      zd.opa = LV_OPA_COVER;
      for (int x = px1; x < px2; x += 10) {
        lv_point_t a0 = { (lv_coord_t)x, (lv_coord_t)y0 };
        lv_point_t a1 = { (lv_coord_t)((x + 6 < px2) ? x + 6 : px2), (lv_coord_t)y0 };
        lv_draw_line(ctx, &zd, &a0, &a1);
      }
    }

    char lb[16];
    skd_fmt_px(lb, sizeof(lb), hi);
    skd_label(ctx, px1 - 4, skd_y_of(py2, ph, hi, lo, span), lb, true, SK_UP);
    skd_fmt_px(lb, sizeof(lb), prev);
    skd_label(ctx, px1 - 4, skd_y_of(py2, ph, prev, lo, span), lb, true, C_TEXT);
    skd_fmt_px(lb, sizeof(lb), lo);
    skd_label(ctx, px1 - 4, skd_y_of(py2, ph, lo, lo, span), lb, true, SK_DN);

    skd_fmt_hhmm(lb, sizeof(lb), 930);
    skd_label(ctx, px1, py2 + 10, lb, false, C_TEXT);
    skd_fmt_hhmm(lb, sizeof(lb), 1130);
    skd_label(ctx, px1 + pw / 2, py2 + 10, lb, true, C_TEXT);
    skd_fmt_hhmm(lb, sizeof(lb), 1500);
    skd_label(ctx, px2, py2 + 10, lb, true, C_TEXT);

    // 现价线固定白：避免绿线被当成「跌了」
    lv_draw_line_dsc_t ld;
    lv_draw_line_dsc_init(&ld);
    ld.color = lv_color_hex(C_TEXT);
    ld.width = 2;
    ld.round_end = 1;
    ld.round_start = 1;
    for (uint16_t i = 1; i < skd_draw_pn; i++) {
      lv_point_t p1, p2;
      p1.x = (lv_coord_t)(px1 + (int32_t)(i - 1) * (pw - 1) / (skd_draw_pn - 1));
      p2.x = (lv_coord_t)(px1 + (int32_t)i * (pw - 1) / (skd_draw_pn - 1));
      p1.y = (lv_coord_t)skd_y_of(py2, ph, skd_draw_pts[i - 1].p, lo, span);
      p2.y = (lv_coord_t)skd_y_of(py2, ph, skd_draw_pts[i].p, lo, span);
      lv_draw_line(ctx, &ld, &p1, &p2);
    }
    return;
  }

  if (skd_draw_mode == 'k' && skd_draw_bn >= 1) {
    float lo = skd_draw_bars[0].l, hi = skd_draw_bars[0].h;
    for (uint8_t i = 1; i < skd_draw_bn; i++) {
      if (skd_draw_bars[i].l < lo) lo = skd_draw_bars[i].l;
      if (skd_draw_bars[i].h > hi) hi = skd_draw_bars[i].h;
    }
    float span = hi - lo;
    if (span < 0.01f) span = 0.01f;
    float pad = span * 0.08f;
    lo -= pad; hi += pad; span = hi - lo;
    float mid = (lo + hi) * 0.5f;

    skd_dash_h(ctx, px1, px2, skd_y_of(py2, ph, hi, lo, span), 0x374151);
    skd_dash_h(ctx, px1, px2, skd_y_of(py2, ph, mid, lo, span), 0x374151);
    skd_dash_h(ctx, px1, px2, skd_y_of(py2, ph, lo, lo, span), 0x374151);

    char lb[16];
    skd_fmt_px(lb, sizeof(lb), hi);
    skd_label(ctx, px1 - 4, skd_y_of(py2, ph, hi, lo, span), lb, true, C_TEXT);
    skd_fmt_px(lb, sizeof(lb), mid);
    skd_label(ctx, px1 - 4, skd_y_of(py2, ph, mid, lo, span), lb, true, C_TEXT);
    skd_fmt_px(lb, sizeof(lb), lo);
    skd_label(ctx, px1 - 4, skd_y_of(py2, ph, lo, lo, span), lb, true, C_TEXT);

    int n = skd_draw_bn;
    int slot = pw / n;
    if (slot < 3) slot = 3;
    int body_w = slot > 6 ? slot - 3 : 1;
    for (uint8_t i = 0; i < skd_draw_bn; i++) {
      const SkdBar *b = &skd_draw_bars[i];
      int cx = px1 + i * slot + slot / 2;
      int y_h = skd_y_of(py2, ph, b->h, lo, span);
      int y_l = skd_y_of(py2, ph, b->l, lo, span);
      int y_o = skd_y_of(py2, ph, b->o, lo, span);
      int y_c = skd_y_of(py2, ph, b->c, lo, span);
      uint32_t col = (b->c >= b->o) ? SK_UP : SK_DN;
      lv_draw_line_dsc_t ld;
      lv_draw_line_dsc_init(&ld);
      ld.color = lv_color_hex(col);
      ld.width = 1;
      lv_point_t w1 = { (lv_coord_t)cx, (lv_coord_t)y_h };
      lv_point_t w2 = { (lv_coord_t)cx, (lv_coord_t)y_l };
      lv_draw_line(ctx, &ld, &w1, &w2);
      lv_draw_rect_dsc_t rd;
      lv_draw_rect_dsc_init(&rd);
      rd.bg_color = lv_color_hex(col);
      rd.bg_opa = LV_OPA_COVER;
      rd.border_width = 0;
      int top = y_o < y_c ? y_o : y_c;
      int bot = y_o > y_c ? y_o : y_c;
      if (bot - top < 1) bot = top + 1;
      lv_area_t body = {
        (lv_coord_t)(cx - body_w / 2), (lv_coord_t)top,
        (lv_coord_t)(cx + body_w / 2), (lv_coord_t)bot
      };
      lv_draw_rect(ctx, &rd, &body);
    }

    skd_fmt_md(lb, sizeof(lb), skd_draw_bars[0].t);
    if (lb[0]) skd_label(ctx, px1, py2 + 10, lb, false, C_TEXT);
    skd_fmt_md(lb, sizeof(lb), skd_draw_bars[n / 2].t);
    if (lb[0]) skd_label(ctx, px1 + pw / 2, py2 + 10, lb, true, C_TEXT);
    skd_fmt_md(lb, sizeof(lb), skd_draw_bars[n - 1].t);
    if (lb[0]) skd_label(ctx, px2, py2 + 10, lb, true, C_TEXT);
  }
}

static void skd_apply(const Buddy *m) {
  if (!skd_open || !m) return;
  // 头：列表同代码刷新时也跟一下价
  for (uint8_t i = 0; i < m->sk_wn; i++) {
    if (!strcmp(m->sk_w[i].code, skd_code_open)) {
      skd_header(m->sk_w[i].name, m->sk_w[i].price, m->sk_w[i].pct);
      break;
    }
  }
  if (!m->skd_on || m->skd_seq == skd_seq_seen) return;
  // 防串股：迟到的别的代码帧丢掉
  if (strcmp(m->skd_code, skd_code_open) != 0) return;
  skd_seq_seen = m->skd_seq;
  if (m->skd_name[0])
    skd_header(m->skd_name, m->skd_price, m->skd_pct);
  else
    skd_header(skd_code_open, m->skd_price, m->skd_pct);
  skd_draw_mode = m->skd_mode ? m->skd_mode : skd_mode_open;
  skd_mode_open = skd_draw_mode;
  skd_tab_paint();
  skd_draw_prev = m->skd_prev;
  skd_draw_pn = m->skd_pn;
  if (skd_draw_pn > BUDDY_SKD_PTS) skd_draw_pn = BUDDY_SKD_PTS;
  memcpy(skd_draw_pts, m->skd_pts, sizeof(SkdPoint) * skd_draw_pn);
  skd_draw_bn = m->skd_bn;
  if (skd_draw_bn > BUDDY_SKD_BARS) skd_draw_bn = BUDDY_SKD_BARS;
  memcpy(skd_draw_bars, m->skd_bars, sizeof(SkdBar) * skd_draw_bn);
  if (m->skd_err[0]) skd_set_msg(m->skd_err);
  else if (skd_draw_mode == 'k' ? skd_draw_bn == 0 : skd_draw_pn < 2)
    skd_set_msg("no data");
  else
    skd_set_msg("");
  if (skd_chart) lv_obj_invalidate(skd_chart);
}

static lv_obj_t *build_skd() {
  lv_obj_t *p = lv_obj_create(lv_layer_top());
  lv_obj_set_size(p, 480, 480);
  lv_obj_set_style_bg_color(p, lv_color_hex(C_BG), 0);
  lv_obj_set_style_bg_opa(p, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_pad_all(p, 0, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(p, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(p, skd_close_cb, LV_EVENT_CLICKED, NULL);
  show(p, false);

  // 单行头：名弹性，价/% 贴右 —— 图区尽量大
  skd_name_lb = mk_label(p, font_mix_18(), C_TEXT, "", 34, 18);
  lv_obj_set_width(skd_name_lb, 220);
  lv_label_set_long_mode(skd_name_lb, LV_LABEL_LONG_DOT);
  skd_price_lb = mk_label(p, &lv_font_montserrat_18, C_TEXT, "-", 260, 18);
  lv_obj_set_width(skd_price_lb, 100);
  lv_obj_set_style_text_align(skd_price_lb, LV_TEXT_ALIGN_RIGHT, 0);
  skd_pct_lb = mk_label(p, font_mix_18(), C_TEXT, "-", 368, 18);
  lv_obj_set_width(skd_pct_lb, 78);
  lv_obj_set_style_text_align(skd_pct_lb, LV_TEXT_ALIGN_RIGHT, 0);

  skd_tab_m = mk_label(p, font_mix_18(), C_TEXT, "分时", 34, 52);
  skd_tab_k = mk_label(p, font_mix_18(), C_MUTED, "日K", 140, 52);
  lv_obj_add_flag(skd_tab_m, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_flag(skd_tab_k, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_ext_click_area(skd_tab_m, 12);
  lv_obj_set_ext_click_area(skd_tab_k, 12);
  lv_obj_set_style_border_color(skd_tab_m, lv_color_hex(C_TEXT), 0);
  lv_obj_set_style_border_color(skd_tab_k, lv_color_hex(C_TEXT), 0);
  lv_obj_set_style_border_width(skd_tab_m, 2, 0);
  lv_obj_set_style_border_width(skd_tab_k, 2, 0);
  lv_obj_set_style_pad_bottom(skd_tab_m, 4, 0);
  lv_obj_set_style_pad_bottom(skd_tab_k, 4, 0);
  lv_obj_add_event_cb(skd_tab_m, skd_tab_evt, LV_EVENT_CLICKED, (void *)(uintptr_t)'m');
  lv_obj_add_event_cb(skd_tab_k, skd_tab_evt, LV_EVENT_CLICKED, (void *)(uintptr_t)'k');
  skd_tab_paint();

  skd_chart = lv_obj_create(p);
  lv_obj_set_size(skd_chart, 412, 360);
  lv_obj_set_pos(skd_chart, 34, 88);
  lv_obj_set_style_bg_color(skd_chart, lv_color_hex(C_CARD), 0);
  lv_obj_set_style_bg_opa(skd_chart, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(skd_chart, 12, 0);
  lv_obj_set_style_border_width(skd_chart, 0, 0);
  lv_obj_set_style_pad_all(skd_chart, 0, 0);
  lv_obj_clear_flag(skd_chart, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(skd_chart, LV_OBJ_FLAG_EVENT_BUBBLE); // 点图空白也能关
  lv_obj_add_event_cb(skd_chart, skd_chart_draw, LV_EVENT_DRAW_MAIN, NULL);

  skd_msg = mk_label(p, font_mix_18(), C_DIM, "", 0, 250);
  lv_obj_set_width(skd_msg, 480);
  lv_obj_set_style_text_align(skd_msg, LV_TEXT_ALIGN_CENTER, 0);
  show(skd_msg, false);
  return p;
}

// ---------------------------------------------------------------------------
// 页 0 · QUOTA（默认落地页）
// ---------------------------------------------------------------------------
// 版面参考 AgentMeter：一家一张卡、没有边框，左边身份图标，右上大号百分比，
// 底下一条粗进度条。所有坐标与 virtual_screen.html 的 drawQuota 一一对应，
// 网页预览和真机像素级同构，改一边就要改另一边。
//
// 以前这里顶上还有一条"LAST 10 MIN"走势线：配额 60 秒才采一次，十分钟就
// 2 个点，画出来是一根横在空白里的直线，既不说明趋势也不好看，整页最显眼的
// 却是那条线。删掉，把高度还给卡片，每张卡的信息密度上来了。
#define Q_ROWS   3
#define Q_ROW_Y  34         // 去顶栏后上移；与 virtual_screen 对齐
#define Q_ROW_H  106        // 卡高 98 + 间距 8
#define Q_CARD_H 98
#define Q_CHIP   40
#define Q_BAR_Y  74         // 进度条在卡内的 y

static lv_obj_t *q_empty;
static lv_obj_t *q_repair;

static void q_repair_cb(lv_event_t *e) {
  (void)e;
  ui_go(UI_V_PAIR);
}
static lv_obj_t *q_card[Q_ROWS];
static lv_obj_t *q_chip[Q_ROWS], *q_chip_lb[Q_ROWS], *q_chip_img[Q_ROWS];
static lv_obj_t *q_name[Q_ROWS], *q_pct[Q_ROWS], *q_sub[Q_ROWS], *q_cur[Q_ROWS];
static lv_obj_t *q_bar[Q_ROWS];

static uint32_t quota_col(int pct) {
  if (pct < 0)  return C_MUTED;
  if (pct < 60) return C_OK;
  if (pct < 85) return C_ACC;
  return 0xEF4444;
}

// ---- 身份图标 -------------------------------------------------------------
// AgentMeter 那套图标是 SF Symbols 字体画的（hexagon+circle / asterisk /
// sparkle / cube.transparent），字库搬不过来，这里用 lv_line 复刻同样的三个
// 图元：立方体线框、六芒星、四角星。坐标都在 40×40 的 chip 内、圆心 (20,20)，
// 半径 9..11，正好是 AgentMeter 那 0.48/0.50/0.52 × 40 的比例。
// 网页端 qMark() 用同样的坐标画，两边必须一字不差。
enum { MK_CUBE, MK_STAR, MK_SPARK, MK_COUNT };

static const lv_point_t P_HEX[]     = { {29,15},{20,10},{11,15},{11,25},{20,30},{29,25},{29,15} };
static const lv_point_t P_HEX_A[]   = { {20,10},{20,20},{11,25} };
static const lv_point_t P_HEX_B[]   = { {20,20},{29,25} };
static const lv_point_t P_STAR_A[]  = { {10,20},{30,20} };
static const lv_point_t P_STAR_B[]  = { {25,11},{15,29} };
static const lv_point_t P_STAR_C[]  = { {15,11},{25,29} };
static const lv_point_t P_SPARK[]   = { {20,9},{22,18},{31,20},{22,22},{20,31},
                                         {18,22},{9,20},{18,18},{20,9} };

static lv_obj_t *q_mark[Q_ROWS][MK_COUNT][3];   // 每种图标最多 3 段折线

static lv_obj_t *mk_mark(lv_obj_t *parent, const lv_point_t *pts, uint16_t n) {
  lv_obj_t *l = lv_line_create(parent);
  lv_obj_set_size(l, Q_CHIP, Q_CHIP);
  lv_obj_set_pos(l, 0, 0);
  lv_obj_set_style_line_width(l, 2, 0);
  lv_obj_set_style_line_rounded(l, true, 0);
  lv_obj_set_style_line_color(l, lv_color_hex(C_TEXT), 0);
  lv_line_set_points(l, pts, n);
  lv_obj_clear_flag(l, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_clear_flag(l, LV_OBJ_FLAG_SCROLLABLE);
  show(l, false);
  return l;
}

static int mark_of(const char *name) {
  if (eqi(name, "CURSOR"))    return MK_CUBE;
  if (eqi(name, "WORKBUDDY")) return MK_STAR;
  if (eqi(name, "DEEPSEEK") || eqi(name, "DSH")) return MK_SPARK;
  return -1;               // 不认识的 provider 退回名字首字母
}

static lv_obj_t *build_quota(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);

  mk_head(p, UI_V_QUOTA);
  // 自己用：卡上的名字和百分比已经够了，不必再标 QUOTA / USED。

  q_empty = mk_label(p, font_mix_18(), C_DIM,
                     "waiting for the bridge...", HEAD_X, 200);
  lv_obj_set_width(q_empty, HEAD_W);
  lv_obj_set_style_text_align(q_empty, LV_TEXT_ALIGN_CENTER, 0);
  show(q_empty, false);

  // 配额页空态的第二行：告诉用户"能自己救回来"。配对成功但令牌被拒时，
  // 屏幕上就只剩"一直等帧"，没有这句提示就只能拔电重来。
  // 顶栏胶囊已删：空态这行本身可点，回配对页自救。
  q_repair = mk_label(p, font_mix_12(), C_DIM,
                      "tap here to pair again", HEAD_X, 240);
  lv_obj_set_width(q_repair, HEAD_W);
  lv_obj_set_style_text_align(q_repair, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_add_flag(q_repair, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(q_repair, q_repair_cb, LV_EVENT_CLICKED, NULL);
  show(q_repair, false);

  for (int i = 0; i < Q_ROWS; i++) {
    int y = Q_ROW_Y + i * Q_ROW_H;

    q_card[i] = lv_obj_create(p);
    lv_obj_set_size(q_card[i], HEAD_W, Q_CARD_H);
    lv_obj_set_pos(q_card[i], HEAD_X, y);
    lv_obj_set_style_bg_color(q_card[i], lv_color_hex(0x0E0E0E), 0);
    lv_obj_set_style_bg_opa(q_card[i], LV_OPA_COVER, 0);
    lv_obj_set_style_radius(q_card[i], 18, 0);
    lv_obj_set_style_border_width(q_card[i], 0, 0);
    lv_obj_set_style_pad_all(q_card[i], 0, 0);
    lv_obj_clear_flag(q_card[i], LV_OBJ_FLAG_SCROLLABLE);
    show(q_card[i], false);

    // 身份块：14% 身份色圆底 + 品牌图元（AgentMeter 同款：圆底 0.14 不透明度）
    q_chip[i] = lv_obj_create(q_card[i]);
    lv_obj_set_size(q_chip[i], Q_CHIP, Q_CHIP);
    lv_obj_set_pos(q_chip[i], 16, 14);
    lv_obj_set_style_radius(q_chip[i], LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_border_width(q_chip[i], 0, 0);
    lv_obj_set_style_pad_all(q_chip[i], 0, 0);
    lv_obj_set_style_bg_color(q_chip[i], lv_color_hex(0x94A3B8), 0);
    lv_obj_set_style_bg_opa(q_chip[i], LV_OPA_20, 0);
    lv_obj_clear_flag(q_chip[i], LV_OBJ_FLAG_SCROLLABLE);

    // 图元先全建，apply 时按 provider 只显示一个（换 provider 不用重建控件）
    q_mark[i][MK_CUBE][0]  = mk_mark(q_chip[i], P_HEX, 7);
    q_mark[i][MK_CUBE][1]  = mk_mark(q_chip[i], P_HEX_A, 3);
    q_mark[i][MK_CUBE][2]  = mk_mark(q_chip[i], P_HEX_B, 2);
    q_mark[i][MK_STAR][0]  = mk_mark(q_chip[i], P_STAR_A, 2);
    q_mark[i][MK_STAR][1]  = mk_mark(q_chip[i], P_STAR_B, 2);
    q_mark[i][MK_STAR][2]  = mk_mark(q_chip[i], P_STAR_C, 2);
    q_mark[i][MK_SPARK][0] = mk_mark(q_chip[i], P_SPARK, 9);

    q_chip_lb[i] = lv_label_create(q_chip[i]);
    lv_obj_set_style_text_font(q_chip_lb[i], &lv_font_montserrat_16, 0);
    lv_label_set_text(q_chip_lb[i], "");
    lv_obj_center(q_chip_lb[i]);
    show(q_chip_lb[i], false);

    // 真图标（本机 Cursor/WorkBuddy/DSH 安装目录抠出来的）优先于线稿图元
    q_chip_img[i] = lv_img_create(q_chip[i]);
    lv_obj_center(q_chip_img[i]);
    show(q_chip_img[i], false);

    // 名字标签留着但不显示：三家都有品牌图标，再写 CURSOR/WORKBUDDY 是重复。
    // 未知 provider 靠圆片字母认，也不靠这行字。
    q_name[i] = mk_label(q_card[i], font_mix_18(), 0xEDEDED, "", 70, 12);
    show(q_name[i], false);

    q_pct[i] = lv_label_create(q_card[i]);
    lv_obj_set_style_text_font(q_pct[i], &lv_font_montserrat_30, 0);
    lv_obj_set_style_text_color(q_pct[i], lv_color_hex(C_TEXT), 0);
    lv_label_set_text(q_pct[i], "");
    lv_obj_set_width(q_pct[i], 130);
    lv_obj_set_style_text_align(q_pct[i], LV_TEXT_ALIGN_RIGHT, 0);
    lv_obj_set_pos(q_pct[i], HEAD_W - 130 - 16, 8);

    // 余额前面的符号（¥ 之类）单独一个 18 号标签贴在数字左边：Montserrat
    // 没有 U+00A5，30 号字画出来是个空心方块；中文回退字模只有 18 号，
    // 硬塞进 30 号里会一小一大，所以拆开画（版式上也更像正经的价格排版）。
    q_cur[i] = mk_label(q_card[i], font_mix_18(), 0xB6BBC2, "", 0, 0);

    // 去掉名字后这行就是主文：字号 18、颜色跟正文走，别再用 C_DIM（那是次要说明色）。
    // 宽 220，右边留给百分比，别和 57% 抢。
    q_sub[i] = mk_label(q_card[i], font_mix_18(), C_TEXT, "", 70, 22);
    lv_obj_set_width(q_sub[i], 220);
    lv_label_set_long_mode(q_sub[i], LV_LABEL_LONG_DOT);

    // 进度条：8px 粗、两端圆头，占满卡宽减内边距
    q_bar[i] = lv_bar_create(q_card[i]);
    lv_obj_set_size(q_bar[i], HEAD_W - 32, 8);
    lv_obj_set_pos(q_bar[i], 16, Q_BAR_Y);
    lv_bar_set_range(q_bar[i], 0, 100);
    lv_bar_set_value(q_bar[i], 0, LV_ANIM_OFF);
    lv_obj_set_style_bg_color(q_bar[i], lv_color_hex(0x1C1C1E), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(q_bar[i], LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_radius(q_bar[i], 4, LV_PART_MAIN);
    lv_obj_set_style_radius(q_bar[i], 4, LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(q_bar[i], lv_color_hex(C_OK), LV_PART_INDICATOR);
    show(q_bar[i], false);
  }

  mk_dots(p, UI_V_QUOTA);
  return p;
}

// 走势线：配额 60 秒采一次，十分钟只有两个点，画出来就是一根横在空白里的
// 直线——信息量约等于零，却是整页最显眼的东西。已删（模型里的 hist 环保留，
// 桥接还在采，将来真想画迷你图时数据还在）。
// fs 里通常已经带了 fv 的数字（"$1.00 used · resets in 4d"），
// 重复一遍就变成两句一样的话，所以先看包含关系。
static const char *sub_line(const Quota *q, char *buf, size_t n) {
  // 右上角已经是大号 "57%"。副标题再把 value 拼一遍就是同一句话读两遍。
  // value 若是 "101.4k / 300k" 这种百分比说不出的事，仍然接在说明前面。
  char pcts[8] = "";
  if (q->pct >= 0) snprintf(pcts, sizeof(pcts), "%d%%", (int)q->pct);
  const char *val = (pcts[0] && !strcmp(q->value, pcts)) ? "" : q->value;
  bool has = val[0] && strstr(q->sub, val) != nullptr;
  if (q->pct < 0 || !val[0]) {
    snprintf(buf, n, "%s", q->sub[0] ? q->sub : val);
  } else if (has || !q->sub[0]) {
    snprintf(buf, n, "%s", q->sub[0] ? q->sub : val);
  } else {
    snprintf(buf, n, "%s  ·  %s", val, q->sub);
  }
  return buf;
}

static void apply_quota(const Buddy *m) {
  static int8_t last_pct[Q_ROWS] = { -2, -2, -2 };

  int n = m->qn < Q_ROWS ? m->qn : Q_ROWS;
  show(q_empty, n == 0);
  show(q_repair, n == 0);

  for (int i = 0; i < Q_ROWS; i++) {
    bool on = i < n;
    show(q_card[i], on);
    show(q_chip[i], on);
    show(q_name[i], false);   // 图标已够认家，标题永远关
    show(q_pct[i], on);
    show(q_sub[i], on);
    if (!on) { last_pct[i] = -2; show(q_bar[i], false); continue; }

    const Quota *q = &m->q[i];
    uint32_t idc = ident_col(q->name);

    lv_obj_set_style_bg_color(q_chip[i], lv_color_hex(idc), 0);
    lv_obj_set_style_text_color(q_chip_lb[i], lv_color_hex(idc), 0);

    const lv_img_dsc_t *ic =
        eqi(q->name, "CURSOR")    ? &icon_cursor :
        eqi(q->name, "WORKBUDDY") ? &icon_workbuddy :
        (eqi(q->name, "DEEPSEEK") || eqi(q->name, "DSH")) ? &icon_dsh : nullptr;
    if (ic) {
      // 有真实品牌图：圆片底透明，线稿/字母都关掉
      lv_obj_set_style_bg_opa(q_chip[i], LV_OPA_TRANSP, 0);
      lv_img_set_src(q_chip_img[i], ic);
      show(q_chip_img[i], true);
      show(q_chip_lb[i], false);
      for (int k = 0; k < MK_COUNT; k++)
        for (int s = 0; s < 3; s++)
          if (q_mark[i][k][s]) show(q_mark[i][k][s], false);
    } else {
      lv_obj_set_style_bg_opa(q_chip[i], LV_OPA_20, 0);
      show(q_chip_img[i], false);
      int mk = mark_of(q->name);
      for (int k = 0; k < MK_COUNT; k++)
        for (int s = 0; s < 3; s++)
          if (q_mark[i][k][s]) {
            lv_obj_set_style_line_color(q_mark[i][k][s], lv_color_hex(idc), 0);
            show(q_mark[i][k][s], k == mk);
          }
      show(q_chip_lb[i], mk < 0);
      char ini[2] = { q->name[0] ? q->name[0] : '?', 0 };
      lv_label_set_text(q_chip_lb[i], mk < 0 ? ini : "");
    }

    if (q->pct < 0) {
      // 余额型：没有分母，进度条不画，右侧的数字自己居中占住整张卡的高度。
      // 前导符号（"¥"、"$"、"RMB " 之类）剥到 q_cur 里用小字画，见建卡处注释。
      const char *v = q->value;
      const char *p = v;
      while (*p && !((*p >= '0' && *p <= '9') || *p == '-' || *p == '+')) p++;
      char pre[10];
      size_t pn = (size_t)(p - v);
      if (pn >= sizeof(pre)) pn = sizeof(pre) - 1;
      memcpy(pre, v, pn);
      pre[pn] = 0;
      // 余额数字用 32：这是卡上唯一的大数字，24 偏瘦，看不清还剩多少钱
      lv_obj_set_style_text_font(q_pct[i], &lv_font_montserrat_32, 0);
      lv_obj_set_style_text_color(q_pct[i], lv_color_hex(C_TEXT), 0);
      lv_label_set_text(q_pct[i], *p ? p : v);
      lv_obj_set_width(q_pct[i], LV_SIZE_CONTENT);   // 宽度跟着数字走，符号才贴得住
      lv_obj_align(q_pct[i], LV_ALIGN_RIGHT_MID, -16, 0);
      lv_label_set_text(q_cur[i], pre);
      show(q_cur[i], pre[0] != 0);
      if (pre[0]) {
        // 18 号符号 vs 32 号数字：往下压 6px 让两者视觉上落在同一条基线上
        lv_obj_align_to(q_cur[i], q_pct[i], LV_ALIGN_OUT_LEFT_MID, -2, 6);
      }
      // 余额没有分母，进度不能填——填了就是在编一个百分比。
      // 只留和另外两张卡一样的暗轨，空着才不像这张卡没画完。
      show(q_bar[i], true);
      lv_bar_set_value(q_bar[i], 0, LV_ANIM_OFF);
      lv_obj_set_style_bg_opa(q_bar[i], LV_OPA_TRANSP, LV_PART_INDICATOR);
      last_pct[i] = -1;
    } else {
      show(q_cur[i], false);
      lv_obj_set_style_text_font(q_pct[i], &lv_font_montserrat_30, 0);
      lv_obj_set_style_text_color(q_pct[i], lv_color_hex(C_TEXT), 0);
      lv_obj_set_width(q_pct[i], 130);
      lv_obj_set_style_text_align(q_pct[i], LV_TEXT_ALIGN_RIGHT, 0);
      lv_obj_set_pos(q_pct[i], HEAD_W - 130 - 16, 8);
      char b[8];
      snprintf(b, sizeof(b), "%d%%", (int)q->pct);
      lv_label_set_text(q_pct[i], b);
      show(q_bar[i], true);
      lv_obj_set_style_bg_opa(q_bar[i], LV_OPA_COVER, LV_PART_INDICATOR);

      // 配额 60 秒才变一次；值没变就别碰进度条，否则动画每 400ms 重启一次
      if (last_pct[i] != q->pct) {
        lv_bar_set_value(q_bar[i], (int)q->pct, LV_ANIM_ON);
        lv_obj_set_style_bg_color(q_bar[i], lv_color_hex(quota_col(q->pct)),
                                  LV_PART_INDICATOR);
        last_pct[i] = q->pct;
      }
    }

    char sub[96];
    lv_label_set_text(q_sub[i], sub_line(q, sub, sizeof(sub)));
  }
}

// ---------------------------------------------------------------------------
// 页 1 · TASKS
// ---------------------------------------------------------------------------
static lv_obj_t *arc;
static lv_obj_t *lb_proj, *lb_state, *lb_action, *lb_detail;
static lv_obj_t *lb_model, *lb_step, *lb_time;
static int g_last_agg = -1;

static lv_obj_t *list;
static lv_obj_t *grp[BUDDY_MAX_SESSIONS];        // 旧分组标题控件保留但不显示（"CURSOR · 3" 多余）
static lv_obj_t *row[BUDDY_MAX_SESSIONS];
static lv_obj_t *row_badge[BUDDY_MAX_SESSIONS];  // 左侧品牌图标（真 logo）；未知家才退回字母
static lv_obj_t *row_badge_lb[BUDDY_MAX_SESSIONS];
static lv_obj_t *row_badge_img[BUDDY_MAX_SESSIONS];
static lv_obj_t *row_name[BUDDY_MAX_SESSIONS];
static lv_obj_t *row_state[BUDDY_MAX_SESSIONS];
static lv_obj_t *row_detail[BUDDY_MAX_SESSIONS];

// 每家的颜色 / 字母 / 真图标。图标来自本机安装目录（见 tools/gen_brand_icons.py），
// 未知家才退回彩色字母方块。
static int agent_rank(const char *ag) {
  if (ag && !strcmp(ag, "ds")) return 0;
  if (ag && !strcmp(ag, "cu")) return 1;
  if (ag && !strcmp(ag, "wb")) return 2;
  return 3;
}
static const char *agent_title(const char *ag) {
  if (ag && !strcmp(ag, "ds")) return "DSH";
  if (ag && !strcmp(ag, "cu")) return "CURSOR";
  if (ag && !strcmp(ag, "wb")) return "WORKBUDDY";
  return "OTHER";
}
static const char *agent_initial(const char *ag) {
  if (ag && !strcmp(ag, "ds")) return "D";
  if (ag && !strcmp(ag, "cu")) return "C";
  if (ag && !strcmp(ag, "wb")) return "W";
  return "?";
}
static uint32_t agent_hex(const char *ag) {
  if (ag && !strcmp(ag, "ds")) return 0x4D6BFE;   // DSH / DeepSeek 蓝
  if (ag && !strcmp(ag, "cu")) return 0x8B5CF6;   // Cursor 紫
  if (ag && !strcmp(ag, "wb")) return 0x14B8A6;   // WorkBuddy 青
  return 0x6B7280;                                // 认不出来的：中性灰
}
static const lv_img_dsc_t *agent_icon(const char *ag) {
  if (ag && !strcmp(ag, "cu")) return &icon_cursor;
  if (ag && !strcmp(ag, "wb")) return &icon_workbuddy;
  if (ag && !strcmp(ag, "ds")) return &icon_dsh;
  return nullptr;
}

// 圆环的“在跑”动画：固定一段 100° 的弧，然后转整个圆环。
// 以前的写法是每帧重设起止角度 (v, v+100)，v 又只跑到 360 —— 末尾那 100°
// 会被 LVGL 夹到 360 上，弧长被压扁；更要命的是 ui_tick 每秒的 slow 刷新
// 都会重新 ui_apply → ring_for 重启动画，于是每秒跳回起点的 0°，
// 看上去就是“卡在一个位置来回抖”。改成旋转属性后 360→0 是同一个位置，
// 循环处看不出接缝，相位也不会被刷新打断（ring_for 里还加了同状态短路）。
static void anim_cb(void *var, int32_t v) {
  lv_arc_set_rotation((lv_obj_t *)var, (uint16_t)v);
}

static void ring_for(uint8_t st) {
  static int last = -1;
  if (st == last) return;      // 同一个状态重复调用：别把转着的动画拨回 0°
  last = st;

  uint32_t col = state_hex(st);
  lv_obj_set_style_arc_color(arc, lv_color_hex(col), LV_PART_INDICATOR);
  lv_anim_del(arc, anim_cb);
  lv_arc_set_rotation(arc, 0);
  lv_arc_set_angles(arc, 0, 100);       // 跟着转的是这一段弧

  lv_anim_t a;
  switch (st) {
    case BS_THINK:
      lv_anim_init(&a); lv_anim_set_var(&a, arc);
      lv_anim_set_exec_cb(&a, anim_cb); lv_anim_set_values(&a, 0, 360);
      lv_anim_set_time(&a, 1100);
      lv_anim_set_path_cb(&a, lv_anim_path_linear);   // 缓动会让转速忽快忽慢
      lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
      lv_anim_start(&a);
      break;
    case BS_WORK:
      lv_anim_init(&a); lv_anim_set_var(&a, arc);
      lv_anim_set_exec_cb(&a, anim_cb); lv_anim_set_values(&a, 0, 360);
      lv_anim_set_time(&a, 2600);
      lv_anim_set_path_cb(&a, lv_anim_path_linear);
      lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
      lv_anim_start(&a);
      break;
    case BS_WAIT:
      lv_arc_set_angles(arc, 0, 270);   break;
    case BS_DONE:
    case BS_ERR:
    case BS_IDLE:
      lv_arc_set_angles(arc, 0, 360);   break;
    case BS_STALE:
      lv_arc_set_angles(arc, 0, 40);    break;  // 短弧：还在名册里，只是一阵没声响
    default:
      lv_arc_set_angles(arc, 0, 0);     break;
  }
}

static lv_obj_t *build_sessions(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);

  mk_head(p, UI_V_TASKS);

  // 单会话版式下整页都可以点：大圆环里没什么可点的，就让整块空白都当按钮
  lv_obj_add_event_cb(p, single_tap_cb, LV_EVENT_CLICKED, NULL);

  // 分区标题用动态内容：单会话是 agent 名字，多会话是"几个在跑"。
  // 原来这里是一枚浮在中间的状态词，换成顶栏胶囊之后就不需要了。
  lb_proj = mk_label(p, font_mix_12(), C_MUTED, "TASKS", HEAD_X, CONTENT_Y);
  lv_obj_set_width(lb_proj, 250);
  lv_label_set_long_mode(lb_proj, LV_LABEL_LONG_DOT);
  // 右上角不再写 "1 NEEDS YOU"：每一行自己的状态词已经是 NEEDS YOU，
  // 再加一行计数是重复的。

  arc = lv_arc_create(p);
  lv_obj_set_size(arc, 296, 296);
  lv_obj_align(arc, LV_ALIGN_TOP_MID, 0, 34);
  lv_arc_set_rotation(arc, 0);
  lv_arc_set_bg_angles(arc, 0, 360);
  lv_arc_set_angles(arc, 0, 360);
  lv_obj_remove_style(arc, NULL, LV_PART_KNOB);
  lv_obj_clear_flag(arc, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_style_arc_width(arc, 14, LV_PART_MAIN);
  lv_obj_set_style_arc_width(arc, 14, LV_PART_INDICATOR);
  lv_obj_set_style_arc_rounded(arc, true, LV_PART_INDICATOR);
  lv_obj_set_style_arc_color(arc, lv_color_hex(C_TRACK), LV_PART_MAIN);

  lb_state = lv_label_create(arc);
  // 开机默认就是空态文案：在第一帧到达前也不要写 OFFLINE（掉线看顶栏胶囊）。
  lv_obj_set_style_text_font(lb_state, font_mix_20(), 0);
  lv_obj_set_style_text_color(lb_state, lv_color_hex(state_hex(BS_IDLE)), 0);
  lv_label_set_text(lb_state, "nothing running");
  lv_obj_align(lb_state, LV_ALIGN_CENTER, 0, -14);

  lb_action = lv_label_create(arc);
  lv_obj_set_style_text_font(lb_action, &lv_font_montserrat_16, 0);
  lv_obj_set_style_text_color(lb_action, lv_color_hex(C_DIM), 0);
  lv_label_set_text(lb_action, "");
  lv_obj_align(lb_action, LV_ALIGN_CENTER, 0, 22);

  lb_detail = mk_label(p, font_mix_12(), C_DIM, "", 40, 396);
  lv_obj_set_width(lb_detail, 400);
  lv_obj_set_style_text_align(lb_detail, LV_TEXT_ALIGN_CENTER, 0);
  lv_label_set_long_mode(lb_detail, LV_LABEL_LONG_DOT);

  lb_model = mk_label(p, font_mix_14(), C_DIM, "", 34, 426);
  lb_step  = mk_label(p, font_mix_14(), C_DIM, "", 210, 426);
  lb_time  = mk_label(p, font_mix_14(), C_DIM, "", 400, 426);

  list = lv_obj_create(p);
  // 列表区 340：行高 60 + 行距 6，标题 24 之后五条 + 两组间隔仍落在圆点上方。
  // 任务顶多 4～5 条，别为了省空把字挤小。
  lv_obj_set_size(list, 412, 340);
  lv_obj_set_pos(list, 34, 34);
  lv_obj_set_style_bg_opa(list, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(list, 0, 0);
  lv_obj_set_style_pad_all(list, 0, 0);
  lv_obj_clear_flag(list, LV_OBJ_FLAG_SCROLLABLE);
  show(list, false);

  for (int i = 0; i < BUDDY_MAX_SESSIONS; i++) {
    grp[i] = mk_label(list, font_mix_12(), C_MUTED, "", 0, 0);
    lv_label_set_text(grp[i], "");
    show(grp[i], false);
  }

  for (int i = 0; i < BUDDY_MAX_SESSIONS; i++) {
    row[i] = lv_obj_create(list);
    // 行高 60：标题用 24（专门加的字模），副标题 18，自己看这块屏看清优先。
    lv_obj_set_size(row[i], 412, 60);
    lv_obj_set_style_bg_color(row[i], lv_color_hex(C_CARD), 0);
    lv_obj_set_style_bg_opa(row[i], LV_OPA_COVER, 0);
    lv_obj_set_style_radius(row[i], 14, 0);
    lv_obj_set_style_border_width(row[i], 0, 0);
    lv_obj_set_style_pad_all(row[i], 0, 0);
    lv_obj_clear_flag(row[i], LV_OBJ_FLAG_SCROLLABLE);

    // 左侧品牌图标。等你确认的那一行另加琥珀左边（apply_list）。
    // 行高 60：图标 32 居中 → y=14；标题+副标题两行块也按同一中线排。
    row_badge[i] = lv_obj_create(row[i]);
    lv_obj_set_size(row_badge[i], 32, 32);
    lv_obj_set_pos(row_badge[i], 10, 14);
    lv_obj_set_style_radius(row_badge[i], 8, 0);
    lv_obj_set_style_border_width(row_badge[i], 0, 0);
    lv_obj_set_style_pad_all(row_badge[i], 0, 0);
    lv_obj_set_style_bg_opa(row_badge[i], LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(row_badge[i], lv_color_hex(0x6B7280), 0);
    lv_obj_clear_flag(row_badge[i], LV_OBJ_FLAG_SCROLLABLE);
    row_badge_lb[i] = lv_label_create(row_badge[i]);
    lv_obj_set_style_text_font(row_badge_lb[i], font_mix_16(), 0);
    lv_obj_set_style_text_color(row_badge_lb[i], lv_color_hex(0xFFFFFF), 0);
    lv_label_set_text(row_badge_lb[i], "?");
    lv_obj_center(row_badge_lb[i]);
    row_badge_img[i] = lv_img_create(row_badge[i]);
    lv_obj_center(row_badge_img[i]);
    show(row_badge_img[i], false);

    // 标题 y=5 / 副标题 y=34：两行块中线 ≈30，和图标 (y=14,h=32) 中线重合。
    // 右侧状态跟标题同一行，别 RIGHT_MID —— 否则 Working 掉到副标题旁边。
    row_name[i] = mk_label(row[i], font_mix_24(), C_TEXT, "", 52, 5);
    lv_obj_set_width(row_name[i], 220);
    lv_label_set_long_mode(row_name[i], LV_LABEL_LONG_DOT);
    row_state[i] = lv_label_create(row[i]);
    lv_obj_set_style_text_font(row_state[i], font_mix_16(), 0);
    lv_label_set_text(row_state[i], "");
    lv_obj_align(row_state[i], LV_ALIGN_TOP_RIGHT, -12, 10);

    // 副标题 18：命令/路径是扫一眼要读的第二信息。
    row_detail[i] = mk_label(row[i], font_mix_18(), C_DIM, "", 52, 34);
    lv_obj_set_width(row_detail[i], 340);
    lv_label_set_long_mode(row_detail[i], LV_LABEL_LONG_DOT);
    lv_obj_add_event_cb(row[i], row_tap_cb, LV_EVENT_CLICKED, (void *)(intptr_t)i);
    show(row[i], false);
  }

  mk_dots(p, UI_V_TASKS);
  return p;
}

// ---------------------------------------------------------------------------
// 页 · DEVICES
// ---------------------------------------------------------------------------
enum { DV_WIFI, DV_IP, DV_RSSI, DV_BATT, DV_CLIENT, DV_PUSH, DV_COUNT };
static lv_obj_t *dv_val[DV_COUNT];
static const char *DV_KEY[DV_COUNT] = {
  "WiFi", "Address", "Signal", "Battery", "Computer", "Last frame"
};

static lv_obj_t *build_devices(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);

  mk_head(p, UI_V_DEVICES);
  // 不写 DEVICE 标题：跟 Settings 一样，页本身就是设备信息

  for (int i = 0; i < DV_COUNT; i++) {
    // 字号加大后行距也跟着松一点，避免 20 号字贴边
    int y = 24 + i * 62;
    lv_obj_t *r = lv_obj_create(p);
    lv_obj_set_size(r, 412, 52);
    lv_obj_set_pos(r, 34, y);
    lv_obj_set_style_bg_color(r, lv_color_hex(C_CARD), 0);
    lv_obj_set_style_bg_opa(r, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(r, 12, 0);
    lv_obj_set_style_border_width(r, 0, 0);
    lv_obj_set_style_pad_all(r, 0, 0);
    lv_obj_clear_flag(r, LV_OBJ_FLAG_SCROLLABLE);

    mk_label(r, font_mix_20(), C_DIM, DV_KEY[i], 16, 14);
    dv_val[i] = mk_label(r, font_mix_20(), C_TEXT, "-", 150, 14);
    lv_obj_set_width(dv_val[i], 246);
    lv_obj_set_style_text_align(dv_val[i], LV_TEXT_ALIGN_RIGHT, 0);
  }

  mk_dots(p, UI_V_DEVICES);
  return p;
}

// ---------------------------------------------------------------------------
// 页 2 · SETTINGS
// ---------------------------------------------------------------------------
static lv_obj_t *st_pct;

static void bright_evt(lv_event_t *e) {
  lv_obj_t *s = lv_event_get_target(e);
  int v = (int)lv_slider_get_value(s);
  g_bright = v;
  if (g_bright_cb) g_bright_cb(v);
  char b[8];
  snprintf(b, sizeof(b), "%d", v * 100 / 255);
  lv_label_set_text(st_pct, b);
}

static void reboot_evt(lv_event_t *e) {
  (void)e;
  delay(80);
  ESP.restart();
}

static void wifi_setup_evt(lv_event_t *e);  // Settings / 配对页 / 无网页共用

static void forget_evt(lv_event_t *e) {
  (void)e;
  // 本来就没存 WiFi：重启无意义，直接进配网
  if (!net_has_wifi()) {
    wifi_setup_evt(e);
    return;
  }
  extern void buddy_forget_wifi();
  buddy_forget_wifi();   // 清 NVS + 重启 → 冷启 SoftAP（失败 STA 后当场开热点会崩）
}

// ---------------------------------------------------------------------------
// 设置页底部的 OTA 行
//
// 用户点这一行 → 设备去电脑拉 firmware.bin（见 net.cpp 的 ota_run）。
// 右边那句话是唯一的状态显示，所以文案要短：tap to install / updating 42% /
// up to date / no computer。
// ---------------------------------------------------------------------------
static lv_obj_t *st_ota_row, *st_ota_sub;
static char      st_ota_txt[40];
static uint32_t  st_ota_note_at;

static void st_ota_set(const char *t) {
  if (!st_ota_sub || !strcmp(st_ota_txt, t)) return;
  snprintf(st_ota_txt, sizeof(st_ota_txt), "%s", t);
  lv_label_set_text(st_ota_sub, st_ota_txt);
}

void ui_ota_progress(int pct) {
  char b[24];
  snprintf(b, sizeof(b), "updating %d%%", pct < 0 ? 0 : pct);
  st_ota_set(b);
  // 下载期间 loop 卡在 ota_run() 里，只有这里能刷新屏幕
  lv_timer_handler();
}

void ui_ota_note(const char *msg) {
  st_ota_note_at = millis();
  st_ota_set(msg);
  lv_timer_handler();
}

static void ota_evt(lv_event_t *e) {
  (void)e;
  if (net_ota_busy()) return;
  const Buddy *m = g_m;
  if (!m || !m->ota_url[0]) {
    st_ota_note_at = millis();
    st_ota_set("no computer");
    return;
  }
  net_ota_begin(m->ota_url, m->ota_ver);
  st_ota_set("starting...");
}

// 每 400ms 一次：不忙的时候才知道该显示哪一句。
static void settings_tick() {
  if (!st_ota_sub || net_ota_busy()) return;
  // 刚失败/刚点过的那句话先留 4 秒，别被 "tap to install" 立刻盖掉
  if (st_ota_note_at && millis() - st_ota_note_at < 4000) return;
  const Buddy *m = g_m;
  bool have = m && m->last_rx;
  uint32_t age = have ? (millis() - m->last_rx) : 0xFFFFFFFFUL;

  // 刚上电那十几秒一帧都还没收到：说 "no computer" 是冤枉电脑（它可能就在那儿），
  // 说 "up to date" 是瞎猜。给一句中性的。OTA 刷完重启一定会看到这一档，
  // 那时候用户正盯着这一行，别让他以为升级把连接弄坏了。
  if (!have && millis() < 20000) { st_ota_set("waiting for pc"); return; }
  // 反过来，超过 15 秒没有新帧就别再念旧结论了 —— 电脑关了/换网了就是没电脑。
  if (!have || age > 15000) { st_ota_set("no computer"); return; }
  if (!m->ota_url[0]) { st_ota_set("waiting for pc"); return; }
  if (m->ota_ver[0] && !strcmp(m->ota_ver, net_ota_installed())) {
    st_ota_set("up to date");
    return;
  }
  st_ota_set("tap to install");
}

static lv_obj_t *build_settings(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);

  mk_head(p, UI_V_SETTINGS);
  // 不写 SETTINGS 标题：顶栏身份已经够了；喝水间隔改在桥接，这里只留设备能力。
  // 字号再抬、块距再松：灰字/密排在这块屏上等于没写。

  mk_label(p, &lv_font_montserrat_26, C_TEXT, "Brightness", 42, 16);
  st_pct = mk_label(p, &lv_font_montserrat_26, C_TEXT, "70", 380, 16);

  lv_obj_t *s = lv_slider_create(p);
  lv_obj_set_size(s, 396, 14);
  lv_obj_set_pos(s, 42, 56);
  lv_slider_set_range(s, 40, 255);
  lv_slider_set_value(s, g_bright, LV_ANIM_OFF);
  lv_obj_set_style_bg_color(s, lv_color_hex(C_TRACK), LV_PART_MAIN);
  lv_obj_set_style_bg_opa(s, LV_OPA_COVER, LV_PART_MAIN);
  lv_obj_set_style_bg_color(s, lv_color_hex(C_TEXT), LV_PART_INDICATOR);
  lv_obj_set_style_bg_color(s, lv_color_hex(C_TEXT), LV_PART_KNOB);
  lv_obj_set_style_pad_all(s, 3, LV_PART_KNOB);
  lv_obj_add_event_cb(s, bright_evt, LV_EVENT_VALUE_CHANGED, nullptr);

  // WiFi setup 是自救主入口（已配对 / USB 推帧跳过配对页时也能进）。
  // Forget 会重启，只留给"坏密码卡死 STA"那种要清库的情况。
  lv_obj_t *btn_ws = mk_btn(p, 42, 92, 396, 52, "WiFi setup", wifi_setup_evt, nullptr);
  lv_obj_t *btn_ws_lb = lv_obj_get_child(btn_ws, 0);
  if (btn_ws_lb) {
    lv_obj_set_style_text_font(btn_ws_lb, &lv_font_montserrat_24, 0);
    lv_obj_set_style_text_color(btn_ws_lb, lv_color_hex(C_TEXT), 0);
  }

  // ghost 只保留描边警示；字必须白，否则远看像空按钮
  lv_obj_t *btn_fw = mk_btn(p, 42, 156, 190, 52, "Forget WiFi", forget_evt, nullptr, true);
  lv_obj_t *btn_rb = mk_btn(p, 248, 156, 190, 52, "Reboot", reboot_evt, nullptr, true);
  lv_obj_t *btn_fw_lb = lv_obj_get_child(btn_fw, 0);
  lv_obj_t *btn_rb_lb = lv_obj_get_child(btn_rb, 0);
  if (btn_fw_lb) {
    lv_obj_set_style_text_font(btn_fw_lb, &lv_font_montserrat_22, 0);
    lv_obj_set_style_text_color(btn_fw_lb, lv_color_hex(C_TEXT), 0);
  }
  if (btn_rb_lb) {
    lv_obj_set_style_text_font(btn_rb_lb, &lv_font_montserrat_22, 0);
    lv_obj_set_style_text_color(btn_rb_lb, lv_color_hex(C_TEXT), 0);
  }

  // OTA：整行可点，左边"是什么"、右边"现在到哪一步"
  st_ota_row = lv_obj_create(p);
  lv_obj_set_size(st_ota_row, 396, 64);
  lv_obj_set_pos(st_ota_row, 42, 220);
  lv_obj_set_style_bg_color(st_ota_row, lv_color_hex(C_CARD), 0);
  lv_obj_set_style_bg_opa(st_ota_row, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(st_ota_row, 14, 0);
  lv_obj_set_style_border_width(st_ota_row, 0, 0);
  lv_obj_set_style_pad_all(st_ota_row, 0, 0);
  lv_obj_clear_flag(st_ota_row, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(st_ota_row, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(st_ota_row, ota_evt, LV_EVENT_CLICKED, NULL);

  mk_label(st_ota_row, &lv_font_montserrat_24, C_TEXT, "Update firmware", 16, 18);
  st_ota_sub = lv_label_create(st_ota_row);
  lv_obj_set_style_text_font(st_ota_sub, &lv_font_montserrat_22, 0);
  lv_obj_set_style_text_color(st_ota_sub, lv_color_hex(C_TEXT), 0);
  lv_obj_set_width(st_ota_sub, 180);
  lv_obj_set_style_text_align(st_ota_sub, LV_TEXT_ALIGN_RIGHT, 0);
  lv_obj_set_pos(st_ota_sub, 200, 20);
  snprintf(st_ota_txt, sizeof(st_ota_txt), "checking...");
  lv_label_set_text(st_ota_sub, st_ota_txt);

  lv_obj_t *about = lv_obj_create(p);
  lv_obj_set_size(about, 396, 168);
  lv_obj_set_pos(about, 42, 298);
  lv_obj_set_style_bg_color(about, lv_color_hex(C_CARD), 0);
  lv_obj_set_style_bg_opa(about, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(about, 16, 0);
  lv_obj_set_style_border_width(about, 0, 0);
  lv_obj_set_style_pad_all(about, 0, 0);
  lv_obj_clear_flag(about, LV_OBJ_FLAG_SCROLLABLE);

  mk_label(about, &lv_font_montserrat_26, C_TEXT, "AgentDeck", 22, 18);
  mk_label(about, &lv_font_montserrat_22, C_TEXT,
           "firmware " BUDDY_FW_VERSION, 22, 58);
  mk_label(about, &lv_font_montserrat_22, C_TEXT,
           BUDDY_CHIP_LABEL, 22, 100);
  mk_label(about, &lv_font_montserrat_22, C_TEXT,
           "bridge :8788   device :80", 22, 142);
  mk_dots(p, UI_V_SETTINGS);
  return p;
}

// ---------------------------------------------------------------------------
// No WiFi 门禁（已配对但 STA 没起来）
//
// 功能页全靠电脑推帧；没网再滑 Quota/Tasks 只会看 OFFLINE，入口还不好找。
// 所以已配对 && !sta 时整屏只留 Retry / Change WiFi，连上了才放行 tileview。
// ---------------------------------------------------------------------------
static lv_obj_t *nw_ssid_lb, *nw_msg_lb, *nw_retry_btn;

static void nw_retry_evt(lv_event_t *e) {
  (void)e;
  if (!net_has_wifi()) {
    wifi_setup_evt(e);   // 没存过账号，Retry 没意义，直接去选网
    return;
  }
  if (nw_msg_lb) {
    lv_label_set_text(nw_msg_lb, "connecting...");
    lv_obj_set_style_text_color(nw_msg_lb, lv_color_hex(C_DIM), 0);
  }
  net_wifi_retry();
}

static void nowifi_paint() {
  if (!pan_nowifi) return;
  const NetInfo *ni = net_info();
  if (net_has_wifi() && ni && ni->ssid[0]) {
    lv_label_set_text(nw_ssid_lb, ni->ssid);
  } else if (ni && ni->ap && ni->ap_ssid[0]) {
    // 冷启 SoftAP：告诉用户热点名；屏上仍走 Change WiFi
    char b[48];
    snprintf(b, sizeof(b), "AP %s", ni->ap_ssid);
    lv_label_set_text(nw_ssid_lb, b);
  } else {
    lv_label_set_text(nw_ssid_lb, "no network saved");
  }
  if (nw_retry_btn) show(nw_retry_btn, net_has_wifi());
}

static void ui_shell_nowifi(void) {
  if (skd_open) skd_close();
  if (dt_open) {
    dt_open = false;
    if (pan_detail) show(pan_detail, false);
  }
  show(tv, false);
  show(pan_pair, false);
  show(pan_nowifi, true);
  nowifi_paint();
  if (nw_msg_lb && net_has_wifi()) {
    lv_label_set_text(nw_msg_lb, "connection failed");
    lv_obj_set_style_text_color(nw_msg_lb, lv_color_hex(0xEF4444), 0);
  } else if (nw_msg_lb) {
    lv_label_set_text(nw_msg_lb, "set up wifi to continue");
    lv_obj_set_style_text_color(nw_msg_lb, lv_color_hex(C_DIM), 0);
  }
}

static lv_obj_t *build_nowifi(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);

  lv_obj_t *t = mk_label(p, font_mix_20(), C_TEXT, "No WiFi", 40, 100);
  lv_obj_set_width(t, 400);
  lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);

  nw_ssid_lb = mk_label(p, &lv_font_montserrat_22, C_TEXT, "-", 40, 150);
  lv_obj_set_width(nw_ssid_lb, 400);
  lv_obj_set_style_text_align(nw_ssid_lb, LV_TEXT_ALIGN_CENTER, 0);

  nw_msg_lb = mk_label(p, font_mix_14(), C_DIM, "connection failed", 40, 196);
  lv_obj_set_width(nw_msg_lb, 400);
  lv_obj_set_style_text_align(nw_msg_lb, LV_TEXT_ALIGN_CENTER, 0);

  nw_retry_btn = mk_btn(p, 42, 280, 396, 64, "Retry", nw_retry_evt, nullptr);
  lv_obj_t *rl = lv_obj_get_child(nw_retry_btn, 0);
  if (rl) lv_obj_set_style_text_font(rl, &lv_font_montserrat_24, 0);

  lv_obj_t *chg = mk_btn(p, 42, 360, 396, 64, "Change WiFi", wifi_setup_evt, nullptr);
  lv_obj_t *cl = lv_obj_get_child(chg, 0);
  if (cl) lv_obj_set_style_text_font(cl, &lv_font_montserrat_24, 0);

  show(p, false);
  return p;
}

// ---------------------------------------------------------------------------
// 配对页（未配对时全屏）
//
// 方向：设备是申请方。屏幕广播找电脑 → 选中一台 → 触摸键盘输 6 位码。
// 码在电脑上显示，设备只负责输——这样"谁批准谁"一目了然。
// ---------------------------------------------------------------------------
// caption 必须在 ref 里：它只是"已配对"这一组的一部分，扫描/输码/配网页都不该
// 看到它。曾经它是匿名创建的（没有变量、也从不 show(false)），结果那块 "is
// paired with this screen" 永远挂在扫描页第一张卡片上——就是"上一步的内容还
// 叠在新页面上"那个 bug 的全部原因。
static lv_obj_t *pr_scan, *pr_key, *pr_client, *pr_unpair, *pr_caption;
static lv_obj_t *pr_title;   // 根上的 PAIR 标题：进配网时要藏，否则跟热点列表叠字

static lv_obj_t *sc_status, *sc_wifi, *sc_empty;
static lv_obj_t *sc_row[NET_MAX_HOSTS], *sc_name[NET_MAX_HOSTS], *sc_ip[NET_MAX_HOSTS];
static lv_obj_t *k_d1, *k_d2, *k_msg;
static lv_obj_t *wifi_btn;

// 配网：热点列表 + 密码键盘
static lv_obj_t *pr_ap, *pr_pw;
static lv_obj_t *ap_status, *ap_row[NET_MAX_AP], *ap_name[NET_MAX_AP], *ap_meta[NET_MAX_AP];
static lv_obj_t *pw_ssid, *pw_text, *pw_msg;
static int  g_wifi_page = 0;          // 0=不在配网  1=热点列表  2=密码
static bool g_wifi_from_settings = false;  // Settings 进来的：返回要回 tileview，别卡在配对页
static char g_ap_ssid[33] = "";
static char g_pwd[64] = "";
static bool g_shift = false;
static int  g_layer = 0;              // 0=字母  1=数字符号
static lv_obj_t *pk[26];              // 26 个字母键的 label

static char g_code[8] = "";
static int  g_sel = -1;

static void ui_pair_show(bool scan, bool key, bool paired);

static void code_repaint() {
  char a[4], b[4];
  for (int i = 0; i < 3; i++) {
    a[i] = g_code[i] ? g_code[i] : '_';
    b[i] = g_code[i + 3] ? g_code[i + 3] : '_';
  }
  a[3] = b[3] = 0;
  lv_label_set_text(k_d1, a);
  lv_label_set_text(k_d2, b);
}

static void scan_evt(lv_event_t *e) {
  g_sel = (int)(intptr_t)lv_event_get_user_data(e);
  g_code[0] = 0;
  lv_label_set_text(k_msg, "");
  code_repaint();
  ui_pair_show(false, true, false);
}

static void rescan_evt(lv_event_t *e) {
  (void)e;
  net_scan_start();
  ui_pair_show(true, false, false);
}

static void back_evt(lv_event_t *e) {
  (void)e;
  g_sel = -1;
  net_scan_start();
  ui_pair_show(true, false, false);
}

static void key_evt(lv_event_t *e) {
  const char *k = (const char *)lv_event_get_user_data(e);
  int n = (int)strlen(g_code);

  if (!strcmp(k, "del")) {
    if (n) g_code[n - 1] = 0;
  } else if (!strcmp(k, "ok")) {
    if (n != 6) {
      lv_label_set_text(k_msg, "need 6 digits");
      return;
    }
    lv_label_set_text(k_msg, "pairing...");
    net_pair_submit(g_sel, g_code);     // 成功后由 net 回调切页
    return;
  } else if (n < 6) {
    g_code[n] = k[0];
    g_code[n + 1] = 0;
  }
  lv_label_set_text(k_msg, "");
  code_repaint();
}

static void unpair_evt(lv_event_t *e) {
  (void)e;
  net_unpair();
  net_scan_start();
  ui_pair_show(true, false, false);
  ui_go(UI_V_PAIR);
}

// 键盘按键：比 mk_btn 大一号字
static lv_obj_t *mk_key(lv_obj_t *parent, int x, int y, int w, int h,
                        const char *text, lv_event_cb_t cb, void *ud) {
  lv_obj_t *b = mk_btn(parent, x, y, w, h, text, cb, ud);
  lv_obj_t *l = lv_obj_get_child(b, 0);
  if (l) lv_obj_set_style_text_font(l, &lv_font_montserrat_32, 0);
  return b;
}

// ---------------------------------------------------------------------------
// 配网页（真机第一次开机用）
//
// 新板子出厂是纯 AP，屏上没有网就找不到电脑，配对流程整条走不通。
// 所以先在屏上把 WiFi 填了：扫热点 → 点一个 → 屏上键盘输密码。
// 密码不比配对码，字母数字符号都要，所以是 26 键 + 数字层，不是 3×4 数字键盘。
// ---------------------------------------------------------------------------
static const char *K_L1 = "qwertyuiop";
static const char *K_L2 = "asdfghjkl";
static const char *K_L3 = "zxcvbnm";
static const char *K_N1 = "1234567890";
static const char *K_N2 = "-_=+@.:/#";
static const char *K_N3 = "$%&()~^";

static lv_obj_t *k_shift, *k_layer;

static char key_char(int i) {
  const char *row = g_layer ? (i < 10 ? K_N1 : (i < 19 ? K_N2 : K_N3))
                            : (i < 10 ? K_L1 : (i < 19 ? K_L2 : K_L3));
  int k = i < 10 ? i : (i < 19 ? i - 10 : i - 19);
  char c = row[k];
  if (!g_layer && g_shift && c >= 'a' && c <= 'z') c = (char)(c - 32);
  return c;
}

static void pwd_repaint() {
  int n = (int)strlen(g_pwd);
  if (!n) {
    lv_label_set_text(pw_text, "password");
    lv_obj_set_style_text_color(pw_text, lv_color_hex(C_MUTED), 0);
    return;
  }
  const char *p = n > 24 ? g_pwd + (n - 24) : g_pwd;
  char b[40];
  snprintf(b, sizeof(b), "%s%s", n > 24 ? "..." : "", p);
  lv_label_set_text(pw_text, b);
  lv_obj_set_style_text_color(pw_text, lv_color_hex(C_TEXT), 0);
}

static void pwd_relabel() {
  char c[2] = {0, 0};
  for (int i = 0; i < 26; i++) {
    if (!pk[i]) continue;
    c[0] = key_char(i);
    lv_label_set_text(pk[i], c);
  }
  if (k_shift) {
    lv_obj_t *l = lv_obj_get_child(k_shift, 0);
    if (l) lv_obj_set_style_text_color(l, lv_color_hex(g_shift ? C_ACC : C_TEXT), 0);
  }
  if (k_layer) {
    lv_obj_t *l = lv_obj_get_child(k_layer, 0);
    if (l) lv_label_set_text(l, g_layer ? "abc" : "123");
  }
}

static void wifi_show(int page) {
  g_wifi_page = page;
  show(pr_ap, page == 1);
  show(pr_pw, page == 2);
  show(pr_scan, page == 0);
  show(pr_key, false);
  show(pr_client, false);
  show(pr_unpair, false);
  show(pr_caption, false);
  // 配网页自带标题；根上 PAIR 留着会和 "choose your wifi" 叠在一起
  show(pr_title, page == 0);
  if (page == 2) {
    lv_label_set_text(pw_ssid, g_ap_ssid);
    lv_label_set_text(pw_msg, "");
    // 上一次失败留下的红字不能带进下一次，否则一进来就像又错了
    lv_obj_set_style_text_color(pw_msg, lv_color_hex(C_DIM), 0);
    pwd_repaint();
  }
}

static void pwd_char_evt(lv_event_t *e) {
  if (net_wifi_stage() == 1) return;    // 正在握手，别改密码了
  net_wifi_stage_reset();               // 一动键盘就算重新开始，别让"密码错"红字反复刷回来
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  int n = (int)strlen(g_pwd);
  if (i >= 0 && i < 26 && n < 63) {
    g_pwd[n] = key_char(i);
    g_pwd[n + 1] = 0;
  }
  lv_label_set_text(pw_msg, "");
  lv_obj_set_style_text_color(pw_msg, lv_color_hex(C_DIM), 0);
  pwd_repaint();
}

static void pwd_del_evt(lv_event_t *e) {
  (void)e;
  if (net_wifi_stage() == 1) return;
  net_wifi_stage_reset();
  int n = (int)strlen(g_pwd);
  if (n) g_pwd[n - 1] = 0;
  lv_label_set_text(pw_msg, "");
  lv_obj_set_style_text_color(pw_msg, lv_color_hex(C_DIM), 0);
  pwd_repaint();
}

static void pwd_space_evt(lv_event_t *e) {
  (void)e;
  if (net_wifi_stage() == 1) return;
  net_wifi_stage_reset();
  int n = (int)strlen(g_pwd);
  if (n < 63) { g_pwd[n] = ' '; g_pwd[n + 1] = 0; }
  pwd_repaint();
}

static void pwd_shift_evt(lv_event_t *e) {
  (void)e;
  g_shift = !g_shift;
  pwd_relabel();
}

static void pwd_layer_evt(lv_event_t *e) {
  (void)e;
  g_layer = !g_layer;
  g_shift = false;
  pwd_relabel();
}

static void pwd_ok_evt(lv_event_t *e) {
  (void)e;
  if (!g_ap_ssid[0] || net_wifi_stage() == 1) return;
  if (!g_pwd[0]) {
    lv_label_set_text(pw_msg, "type the password first");
    lv_obj_set_style_text_color(pw_msg, lv_color_hex(0xEF4444), 0);
    return;
  }
  lv_label_set_text(pw_msg, "connecting...");
  lv_obj_set_style_text_color(pw_msg, lv_color_hex(C_DIM), 0);
  net_wifi_apply(g_ap_ssid, g_pwd);
}

static void ap_evt(lv_event_t *e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  WifiAp ap;
  if (!net_wifi_ap_get(i, &ap)) return;
  snprintf(g_ap_ssid, sizeof(g_ap_ssid), "%s", ap.ssid);
  g_pwd[0] = 0;
  g_shift = false;
  g_layer = 0;
  net_wifi_stage_reset();

  // 开放网络没有密码可输，点了就直接连，别让用户对着空键盘点 OK
  if (ap.open) {
    wifi_show(2);
    lv_label_set_text(pw_text, "open network");
    lv_obj_set_style_text_color(pw_text, lv_color_hex(C_MUTED), 0);
    lv_label_set_text(pw_msg, "connecting...");
    lv_obj_set_style_text_color(pw_msg, lv_color_hex(C_DIM), 0);
    net_wifi_apply(ap.ssid, "");
    return;
  }

  // 连过的网络：把上次的密码填回去，直接点 OK 就能重连
  bool remembered = net_wifi_saved_pwd(ap.ssid, g_pwd, sizeof(g_pwd));
  pwd_relabel();
  wifi_show(2);
  if (remembered) {
    lv_label_set_text(pw_msg, "password remembered - tap OK");
    lv_obj_set_style_text_color(pw_msg, lv_color_hex(C_DIM), 0);
  }
}

static void wifi_leave() {
  // 配网收尾：没 STA 的已配对必须回 No WiFi 门禁，不能露功能页
  g_wifi_page = 0;
  show(pr_ap, false);
  show(pr_pw, false);
  const NetInfo *ni = net_info();
  bool paired = ni && ni->paired;
  bool sta = ni && ni->sta;
  g_wifi_from_settings = false;
  if (paired && !sta) {
    show(pan_pair, false);
    ui_shell_nowifi();
  } else if (paired && sta) {
    show(pan_nowifi, false);
    show(pan_pair, false);
    show(tv, true);
    ui_go(UI_V_SETTINGS);
  } else {
    show(pan_nowifi, false);
    ui_pair_show(true, false, false);
    if (sta) net_scan_start();
  }
}

static void wifi_setup_evt(lv_event_t *e) {
  (void)e;
  // 配网控件挂在 pan_pair：已配对 / No WiFi 门禁也要把它盖上来
  int v = ui_view();
  g_wifi_from_settings = (v == UI_V_SETTINGS || v == UI_V_NOWIFI ||
                          (v != UI_V_PAIR && v < UI_V_COUNT));
  show(tv, false);
  show(pan_nowifi, false);
  show(pan_pair, true);
  net_wifi_stage_reset();
  net_wifi_scan_start();
  wifi_show(1);
}

static void wifi_evt(lv_event_t *e) {
  // 配对扫描页底部按钮：同样进扫热点，但不记成 Settings 来源
  (void)e;
  g_wifi_from_settings = false;
  net_wifi_stage_reset();
  net_wifi_scan_start();
  wifi_show(1);
}

static void wifi_back_evt(lv_event_t *e) {
  (void)e;
  wifi_leave();
}

static void wifi_rescan_evt(lv_event_t *e) {
  (void)e;
  net_wifi_scan_start();
}

static void pwd_back_evt(lv_event_t *e) {
  (void)e;
  net_wifi_scan_start();
  wifi_show(1);
}

static lv_obj_t *build_pair(lv_obj_t *parent) {
  lv_obj_t *p = mk_page(parent);

  // 跟 Settings 同级字号：14 在这块屏上等于没写
  pr_title = mk_label(p, &lv_font_montserrat_22, C_MUTED, "PAIR", 34, 18);

  // ---- 扫描页 ----
  pr_scan = mk_page(p);
  mk_label(pr_scan, &lv_font_montserrat_22, C_TEXT, "find your computer", 34, 48);
  lv_obj_t *btn_resc = mk_btn(pr_scan, 286, 40, 160, 48, "Scan again", rescan_evt, nullptr);
  lv_obj_t *btn_resc_lb = lv_obj_get_child(btn_resc, 0);
  if (btn_resc_lb) lv_obj_set_style_text_font(btn_resc_lb, &lv_font_montserrat_18, 0);

  // 必须一眼看出有没有网：以前只写 no computer，WiFi 其实通着也像断了
  sc_wifi = mk_label(pr_scan, font_mix_18(), C_DIM, "WiFi …", 34, 96);
  lv_obj_set_width(sc_wifi, 412);

  sc_status = mk_label(pr_scan, &lv_font_montserrat_18, C_MUTED, "scanning...", 34, 124);
  lv_obj_set_width(sc_status, 412);

  sc_empty = mk_label(pr_scan, font_mix_16(), C_MUTED,
                      "open AgentDeck on the PC\nsame WiFi · then Scan again", 34, 220);
  lv_obj_set_width(sc_empty, 412);
  lv_obj_set_style_text_align(sc_empty, LV_TEXT_ALIGN_CENTER, 0);
  show(sc_empty, false);

  // 最多 4 台；行距要给底部 Change WiFi 留空，不能压住按钮
  for (int i = 0; i < NET_MAX_HOSTS; i++) {
    lv_obj_t *r = lv_obj_create(pr_scan);
    lv_obj_set_size(r, 412, 56);
    lv_obj_set_pos(r, 34, 152 + i * 62);
    lv_obj_set_style_bg_color(r, lv_color_hex(C_CARD), 0);
    lv_obj_set_style_bg_opa(r, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(r, lv_color_hex(0x1A1A1A), LV_STATE_PRESSED);
    lv_obj_set_style_radius(r, 14, 0);
    lv_obj_set_style_border_width(r, 0, 0);
    lv_obj_set_style_pad_all(r, 0, 0);
    lv_obj_clear_flag(r, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(r, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(r, scan_evt, LV_EVENT_CLICKED, (void *)(intptr_t)i);

    sc_name[i] = mk_label(r, &lv_font_montserrat_22, C_TEXT, "PC", 18, 6);
    sc_ip[i]   = mk_label(r, &lv_font_montserrat_16, C_MUTED, "", 18, 32);
    sc_row[i]  = r;
    show(r, false);
  }

  // ---- 输码页 ----
  pr_key = mk_page(p);
  mk_btn(pr_key, 34, 36, 70, 48, "<", back_evt, nullptr);
  mk_label(pr_key, &lv_font_montserrat_20, C_DIM, "type the code from the pc", 120, 48);

  k_d1 = mk_label(pr_key, &lv_font_montserrat_40, C_TEXT, "___", 110, 96);
  k_d2 = mk_label(pr_key, &lv_font_montserrat_40, C_TEXT, "___", 268, 96);
  lv_obj_set_style_text_letter_space(k_d1, 8, 0);
  lv_obj_set_style_text_letter_space(k_d2, 8, 0);

  k_msg = mk_label(pr_key, font_mix_16(), C_ACC, "", 34, 148);
  lv_obj_set_width(k_msg, 412);
  lv_obj_set_style_text_align(k_msg, LV_TEXT_ALIGN_CENTER, 0);

  static const char *KEYS[12] = {
    "1", "2", "3", "4", "5", "6", "7", "8", "9", "del", "0", "ok"
  };
  static const char *SHOW[12] = {
    "1", "2", "3", "4", "5", "6", "7", "8", "9", "<", "0", "OK"
  };
  for (int i = 0; i < 12; i++) {
    int x = 40 + (i % 3) * 134;
    int y = 178 + (i / 3) * 78;
    lv_obj_t *b = mk_key(pr_key, x, y, 120, 66, SHOW[i], key_evt, (void *)KEYS[i]);
    if (i == 11) {   // OK 高亮：这是这一屏唯一的"提交"
      lv_obj_set_style_bg_color(b, lv_color_hex(C_ACC), 0);
      lv_obj_t *l = lv_obj_get_child(b, 0);
      if (l) lv_obj_set_style_text_color(l, lv_color_hex(0x1A1200), 0);
    }
  }

  // 有网也要留着：改热点 / 看清「其实已经连上了」
  wifi_btn = mk_btn(pr_scan, 34, 408, 412, 52, "WiFi setup", wifi_evt, nullptr);
  lv_obj_t *wifi_lb = lv_obj_get_child(wifi_btn, 0);
  if (wifi_lb) lv_obj_set_style_text_font(wifi_lb, &lv_font_montserrat_22, 0);
  show(wifi_btn, true);

  // ---- 配网：热点列表 ----
  pr_ap = mk_page(p);
  mk_btn(pr_ap, 12, 28, 70, 48, "<", wifi_back_evt, nullptr);
  mk_label(pr_ap, &lv_font_montserrat_22, C_TEXT, "choose your wifi", 92, 38);
  ap_status = mk_label(pr_ap, &lv_font_montserrat_18, C_MUTED, "searching...", 20, 84);
  lv_obj_set_width(ap_status, 440);

  for (int i = 0; i < 6; i++) {
    lv_obj_t *r = lv_obj_create(pr_ap);
    lv_obj_set_size(r, 440, 52);
    lv_obj_set_pos(r, 20, 116 + i * 50);
    lv_obj_set_style_bg_color(r, lv_color_hex(C_CARD), 0);
    lv_obj_set_style_bg_opa(r, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(r, lv_color_hex(0x1A1A1A), LV_STATE_PRESSED);
    lv_obj_set_style_radius(r, 12, 0);
    lv_obj_set_style_border_width(r, 0, 0);
    lv_obj_set_style_pad_all(r, 0, 0);
    lv_obj_clear_flag(r, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(r, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(r, ap_evt, LV_EVENT_CLICKED, (void *)(intptr_t)i);

    // 左 SSID、右信号：以前两个 label 都钉在 (18,12/15)，字叠成一团
    ap_name[i] = mk_label(r, font_mix_18(), C_TEXT, "", 14, 14);
    lv_obj_set_width(ap_name[i], 250);
    ap_meta[i] = mk_label(r, &lv_font_montserrat_16, C_MUTED, "", 270, 16);
    lv_obj_set_width(ap_meta[i], 156);
    lv_obj_set_style_text_align(ap_meta[i], LV_TEXT_ALIGN_RIGHT, 0);
    ap_row[i] = r;
    show(r, false);
  }

  lv_obj_t *ap_resc = mk_btn(pr_ap, 20, 414, 440, 52, "Scan again", wifi_rescan_evt, nullptr);
  lv_obj_t *ap_resc_lb = lv_obj_get_child(ap_resc, 0);
  if (ap_resc_lb) lv_obj_set_style_text_font(ap_resc_lb, &lv_font_montserrat_20, 0);

  // ---- 配网：密码 ----
  pr_pw = mk_page(p);
  mk_btn(pr_pw, 12, 28, 70, 48, "<", pwd_back_evt, nullptr);
  mk_label(pr_pw, &lv_font_montserrat_18, C_MUTED, "PASSWORD", 92, 28);
  pw_ssid = mk_label(pr_pw, font_mix_20(), C_TEXT, "-", 92, 54);
  lv_obj_set_width(pw_ssid, 360);
  pw_text = mk_label(pr_pw, &lv_font_montserrat_24, C_MUTED, "password", 20, 96);
  lv_obj_set_width(pw_text, 440);
  pw_msg = mk_label(pr_pw, font_mix_16(), C_ACC, "", 20, 128);
  lv_obj_set_width(pw_msg, 440);

  // 字母键：三行 10/9/7，索引与 key_char() 对齐
  for (int i = 0; i < 26; i++) {
    int x, y;
    if (i < 10)      { x = 12 + i * 46;               y = 144; }
    else if (i < 19) { x = 35 + (i - 10) * 46;        y = 212; }
    else             { x = 78 + (i - 19) * 46;        y = 280; }
    lv_obj_t *b = mk_key(pr_pw, x, y, 42, 64, "a", pwd_char_evt, (void *)(intptr_t)i);
    pk[i] = lv_obj_get_child(b, 0);
  }
  k_shift = mk_key(pr_pw, 12, 280, 62, 64, "Aa", pwd_shift_evt, nullptr);
  mk_key(pr_pw, 402, 280, 66, 64, "<", pwd_del_evt, nullptr);
  k_layer = mk_key(pr_pw, 12, 348, 84, 64, "123", pwd_layer_evt, nullptr);
  lv_obj_t *sp = mk_key(pr_pw, 100, 348, 190, 64, "space", pwd_space_evt, nullptr);
  lv_obj_set_style_text_font(lv_obj_get_child(sp, 0), &lv_font_montserrat_18, 0);
  lv_obj_t *ok = mk_key(pr_pw, 294, 348, 174, 64, "OK", pwd_ok_evt, nullptr);
  lv_obj_set_style_bg_color(ok, lv_color_hex(C_ACC), 0);
  lv_obj_set_style_text_color(lv_obj_get_child(ok, 0), lv_color_hex(0x1A1200), 0);

  show(pr_ap, false);
  show(pr_pw, false);
  pwd_relabel();

  // ---- 已配对 ----
  pr_client = mk_label(p, &lv_font_montserrat_22, C_TEXT, "desktop", 40, 140);
  lv_obj_set_width(pr_client, 400);
  lv_obj_set_style_text_align(pr_client, LV_TEXT_ALIGN_CENTER, 0);
  pr_caption = mk_label(p, font_mix_14(), C_MUTED, "is paired with this screen", 40, 180);
  lv_obj_set_width(pr_caption, 400);
  lv_obj_set_style_text_align(pr_caption, LV_TEXT_ALIGN_CENTER, 0);
  pr_unpair = mk_btn(p, 160, 236, 160, 46, "Unpair", unpair_evt, nullptr);
  show(pr_client, false);
  show(pr_caption, false);
  show(pr_unpair, false);

  return p;
}

static void ui_pair_show(bool scan, bool key, bool paired) {
  show(pr_scan, scan);
  show(pr_key, key);
  show(pr_client, paired);
  show(pr_caption, paired);
  show(pr_unpair, paired);
  show(pr_title, scan || paired);  // 输码页自己有说明，别再叠 PAIR
  // 从配网里退出来时一并收掉这两页，否则会和扫描页叠在一起
  if (g_wifi_page) {
    show(pr_ap, false);
    show(pr_pw, false);
    g_wifi_page = 0;
  }
}

static void ui_pair_done_cb(bool ok, const char *msg) {
  if (ok || !k_msg) return;
  lv_label_set_text(k_msg, (msg && msg[0]) ? msg : "pairing failed");
  lv_obj_set_style_text_color(k_msg, lv_color_hex(0xEF4444), 0);
}

// ---------------------------------------------------------------------------
void ui_init() {
  scr = lv_scr_act();
  lv_obj_set_style_bg_color(scr, lv_color_hex(C_BG), 0);
  lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
  lv_obj_clear_flag(scr, LV_OBJ_FLAG_SCROLLABLE);

  // 未配对 / 无网门禁：两块全屏层，互斥于 tileview
  pan_pair = build_pair(scr);
  pan_nowifi = build_nowifi(scr);
  show(pan_pair, true);
  show(pan_nowifi, false);
  ui_pair_show(true, false, false);
  net_on_pair_done(ui_pair_done_cb);

  // 被关掉的应用页挂这里：仍保留控件树（静态指针都指着它们），只是不进滑动。
  page_hold = lv_obj_create(scr);
  lv_obj_set_size(page_hold, 480, 480);
  lv_obj_add_flag(page_hold, LV_OBJ_FLAG_HIDDEN);
  lv_obj_clear_flag(page_hold, LV_OBJ_FLAG_SCROLLABLE);

  // 建页前先落到默认序，mk_dots 才能按可见序列画点；NVS 稍后覆盖。
  layout_default();

  // 已配对后的滑动页
  tv = lv_tileview_create(scr);
  lv_obj_set_size(tv, 480, 480);
  lv_obj_set_pos(tv, 0, 0);
  lv_obj_set_style_bg_color(tv, lv_color_hex(C_BG), 0);
  lv_obj_set_style_bg_opa(tv, LV_OPA_COVER, 0);
  lv_obj_set_scrollbar_mode(tv, LV_SCROLLBAR_MODE_OFF);

  tiles[UI_V_WATER]    = lv_tileview_add_tile(tv, 0, 0, LV_DIR_HOR);
  tiles[UI_V_STOCKS]   = lv_tileview_add_tile(tv, 1, 0, LV_DIR_HOR);
  tiles[UI_V_QUOTA]    = lv_tileview_add_tile(tv, 2, 0, LV_DIR_HOR);
  tiles[UI_V_TASKS]    = lv_tileview_add_tile(tv, 3, 0, LV_DIR_HOR);
  tiles[UI_V_DEVICES]  = lv_tileview_add_tile(tv, 4, 0, LV_DIR_HOR);
  tiles[UI_V_SETTINGS] = lv_tileview_add_tile(tv, 5, 0, LV_DIR_HOR);

  water_load();   // 建页之前先读回杯数，否则第一帧显示 0
  build_water(tiles[UI_V_WATER]);
  build_stocks(tiles[UI_V_STOCKS]);
  build_quota(tiles[UI_V_QUOTA]);
  build_sessions(tiles[UI_V_TASKS]);
  build_devices(tiles[UI_V_DEVICES]);
  build_settings(tiles[UI_V_SETTINGS]);

  // 开机用 NVS 里上次电脑推过的版式；没有就保持默认（应用页 + SETTINGS 钉尾）。
  layout_load_nvs();

  show(tv, false);   // 由 net 的配对状态决定显示哪一屏

  // 详情页挂在 lv_layer_top()：盖在 tileview 上，不占滑动序列，也不影响配对页
  pan_detail = build_detail();
  // 时钟页同一层，建在详情之后（后建的画在上面）；两者互斥，detail 开着就不弹
  pan_clock = build_clock();
  pan_skd = build_skd();  // 自选分时/日K，与详情互斥
  // 全局顶栏已去掉：电量改在 Devices 行里看，不再挂 layer_top。
  water_paint();

  // 把 LVGL 堆的余量打出来：这一屏的控件都是开机就建好的（不在滑动时才建），
  // 所以启动后这个数字就是峰值。低于 8K 就该调 LV_MEM_SIZE 了。
  lv_mem_monitor_t mon;
  lv_mem_monitor(&mon);
  Serial.printf("[lvgl] mem used %u / %u  free %u  biggest %u  frag %u%%\n",
                (unsigned)(mon.total_size - mon.free_size), (unsigned)mon.total_size,
                (unsigned)mon.free_size, (unsigned)mon.free_biggest_size,
                (unsigned)mon.frag_pct);
}

void ui_go(int view) {
  if (view == UI_V_NOWIFI) {
    ui_shell_nowifi();
    return;
  }
  if (view == UI_V_PAIR) {
    show(pan_nowifi, false);
    show(pan_pair, true);
    show(tv, false);
    return;
  }
  if (view < 0 || view >= UI_V_COUNT) return;
  // 已配对却没 STA：功能页没用，一律拦到 No WiFi（配网流程 g_wifi_page 除外）
  if (net_info() && net_info()->paired && !net_info()->sta && !g_wifi_page) {
    ui_shell_nowifi();
    return;
  }
  // 列号 ≠ UI_V_*：按 tile 指针滚，避免 set_tile_id 找错位置。
  view = layout_resolve(view);
  if (!tiles[view]) return;
  show(pan_nowifi, false);
  show(pan_pair, false);
  show(tv, true);
  lv_obj_set_tile(tv, tiles[view], LV_ANIM_ON);
}

int ui_view() {
  if (pan_nowifi && !lv_obj_has_flag(pan_nowifi, LV_OBJ_FLAG_HIDDEN)) return UI_V_NOWIFI;
  if (!pan_pair || !lv_obj_has_flag(pan_pair, LV_OBJ_FLAG_HIDDEN)) return UI_V_PAIR;
  lv_obj_t *act = lv_tileview_get_tile_act(tv);
  for (int i = 0; i < UI_V_COUNT; i++) if (tiles[i] == act) return i;
  return UI_V_QUOTA;
}

void ui_on_brightness(ui_bright_cb cb) { g_bright_cb = cb; }
int  ui_brightness() { return g_bright; }

// ---------------------------------------------------------------------------
static void apply_single(const Buddy *m) {
  if (m->total == 0) {
    // 没有任务 ≠ 掉线。中间直接 nothing running，别亮 IDLE/OFFLINE 吓人。
    // OFFLINE 只留给 ui_tick 里真断线（last_rx 超时）那条路。
    lv_label_set_text(lb_proj, "");
    show(lb_proj, false);
    // 长句用 20px：montserrat_30 放不下 "nothing running"，会顶出圆环。
    lv_obj_set_style_text_font(lb_state, font_mix_20(), 0);
    lv_label_set_text(lb_state, "nothing running");
    lv_obj_set_style_text_color(lb_state, lv_color_hex(state_hex(BS_IDLE)), 0);
    lv_label_set_text(lb_action, "");
    lv_label_set_text(lb_detail, "");
    lv_label_set_text(lb_model, "");
    lv_label_set_text(lb_step, "");
    lv_label_set_text(lb_time, "");
    return;
  }

  const Session *s = &m->s[0];
  uint8_t st = m->agg;

  lv_label_set_text(lb_proj, s->label);
  // 有任务时恢复大字号（空态会改成 font_mix_20）。「安静」是汉字，
  // Montserrat 画出来是空白，这一档必须走混合字库。
  lv_obj_set_style_text_font(lb_state,
      st == BS_STALE ? font_mix_20() : &lv_font_montserrat_30, 0);
  lv_label_set_text(lb_state, state_word(st));
  lv_obj_set_style_text_color(lb_state, lv_color_hex(state_hex(st)), 0);
  lv_label_set_text(lb_action, s->action);
  lv_label_set_text(lb_detail, s->detail);

  char b[16];
  snprintf(b, sizeof(b), "step %u", (unsigned)s->steps);
  lv_label_set_text(lb_step, b);
  lv_label_set_text(lb_model, s->model);

  uint32_t e = s->elapsed;
  snprintf(b, sizeof(b), "%02u:%02u", (unsigned)(e / 60), (unsigned)(e % 60));
  lv_label_set_text(lb_time, b);
}

// 按 agent 分组重排：组间顺序固定（DSH / CURSOR / WORKBUDDY / 其它），
// 组内保持桥接给的顺序——那个顺序已经是"先等你、再在跑、最后是做完的"。
static void apply_list(const Buddy *m) {
  int order[BUDDY_MAX_SESSIONS];
  int n = 0;
  for (int rank = 0; rank < 4; rank++) {
    for (int i = 0; i < m->shown && i < BUDDY_MAX_SESSIONS; i++) {
      if (agent_rank(m->s[i].agent) == rank) order[n++] = i;
    }
  }

  int y = 0;        // 列表内的相对 y
  int slot = 0;     // 复用第几个行对象
  for (int k = 0; k < n; k++) {
    const Session *s = &m->s[order[k]];
    // 组与组之间留一点空隙；不再画 "CURSOR · 3"——行上已有品牌图标
    bool opens_group = (k == 0) || strcmp(s->agent, m->s[order[k - 1]].agent) != 0;
    if (opens_group && k > 0) y += 8;

    lv_obj_t *r = row[slot];
    g_slot_sess[slot] = order[k];
    lv_obj_set_pos(r, 0, y);
    show(r, true);

    const lv_img_dsc_t *ic = agent_icon(s->agent);
    if (ic) {
      lv_obj_set_style_bg_opa(row_badge[slot], LV_OPA_TRANSP, 0);
      lv_img_set_src(row_badge_img[slot], ic);
      show(row_badge_img[slot], true);
      show(row_badge_lb[slot], false);
    } else {
      lv_obj_set_style_bg_opa(row_badge[slot], LV_OPA_COVER, 0);
      lv_obj_set_style_bg_color(row_badge[slot], lv_color_hex(agent_hex(s->agent)), 0);
      lv_label_set_text(row_badge_lb[slot], agent_initial(s->agent));
      show(row_badge_lb[slot], true);
      show(row_badge_img[slot], false);
    }
    lv_label_set_text(row_name[slot], s->label);
    lv_label_set_text(row_state[slot], state_word(s->st));
    lv_obj_set_style_text_color(row_state[slot], lv_color_hex(state_hex(s->st)), 0);
    lv_label_set_text(row_detail[slot], s->detail);
    if (s->st == BS_WAIT) {
      // 需要你确认时，右边那几个琥珀字在一臂距离上不够。左边一条同色边，
      // 别的行没有，扫一眼就会停在这一行。
      lv_obj_set_style_border_side(r, LV_BORDER_SIDE_LEFT, 0);
      lv_obj_set_style_border_width(r, 4, 0);
      lv_obj_set_style_border_color(r, lv_color_hex(state_hex(BS_WAIT)), 0);
      lv_obj_set_style_border_opa(r, LV_OPA_COVER, 0);
    } else {
      lv_obj_set_style_border_width(r, 0, 0);
    }

    y += 60 + 6;
    slot++;
  }

  for (int i = slot; i < BUDDY_MAX_SESSIONS; i++) { show(row[i], false); g_slot_sess[i] = -1; }
  for (int i = 0; i < BUDDY_MAX_SESSIONS; i++) show(grp[i], false);
}

void ui_apply(const Buddy *m) {
  if (!m) return;

  g_m = m;
  hdr_apply(m);

  // USB 串口来的帧也算在线：桥接插着线就能用，不必先配网配对。
  // 但没 STA 时别把人从配对页拽走——WiFi setup 只在配对页底部（Settings 也能进），
  // 一跳到 Quota 就找不到配网入口，逻辑断环。
  if (ui_view() == UI_V_PAIR && s_serial_at && millis() - s_serial_at < 10000 &&
      net_info() && net_info()->sta) {
    ui_go(UI_V_QUOTA);
    Serial.println("[ui] serial link up -> quota page");
  }

  detail_apply(m);
  skd_apply(m);
  clock_tick(m);             // 有任务才拆时钟；空心跳粘住（见 ck_latched）
  apply_quota(m);            // 配额页无论当前在哪都要保持正确，切过去才不会看到旧值
  stocks_paint(m);           // 同理：滑到股票页时不该还是开机空态

  // 任务页的标签也**不管当前在哪一页**都跟着模型走。
  // 以前这里有一句 `if (ui_view() != UI_V_TASKS) return;`，本意是省点刷新，
  // 实际后果是：帧在别的页面到达时任务页一个字段都不更新，等你滑到任务页，
  // 看到的是上一帧（甚至开机默认值）的 OFFline/TASKS —— 用户直接理解成"设备
  // 掉线了"。标签是隐藏对象，刷新它们不花什么钱，不值得为这点开销牺牲正确性。
  g_last_agg = m->agg;
  ring_for(m->agg);

  // 只要有任务就用列表，哪怕只有一个 —— 一行名字 + 状态 + 在干什么，
  // 比一个大圆环里一个状态词信息多得多。大圆环只留给"当前没有任务"的空态：
  // 那时环是完整的一圈 IDLE 色，中间写 nothing running（不是 OFFLINE）。
  bool listMode = (m->shown >= 1);
  show(arc, !listMode);
  show(lb_detail, !listMode);
  show(lb_model, !listMode && m->s[0].model[0]);
  show(lb_step, !listMode);
  show(lb_time, !listMode);
  show(list, listMode);

  if (listMode) {
    apply_list(m);
    // "1 agent" 这种计数行多余：列表本身就在，图标也标明是哪家
    lv_label_set_text(lb_proj, "");
    show(lb_proj, false);
  } else {
    show(lb_proj, true);
    apply_single(m);
  }
}

// ---------------------------------------------------------------------------
static void fmt_ago(uint32_t ms, char *out, size_t n) {
  if (ms < 1500)       snprintf(out, n, "just now");
  else if (ms < 60000) snprintf(out, n, "%us ago", (unsigned)(ms / 1000));
  else                 snprintf(out, n, "%um ago", (unsigned)(ms / 60000));
}

// 配网页的刷新：热点列表 / 密码页等连接结果
static void wifi_tick() {
  if (g_wifi_page == 1) {
    if (net_wifi_scanning()) {
      lv_label_set_text(ap_status, "searching the air...");
      for (int i = 0; i < 6; i++) show(ap_row[i], false);
      return;
    }
    int n = net_wifi_ap_count();
    if (n == 0) {
      // "扫不到"和"扫失败了"是两件事，给的话要不一样，否则用户一直按 Scan again 也没用
      if (net_wifi_scan_failed()) {
        lv_label_set_text(ap_status, "scan failed - tap Scan again");
      } else {
        lv_label_set_text(ap_status, "no 2.4GHz network - 5GHz won't work here");
      }
      for (int i = 0; i < 6; i++) show(ap_row[i], false);
      return;
    }
    char b[64];
    snprintf(b, sizeof(b), "%d network%s - tap yours", n, n == 1 ? "" : "s");
    lv_label_set_text(ap_status, b);

    for (int i = 0; i < 6; i++) {
      WifiAp ap;
      bool on = net_wifi_ap_get(i, &ap);
      show(ap_row[i], on);
      if (!on) continue;
      lv_label_set_text(ap_name[i], ap.ssid);
      char meta[48];
      snprintf(meta, sizeof(meta), "%s  %d dBm%s", ap.open ? "open" : "locked",
               (int)ap.rssi, ap.saved ? "  saved" : "");
      lv_label_set_text(ap_meta[i], meta);
    }
    return;
  }

  if (g_wifi_page == 2) {
    int st = net_wifi_stage();
    if (st == 2) {
      lv_label_set_text(pw_msg, "connected");
      // 连上了：未配对继续找电脑；从 Settings 来的 / 已配对 → 回设置页
      if (g_wifi_from_settings || (net_info() && net_info()->paired)) {
        wifi_leave();
      } else {
        wifi_show(0);
        net_scan_start();
      }
    } else if (st == 3) {
      // why==1 才像密码；超时/射频忙绝不能骂密码（用户密码经常是对的）
      int why = net_wifi_fail_reason();
      const char *msg = (why == 1) ? "auth failed - check password"
                      : (why == 2) ? "network not found"
                      :              "still connecting - tap Retry";
      lv_label_set_text(pw_msg, msg);
      lv_obj_set_style_text_color(pw_msg, lv_color_hex(0xEF4444), 0);
      net_wifi_stage_reset();
    }
  }
}

void ui_tick(const Buddy *m) {
  if (!m) return;
  g_m = m;
  const NetInfo *ni = net_info();

  static uint32_t last = 0;
  uint32_t now = millis();
  bool slow = (now - last > 400);
  if (slow) last = now;

  // 胶囊要看"距离上一帧多久"，所以不跟着帧走，自己每 tick 更新
  if (slow) hdr_apply(m);
  if (slow) batt_apply();   // bat_box 未建时直接 return
  if (slow) clock_tick(m);
  if (slow) settings_tick();   // 设置页的 OTA 状态行
  water_tick();  // 到点要准，不跟 slow 绑

  // 配网流程（扫热点/键盘）自己管壳，别被门禁/配对状态刷走
  if (g_wifi_page) {
    if (slow) wifi_tick();
    return;
  }

  // 已配对无 STA → 钉死 No WiFi；连上了从门禁放行进 home
  if (ni->paired && !ni->sta) {
    if (ui_view() != UI_V_NOWIFI) ui_shell_nowifi();
    else if (slow) nowifi_paint();
    return;
  }
  if (ni->paired && ni->sta && ui_view() == UI_V_NOWIFI) {
    show(pan_nowifi, false);
    ui_go(layout_resolve(lay_home));
    return;
  }

  int view = ui_view();

  // ---- 配对页 ----
  if (view == UI_V_PAIR) {
    bool paired = ni->paired;

    if (paired) {
      // 有网的已配对不应停在配对页；无网已在上面门禁处理
      ui_go(layout_resolve(lay_home));
      return;
    }

    // WiFi 起来后：early 已扫过就别清掉；没有主机再补扫一轮
    static bool kicked = false;
    if (!kicked && (ni->sta || ni->ap)) {
      kicked = true;
      if (net_host_count() == 0) net_scan_start();
      ui_pair_show(true, false, false);
    }

    if (slow) {
      show(wifi_btn, true);
      lv_obj_t *wlb = wifi_btn ? lv_obj_get_child(wifi_btn, 0) : nullptr;
      if (wlb) lv_label_set_text(wlb, ni->sta ? "Change WiFi" : "WiFi setup");

      if (sc_wifi) {
        char wb[72];
        if (ni->sta && ni->ssid[0]) {
          snprintf(wb, sizeof(wb), "WiFi · %s · %s", ni->ssid,
                   ni->ip[0] ? ni->ip : "…");
        } else if (ni->ap && ni->ap_ssid[0]) {
          snprintf(wb, sizeof(wb), "AP · %s · setup WiFi", ni->ap_ssid);
        } else {
          snprintf(wb, sizeof(wb), "WiFi off · tap setup below");
        }
        lv_label_set_text(sc_wifi, wb);
        lv_obj_set_style_text_color(sc_wifi,
            lv_color_hex(ni->sta ? C_TEXT : C_ACC), 0);
      }

      if (net_scanning() && net_host_count() == 0) {
        lv_label_set_text(sc_status, "scanning the local network...");
        show(sc_empty, false);
        for (int i = 0; i < NET_MAX_HOSTS; i++) show(sc_row[i], false);
      } else {
        int n = net_host_count();
        char b[48];
        if (n == 0) {
          if (ni->sta) {
            lv_label_set_text(sc_status, "no computer found");
            lv_label_set_text(sc_empty,
                              "open AgentDeck on the PC\nsame WiFi · then Scan again");
          } else {
            lv_label_set_text(sc_status, "not on wifi yet");
            lv_label_set_text(sc_empty, "tap WiFi setup below");
          }
          show(sc_empty, true);
        } else {
          snprintf(b, sizeof(b), "%d computer%s found - tap one", n, n == 1 ? "" : "s");
          lv_label_set_text(sc_status, b);
          show(sc_empty, false);
        }

        PcHost h;
        for (int i = 0; i < NET_MAX_HOSTS; i++) {
          bool on = net_host_get(i, &h);
          show(sc_row[i], on);
          if (!on) continue;
          char name[NET_HOST_NAME];
          snprintf(name, sizeof(name), "%s", h.name);
          lv_label_set_text(sc_name[i], name);
          snprintf(b, sizeof(b), "%s", h.ip);
          lv_label_set_text(sc_ip[i], b);
        }
      }
    }
    return;
  }

  // ---- Quota ----（数据 60 秒才变一次，400ms 的节奏已经足够）
  if (view == UI_V_QUOTA && slow) apply_quota(m);

  // ---- Tasks ----
  if (view == UI_V_TASKS) {
    // 空列表约定：圆环中间永远写 nothing running，不写 OFFLINE。
    // 掉线只由顶栏胶囊说；以前 !linked 时把空态改成 OFFLINE，和说好的相反。
    // 有任务且真断线（60s 无帧）才把列表收起、中间改 OFFLINE。
    uint32_t age = m->last_rx ? (now - m->last_rx) : 0xFFFFFFFFUL;
    bool linked = age < 60000UL;

    if (!linked && m->total > 0) {
      show(list, false);
      show(arc, true);
      show(lb_proj, false);
      // 掉线两个字不在 Montserrat 里，跟胶囊同一套 font_mix，也用同一个词。
      lv_obj_set_style_text_font(lb_state, font_mix_20(), 0);
      lv_label_set_text(lb_state, "掉线");
      // 跟 state_hex(BS_OFF) 一样用红：掉线要刺眼，别跟 STALE 的灰混在一起
      lv_obj_set_style_text_color(lb_state, lv_color_hex(state_hex(BS_OFF)), 0);
      lv_label_set_text(lb_action, "");
      if (g_last_agg != BS_OFF) { ring_for(BS_OFF); g_last_agg = BS_OFF; }
    } else if (g_last_agg != m->agg || slow || m->total == 0 || !linked) {
      // total==0 / 刚从断线恢复：强制走 apply，把 OFFLINE 清回 nothing running
      ui_apply(m);
    }
  }

  // ---- Devices ----
  if (view == UI_V_DEVICES && slow) {
    char b[64];
    lv_label_set_text(dv_val[DV_WIFI],
        ni->sta ? ni->ssid : (ni->ap ? ni->ap_ssid : "disconnected"));
    lv_label_set_text(dv_val[DV_IP], ni->ip[0] ? ni->ip : "-");

    if (ni->sta && ni->rssi) snprintf(b, sizeof(b), "%d dBm", (int)ni->rssi);
    else                     snprintf(b, sizeof(b), "%s", "-");
    lv_label_set_text(dv_val[DV_RSSI], b);

    if (ni->batt == 255)     snprintf(b, sizeof(b), "%s", "-");
    else if (ni->charging)   snprintf(b, sizeof(b), "%u%% charging", (unsigned)ni->batt);
    else                     snprintf(b, sizeof(b), "%u%%", (unsigned)ni->batt);
    lv_label_set_text(dv_val[DV_BATT], b);

    lv_label_set_text(dv_val[DV_CLIENT],
        ni->paired ? (ni->client[0] ? ni->client : "desktop") : "none");

    if (ni->pushes == 0) fmt_ago(0xFFFFFFFF, b, sizeof(b));
    else                 fmt_ago(now - ni->last_push, b, sizeof(b));
    lv_label_set_text(dv_val[DV_PUSH], ni->pushes ? b : "none");
  }

  // ---- Settings ----
  if (view == UI_V_SETTINGS && slow) {
    char b[8];
    snprintf(b, sizeof(b), "%d", g_bright * 100 / 255);
    lv_label_set_text(st_pct, b);
  }
}

// ---------------------------------------------------------------------------
// 调试：控件树 dump（串口发 "#dump" 触发）
//
// 这块屏是 QSPI 只写、没有回读通道，板子上也没有摄像头，"截图"在硬件上不成立
// （lv_snapshot 要一张 480x480x2 = 460KB 的缓冲，比整个空闲堆还大）。所以换成
// 把控件树连几何一起打出来：重叠、越界、字号太小都能从坐标里算出来。
// ---------------------------------------------------------------------------
static const char *class_tag(lv_obj_t *o) {
  if (lv_obj_check_type(o, &lv_label_class))    return "label";
  if (lv_obj_check_type(o, &lv_img_class))      return "img";
  if (lv_obj_check_type(o, &lv_btn_class))      return "btn";
  if (lv_obj_check_type(o, &lv_slider_class))   return "slider";
  if (lv_obj_check_type(o, &lv_arc_class))      return "arc";
  if (lv_obj_check_type(o, &lv_line_class))     return "line";
  if (lv_obj_check_type(o, &lv_bar_class))      return "bar";
  if (lv_obj_check_type(o, &lv_chart_class))    return "chart";
  if (lv_obj_check_type(o, &lv_tileview_class)) return "tileview";
  return "obj";
}

// 字模里没有的字符，LVGL 8.4 会退到 lv_font_placeholder 画一个空心方块
// （LV_USE_FONT_PLACEHOLDER），屏上就是一个空框。这种缺字不报错、也不进
// 任何日志，只能靠肉眼在 480×480 上找 —— 所以 dump 时顺便把缺的字列出来。
static uint32_t u8_next(const char *s, int *i) {
  const unsigned char *p = (const unsigned char *)s + *i;
  uint32_t c = *p;
  if (c < 0x80) { *i += 1; return c; }
  int n;
  uint32_t v;
  if ((c & 0xE0) == 0xC0)      { n = 1; v = c & 0x1F; }
  else if ((c & 0xF0) == 0xE0) { n = 2; v = c & 0x0F; }
  else if ((c & 0xF8) == 0xF0) { n = 3; v = c & 0x07; }
  else { *i += 1; return 0xFFFD; }
  for (int k = 0; k < n; k++) {
    unsigned char cc = p[1 + k];
    if (cc == 0 || (cc & 0xC0) != 0x80) { *i += 1; return 0xFFFD; }
    v = (v << 6) | (cc & 0x3F);
  }
  *i += n + 1;
  return v;
}

static void dump_glyph_gaps(lv_obj_t *o) {
  const lv_font_t *f = lv_obj_get_style_text_font(o, LV_PART_MAIN);
  if (!f) f = LV_FONT_DEFAULT;
  const char *t = lv_label_get_text(o);
  if (!t || !t[0]) return;
  int i = 0;
  while (t[i]) {
    uint32_t cp = u8_next(t, &i);
    if (cp < 0x20 || cp == 0x7F || cp == 0xFFFD) continue;
    lv_font_glyph_dsc_t d;
    lv_memset_00(&d, sizeof(d));
    bool ok = lv_font_get_glyph_dsc(f, &d, cp, 0);
    if (!ok || d.is_placeholder)
      Serial.printf("! miss U+%04X in \"%s\"\n", (unsigned)cp, t);
  }
}

static void dump_one(lv_obj_t *o, int depth) {
  if (!o || depth > 12) return;
  lv_area_t a;
  lv_obj_get_coords(o, &a);

  char txt[56];
  txt[0] = 0;
  if (lv_obj_check_type(o, &lv_label_class)) {
    const char *t = lv_label_get_text(o);
    int k = 0;
    for (const char *s = t ? t : ""; *s && k < 44; s++) {
      unsigned char c = (unsigned char)*s;
      if (c == '\n')      txt[k++] = '/';
      else if (c == '"')  txt[k++] = '\'';
      else if (c >= 0x20) txt[k++] = (char)c;
    }
    txt[k] = 0;
  }

  char line[72];
  snprintf(line, sizeof(line), "%s %s %d,%d %dx%d",
           lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN) ? "H" : "-",
           class_tag(o),
           (int)a.x1, (int)a.y1,
           (int)lv_area_get_width(&a), (int)lv_area_get_height(&a));
  if (txt[0]) Serial.printf("%*s%s \"%s\"\n", depth * 2, "", line, txt);
  else        Serial.printf("%*s%s\n", depth * 2, "", line);

  if (lv_obj_check_type(o, &lv_label_class)) dump_glyph_gaps(o);

  uint32_t n = lv_obj_get_child_cnt(o);
  for (uint32_t i = 0; i < n; i++) dump_one(lv_obj_get_child(o, i), depth + 1);
}

// 测试用：起一次带动画的翻页（`#bench` 里量帧率用）。
// 真机上没法让用户配合"现在划一下"，只能自己动。
void ui_bench_swipe(void) {
  if (!tv || vis_n == 0) return;
  int cur = layout_col(ui_view());
  if (cur < 0) cur = 0;
  int next = (cur + 1) % vis_n;
  int v = vis[next];
  if (tiles[v]) lv_obj_set_tile(tv, tiles[v], LV_ANIM_ON);
}

void ui_debug_dump() {
  Serial.printf("#dump view=%d\n", ui_view());
  // 为什么把模型快照也印出来：串口 printf 在 CDC 缓冲满时会丢行，光靠日志
  // 判断"到底走没走到那个分支"不可靠；dump 是一次性抓的，塞在这里跑不掉。
  if (g_m) {
    Serial.printf("#st total=%u shown=%u agg=%u needs=%u\n",
                  (unsigned)g_m->total, (unsigned)g_m->shown,
                  (unsigned)g_m->agg, (unsigned)g_m->needs);
  }
  dump_one(lv_scr_act(), 0);
  lv_obj_t *top = lv_layer_top();
  if (top && lv_obj_get_child_cnt(top) > 0) {
    Serial.println("#layer_top");
    dump_one(top, 1);
  }
  Serial.println("#end");
}