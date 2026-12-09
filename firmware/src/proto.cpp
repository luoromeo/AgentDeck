#include "proto.h"

#include <ArduinoJson.h>

#include "net.h"
#include "ui.h"

// st.pg / st.ph 用全小写全名，跟 pages.json 一致；未知 id 丢掉。
static int page_id_from(const char *s) {
  if (!s || !s[0]) return -1;
  if (!strcmp(s, "water"))   return UI_V_WATER;
  if (!strcmp(s, "stocks"))  return UI_V_STOCKS;
  if (!strcmp(s, "quota"))   return UI_V_QUOTA;
  if (!strcmp(s, "tasks"))   return UI_V_TASKS;
  // "stats" 已下线：旧 pages.json 里若还带着就丢掉，别映射到错页
  if (!strcmp(s, "devices")) return UI_V_DEVICES;
  return -1;
}

// 只保留 ASCII 可打印字符：字体没有 CJK 字形，混进去就是一堆方块。
// 设计上《全英文界面》，非 ASCII 一律降级成 '·'。
// 拷字符串：整字拷贝 UTF-8，别把汉字劈成半个
//
// 早先这里是 copy_ascii，把所有非 ASCII 字节换成 '.'，
// 结果中文标题到屏上变成一串点——任务页等于废了。
// 现在按 UTF-8 序列长度整体搬，放不下就整个字丢掉（宁可少一个字，不留乱码）。
static bool utf8_cont(unsigned char c) { return (c & 0xC0) == 0x80; }

// keep_nl：详情 console 靠 '\n' 分行；其它字段仍把控制符压成空格，避免脏数据。
static void copy_utf8_ex(char *dst, size_t cap, const char *src, bool keep_nl) {
  if (!dst || cap == 0) return;
  size_t i = 0;
  dst[0] = '\0';
  if (!src) return;

  const unsigned char *p = (const unsigned char *)src;
  while (*p) {
    unsigned char c = *p;

    if (c < 0x80) {
      if (i + 2 > cap) break;
      if (keep_nl && c == '\n') dst[i++] = '\n';
      else dst[i++] = (c >= 0x20 && c != 0x7F) ? (char)c : ' ';
      p++;
      continue;
    }

    size_t len;
    if ((c & 0xE0) == 0xC0)      len = 2;
    else if ((c & 0xF0) == 0xE0) len = 3;
    else if ((c & 0xF8) == 0xF0) len = 4;
    else { p++; continue; }

    bool ok = true;
    for (size_t k = 1; k < len; k++) {
      if (!utf8_cont(p[k])) { ok = false; break; }
    }
    if (!ok) { p++; continue; }

    if (i + len + 1 > cap) break;
    memcpy(dst + i, p, len);
    i += len;
    p += len;
  }
  dst[i] = '\0';
}

static void copy_utf8(char *dst, size_t cap, const char *src) {
  copy_utf8_ex(dst, cap, src, false);
}

