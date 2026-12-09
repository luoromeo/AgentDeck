// AgentDeck · ESP32-C6-Touch-AMOLED-2.16
//
// 上电顺序（顺序错了表现为黑屏，且很难查）：
//   1. USB CDC -> 2. Wire -> 3. PMU(开 ALDO3) -> 4. 触摸 -> 5. 屏幕 QSPI
//   -> 5.5 WiFi early STA（在 DMA/LVGL 占堆之前）-> 6. LVGL
//
// 这块 C6 板没有独立的 LCD_RST 脚：复位就是把 AXP2101 的 ALDO3 关掉再打开。
// 官方 Arduino 示例同样是先 Custom_PmicPortInit() 再 new DisplayPort()，
// 顺序反了屏就一直黑着。
//
// 引脚与电源顺序取自官方文档 + 官方 XiaoZhi 板级配置，不按规格表推理。

#include <Arduino.h>
#include <Wire.h>
#include <esp_heap_caps.h>
#include <esp_timer.h>
#include <lvgl.h>

#include "Arduino_GFX_Library.h"
#include "TouchDrvCSTXXX.hpp"
#include "XPowersLib.h"

#include "model.h"
#include "net.h"
#include "pin_config.h"
#include "proto.h"
#include "ui.h"

#include <Preferences.h>

static Arduino_DataBus *bus = nullptr;
static Arduino_CO5300  *gfx = nullptr;
static TouchDrvCST92xx  touch;
static XPowersAXP2101   pmu;

static lv_disp_draw_buf_t draw_buf;
static lv_color_t *buf1 = nullptr;
static lv_color_t *buf2 = nullptr;
#if BUDDY_DISP_ROT != 0
// 软件旋转暂存：和 LVGL 脏区缓冲同大。CO5300 不能硬件 90°，只能在这里转置。
static lv_color_t *rot_buf = nullptr;
#endif

static Buddy  g_model = {};
static uint32_t g_last_frame = 0;

// ---------------------------------------------------------------------------
// 串口行缓冲
// ---------------------------------------------------------------------------
// dt 帧带 ~1400 字 console；JSON 外壳再加一点，1536 会截断后静默丢帧。
static char   g_line[2560];
static size_t g_line_len = 0;
static uint32_t g_frames = 0, g_bad = 0;

static void bench_run();   // 定义在 loop() 上面

static void poll_serial() {
  while (Serial.available() > 0) {
    int c = Serial.read();
    if (c < 0) break;
    if (c == '\n' || c == '\r') {
      if (g_line_len > 0) {
        g_line[g_line_len] = '\0';
        if (g_line[0] == '#') {
          // 调试命令：整行不参与协议解析，免得 "#dump" 被当成坏帧把 g_bad 抬高
          if (strcmp(g_line, "#dump") == 0) {
            ui_debug_dump();
          } else if (strcmp(g_line, "#bench") == 0) {
            bench_run();
          } else if (strcmp(g_line, "#ota") == 0) {
            // 调试用：等同在设置页点一下「Update firmware」。
            // 真机没法远程点屏幕，而 OTA 这条路（拉流→写分区→重启）必须真跑一遍
            // 才算验证过 —— 一条串口命令比"让用户点一下然后猜"可靠。
            if (g_model.ota_url[0]) {
              Serial.printf("[ota] manual trigger %s\n", g_model.ota_url);
              net_ota_begin(g_model.ota_url, g_model.ota_ver);
            } else {
              Serial.println("[ota] no url yet: bridge 没广告 otv/ota，或还没收到帧");
            }
          } else if (strcmp(g_line, "#wx") == 0) {
            // 调试用：不等"电脑安静 30s"，立刻拉一次 open-meteo。
            // 时钟页 stuck 在 looking for weather 时，靠这条看是 DNS/HTTP/JSON 哪步挂了。
            bool ok = net_wx_fetch_now();
            Serial.printf("[wx] manual %s\n", ok ? "ok" : "fail");
          } else if (strcmp(g_line, "#wifiscan") == 0) {
            // 调试用：等同配网页点 Scan。走同一条 net_wifi_scan_start()，
            // 真机没法远程点屏幕，这条是验证"扫热点"唯一可靠办法。
            net_wifi_scan_start();
            uint32_t t0 = millis();
            while (net_wifi_scanning() && millis() - t0 < 10000) delay(50);
            int n = net_wifi_ap_count();
            Serial.printf("[wifi] done n=%d failed=%d\n", n,
                          (int)net_wifi_scan_failed());
            for (int i = 0; i < n && i < 12; i++) {
              WifiAp ap;
              if (!net_wifi_ap_get(i, &ap)) break;
              Serial.printf("  [%d] %s  %d dBm%s\n", i, ap.ssid, (int)ap.rssi,
                            ap.open ? " open" : "");
            }
          } else {
            Serial.printf("#? %s\n", g_line);
          }
        } else if (proto_feed(g_line, &g_model)) {
          g_frames++;
          g_last_frame = millis();
          ui_note_serial();      // 串口帧也算在线：不必先配网配对就能看界面
          ui_apply(&g_model);
        } else {
          g_bad++;
        }
        g_line_len = 0;
      }
    } else if (g_line_len < sizeof(g_line) - 1) {
      g_line[g_line_len++] = (char)c;
    } else {
      g_line_len = 0;   // 超长直接丢弃，避免把内存填满
    }
  }
}

