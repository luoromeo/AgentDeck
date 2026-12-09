#pragma once

#include "model.h"

// 页面索引即 tileview 的列号。
// 最左边是喝水（一天里发生最多次的小事，抬手就能记一杯），往右是股票
// （扫一眼行情），再往右是额度和"电脑那边在干什么"。
// 配对成功落在 QUOTA 而不是最左页：用户最常问的是"额度还剩多少"。
#define UI_V_WATER     0
#define UI_V_STOCKS    1   // 原 POMO 列号；番茄钟已删
#define UI_V_QUOTA     2
#define UI_V_TASKS     3
#define UI_V_STATS     4
#define UI_V_DEVICES   5
#define UI_V_SETTINGS  6
#define UI_V_COUNT     7

// 配对页不在滑动序列里：未配对时它就是唯一一屏
#define UI_V_PAIR     9

void ui_init();
void ui_apply(const Buddy *m);
void ui_tick(const Buddy *m);   // 每 200ms：刷新计时、断连判定、电量

// 串口（USB CDC）收到一帧时由 main 调用。
// USB 也是真链路：桥接能直接把帧写进 CDC，这时不该逼着用户先配网 + 配对才给看界面。
void ui_note_serial(void);

// 切页。UI_V_PAIR 显示配对页（未配对），其它值滑到对应 tile。
// 目标页若不在可见序列，落到 home（再不行就序列第一页）。
void ui_go(int view);
int  ui_view();

// 电脑 st.pg / st.ph：应用功能页顺序 + home。SETTINGS 由固件钉尾，不要放进 pages。
// 与当前不同才重映射并写 NVS；非法/空序列直接忽略（保留上一版）。
void ui_layout_apply(const uint8_t *pages, uint8_t n, uint8_t home);

// 电脑 st.we：喝水提醒间隔（0/30/45/60 分钟）。入口在桥接，设备 SETTINGS 不再改。
void ui_water_set_every(uint8_t minutes);

// 用户点开了一条会话 → 取出待发的详情请求（sid），没有就返回 false。
// 由 net.cpp 在 /api/state 的响应里捎带回去：设备是纯 server，不主动连电脑。
bool ui_take_want(char *sid, unsigned n);

// 亮度（0~255）。UI 只管数值，实际推给面板由 main 注册回调。
typedef void (*ui_bright_cb)(int v);
void ui_on_brightness(ui_bright_cb cb);
int  ui_brightness();

// OTA 进度（0~100）：下载期间 net.cpp 用它刷新设置页那一行。
// 内部会顺手催一次 lv_timer_handler()——那段时间 loop 被卡住，不催就一直是 0%。
void ui_ota_progress(int pct);
// OTA 结果/提示的一句话（"installed - rebooting" / "update failed - see serial"）
void ui_ota_note(const char *msg);

// 调试：把当前屏幕上的控件树连几何一起打到串口（`#dump` 触发）。
// 这块屏是 QSPI 只写、没有回读，屏幕截图在硬件上不成立；控件树 + 坐标是能拿到的
// 唯一"照片"，重叠、越界、字号太小都能从坐标里直接算出来。见 §34。
void ui_debug_dump();

// 测试用：起一次带动画的翻页（`#bench` 用它量帧间隔）
void ui_bench_swipe(void);