bool proto_feed(const char *line, Buddy *m) {
  if (!line || !m) return false;

  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, line);
  if (err) return false;

  const char *type = doc["t"] | "";

  // 详情帧：一次性，只带被点开的那一条会话（完整 detail），不是每帧都发。
  // 设备点一下 → /api/state 的响应里说"我要看 sid=xxx" → 电脑下一帧回这个。
  if (strcmp(type, "dt") == 0) {
    copy_utf8(m->d_sid,    sizeof(m->d_sid),    doc["sid"] | "");
    copy_utf8(m->d_label,  sizeof(m->d_label),  doc["l"] | "");
    copy_utf8(m->d_action, sizeof(m->d_action), doc["a"] | "");
    copy_utf8(m->d_status, sizeof(m->d_status), doc["s"] | "");
    // console 多行：必须保留 '\n'，否则固件只能看到一整坨糊在一起的字。
    copy_utf8_ex(m->d_text, sizeof(m->d_text), doc["d"] | "", true);
    copy_utf8(m->d_model,  sizeof(m->d_model),  doc["m"] | "");
    copy_utf8(m->d_note,   sizeof(m->d_note),   doc["x"] | "");
    m->d_step    = (uint16_t)(doc["n"] | 0);
    m->d_elapsed = (uint32_t)(doc["e"] | 0);
    m->d_on      = true;
    m->d_seq++;
    m->last_rx   = millis();
    return true;
  }

  // 自选分时/日K：点开才推；字段见 specs/2026-12-09-stock-chart-overlay-design.md
  if (strcmp(type, "skd") == 0) {
    copy_utf8(m->skd_code, sizeof(m->skd_code), doc["c"] | "");
    copy_utf8(m->skd_name, sizeof(m->skd_name), doc["n"] | "");
    m->skd_price = doc["p"].isNull() ? NAN : (float)(doc["p"] | 0.0);
    m->skd_pct   = doc["pct"].isNull() ? NAN : (float)(doc["pct"] | 0.0);
    m->skd_prev  = doc["prev"].isNull() ? NAN : (float)(doc["prev"] | 0.0);
    const char *md = doc["m"] | "m";
    m->skd_mode = (md[0] == 'k' || md[0] == 'K') ? 'k' : 'm';
    copy_utf8(m->skd_err, sizeof(m->skd_err), doc["err"] | "");
    m->skd_pn = 0;
    m->skd_bn = 0;
    JsonArray pts = doc["pts"].as<JsonArray>();
    if (!pts.isNull()) {
      for (JsonVariant v : pts) {
        if (m->skd_pn >= BUDDY_SKD_PTS) break;
        JsonArray row = v.as<JsonArray>();
        if (row.isNull() || row.size() < 2) continue;
        m->skd_pts[m->skd_pn].t = (int16_t)(row[0] | 0);
        m->skd_pts[m->skd_pn].p = (float)(row[1] | 0.0);
        m->skd_pn++;
      }
    }
    JsonArray bars = doc["bars"].as<JsonArray>();
    if (!bars.isNull()) {
      for (JsonVariant v : bars) {
        if (m->skd_bn >= BUDDY_SKD_BARS) break;
        JsonObject b = v.as<JsonObject>();
        if (b.isNull()) continue;
        m->skd_bars[m->skd_bn].o = (float)(b["o"] | 0.0);
        m->skd_bars[m->skd_bn].h = (float)(b["h"] | 0.0);
        m->skd_bars[m->skd_bn].l = (float)(b["l"] | 0.0);
        m->skd_bars[m->skd_bn].c = (float)(b["c"] | 0.0);
        m->skd_bars[m->skd_bn].t = (uint32_t)(b["t"] | 0);
        m->skd_bn++;
      }
    }
    m->skd_on = true;
    m->skd_seq++;
    m->last_rx = millis();
    return true;
  }

  // hb = 心跳。它和 st 是同一个东西（bridge 的 MACHINE.wire() 换个 t 而已），
  // 只是电脑空闲时每 5 秒发一次，用来告诉设备"我还活着"。以前这里只认 st，
  // 于是电脑一闲下来屏就冻结在最后一帧、顶栏掉成 OFFLINE —— 明明一切正常。
  if (strcmp(type, "st") != 0 && strcmp(type, "hb") != 0) return false;

  // 电脑捎来的天气地点（`wx`）。设备只在电脑安静下来之后才用它去取天气，
  // 见 net.cpp 的 wx_tick()。地点没变时 net_set_location() 什么都不做，不写 NVS。
  JsonObject wx = doc["wx"];
  if (!wx.isNull()) {
    net_set_location(wx["la"] | 0.0f, wx["lo"] | 0.0f, wx["c"] | "");
  }

  // OTA：电脑把"最新固件在哪"捎在帧里。设备不主动拉——只有用户在设置页
  // 点一下才发 POST /api/ota（见 net.cpp 的 ota_run）。没有这两个键的老桥接
  // 会把它们写成空串，设置页显示 no computer，不影响别的一切。
  copy_utf8(m->ota_url, sizeof(m->ota_url), doc["ota"] | "");
  copy_utf8(m->ota_ver, sizeof(m->ota_ver), doc["otv"] | "");

  // 喝水间隔：电脑 water.json → st.we；缺键不改（老桥接 / 残帧别把 NVS 冲掉）
  if (!doc["we"].isNull()) {
    int we = doc["we"] | -1;
    if (we == 0 || we == 30 || we == 45 || we == 60)
      ui_water_set_every((uint8_t)we);
  }

  JsonArray arr = doc["s"];
  if (arr.isNull()) return false;

  uint8_t needs = 0, errs = 0, n = 0;

  for (JsonObject it : arr) {
    uint8_t st = state_from(it["s"] | "");
    if (st == BS_WAIT) needs++;
    if (st == BS_ERR)  errs++;

    if (n < BUDDY_MAX_SESSIONS) {
      Session &d = m->s[n];
      copy_utf8(d.sid,    sizeof(d.sid),    it["si"] | "");
      copy_utf8(d.agent,  sizeof(d.agent),  it["ag"] | "");
      copy_utf8(d.label,  sizeof(d.label),  it["l"] | "?");
      copy_utf8(d.action, sizeof(d.action), it["a"] | "");
      copy_utf8(d.detail, sizeof(d.detail), it["d"] | "");
      copy_utf8(d.model,  sizeof(d.model),  it["m"] | "");
      d.st      = st;
      d.steps   = (uint16_t)(it["n"] | 0);
      d.elapsed = (uint32_t)(it["e"] | 0);
      n++;
    }
  }

  m->shown   = n;
  m->total   = (uint8_t)arr.size();
  m->needs   = needs;
  m->errs    = errs;
  m->seq     = (uint32_t)(doc["q"] | 0);
  m->last_rx = millis();

  // 配额：可选字段。没有就保留上一轮，避免老 bridge 把屏幕刷成空白。
  JsonArray qa = doc["qu"];
  if (!qa.isNull()) {
    uint8_t k = 0;
    for (JsonObject it : qa) {
      if (k >= BUDDY_MAX_QUOTA) break;
      Quota &q = m->q[k];
      copy_utf8(q.name,  sizeof(q.name),  it["n"] | "?");
      copy_utf8(q.value, sizeof(q.value), it["v"] | "-");
      copy_utf8(q.sub,   sizeof(q.sub),   it["s"] | "");
      q.pct = (int8_t)(it["p"] | -1);
      if (q.pct > 100) q.pct = 100;
      if (q.pct < -1)  q.pct = -1;
      k++;
    }
    m->qn = k;
  }

  // 股票快照：有 sk 才开页；p/pct 缺省用 NAN，UI 才能画 "—" 而不是 0.00。
  JsonObject sk = doc["sk"];
  if (!sk.isNull()) {
    m->sk_on = true;
    m->sk_stale = sk["stale"] | false;
    for (uint8_t i = 0; i < 2; i++) {
      m->sk_ix[i].code[0] = 0;
      m->sk_ix[i].name[0] = 0;
      m->sk_ix[i].price = NAN;
      m->sk_ix[i].pct = NAN;
    }
    JsonArray ix = sk["ix"];
    uint8_t i = 0;
    if (!ix.isNull()) {
      for (JsonObject it : ix) {
        if (i >= 2) break;
        copy_utf8(m->sk_ix[i].code, sizeof(m->sk_ix[i].code), it["c"] | "");
        copy_utf8(m->sk_ix[i].name, sizeof(m->sk_ix[i].name), it["n"] | "");
        if (!it["p"].isNull()) m->sk_ix[i].price = (float)(it["p"] | 0.0);
        if (!it["pct"].isNull()) m->sk_ix[i].pct = (float)(it["pct"] | 0.0);
        i++;
      }
    }
    JsonArray wa = sk["w"];
    uint8_t n_w = 0;
    if (!wa.isNull()) {
      for (JsonObject it : wa) {
        if (n_w >= BUDDY_MAX_STOCKS) break;
        copy_utf8(m->sk_w[n_w].code, sizeof(m->sk_w[n_w].code), it["c"] | "");
        copy_utf8(m->sk_w[n_w].name, sizeof(m->sk_w[n_w].name), it["n"] | "");
        m->sk_w[n_w].price = it["p"].isNull() ? NAN : (float)(it["p"] | 0.0);
        m->sk_w[n_w].pct = it["pct"].isNull() ? NAN : (float)(it["pct"] | 0.0);
        n_w++;
      }
    }
    m->sk_wn = n_w;
  }

  // 滑动页序：电脑 pages.json 为真相。SETTINGS 不在 pg 里（固件钉尾）。
  // 非法/空数组不覆盖——断网重连时偶发残帧别把 NVS 写坏。
  JsonArray pg = doc["pg"];
  if (!pg.isNull()) {
    uint8_t ids[UI_V_COUNT];
    uint8_t n = 0;
    bool seen[UI_V_COUNT] = {};
    for (JsonVariant v : pg) {
      int id = page_id_from(v.as<const char *>());
      if (id < 0 || id == UI_V_SETTINGS) continue;
      if (seen[id]) continue;
      seen[id] = true;
      ids[n++] = (uint8_t)id;
      if (n >= UI_V_COUNT - 1) break;  // 应用页最多 6，SETTINGS 占一位
    }
    if (n > 0) {
      int home = page_id_from(doc["ph"] | "");
      if (home < 0 || !seen[home]) home = ids[0];
      ui_layout_apply(ids, n, (uint8_t)home);
    }
  }

  // 走势线打点：15 秒一个。没满之前往后追加（线从左往右长出来），满了整体左移。
  // 和 bridge/quota.py 的 tick() 是同一套规则，网页预览才不会和真机长得不一样。
  uint32_t now = millis();
  if (m->hist_n == 0 || now - m->hist_at >= BUDDY_HIST_MS) {
    if (m->hist_n < BUDDY_HIST_N) {
      for (int k = 0; k < BUDDY_MAX_QUOTA; k++)
        m->hist[k][m->hist_n] = (k < m->qn) ? m->q[k].pct : -1;
      m->hist_n++;
    } else {
      for (int k = 0; k < BUDDY_MAX_QUOTA; k++) {
        memmove(&m->hist[k][0], &m->hist[k][1], BUDDY_HIST_N - 1);
        m->hist[k][BUDDY_HIST_N - 1] = (k < m->qn) ? m->q[k].pct : -1;
      }
    }
    m->hist_at = now;
  }

  // 聚合态：有需要确认的优先，其次出错，否则取第一个会话。
  // 一条会话都没有的时候是 IDLE 而不是 OFF：OFFLINE 只表示"帧断了"，
  // 这件事由 ui_tick 用 last_rx 超时判定，不能因为电脑闲着没事干就说设备掉线。
  if (needs)                     m->agg = BS_WAIT;
  else if (errs)                 m->agg = BS_ERR;
  else if (n == 0)               m->agg = BS_IDLE;
  else                           m->agg = m->s[0].st;

  return true;
}
