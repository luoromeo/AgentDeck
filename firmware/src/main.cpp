// AgentDeck · ESP32-C6-Touch-AMOLED-2.16
//
// 上电顺序（顺序错了表现为黑屏，且很难查）：
//   1. USB CDC -> 2. Wire -> 3. PMU(开 ALDO3) -> 4. 触摸 -> 5. 屏幕 QSPI -> 6. LVGL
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

static Buddy  g_model = {};
static uint32_t g_last_frame = 0;

// ---------------------------------------------------------------------------
// 串口行缓冲
// ---------------------------------------------------------------------------
static char   g_line[1536];
static size_t g_line_len = 0;
static uint32_t g_frames = 0, g_bad = 0;

static void poll_serial() {
  while (Serial.available() > 0) {
    int c = Serial.read();
    if (c < 0) break;
    if (c == '\n' || c == '\r') {
      if (g_line_len > 0) {
        g_line[g_line_len] = '\0';
        if (g_line[0] == '#') {
          // 调试命令：整行不参与协议解析，免得 "#dump" 被当成坏帧把 g_bad 抬高
          if (strcmp(g_line, "#dump") == 0) ui_debug_dump();
          else Serial.printf("#? %s\n", g_line);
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
static void rounder_cb(lv_disp_drv_t *drv, lv_area_t *area) {
  if (area->x1 % 2 != 0) area->x1--;
  if (area->y1 % 2 != 0) area->y1--;
  if (area->x2 % 2 == 0) area->x2++;
  if (area->y2 % 2 == 0) area->y2++;
}

static void flush_cb(lv_disp_drv_t *drv, const lv_area_t *area, lv_color_t *px) {
  uint32_t w = (uint32_t)(area->x2 - area->x1 + 1);
  uint32_t h = (uint32_t)(area->y2 - area->y1 + 1);

#if (LV_COLOR_16_SWAP != 0)
  gfx->draw16bitBeRGBBitmap(area->x1, area->y1, (uint16_t *)&px->full, w, h);
#else
  gfx->draw16bitRGBBitmap(area->x1, area->y1, (uint16_t *)&px->full, w, h);
#endif
  lv_disp_flush_ready(drv);
}

static void touch_cb(lv_indev_drv_t *drv, lv_indev_data_t *data) {
  int16_t xs[2] = {0, 0}, ys[2] = {0, 0};
  uint8_t n = touch.getPoint(xs, ys, 1);
  if (n > 0) {
    data->point.x = xs[0];
    data->point.y = ys[0];
    data->state = LV_INDEV_STATE_PR;
  } else {
    data->state = LV_INDEV_STATE_REL;
  }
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
  if (!gfx->begin()) {
    link_text("display: begin() failed");
  }
  gfx->setBrightness(180);
  bus->writeC8D8(0x36, 0xA0);   // 面板寄存器：设定扫描方向/像素格式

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
  Serial.printf("[lvgl] buf %ux2  free heap %u\n", (unsigned)px,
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

  lv_timer_handler();
  delay(3);
}