// ---------------------------------------------------------------------------
// LVGL 显示
// ---------------------------------------------------------------------------
// 面板要求：重绘区域的起边向下取偶、止边向上取偶。
// 少了这个，QSPI 推屏会出现撕裂和花边。
// flush 统计：`#bench` 用它算帧间隔。平时只是几个加法。
static volatile uint32_t fl_n = 0, fl_us_sum = 0, fl_us_max = 0;

static void rounder_cb(lv_disp_drv_t *drv, lv_area_t *area) {
  if (area->x1 % 2 != 0) area->x1--;
  if (area->y1 % 2 != 0) area->y1--;
  if (area->x2 % 2 == 0) area->x2++;
  if (area->y2 % 2 == 0) area->y2++;
}

static void flush_cb(lv_disp_drv_t *drv, const lv_area_t *area, lv_color_t *px) {
  uint32_t w = (uint32_t)(area->x2 - area->x1 + 1);
  uint32_t h = (uint32_t)(area->y2 - area->y1 + 1);

  uint32_t ft0 = micros();
#if BUDDY_DISP_ROT == 0
# if (LV_COLOR_16_SWAP != 0)
  gfx->draw16bitBeRGBBitmap(area->x1, area->y1, (uint16_t *)&px->full, w, h);
# else
  gfx->draw16bitRGBBitmap(area->x1, area->y1, (uint16_t *)&px->full, w, h);
# endif
#else
  // 逻辑坐标 → 面板坐标。方屏 W=H，逆时针 90：(x,y)→(y, W-1-x)
  const int32_t W = LCD_WIDTH;
  int32_t dx1, dy1, dw, dh;
# if BUDDY_DISP_ROT == 3   // 逆时针 90°（往左）
  dx1 = area->y1;
  dy1 = W - 1 - area->x2;
  dw = (int32_t)h;
  dh = (int32_t)w;
  for (uint32_t row = 0; row < h; row++) {
    for (uint32_t col = 0; col < w; col++) {
      // dest 局部：(lx,ly)=(row, w-1-col)，行宽 = dw = h
      rot_buf[(size_t)(w - 1 - col) * (size_t)h + row] = px[row * w + col];
    }
  }
# elif BUDDY_DISP_ROT == 1   // 顺时针 90°
  dx1 = W - 1 - area->y2;
  dy1 = area->x1;
  dw = (int32_t)h;
  dh = (int32_t)w;
  for (uint32_t row = 0; row < h; row++) {
    for (uint32_t col = 0; col < w; col++) {
      rot_buf[(size_t)col * (size_t)h + (h - 1 - row)] = px[row * w + col];
    }
  }
# elif BUDDY_DISP_ROT == 2   // 180°
  dx1 = W - 1 - area->x2;
  dy1 = W - 1 - area->y2;
  dw = (int32_t)w;
  dh = (int32_t)h;
  for (uint32_t row = 0; row < h; row++) {
    for (uint32_t col = 0; col < w; col++) {
      rot_buf[(size_t)(h - 1 - row) * w + (w - 1 - col)] = px[row * w + col];
    }
  }
# else
#  error "BUDDY_DISP_ROT must be 0..3"
# endif
# if (LV_COLOR_16_SWAP != 0)
  gfx->draw16bitBeRGBBitmap(dx1, dy1, (uint16_t *)&rot_buf->full, dw, dh);
# else
  gfx->draw16bitRGBBitmap(dx1, dy1, (uint16_t *)&rot_buf->full, dw, dh);
# endif
#endif
  uint32_t fd = micros() - ft0;
  fl_n = fl_n + 1;
  fl_us_sum = fl_us_sum + fd;
  if (fd > fl_us_max) fl_us_max = fd;
  lv_disp_flush_ready(drv);
}

