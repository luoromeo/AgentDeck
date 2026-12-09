// 设备侧网络
//
// **方向与 esp32-pager 一致：设备是申请方，PC 是授权方。**
// 屏幕广播找电脑 → 选中一台 → 输入电脑上显示的 6 位码 → PC 校验后发令牌。
// 设备只存令牌的 SHA-256，用来校验后续推来的状态帧。
//
// 端点（本机对外提供，供 PC 推送）：
//   GET  /api/hello    自述信息（PC 配对后用它确认设备在线）
//   POST /api/state    X-Buddy-Token: <token>  状态帧
//   POST /api/revoke   X-Buddy-Token: <token>  电脑端解除配对
//   POST /api/wifi     {ssid, pwd}             设备侧配网（AP 模式下）
//
// 设备主动调用 PC：
//   UDP  255.255.255.255:8790  "AD_FIND_V1"  -> {name, ip, port, paired}
//   POST http://<pc>:<port>/pair/claim {code, device} -> {ok, token}
#pragma once

#include <stdint.h>
#include <stddef.h>

#define BUDDY_FW_VERSION "0.3.1"

// 广播后等 3 秒收应答
#define NET_SCAN_MS      3000UL
#define NET_MAX_HOSTS    4
#define NET_HOST_NAME    24

struct NetInfo {
  bool     sta;
  bool     ap;
  bool     mdns;
  char     ip[16];
  char     ssid[33];
  char     ap_ssid[33];
  int8_t   rssi;
  uint8_t  batt;         // 0~100，255 = 未知
  bool     charging;
  bool     paired;
  char     client[33];   // 配对的那台电脑的名字
  uint32_t client_at;
  uint32_t pushes;
  uint32_t last_push;
};

// 扫描到的一台电脑
struct PcHost {
  char     name[NET_HOST_NAME];
  char     ip[16];
  uint16_t port;
};

// 配网：扫到的一个热点
#define NET_MAX_AP 8
struct WifiAp {
  char     ssid[33];
  int8_t   rssi;
  bool     open;       // 无密码
  bool     saved;      // 就是当前存着的那一个
};

typedef void (*net_frame_cb)(const char *json, size_t len);
typedef void (*net_pair_cb)(bool paired);
// 提交配对码的结果：ok=false 时 msg 是给屏幕看的一句话
typedef void (*net_pair_done_cb)(bool ok, const char *msg);

// 在分配 LVGL/DMA 大块之前调用：只踢一脚 STA（读 NVS → WiFi.begin）。
// C6 无 PSRAM；UI 建完后再握手会 esp-aes OOM，表现为永远 status=6。
void net_wifi_early();

void net_begin();
void net_tick();

const NetInfo *net_info();
void net_set_battery(uint8_t pct, bool charging);

// OTA：电脑（桥接）把编译好的 firmware.bin 挂在 /fw.bin 上，并在状态帧里
// 广告地址（见 proto.cpp 的 ota / otv）。设备是拉的那一方：用户在设置页
// 点一下才拉，免得电脑一重编译就把屏刷一遍。
void net_ota_begin(const char *url, const char *stamp);
bool net_ota_busy();
const char *net_ota_installed();   // 上次刷成功的构建戳（空串 = 没刷过）

void net_on_frame(net_frame_cb cb);
void net_on_pair(net_pair_cb cb);
void net_on_pair_done(net_pair_done_cb cb);

// 开始一次广播扫描（异步，3 秒内收应答）
void net_scan_start();
bool net_scanning();
int  net_host_count();
bool net_host_get(int idx, PcHost *out);

// 选中第 idx 台电脑，并提交 6 位码（阻塞，最多约 6 秒）
// 只排队；真正的 HTTP claim 在 net_tick 里跑（别在 LVGL 回调里同步 POST）
void net_pair_submit(int idx, const char *code);

// 解除配对：清本地令牌，回扫描页
void net_unpair();

bool net_ap_mode();

// ---------------------------------------------------------------------------
// 配网（首次开机 / 换了路由器）
//
// 真机第一次开机是没有 WiFi 的，不能指望用户去连 AP 开网页填表单，
// 所以屏上直接做：扫热点 → 点一个 → 屏上键盘输密码 → 连。
// ---------------------------------------------------------------------------
void net_wifi_scan_start();
bool net_wifi_scanning();
bool net_wifi_scan_failed();     // 扫完了但失败（射频没起来），跟"附近真没热点"要分开说
int  net_wifi_ap_count();        // 已过滤 5GHz/隐藏网、按 SSID 去重、按信号排序后的条数
bool net_wifi_ap_get(int idx, WifiAp *out);

// 用这组账号密码去连。异步：结果看 net_wifi_stage()。
void net_wifi_apply(const char *ssid, const char *pwd);

// 0=没在连  1=正在连  2=连上了  3=失败
int  net_wifi_stage();
void net_wifi_stage_reset();
// stage==3 时：1 像密码错 / 2 找不到 SSID / 3 超时或其他（别一律骂密码）
int  net_wifi_fail_reason();

// 存着账号（升级/重启后自动连）
bool net_has_wifi();

// 用 NVS 里的账号再握手一次（无 WiFi 页的 Retry）。没存账号则空操作。
void net_wifi_retry();

// ---------------------------------------------------------------------------
// 离线时钟页：时间（NTP）+ 天气（open-meteo）
//
// 电脑不在的时候屏幕上总得有点有用的东西。时间必须由设备自己对 NTP，天气也必须
// 设备自己取——电脑关机了，谁也不能替它去问。
// 地点是电脑在状态帧里捎过来的（`wx` 字段），存 NVS；没给过就默认上海。
// 只在"电脑已经安静 30 秒"之后才去取：正常使用时不要去占用射频和 loop 时间。
// ---------------------------------------------------------------------------
#define WX_EVERY_MS   1800000UL   // 成功之后 30 分钟再取
#define WX_RETRY_MS   300000UL    // 失败之后 5 分钟再试（HTTPClient 会卡死 server）
#define WX_QUIET_MS   30000UL     // 电脑安静这么久才去取（也才可能显示时钟页）

struct WxInfo {
  bool     time_ok;    // NTP 对上过
  bool     ok;         // 有过一次成功的天气
  float    temp;       // 摄氏
  int      code;       // WMO weather_code（-1 = 不知道）
  uint32_t age_s;      // 距上次成功多少秒（没成功过 = 0xFFFFFFFF）
  char     city[24];
};

const WxInfo *net_wx();
// 立刻拉一次天气（`#wx` 调试 / 安静后的 tick）。成功则 wx.ok=true。
bool net_wx_fetch_now();

// 电脑捎来的地点；变了才落盘并立刻重取
void net_set_location(float lat, float lon, const char *city);

// 这个 SSID 就是存着的那一个时，把它原来的密码拷出来（屏幕键盘打长密码太痛苦）
bool net_wifi_saved_pwd(const char *ssid, char *out, size_t n);

