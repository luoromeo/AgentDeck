#pragma once
#include <stdint.h>
#include <string.h>
#include <math.h>

// 屏上一屏最多放 4 个会话，多出来的折成 "+N"
#define BUDDY_MAX_SESSIONS 4
// 长度按 UTF-8 字节算：一个汉字 3 字节，桥接侧按字符截断（标签 20 字、详情 40 字），
// 所以缓冲要给到 3 倍，否则中文标题会被从中间劈开。
#define BUDDY_LABEL_LEN  64
#define BUDDY_ACTION_LEN 16
#define BUDDY_DETAIL_LEN 128
#define BUDDY_MODEL_LEN  40
// 详情页 console：可滚动，最多 24 行。点开才回一帧 dt。
// 24 × ~55 字 + 换行 ≈ 1400；跟 bridge DETAIL_LOG_CHARS / LOG_LINES 对齐。
#define BUDDY_DETAIL_LOG_N  24
#define BUDDY_DETAIL_TEXT   1400
// 会话 id：桥接只发前 8 位（够区分一屏 4 条），这里留一点余量
#define BUDDY_SID_LEN 12

// 配额卡：一屏放 4 家（cursor / workbuddy / dsh / 备用）
#define BUDDY_MAX_QUOTA 4
#define BUDDY_QNAME_LEN 14
#define BUDDY_QVAL_LEN  20
#define BUDDY_QSUB_LEN  28

// 走势线样本：每 15 秒记一个点，留 40 个 = 最近 10 分钟。
// 与 bridge/quota.py 的 HIST_N/HIST_SEC、virtual_screen.html 的 Q_HIST 必须是同一个数，
// 否则网页预览上的线和真机对不上。
#define BUDDY_HIST_N    40
#define BUDDY_HIST_MS   15000UL

// 电脑安静多久之后整屏换成时钟页；点一下可以先看回列表，这么久之后自己再出现。
#define BUDDY_CLOCK_MS  120000UL
#define BUDDY_SNOOZE_MS 60000UL

// 状态枚举必须与 bridge 的 S_* / 虚拟屏的 C 表一致。
// BS_STALE：会话还在、只是一阵没事件——以前不认识 "stale" 会掉进 default→OFFLINE，
// 用户以为掉线了；其实只是安静了。
enum BState : uint8_t {
  BS_OFF = 0,
  BS_IDLE,
  BS_THINK,
  BS_WORK,
  BS_WAIT,
  BS_DONE,
  BS_ERR,
  BS_STALE,
};

struct Session {
  char     sid[BUDDY_SID_LEN];   // 桥接分配的短 id，点开详情时用它说明"看哪一条"
  char     agent[4];             // 哪家 agent：ds / cu / wb（列表按它分组）
  char     label[BUDDY_LABEL_LEN];
  char     action[BUDDY_ACTION_LEN];
  char     detail[BUDDY_DETAIL_LEN];
  char     model[BUDDY_MODEL_LEN];
  uint8_t  st;
  uint16_t steps;
  uint32_t elapsed;   // 秒
};

// 一条配额：pct < 0 表示"没有分母"（余额型），进度条留空
struct Quota {
  char     name[BUDDY_QNAME_LEN];
  char     value[BUDDY_QVAL_LEN];
  char     sub[BUDDY_QSUB_LEN];
  int8_t   pct;
};

// 股票行：price/pct 用 NAN 表示缺行情（全失败或该码拉不到），UI 画成 "—"
#define BUDDY_MAX_STOCKS  24
#define BUDDY_SCODE_LEN   12
#define BUDDY_SNAME_LEN   16
// 分时抽稀上限 / 日K 根数：跟桥接 CHART_* 对齐，别把 ArduinoJson 堆顶爆
#define BUDDY_SKD_PTS     120
#define BUDDY_SKD_BARS    24
#define BUDDY_SKD_ERR_LEN 24

struct StockRow {
  char  code[BUDDY_SCODE_LEN];
  char  name[BUDDY_SNAME_LEN];
  float price;
  float pct;
};

struct SkdPoint {
  int16_t t;   // hhmm
  float   p;
};

struct SkdBar {
  float    o, h, l, c;
  uint32_t t;   // YYYYMMDD，日K 横轴刻度用；0=未知
};

struct Buddy {
  Session  s[BUDDY_MAX_SESSIONS];
  uint8_t  total;     // 实际会话数（可能大于显示数）
  uint8_t  shown;     // 实际填进数组的数量
  uint8_t  needs;     // 处于 wait 的会话数
  uint8_t  errs;
  uint8_t  agg;       // 聚合状态
  uint32_t seq;
  uint32_t last_rx;   // millis()