// ---------------------------------------------------------------------------
// 触摸：CST92xx 是"报告制"（读一次队列就空），LVGL 是"电平制"（每次问你现在按没按）
// ---------------------------------------------------------------------------
// 实测（2026-12-06，45 次真实按压的串口记录）暴露的规律：
//   真按压 60~140ms，按下期间两次报告之间的空档 ≤20ms（控制器约 10ms 一帧，很稳）；
//   但**松手之后约 25ms 会再来一帧坐落在同一坐标上的"按下"帧**，只持续 11~26ms。
//   （例：PR 102,195 → REL 26ms 后 → PR 102,195 持续 14ms → REL）
// 坐标一模一样到像素，人手指做不到，所以是控制器在抬起的帧之后又补发了一帧残留数据。
// LVGL 只认"按下→松开"，于是这一帧残留就变成了**第二次点击** —— 键盘上就是
// 一次按键输入两个字符。
//
// 三道闸（值都取自上面那份实测，不是拍的）：
//   TP_HOLD_MS      读到 0 之后仍当"手还在"，最多再等这么久。实测按下期间的空档 ≤20ms、
//                   残留帧在松手后 22~27ms 到，取 55ms 两者都覆盖；副作用是松手判定
//                   晚 55ms，人手感觉不到。
//   TP_MIN_PRESS_MS / TP_RELEASE_GAP  默认关（0）。它们看着更"安全"，其实都会误杀真实
//                   输入：实测有 22ms 的真实短按（读数周期 30ms 时一次按压可能只落到
//                   一帧），而人手快速连按两下同一个键的间隔可以短到 100ms 以内。
//                   残留帧既然已经被 TP_HOLD_MS 并进同一次按压，就不需要它们了。
//                   真遇到"隔很久才冒出来的幽灵点"再打开这两个，值从日志里定。
#define TP_TRACE        0     // 1 = 每次按下/松手打一行串口（调触摸时开）
#define TP_HOLD_MS      55
#define TP_MIN_PRESS_MS 0
#define TP_RELEASE_GAP  0

static uint32_t tp_last_report_ms;   // 最近一次真的读到坐标的时刻
static int16_t  tp_x, tp_y;          // 最近一次坐标（保持期间一直报同一个点）
static bool     tp_raw;              // 原始：手在屏上（报告 + 保持窗口）
static bool     tp_down;             // 上一轮报给 LVGL 的状态
static uint32_t tp_press_ms;         // 这次按下的起点
static uint32_t tp_rel_ms;           // 上次报给 LVGL 的松手时刻
static uint32_t tp_blank_max;        // 诊断：这次按下期间最长空档

static void activity();   // 息屏逻辑在下面（on_bright 之后），这里先声明

