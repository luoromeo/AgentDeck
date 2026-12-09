#pragma once

// 选分支要靠 CONFIG_IDF_TARGET_*，它来自 sdkconfig.h。有些 .cpp 先包含本文件、
// 后包含 Arduino.h，所以这里自己把 sdkconfig.h 拉进来，别依赖包含顺序。
#if __has_include(<sdkconfig.h>)
#include <sdkconfig.h>
#endif

// 微雪 AMOLED-2.16 系列的引脚定义 —— 这里两代板都支持，编译期按目标芯片选。
//
// 为什么分支：微雪出过两块长得几乎一样的板子，外设相同、脚位完全不同，
// 官方明确说固件不可互换：
//
//   ESP32-S3-Touch-AMOLED-2.16（双麦款）  I2C 14/15  触摸 11/40  屏 RST 39  QSPI 12/38
//   ESP32-C6-Touch-AMOLED-2.16            I2C 7/8    触摸 5/11   屏 RST 由 PMIC ALDO3 控  QSPI 15/0
//
// 两组数都取自各自官方 Arduino 示例的 pin_config.h / 官方 XiaoZhi 板级配置，
// 不按规格表推理 —— 规格表只写"QSPI 7 个脚"，不标哪只是 SCLK 哪只是 RST。

// 由 platformio.ini 的 env 决定目标芯片，CONFIG_IDF_TARGET_* 来自 sdkconfig.h
#if defined(CONFIG_IDF_TARGET_ESP32C6)

  // ---------------- ESP32-C6（无 PSRAM，512KB SRAM） ----------------
  #define BUDDY_BOARD_NAME  "ESP32-C6-Touch-AMOLED-2.16"
  #define BUDDY_CHIP_LABEL  "ESP32-C6 / AMOLED 2.16 / 480x480"
  #define BUDDY_LCD_RST_VIA_PMU 1        // 屏没有 RST 脚，靠 ALDO3 断电复位

  #define LCD_SDIO0  1
  #define LCD_SDIO1  2
  #define LCD_SDIO2  3
  #define LCD_SDIO3  4
  #define LCD_SCLK   0
  #define LCD_CS     15
  #define LCD_RESET  (-1)
  #define LCD_WIDTH  480
  #define LCD_HEIGHT 480

  #define IIC_SDA 8
  #define IIC_SCL 7
  #define TP_INT  5
  #define TP_RST  11

  #define PIN_BOOT 9
  #define PIN_KEY  10

  // 没有 PSRAM：整屏 450KB 放不下。原先 1/10 在 UI 建完后内部堆只剩 ~8KB，
  // 配对 HTTP / UDP 应答都会 OOM（甚至 LVGL 回调里跑 HTTPClient 直接栈崩重启）。
  // 1/12 大约多挤出 ~23KB 给 lwIP，翻页仍靠脏矩形，观感可接受。
  #define BUDDY_FB_DIV 12

  // QSPI 时钟。整屏 480x480x2B = 450KB，40MHz 四线 = 20MB/s，光传输就 23ms ——
  // 这就是"翻页不顺"的根。80MHz 能砍一半，但要看板子走线撑不撑得住（撑不住
  // 就是雪花/撕裂），所以做成一个可调的数，靠实测决定。
  #define BUDDY_QSPI_HZ 80000000

#elif defined(CONFIG_IDF_TARGET_ESP32S3)

  // ---------------- ESP32-S3（S3R8，8MB PSRAM） ----------------
  #define BUDDY_BOARD_NAME  "ESP32-S3-Touch-AMOLED-2.16"
  #define BUDDY_CHIP_LABEL  "ESP32-S3 / AMOLED 2.16 / 480x480"
  #define BUDDY_LCD_RST_VIA_PMU 0        // 有自己的 RST 脚

  #define LCD_SDIO0  4
  #define LCD_SDIO1  5
  #define LCD_SDIO2  6
  #define LCD_SDIO3  7
  #define LCD_SCLK   38
  #define LCD_CS     12
  #define LCD_RESET  39
  #define LCD_WIDTH  480
  #define LCD_HEIGHT 480

  #define IIC_SDA 15
  #define IIC_SCL 14
  #define TP_INT  11
  #define TP_RST  40

  #define PIN_KEY  18

  // PSRAM 富余，缓冲给到 1/5 屏，脏区推送更连贯
  #define BUDDY_FB_DIV 5
  #define BUDDY_QSPI_HZ 40000000

#else
  #error "不支持的芯片：只写了 ESP32-C6 和 ESP32-S3 的脚位"
#endif

// 显示朝向。CO5300 的 MADCTL 只有镜像、没有行列交换，90°/270° 必须在
// flush 里软件转置像素（见 main.cpp）。方屏 480×480，转完分辨率不变。
//   0 = 出厂原样
//   1 = 顺时针 90°
//   2 = 180°
//   3 = 逆时针 90°（往左转，方便桌面竖着摆）
#ifndef BUDDY_DISP_ROT
#define BUDDY_DISP_ROT 3
#endif

// ---- 音频（本期固件不用，留着备查）----
// C6:   I2S MCLK 19 / BCLK 20 / DIN 21 / LRCK 22 / DOUT 23，功放使能走 ALDO2
// S3:   见下方旧注释，官方示例为 ES7210 双麦 + ES8311