  Quota    q[BUDDY_MAX_QUOTA];
  uint8_t  qn;        // 实际配额条数（0 = 桥接还没采到）

  // OTA：电脑在每帧里广告自己挂的固件地址（ota）和这一版的构建戳（otv）。
  // 设备只在用户点「Update firmware」时才去拉；otv 用来判断"是不是已经最新"。
  // 都是桥接的可选键，老桥接不发 → 空串 → 设置页显示 no computer。
  char     ota_url[96];
  char     ota_ver[20];

  // 走势线：每个样本存四家的 pct，-1 表示当时没采到（或没有分母）。
  // 40×4 = 160 字节，比一条图表的开销小得多，所以放模型里而不是另开缓存。
  int8_t   hist[BUDDY_MAX_QUOTA][BUDDY_HIST_N];
  uint8_t  hist_n;    // 已有样本数
  uint32_t hist_at;   // 上次打点 millis()

  // 详情页：只在用户点开某条会话时才有内容（电脑回一帧 dt）。
  // d_seq 每收到一帧 dt 就 +1，界面靠它判断"又点了一次"——关掉之后同一条会话
  // 还能再点开，否则 sid 没变就永远不会重新弹出来。
  bool     d_on;
  uint16_t d_seq;
  char     d_sid[BUDDY_SID_LEN];
  char     d_label[BUDDY_LABEL_LEN];
  char     d_action[BUDDY_ACTION_LEN];
  char     d_status[12];
  char     d_text[BUDDY_DETAIL_TEXT];
  char     d_model[BUDDY_MODEL_LEN];
  char     d_note[BUDDY_DETAIL_LEN];
  uint16_t d_step;
  uint32_t d_elapsed;

  // 股票页：sk_on=false 表示桥接还没带过 sk（旧固件/冷启动），别画假数。
  bool     sk_on;
  bool     sk_stale;
  StockRow sk_ix[2];
  uint8_t  sk_wn;
  StockRow sk_w[BUDDY_MAX_STOCKS];

  // 自选分时/日K：点开才有（skd 帧）。skd_seq 每帧 +1，UI 靠它重画。
  bool     skd_on;
  uint16_t skd_seq;
  char     skd_code[BUDDY_SCODE_LEN];
  char     skd_name[BUDDY_SNAME_LEN];
  float    skd_price;
  float    skd_pct;
  float    skd_prev;   // 昨收；分时 0 轴。NAN=未知
  char     skd_mode;   // 'm' / 'k'
  char     skd_err[BUDDY_SKD_ERR_LEN];
  uint16_t skd_pn;
  SkdPoint skd_pts[BUDDY_SKD_PTS];
  uint8_t  skd_bn;
  SkdBar   skd_bars[BUDDY_SKD_BARS];
};

inline uint8_t state_from(const char *v) {
  if (!v) return BS_OFF;
  if (!strcmp(v, "idle"))  return BS_IDLE;
  if (!strcmp(v, "think")) return BS_THINK;
  if (!strcmp(v, "work"))  return BS_WORK;
  if (!strcmp(v, "wait"))  return BS_WAIT;
  if (!strcmp(v, "done"))  return BS_DONE;
  if (!strcmp(v, "err"))   return BS_ERR;
  if (!strcmp(v, "stale")) return BS_STALE;
  return BS_OFF;
}

inline const char *state_word(uint8_t st) {
  switch (st) {
    case BS_IDLE:  return "IDLE";
    case BS_THINK: return "THINKING";
    case BS_WORK:  return "WORKING";
    case BS_WAIT:  return "NEEDS YOU";
    case BS_DONE:  return "DONE";
    case BS_ERR:   return "ERROR";
    case BS_STALE: return "安静";
    default:       return "OFFLINE";
  }
}

// idle 蓝 / think 紫 / work 青 / wait 琥珀 / done 绿 / err+off 红。
// 「安静」用次要灰 #9CA3AF，不用 #4B5563：状态词自己要能读，
// 安静靠「不是青、也不是琥珀」跟在跑 / 等你分开。掉线是另一件事，看顶栏胶囊。
inline uint32_t state_hex(uint8_t st) {
  switch (st) {
    case BS_IDLE:  return 0x3B82F6;
    case BS_THINK: return 0xA855F7;
    case BS_WORK:  return 0x22D3EE;
    case BS_WAIT:  return 0xF59E0B;
    case BS_DONE:  return 0x22C55E;
    case BS_ERR:   return 0xEF4444;
    case BS_STALE: return 0x9CA3AF;
    default:       return 0xEF4444;
  }
}