static void touch_cb(lv_indev_drv_t *drv, lv_indev_data_t *data) {
  int16_t xs[2] = {0, 0}, ys[2] = {0, 0};
  uint8_t n = touch.getPoint(xs, ys, 1);
  uint32_t now = millis();

  if (n > 0) {
    if (tp_raw) {
      uint32_t gap = now - tp_last_report_ms;
      if (gap > tp_blank_max) tp_blank_max = gap;
    }
    // getPoint 已经按 MADCTL 原朝向映射到面板坐标；软件旋转后要再反变换，
    // 否则点到的是旋转前的位置（往左 90° 时横滑会变成竖滑）。
    int16_t px = xs[0], py = ys[0];
#if BUDDY_DISP_ROT == 3
    tp_x = (int16_t)(LCD_WIDTH - 1 - py);
    tp_y = px;
#elif BUDDY_DISP_ROT == 1
    tp_x = py;
    tp_y = (int16_t)(LCD_HEIGHT - 1 - px);
#elif BUDDY_DISP_ROT == 2
    tp_x = (int16_t)(LCD_WIDTH - 1 - px);
    tp_y = (int16_t)(LCD_HEIGHT - 1 - py);
#else
    tp_x = px;
    tp_y = py;
#endif
    tp_last_report_ms = now;
  }

  bool raw = (n > 0) || (tp_raw && (now - tp_last_report_ms) < (uint32_t)TP_HOLD_MS);
  if (raw && !tp_raw) {          // 原始按下：开始候选
    tp_press_ms = now;
    tp_blank_max = 0;
    activity();                  // 息屏时点一下就是"我要看"，顺手唤醒
  }
  tp_raw = raw;

  bool down;
  if (!raw) {
    down = false;
  } else if (now - tp_rel_ms < (uint32_t)TP_RELEASE_GAP) {
    down = false;                // 刚松手：残留帧 / 抖动，整段吞掉
  } else {
    down = (now - tp_press_ms) >= (uint32_t)TP_MIN_PRESS_MS;
  }

#if TP_TRACE
  if (down != tp_down) {
    if (down) {
      Serial.printf("[tp] t=%lu PR x=%d y=%d\n", (unsigned long)now, tp_x, tp_y);
    } else {
      Serial.printf("[tp] t=%lu REL held=%lu blank_max=%lu\n", (unsigned long)now,
                    (unsigned long)(now - tp_press_ms), (unsigned long)tp_blank_max);
    }
  }
#endif

  if (tp_down && !down) tp_rel_ms = now;   // 只记录真的报出去的松手
  tp_down = down;

  data->point.x = tp_x;
  data->point.y = tp_y;
  data->state = down ? LV_INDEV_STATE_PR : LV_INDEV_STATE_REL;
}

static void tick_cb(void *arg) { lv_tick_inc(2); }

static void ui_timer_cb(lv_timer_t *t) {
  (void)t;
  ui_tick(&g_model);
}

// ---------------------------------------------------------------------------
// 网络侧的接缝
// ---------------------------------------------------------------------------
static void on_net_frame(const char *json, size_t len) {
  (void)len;
  if (proto_feed(json, &g_model)) {
    g_frames++;
    g_last_frame = millis();
    ui_apply(&g_model);
  } else {
    g_bad++;
  }
}

// 配上了就直接进 Sessions —— 用户接下来想看的就是这个。
// 被解除时回到配对页，因为那是当下唯一有意义的一屏。
static void on_net_pair(bool paired) {
  ui_go(paired ? UI_V_QUOTA : UI_V_PAIR);
}

static void on_bright(int v) { if (gfx) gfx->setBrightness((uint8_t)v); }

// ---------------------------------------------------------------------------
// 电源键（KEY = GPIO10）与息屏
//
// PWR 那颗键归 AXP2101 管：接电默认开机、长按断电、单击开机，固件插不上手。
// 能自定义的是旁边这颗 KEY，这里给它两个动作：
//   短按  → 息屏 / 点亮（半夜想看一眼时间，不想整屏亮起来刺眼）
//   长按 1.5s → 干净关机（pmu.shutdown()；插着 USB 时关不掉，会重新上电）
//
// 息屏不是只把亮度调 0：面板在 0 亮度下照样吃电，而且 LVGL 还在按脏区推屏。
// 所以息屏时把背光降到 0，并把 loop 里的 lv_timer_handler 降到 ~8Hz
// （不能彻底停：触摸读取在 LVGL 的 indev 里，停了就永远点不亮）。
// ---------------------------------------------------------------------------
#define KEY_HOLD_MS     1500
// 不要自动灭屏：这块屏是桌面看板，插电/电池都该一直亮着。
// 想歇着就短按 KEY 手动息屏；以前电池 5 分钟无人碰就灭，看着像"自己睡了"。

static bool     g_pmu_ok = false;
static bool     scr_on = true;
static uint32_t act_at = 0;      // 最后一次"有人在用"的时刻（唤醒统计用）
static bool     key_low = false;
static uint32_t key_at = 0;
static bool     key_fired = false;

static void screen_set(bool on) {
  if (on == scr_on) return;
  scr_on = on;
  if (on) {
    if (gfx) gfx->setBrightness((uint8_t)ui_brightness());
    lv_timer_handler();          // 把灭屏这段攒下的脏区一次性推出去
  } else {
    if (gfx) gfx->setBrightness(0);
  }
  Serial.printf("[pwr] screen %s\n", on ? "on" : "off");
}

static void activity() {
  act_at = millis();
  if (!scr_on) screen_set(true);
}

static void key_tick() {
  uint32_t now = millis();
  int lv = digitalRead(PIN_KEY);

  if (lv == LOW) {
    if (!key_low) {
      key_low = true;
      key_at = now;
    }
    // 长按：关机。pmu.shutdown() 之后主循环不会再走，所以先灭屏再关。
    if (!key_fired && now - key_at >= KEY_HOLD_MS) {
      key_fired = true;
      Serial.println("[pwr] key hold -> shutdown");
      if (gfx) gfx->setBrightness(0);
      delay(150);
      if (g_pmu_ok) pmu.shutdown();
      delay(300);
      ESP.restart();             // shutdown 失败（插着 USB）时的兜底
    }
  } else if (key_low) {
    key_low = false;
    if (!key_fired && now - key_at >= 20) {
      screen_set(!scr_on);
      act_at = now;
    }
  }

  // 故意不做"空闲自动灭屏"。看板用途下自动睡比省那一点电更烦。
}

// 从设置页清掉 WiFi 凭证：下次上电直接进配网热点
void buddy_forget_wifi() {
  Preferences p;
  p.begin("buddy", false);
  p.remove("ssid");
  p.remove("pwd");
  p.end();
  delay(120);
  ESP.restart();
}

// ---------------------------------------------------------------------------
static void link_text(const char *s) {
  Serial.println();
  Serial.println("  AgentDeck · AMOLED 2.16");
  Serial.printf("  %s\n", s);
  Serial.println("  waiting for bridge frames on USB CDC");
  Serial.println();
}

void setup() {
  Serial.begin(115200);
  delay(200);

  Wire.begin(IIC_SDA, IIC_SCL);

  // PMU：读电量/充电态（设备页要用），同时给面板供电与复位。
  // S3 版面板有自己的 RST 脚；C6 版没有，ALDO3 就是它的电源+复位开关 ——
  // 官方 Arduino 示例也是先 Custom_PmicPortInit() 再 new DisplayPort()。
  bool pmu_ok = pmu.begin(Wire, AXP2101_SLAVE_ADDRESS, IIC_SDA, IIC_SCL);
  g_pmu_ok = pmu_ok;
  if (!pmu_ok) {
    link_text("pmu: not found (continuing)");
  } else {
    pmu.enableBattDetection();
    pmu.enableBattVoltageMeasure();
    pmu.setALDO1Voltage(3300);
    pmu.setALDO2Voltage(3300);   // 功放供电，本期不发声也要先立起来
    pmu.setALDO3Voltage(3300);   // 屏幕
    pmu.setALDO4Voltage(3300);
  }

  // 电源键：KEY 按下接地（内部上拉）。读完立刻记一次"有人在用"，
  // 免得开机那一刻 act_at 还是 0，5 分钟后立刻自动灭屏。
  pinMode(PIN_KEY, INPUT_PULLUP);
  act_at = millis();
  Serial.printf("[pwr] pmu=%d key=%d\n", (int)pmu_ok, digitalRead(PIN_KEY));

#if BUDDY_LCD_RST_VIA_PMU
  // 面板复位：断电 -> 上电 -> 等面板内部稳压和初始化
  if (pmu_ok) {
    pmu.disableALDO3();
    delay(120);
    pmu.enableALDO3();
    delay(120);
  }
#endif

  // 触摸：先 begin 再设坐标映射，顺序反了会拿到未初始化的轴
  touch.setPins(TP_RST, TP_INT);
  bool has_touch = touch.begin(Wire, CST92XX_SLAVE_ADDRESS, IIC_SDA, IIC_SCL);
  if (has_touch) {
    touch.setMaxCoordinates(LCD_WIDTH, LCD_HEIGHT);
    touch.setSwapXY(true);
    touch.setMirrorXY(true, false);
  }

  // 屏幕（C6 上 RST 为 -1：复位已经在上面用 ALDO3 做过了）
  bus = new Arduino_ESP32QSPI(LCD_CS, LCD_SCLK, LCD_SDIO0, LCD_SDIO1, LCD_SDIO2, LCD_SDIO3);
  gfx = new Arduino_CO5300(bus, LCD_RESET, 0 /*rotation*/, LCD_WIDTH, LCD_HEIGHT, 0, 0, 0, 0);
  if (!gfx->begin(BUDDY_QSPI_HZ)) {
    link_text("display: begin() failed");
  }
  gfx->setBrightness(180);
  bus->writeC8D8(0x36, 0xA0);   // 面板寄存器：设定扫描方向/像素格式

  // WiFi 必须赶在 DMA/LVGL 大块分配之前踢 STA。
  // 日志实证：UI 建完再握手 → esp-aes Failed to allocate memory，永远 status=6。
  // 这里最多黑屏等 20s，换来握手时内部堆还是整块的。
  net_wifi_early();

  // LVGL 缓冲：QSPI 推屏的源地址必须在内部 RAM。
  // C6 没有 PSRAM（512KB SRAM 塞不下整屏 450KB），只能给 1/10 屏；
  // S3 有 8MB PSRAM 富余，给 1/5 屏，脏区推送更连贯。
  const uint32_t px = (uint32_t)LCD_WIDTH * LCD_HEIGHT / BUDDY_FB_DIV;
  buf1 = (lv_color_t *)heap_caps_malloc(px * sizeof(lv_color_t), MALLOC_CAP_DMA);
  buf2 = (lv_color_t *)heap_caps_malloc(px * sizeof(lv_color_t), MALLOC_CAP_DMA);
  if (!buf1 || !buf2) {
    link_text("lvgl: DMA buffer alloc failed");
    while (true) delay(1000);
  }
#if BUDDY_DISP_ROT != 0
  // 旋转缓冲不必 DMA：只是 CPU 转置后再交给 draw16bit*；内部 RAM 即可。
  rot_buf = (lv_color_t *)heap_caps_malloc(px * sizeof(lv_color_t), MALLOC_CAP_INTERNAL);
  if (!rot_buf) {
    link_text("lvgl: rot buffer alloc failed");
    while (true) delay(1000);
  }
#endif
  Serial.printf("[lvgl] buf %ux2 rot=%d free heap %u\n", (unsigned)px,
                (int)BUDDY_DISP_ROT,
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_DMA));

  lv_init();
  lv_disp_draw_buf_init(&draw_buf, buf1, buf2, px);

  static lv_disp_drv_t disp_drv;
  lv_disp_drv_init(&disp_drv);
  disp_drv.hor_res = LCD_WIDTH;
  disp_drv.ver_res = LCD_HEIGHT;
  disp_drv.flush_cb = flush_cb;
  disp_drv.rounder_cb = rounder_cb;
  disp_drv.draw_buf = &draw_buf;
  lv_disp_drv_register(&disp_drv);

  if (has_touch) {
    static lv_indev_drv_t indev_drv;
    lv_indev_drv_init(&indev_drv);
    indev_drv.type = LV_INDEV_TYPE_POINTER;
    indev_drv.read_cb = touch_cb;
    lv_indev_drv_register(&indev_drv);
  }

  const esp_timer_create_args_t tick_args = {.callback = &tick_cb, .name = "lv_tick"};
  esp_timer_handle_t tick_timer = nullptr;
  esp_timer_create(&tick_args, &tick_timer);
  esp_timer_start_periodic(tick_timer, 2000);   // 2ms

  ui_init();
  ui_on_brightness(on_bright);

  lv_timer_create(ui_timer_cb, 200, nullptr);

  g_model.last_rx = 0;   // 启动即视为断连，收到第一帧才亮
  ui_apply(&g_model);

  net_on_frame(on_net_frame);
  net_on_pair(on_net_pair);
  net_begin();

  // 没有落盘令牌 = 这台设备还没被谁认领，开机就该是配对码。
  // 有令牌就直接进 Sessions —— 插电即用，不需要任何操作。
  ui_go(net_info()->paired ? UI_V_QUOTA : UI_V_PAIR);

  link_text("ready");
}

// 渲染测速：整屏重绘一次要多久（= 翻页动画每帧的成本），再起一次真动画量帧间隔。
// 改 QSPI 时钟前后各跑一次就有对比 —— 屏幕不能回读，只能靠这种自测拿数据。
static void bench_run() {
  // 先空刷一次：第一遍要解码字形，算进去会偏大
  lv_obj_invalidate(lv_scr_act());
  lv_refr_now(NULL);

  uint32_t t0 = micros();
  lv_obj_invalidate(lv_scr_act());
  lv_refr_now(NULL);
  uint32_t full = micros() - t0;

  fl_n = 0; fl_us_sum = 0; fl_us_max = 0;
  uint32_t t1 = micros();
  ui_bench_swipe();
  // 一直跑到"连续 40ms 没有再推屏"为止：这才是手指抬起后画面停稳的用时。
  uint32_t guard = millis();
  uint32_t last_flush = millis();
  uint32_t frames_at_settle = 0, settle_ms = 0;
  while (millis() - guard < 1500) {
    uint32_t before = fl_n;
    lv_timer_handler();
    if (fl_n != before) last_flush = millis();
    if (millis() - last_flush > 40) {
      settle_ms = millis() - guard;
      frames_at_settle = fl_n;
      break;
    }
    delay(1);
  }
  uint32_t span = micros() - t1;
  Serial.printf("[bench] full %lu us (%.1f fps) | anim %lu frames / settle %lu ms / total %lu us, avg %lu us, max %lu us\n",
                (unsigned long)full, full ? 1000000.0f / (float)full : 0.0f,
                (unsigned long)(frames_at_settle ? frames_at_settle : fl_n),
                (unsigned long)settle_ms, (unsigned long)span,
                (unsigned long)(fl_n ? fl_us_sum / fl_n : 0),
                (unsigned long)fl_us_max);
}

void loop() {
  poll_serial();
  net_tick();

  // 电量每 5 秒读一次：PMU 的 ADC 自己也在轮询，读太勤会互相抢总线
  static uint32_t batt_at = 0;
  if (millis() - batt_at > 5000) {
    batt_at = millis();
    uint8_t pct = pmu.getBatteryPercent();
    if (pct <= 100) net_set_battery(pct, pmu.isCharging());
  }

  key_tick();

  // 息屏时降频重绘（见 PWR_BLOCK 的注释：不能彻底停，触摸唤醒靠这口饭）
  static uint32_t lv_at = 0;
  if (scr_on || millis() - lv_at > 120) {
    lv_at = millis();
    lv_timer_handler();
  }
  delay(3);
}
