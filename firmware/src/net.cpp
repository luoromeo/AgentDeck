#include "net.h"
#include "pin_config.h"
#include "ui.h"

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <Update.h>
#include <WebServer.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <cerrno>
#include <cstring>
#include <esp_heap_caps.h>
#include <esp_random.h>
#include <lwip/sockets.h>
#include <mbedtls/sha256.h>

// ---------------------------------------------------------------------------
// TCP TIME_WAIT / PCB 耗尽（桥接 1Hz 推送）：
//
// 预编译 lwIP：MSL=60s → TIME_WAIT≈120s，PCB=16，SO_LINGER 未编译。
// 短连接若由设备先关，十几次就把 :80 accept 堵死（ping 仍通）。
//
// 资料（igrr、MicroPython #12819/#15844）：
//   1) 客户端先关 → 服务端不进 TIME_WAIT；
//   2) 或长连接复用，根本不每秒新开 TCP；
//   3) 本核 connected() 不认 recv()==0 为 FIN，不能靠它等关。
//
// 做法：send_json 回 Connection: keep-alive；DeckWebServer 响应后留在
// WAIT_READ 等下一请求。短连接（close）才走 WAIT_CLOSE + recv()==0。
// ---------------------------------------------------------------------------
static bool peer_fin(NetworkClient &c) {
  int fd = c.fd();
  if (fd < 0) return true;
  char b;
  int n = ::recv(fd, &b, 1, MSG_DONTWAIT | MSG_PEEK);
  // n==0：对端发了 FIN。不要看 errno——很多栈在 FIN 时 errno 仍是旧值。
  if (n == 0) return true;
  if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINPROGRESS)
    return true;
  return false;
}

// keep-alive 空闲多久没下一请求就收掉（桥接 1Hz，5s 足够容一次漏拍）。
static const unsigned long DECK_KEEP_IDLE_MS = 5000;
// Connection: close 时等对端 FIN 的上限；超时才主动关。
static const unsigned long DECK_CLOSE_WAIT_MS = 800;

// 本轮响应是否声明了 keep-alive（send_json 写入，handleClient 读完后决定去向）
static bool g_resp_keepalive = false;

class DeckWebServer : public WebServer {
public:
  explicit DeckWebServer(int port = 80) : WebServer(port) {}

  void handleClient() override {
    if (_currentStatus == HC_NONE) {
      _currentClient = _server.accept();
      if (!_currentClient) {
        if (_nullDelay) delay(1);
        return;
      }
      _currentStatus = HC_WAIT_READ;
      _statusChange = millis();
    }

    bool keep = false;
    bool do_yield = false;

    if (_currentStatus == HC_WAIT_CLOSE) {
      // 短连接收尾：等电脑 FIN。recv==0 才算数，不信 connected()。
      if (peer_fin(_currentClient)) {
        keep = false;
      } else if (millis() - _statusChange <= DECK_CLOSE_WAIT_MS) {
        keep = true;
        do_yield = true;
      }
    } else if (peer_fin(_currentClient)) {
      keep = false;
    } else {
      switch (_currentStatus) {
        case HC_NONE:
          break;
        case HC_WAIT_READ:
          if (_currentClient.available()) {
            _currentClient.setTimeout(HTTP_MAX_SEND_WAIT);
            if (_parseRequest(_currentClient)) {
              _contentLength = CONTENT_LENGTH_NOT_SET;
              _responseCode = 0;
              _clearResponseHeaders();
              g_resp_keepalive = false;
              if (_chain) {
                _chain->runChain(*this, [this]() { return _handleRequest(); });
              } else {
                _handleRequest();
              }
              if (_currentClient.isSSE()) {
                _currentStatus = HC_WAIT_CLOSE;
                _statusChange = millis();
                keep = true;
              } else if (g_resp_keepalive) {
                // 同一条 TCP 上下一条：整桥接生命期只占 1 个 PCB
                _currentStatus = HC_WAIT_READ;
                _statusChange = millis();
                keep = true;
              } else {
                _currentStatus = HC_WAIT_CLOSE;
                _statusChange = millis();
                keep = true;
              }
            }
          } else if (millis() - _statusChange <= DECK_KEEP_IDLE_MS) {
            keep = true;
            do_yield = true;
          }
          break;
        case HC_WAIT_CLOSE:
          break;
      }
    }

    if (!keep) {
      _currentClient = NetworkClient();
      _currentStatus = HC_NONE;
      _currentUpload.reset();
      _currentRaw.reset();
      g_resp_keepalive = false;
    }
    if (do_yield) yield();
  }
};

static DeckWebServer server(80);
static Preferences prefs;
static NetInfo    info = {};
static net_frame_cb   on_frame = nullptr;
static net_pair_cb    on_pair  = nullptr;
static net_pair_done_cb on_pair_done = nullptr;

static char     g_devid[9] = "00000000";
static uint8_t  g_th[32];           // 配对令牌的 SHA-256
static bool     g_has_th = false;

static uint32_t g_boot = 0;
static bool     g_sta_tried = false;
static bool     g_sta_early = false;  // net_wifi_early 已 begin，net_begin 里别再掐一次
static void scan_poll();              // early 扫 PC 时在定义前就要调

// 离线时钟页的时间/天气（实现在文件末尾，net_begin/net_tick 里要用）
static void wx_load();
static void wx_tick();

// 局域网扫描
static WiFiUDP  udp;
static bool     g_scanning = false;
static uint32_t g_scan_to = 0;
static PcHost   g_hosts[NET_MAX_HOSTS];
static int      g_host_n = 0;

// 配网状态
static int      g_wifi_stage = 0;      // 0 idle / 1 connecting / 2 ok / 3 fail
static uint32_t g_wifi_to = 0;
static uint8_t  g_wifi_fail = 0;       // stage==3 时：1 像密码错 / 2 找不到网 / 3 超时
static char     g_try_ssid[33] = "";
static char     g_try_pwd[64]  = "";
static bool     g_ever_up      = false; // 这次开机有没有真连上过（决定要不要退回热点）
static uint32_t g_last_up      = 0;     // 最后一次连上的时刻（判断"掉线多久算真掉线"）
static uint32_t g_ap_at        = 0;     // SoftAP 起来的时刻：太年轻时扫必 -2

// STA 仍报 CONNECTED、设备页也有 IP，但 PC 推 /api/state 全超时：射频/HTTP 假死。
// 用"多久没成功收过一个 HTTP"当判据；到点只 WiFi.reconnect，不开 SoftAP。
static uint32_t g_last_http_ms = 0;
static uint32_t g_http_heal_at = 0;
#define HTTP_QUIET_MS     45000UL
#define HTTP_HEAL_COOL_MS 60000UL

static void http_note(void) { g_last_http_ms = millis(); }

// 给屏幕用的热点表：原始结果按 -1 下标过滤/去重/排序后的索引
static int      g_ap_map[NET_MAX_AP];
static int      g_ap_n = -1;            // -1 = 还没构建

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------
static void hex_enc(const uint8_t *in, size_t n, char *out) {
  static const char *H = "0123456789abcdef";
  for (size_t i = 0; i < n; i++) {
    out[i * 2]     = H[in[i] >> 4];
    out[i * 2 + 1] = H[in[i] & 0x0F];
  }
  out[n * 2] = '\0';
}

static void sha256(const char *s, uint8_t out[32]) {
  mbedtls_sha256((const unsigned char *)s, strlen(s), out, 0);
}

static String json_esc(const String &s) {
  String o;
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '"' || c == '\\') o += '\\';
    o += c;
  }
  return o;
}

static void send_json(int code, const String &body) {
  // 不用 WebServer::send()：它在 _prepareHeader 里写死 Connection: close，
  // keep-alive 复用会被掐掉。自己写头，桥接才能把 1Hz 推送压在同一条 TCP 上。
  NetworkClient cl = server.client();
  const char *reason =
      (code == 200) ? "OK" :
      (code == 401) ? "Unauthorized" :
      (code == 400) ? "Bad Request" : "Error";
  char head[220];
  int n = snprintf(
      head, sizeof(head),
      "HTTP/1.1 %d %s\r\n"
      "Content-Type: application/json\r\n"
      "Content-Length: %u\r\n"
      "Access-Control-Allow-Origin: *\r\n"
      "Cache-Control: no-store\r\n"
      "Connection: keep-alive\r\n"
      "\r\n",
      code, reason, (unsigned)body.length());
  if (n > 0) cl.write((const uint8_t *)head, (size_t)n);
  if (body.length()) cl.write((const uint8_t *)body.c_str(), body.length());
  g_resp_keepalive = true;
  // 任意应答都算"HTTP 还活着"：假死看门狗靠这个时间戳，不是靠 WiFi.status()。
  http_note();
}

static void send_err(int code, const char *err, const char *msg) {
  send_json(code, String("{\"ok\":false,\"err\":\"") + err + "\",\"msg\":\"" + msg + "\"}");
}

// ---------------------------------------------------------------------------
// 令牌
// ---------------------------------------------------------------------------
static void th_save(const uint8_t h[32]) {
  memcpy(g_th, h, 32);
  g_has_th = true;
  prefs.putBytes("th", h, 32);
}

static void th_clear() {
  memset(g_th, 0, 32);
  g_has_th = false;
  prefs.remove("th");
}

static bool th_check(const String &token) {
  if (!g_has_th) return false;
  if (token.length() < 8) {
    // 走到这里说明令牌头根本没被解析出来：ESP32 的 WebServer 只把
    // collectHeaders() 声明过的自定义头给 header()，没声明就永远返回空。
    Serial.println("[th] token header missing");
    return false;
  }
  uint8_t h[32];
  sha256(token.c_str(), h);
  // 定长比较，避免按字节短路泄露前缀
  uint8_t d = 0;
  for (int i = 0; i < 32; i++) d |= (h[i] ^ g_th[i]);
  if (d) {
    // 令牌对不上：两边的哈希前缀一起打出来。2026-12-06 那次"配上了但一直
    // waiting for the bridge"就是靠这行定位的——不然设备侧完全沉默。
    Serial.printf("[th] reject got=%02x%02x%02x%02x want=%02x%02x%02x%02x len=%u\n",
                  h[0], h[1], h[2], h[3],
                  g_th[0], g_th[1], g_th[2], g_th[3], (unsigned)token.length());
  }
  return d == 0;
}

static String bearer() {
  // 新头名 X-AgentDeck-Token；旧固件/旧桥接发的 X-Buddy-Token 照样认，
  // 免得改名把已经在用的那一对（PC + 设备）直接拆散。
  String t = server.header("X-AgentDeck-Token");
  if (!t.length()) t = server.header("X-Buddy-Token");
  if (!t.length()) {
    String a = server.header("Authorization");
    if (a.startsWith("Bearer ")) t = a.substring(7);
  }
  t.trim();
  return t;
}

// ---------------------------------------------------------------------------
// 网络
// ---------------------------------------------------------------------------
static void ap_on() {
  if (info.ap) return;
  // 冷启无凭证时才走这里。失败 STA 之后不要调（会崩）——见 net_tick。
  WiFi.mode(WIFI_AP_STA);
  uint8_t mac[6];
  WiFi.macAddress(mac);
  // SoftAP 名/口令会写进 setup.md；改口令必须同步文档，别再写成「无密码」
  snprintf(info.ap_ssid, sizeof(info.ap_ssid), "Deck-%02X%02X", mac[4], mac[5]);
  WiFi.softAP(info.ap_ssid, "buddy1234");
  info.ap = true;
  g_ap_at = millis();
  Serial.printf("[net] ap %s  %s\n", info.ap_ssid, WiFi.softAPIP().toString().c_str());
}

static void on_wifi_arduino_event(arduino_event_id_t event, arduino_event_info_t info_ev) {
  // 只打关键诊断：断开原因能区分密码错(15)/找不到AP(201)/握手失败等
  if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
    Serial.printf("[wifi] disconnected reason=%u heap=%u largest=%u\n",
                  (unsigned)info_ev.wifi_sta_disconnected.reason,
                  (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                  (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));
  } else if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
    // 用 WiFi.localIP()：不同 Arduino-ESP32 版本 got_ip 结构字段名不一致
    Serial.printf("[wifi] got ip %s\n", WiFi.localIP().toString().c_str());
  }
}

static void sta_try() {
  String ssid = prefs.getString("ssid", "");
  String pwd  = prefs.getString("pwd", "");
  if (!ssid.length()) return;
  g_sta_tried = true;
  strncpy(info.ssid, ssid.c_str(), sizeof(info.ssid) - 1);
  // early 已经 begin 过：再 begin/disconnect 会打断握手或踩 WIFI_STATE
  if (g_sta_early) {
    Serial.printf("[net] sta already early -> %s status=%d\n",
                  ssid.c_str(), (int)WiFi.status());
    return;
  }
  WiFi.mode(info.ap ? WIFI_AP_STA : WIFI_STA);
  WiFi.setHostname("agentdeck");
  // 见 net_tick 里 sta up 处注释：server 模式必须关 modem sleep
  WiFi.setSleep(false);
  WiFi.begin(ssid.c_str(), pwd.c_str());
  Serial.printf("[net] sta -> %s\n", ssid.c_str());
}

void net_wifi_early() {
  // 必须在 DMA 帧缓冲 / ui_init 之前：那两坨会把内部堆撕碎，
  // 随后 WPA 的 esp-aes 分配失败 → 永远连不上（串口刷 Failed to allocate memory）。
  static bool once = false;
  if (once) return;
  once = true;

  WiFi.onEvent(on_wifi_arduino_event);

  Preferences p;
  if (!p.begin("buddy", true /*readonly*/)) {
    Serial.println("[net] early: no NVS");
    return;
  }
  String ssid = p.getString("ssid", "");
  String pwd  = p.getString("pwd", "");
  p.end();
  if (!ssid.length()) {
    Serial.println("[net] early: no saved wifi");
    return;
  }

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("agentdeck");
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(ssid.c_str(), pwd.c_str());
  g_sta_early = true;
  g_sta_tried = true;
  g_boot = millis();
  strncpy(info.ssid, ssid.c_str(), sizeof(info.ssid) - 1);
  Serial.printf("[net] early sta -> %s heap=%u largest=%u\n",
                ssid.c_str(),
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));

  // 尽量在 UI 占堆前拿下 IP；黑屏多等几秒，总比 AES OOM 好
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    delay(100);
  }
  Serial.printf("[net] early wait %lums status=%d heap=%u largest=%u\n",
                (unsigned long)(millis() - t0), (int)WiFi.status(),
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));

  // 堆还整的时候先扫电脑。UI/DMA 建完后再广播，串口常见：
  //   endPacket(): could not send data: 12  → 永远 0 host
  if (WiFi.status() == WL_CONNECTED) {
    info.sta = true;
    String ip = WiFi.localIP().toString();
    strncpy(info.ip, ip.c_str(), sizeof(info.ip) - 1);
    strncpy(info.ssid, WiFi.SSID().c_str(), sizeof(info.ssid) - 1);
    info.rssi = (int8_t)WiFi.RSSI();
    net_scan_start();
    uint32_t t1 = millis();
    while (g_scanning && millis() - t1 < NET_SCAN_MS + 200) {
      scan_poll();
      delay(20);
    }
    Serial.printf("[net] early scan hosts=%d\n", g_host_n);
  }
}

// ---------------------------------------------------------------------------
// 端点（本机对外，供 PC 推送）
// ---------------------------------------------------------------------------
static void h_hello() {
  String b = "{";
  b += "\"name\":\"Deck-";
  b += g_devid;
  b += "\"";
  b += ",\"fw\":\"" BUDDY_FW_VERSION "\"";
  b += ",\"model\":\"" BUDDY_BOARD_NAME "\"";
  b += ",\"paired\":";
  b += g_has_th ? "true" : "false";
  b += ",\"batt\":" + String(info.batt == 255 ? 0 : info.batt);
  b += ",\"chg\":";
  b += info.charging ? "true" : "false";
  b += ",\"ip\":\"";
  b += info.ip;
  b += "\",\"ap\":";
  b += info.ap ? "true" : "false";
  // ?dbg=1 时多回一个令牌哈希前缀：出"令牌失效"时能对着桥接的 tokenHash
  // 一眼看出设备侧存的到底是哪一枚令牌的哈希，不用接线看串口。
  // 只是 sha256 的前 4 字节，不是令牌本身。
  if (server.hasArg("dbg")) {
    char th[16];
    snprintf(th, sizeof th, "%02x%02x%02x%02x", g_th[0], g_th[1], g_th[2], g_th[3]);
    b += ",\"th\":\"";
    b += th;
    b += "\"";
  }
  b += "}";
  send_json(200, b);
}

static void h_state() {
  if (!th_check(bearer())) {
    send_err(401, "bad_token", "token invalid");
    return;
  }
  String body = server.arg("plain");
  if (body.length() < 8) {
    send_err(400, "bad_frame", "empty frame");
    return;
  }
  info.pushes++;
  info.last_push = millis();
  if (on_frame) on_frame(body.c_str(), body.length());

  // 回执捎带 want：会话详情(d) 或自选图(sk)。设备是 server，只能借推送回执说话。
  char wk[4], wid[16], wm[4];
  if (ui_take_want(wk, sizeof(wk), wid, sizeof(wid), wm, sizeof(wm))) {
    char b[128];
    if (!strcmp(wk, "sk")) {
      snprintf(b, sizeof(b),
               "{\"ok\":true,\"want\":{\"k\":\"sk\",\"c\":\"%s\",\"m\":\"%s\"}}",
               wid, wm[0] ? wm : "m");
    } else {
      snprintf(b, sizeof(b),
               "{\"ok\":true,\"want\":{\"k\":\"d\",\"sid\":\"%s\"}}", wid);
    }
    send_json(200, b);
    return;
  }
  send_json(200, "{\"ok\":true}");
}

static void h_revoke() {
  if (g_has_th && !th_check(bearer())) {
    send_err(401, "bad_token", "token invalid");
    return;
  }
  th_clear();
  info.paired = false;
  info.client[0] = 0;
  prefs.remove("client");
  Serial.println("[pair] revoked by pc");
  if (on_pair) on_pair(false);
  send_json(200, "{\"ok\":true}");
}

static void h_wifi() {
  String body = server.arg("plain");
  String ssid, pwd;
  int si = body.indexOf("\"ssid\"");
  if (si >= 0) {
    int q1 = body.indexOf('"', body.indexOf(':', si));
    int q2 = body.indexOf('"', q1 + 1);
    if (q1 >= 0 && q2 > q1) ssid = body.substring(q1 + 1, q2);
  }
  int pi = body.indexOf("\"pwd\"");
  if (pi >= 0) {
    int q1 = body.indexOf('"', body.indexOf(':', pi));
    int q2 = body.indexOf('"', q1 + 1);
    if (q1 >= 0 && q2 > q1) pwd = body.substring(q1 + 1, q2);
  }
  if (!ssid.length()) {
    send_err(400, "bad_ssid", "ssid empty");
    return;
  }
  prefs.putString("ssid", ssid);
  prefs.putString("pwd", pwd);
  send_json(200, "{\"ok\":true,\"reboot\":true}");
  delay(200);
  ESP.restart();
}

static void h_notfound() { send_err(404, "not_found", "no such endpoint"); }

// ---------------------------------------------------------------------------
// 扫描：广播找电脑
// ---------------------------------------------------------------------------
static bool udp_send_find(IPAddress dest) {
  if (!udp.beginPacket(dest, 8790)) return false;
  if (udp.write((const uint8_t *)"AD_FIND_V1", 10) != 10) return false;
  // endPacket==0：常见 errno=12（UI 吃完堆后 pbuf 分配失败）
  return udp.endPacket() != 0;
}

void net_scan_start() {
  // 先备份：UI 后发包常失败，不能把 early 扫到的主机表清空后留 0
  PcHost bak[NET_MAX_HOSTS];
  int bak_n = g_host_n;
  if (bak_n > 0) memcpy(bak, g_hosts, sizeof(PcHost) * (size_t)bak_n);

  g_host_n = 0;
  g_scanning = true;
  g_scan_to = millis() + NET_SCAN_MS;

  if (!info.sta && !info.ap) {
    g_scanning = false;
    if (bak_n > 0) {
      memcpy(g_hosts, bak, sizeof(PcHost) * (size_t)bak_n);
      g_host_n = bak_n;
    }
    return;
  }

  if (!udp.begin(8791)) {
    Serial.printf("[net] udp begin failed heap=%u largest=%u\n",
                  (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                  (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));
    g_scanning = false;
    if (bak_n > 0) {
      memcpy(g_hosts, bak, sizeof(PcHost) * (size_t)bak_n);
      g_host_n = bak_n;
    }
    return;
  }

  IPAddress ip   = info.sta ? WiFi.localIP() : WiFi.softAPIP();
  IPAddress mask = WiFi.subnetMask();
  IPAddress bc(ip[0] | (uint8_t)~mask[0], ip[1] | (uint8_t)~mask[1],
               ip[2] | (uint8_t)~mask[2], ip[3] | (uint8_t)~mask[3]);
  IPAddress all(255, 255, 255, 255);

  bool sent = false;
  for (int t = 0; t < 4 && !sent; t++) {
    if (t) delay(40);
    bool a = udp_send_find(bc);
    bool b = udp_send_find(all);
    sent = a || b;
  }
  Serial.printf("[net] scan -> %s / 255.255.255.255 sent=%d heap=%u largest=%u\n",
                bc.toString().c_str(), (int)sent,
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));
  if (!sent && bak_n > 0) {
    // 这轮广播没发出去：继续听一会儿，同时立刻把旧结果还给 UI
    memcpy(g_hosts, bak, sizeof(PcHost) * (size_t)bak_n);
    g_host_n = bak_n;
  }
}

bool net_scanning() { return g_scanning; }
int  net_host_count() { return g_host_n; }

bool net_host_get(int idx, PcHost *out) {
  if (idx < 0 || idx >= g_host_n) return false;
  if (out) *out = g_hosts[idx];
  return true;
}

static void scan_poll() {
  if (!g_scanning) return;

  int sz = udp.parsePacket();
  if (sz > 0) {
    char buf[192];
    int n = udp.read(buf, sizeof(buf) - 1);
    if (n > 0) {
      buf[n] = 0;
      JsonDocument doc;
      if (!deserializeJson(doc, buf)) {
        const char *pip = doc["ip"] | "";
        if (pip[0] && g_host_n < NET_MAX_HOSTS) {
          bool dup = false;
          for (int i = 0; i < g_host_n; i++) {
            if (!strcmp(g_hosts[i].ip, pip)) { dup = true; break; }
          }
          if (!dup) {
            PcHost &h = g_hosts[g_host_n++];
            snprintf(h.name, sizeof(h.name), "%s", (const char *)(doc["name"] | "PC"));
            snprintf(h.ip, sizeof(h.ip), "%s", pip);
            h.port = (uint16_t)(doc["port"] | 8788);
            Serial.printf("[net] found %s @ %s:%u\n", h.name, h.ip, h.port);
          }
        }
      }
    }
  }

  if (millis() > g_scan_to) {
    g_scanning = false;
    udp.stop();
    Serial.printf("[net] scan done, %d host(s)\n", g_host_n);
  }
}

// ---------------------------------------------------------------------------
// 配网：扫热点 / 提交密码
//
// 用异步 scanNetworks()：屏上要边转圈边收结果，同步扫会把 LVGL 卡死几秒。
// ---------------------------------------------------------------------------
void net_wifi_scan_start() {
  if (g_wifi_stage == 1) return;    // 正在连，别拿扫描去打断握手
  // 硬规则（本机 COM9 实测）：失败 STA 之后再 softAP → wifi_softap_start Load fault 重启循环。
  // 扫热点只需要 STA 射频，没连上也能扫。冷启无凭证时 net_begin 已 ap_on，这里绝不再起 SoftAP。
  if (!info.ap && !info.sta) {
    WiFi.mode(WIFI_STA);
    delay(40);
  }
  g_ap_n = -1;                      // 结果表作废，等这轮扫完重建

  // 根因（arduino-esp32#8916）：STA 握手/auto-reconnect 占射频 → scan -2。
  // 对策：停掉未完成 STA；若已有冷启 SoftAP 则等它够老。不要为了扫去 ap_on。
  if (!info.sta) {
    WiFi.setAutoReconnect(false);
    if (info.ap && g_ap_at) {
      uint32_t age = millis() - g_ap_at;
      if (age < 1000) delay(1000 - age);
    }
    WiFi.disconnect(false /*wifioff*/, false /*erase*/);
    delay(400);
  }

  int16_t r = WiFi.scanNetworks(true /*async*/, false /*show_hidden*/,
                                false /*passive*/, 300);
  Serial.printf("[wifi] scan start -> %d\n", (int)r);
  if (r == WIFI_SCAN_FAILED) {
    delay(500);
    r = WiFi.scanNetworks(true, false, false, 300);
    Serial.printf("[wifi] scan retry -> %d\n", (int)r);
  }
}

bool net_wifi_scanning() { return WiFi.scanComplete() == WIFI_SCAN_RUNNING; }
bool net_wifi_scan_failed() { return WiFi.scanComplete() == WIFI_SCAN_FAILED; }

// 原始扫描结果不能直接给屏幕用，有三个坑：
//   1. 同一 SSID 会有多条（2.4G/5G、多 AP 漫游），列表里会重复出现同一个名字；
//   2. C6 只有 2.4GHz 射频，扫到的 5GHz 热点点了永远连不上；
//   3. 隐藏网络扫出来没有名字，用户既看不懂也没法点。
// 所以先过滤 + 按 SSID 去重（留信号最强的一条）+ 按信号强弱排序，再给 UI 用。
static void ap_build() {
  int n = WiFi.scanComplete();
  // 扫描还在跑（-1）时绝不能把空表缓存下来，否则扫完也一直是空的
  if (n == WIFI_SCAN_RUNNING) return;

  g_ap_n = 0;
  if (n <= 0) return;

  for (int i = 0; i < n && g_ap_n < NET_MAX_AP; i++) {
    String s = WiFi.SSID(i);
    if (!s.length()) continue;             // 隐藏网络
    if (WiFi.channel(i) > 14) continue;    // 5GHz，C6 连不上

    int same = -1;
    for (int j = 0; j < g_ap_n; j++) {
      if (s == WiFi.SSID(g_ap_map[j])) { same = j; break; }
    }
    if (same >= 0) {
      if (WiFi.RSSI(i) > WiFi.RSSI(g_ap_map[same])) g_ap_map[same] = i;
    } else {
      g_ap_map[g_ap_n++] = i;
    }
  }

  // 插排：信号强的排前面，多半就是家里/办公室那个
  for (int i = 1; i < g_ap_n; i++) {
    int v = g_ap_map[i], j = i - 1;
    while (j >= 0 && WiFi.RSSI(g_ap_map[j]) < WiFi.RSSI(v)) {
      g_ap_map[j + 1] = g_ap_map[j];
      j--;
    }
    g_ap_map[j + 1] = v;
  }
}

int net_wifi_ap_count() {
  if (g_ap_n < 0) ap_build();
  return g_ap_n > 0 ? g_ap_n : 0;
}

bool net_wifi_ap_get(int idx, WifiAp *out) {
  if (g_ap_n < 0) ap_build();
  if (g_ap_n <= 0 || idx < 0 || idx >= g_ap_n) return false;
  if (!out) return true;

  int i = g_ap_map[idx];
  String s = WiFi.SSID(i);
  snprintf(out->ssid, sizeof(out->ssid), "%s", s.c_str());
  out->rssi  = (int8_t)WiFi.RSSI(i);
  out->open  = (WiFi.encryptionType(i) == WIFI_AUTH_OPEN);
  String cur = prefs.getString("ssid", "");
  out->saved = cur.length() && cur == s;
  return true;
}

void net_wifi_apply(const char *ssid, const char *pwd) {
  if (!ssid || !ssid[0]) return;
  strncpy(g_try_ssid, ssid, sizeof(g_try_ssid) - 1);
  g_try_ssid[sizeof(g_try_ssid) - 1] = 0;
  strncpy(g_try_pwd, pwd ? pwd : "", sizeof(g_try_pwd) - 1);
  g_try_pwd[sizeof(g_try_pwd) - 1] = 0;

  // 已有冷启 SoftAP 才保留 AP_STA；失败 STA 后再 ap_on 会崩重启。
  // 屏上配网走纯 STA begin（与能用的 sta_try 同一条路）。
  if (info.ap) {
    WiFi.mode(WIFI_AP_STA);
  } else {
    WiFi.mode(WIFI_STA);
  }
  WiFi.setHostname("agentdeck");
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);

  g_wifi_stage = 1;
  g_wifi_to = millis() + 45000;
  g_boot = millis();
  g_sta_early = true;  // 已经 begin，避免 sta_try / tick 再掐
  g_sta_tried = true;
  WiFi.begin(g_try_ssid, g_try_pwd);
  Serial.printf("[wifi] trying %s\n", g_try_ssid);
}

int  net_wifi_stage() { return g_wifi_stage; }
void net_wifi_stage_reset() { if (g_wifi_stage != 1) g_wifi_stage = 0; }
int  net_wifi_fail_reason() { return (int)g_wifi_fail; }
bool net_has_wifi() { return prefs.getString("ssid", "").length() > 0; }

void net_wifi_retry() {
  if (!net_has_wifi()) return;
  g_boot = millis();
  g_wifi_stage = 0;
  // 用户点重试：必须真正再 begin；early 标志会让 sta_try 直接 return
  g_sta_early = false;
  Serial.println("[net] sta retry (user)");
  sta_try();
}

bool net_wifi_saved_pwd(const char *ssid, char *out, size_t n) {
  if (!ssid || !out || !n) return false;
  String cur = prefs.getString("ssid", "");
  if (!cur.length() || cur != ssid) return false;
  String pw = prefs.getString("pwd", "");
  snprintf(out, n, "%s", pw.c_str());
  return pw.length() > 0;
}

// ---------------------------------------------------------------------------
// 提交配对码
// ---------------------------------------------------------------------------
static const char *err_text(int http_code, const String &resp) {
  // http<=0：根本没连上电脑（超时/拒连/防火墙），不是码错。
  // 以前一律 "refused the request"，密码对的用户会以为 PC 在拒码。
  if (http_code <= 0) return "cannot reach the computer";
  JsonDocument doc;
  if (!deserializeJson(doc, resp)) {
    const char *e = doc["err"] | "";
    if (!strcmp(e, "invalid_code")) return "wrong code, check the pc screen";
    if (!strcmp(e, "locked"))       return "too many tries, wait a minute";
    if (!strcmp(e, "expired"))      return "code expired, look at the pc";
    if (!strcmp(e, "bad_device"))   return "device id rejected";
  }
  if (http_code == 401) return "wrong code, check the pc screen";
  if (http_code == 429) return "too many tries, wait a minute";
  return "the pc refused the request";
}

// 配对不能在 LVGL 点击回调里同步跑 HTTPClient：
// loop 任务栈只有 ~8KB，事件嵌套 + WiFiClient/HTTPClient/String 一压就栈溢出，
// 表现就是点 OK 立刻重启，屏上像"配对失败"。改成只排队，net_tick 里跑。
static bool g_pair_want = false;
static int  g_pair_idx = -1;
static char g_pair_code[8] = "";

void net_pair_submit(int idx, const char *code) {
  if (idx < 0 || idx >= g_host_n) {
    if (on_pair_done) on_pair_done(false, "no computer selected");
    return;
  }
  if (!code || strlen(code) != 6) {
    if (on_pair_done) on_pair_done(false, "need 6 digits");
    return;
  }
  g_pair_idx = idx;
  snprintf(g_pair_code, sizeof(g_pair_code), "%s", code);
  g_pair_want = true;
  Serial.printf("[pair] queued -> %s:%u code=%s heap=%u largest=%u\n",
                g_hosts[idx].ip, (unsigned)g_hosts[idx].port, g_pair_code,
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));
}

static void pair_run() {
  g_pair_want = false;
  int idx = g_pair_idx;
  if (idx < 0 || idx >= g_host_n) {
    if (on_pair_done) on_pair_done(false, "no computer selected");
    return;
  }

  PcHost &h = g_hosts[idx];
  String url = String("http://") + h.ip + ":" + h.port + "/pair/claim";
  String body = String("{\"code\":\"") + g_pair_code +
                "\",\"device\":{\"id\":\"" + g_devid +
                "\",\"name\":\"Deck-" + g_devid +
                "\",\"port\":80,\"fw\":\"" BUDDY_FW_VERSION "\"}}";

  Serial.printf("[pair] claim -> %s (sta %s) heap=%u largest=%u\n",
                url.c_str(), WiFi.localIP().toString().c_str(),
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL));

  // 与 wx_fetch 同一套：显式 WiFiClient + connect timeout。
  // 裸 http.begin(url) 在 C6 上偶发直接 -1，看起来像 PC 拒码。
  WiFiClient client;
  client.setTimeout(5000);
  HTTPClient http;
  http.setConnectTimeout(5000);
  http.setTimeout(8000);
  http.setReuse(false);
  if (!http.begin(client, url)) {
    client.stop();
    Serial.println("[pair] begin fail");
    if (on_pair_done) on_pair_done(false, "cannot reach the computer");
    return;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Connection", "close");
  int st = http.POST(body);
  String resp = http.getString();
  http.end();
  client.stop();

  if (st != 200) {
    Serial.printf("[pair] fail http %d %s\n", st, resp.c_str());
    if (on_pair_done) on_pair_done(false, err_text(st, resp));
    return;
  }

  JsonDocument doc;
  if (deserializeJson(doc, resp) || !(doc["ok"] | false)) {
    if (on_pair_done) on_pair_done(false, "bad reply from the pc");
    return;
  }

  String tok = doc["token"] | "";
  if (tok.length() < 8) {
    if (on_pair_done) on_pair_done(false, "the pc sent no token");
    return;
  }

  uint8_t hh[32];
  sha256(tok.c_str(), hh);
  th_save(hh);
  Serial.printf("[pair] th saved %02x%02x%02x%02x (tok len %u)\n",
                hh[0], hh[1], hh[2], hh[3], (unsigned)tok.length());

  String pc = doc["pc"] | h.name;
  snprintf(info.client, sizeof(info.client), "%s", pc.c_str());
  prefs.putString("client", info.client);
  info.paired = true;
  info.client_at = millis();

  Serial.printf("[pair] paired with %s\n", info.client);
  if (on_pair) on_pair(true);
  if (on_pair_done) on_pair_done(true, "");
}

// ---------------------------------------------------------------------------
// OTA
//
// 方向：**设备拉**（HTTPClient GET），不是电脑推。理由：
//   * 设备只有一个 WebServer，接 4MB 的请求体得自己流式读 + 定长校验；
//     HTTPClient 拉流是现成的，Update.write() 直接吃流。
//   * 电脑侧 /fw.bin 只是把 .pio/build/.../firmware.bin 原样吐出来，没有状态。
//
// 为什么不在收到帧时自动刷：桥接每秒推一帧，电脑那边一重编译就会刷屏，
// 而刷到一半断网 = 变砖。多点一下「Update firmware」是值得的。
// ---------------------------------------------------------------------------
static bool g_ota_want = false;
static bool g_ota_busy = false;
static char g_ota_url[128];
static char g_ota_stamp[24];
static char g_ota_have[24];

bool net_ota_busy() { return g_ota_busy; }
const char *net_ota_installed() { return g_ota_have; }

void net_ota_begin(const char *url, const char *stamp) {
  if (!url || !*url || g_ota_busy) return;
  snprintf(g_ota_url, sizeof(g_ota_url), "%s", url);
  snprintf(g_ota_stamp, sizeof(g_ota_stamp), "%s", stamp ? stamp : "");
  g_ota_want = true;
  Serial.printf("[ota] queued %s\n", g_ota_url);
}

// 拉流 → 写 OTA 分区。整个过程把 loop 卡住 20~40 秒：
// 这段时间里的重绘靠 ui_ota_progress() 手动催，桥接的推送会超时重试（无害）。
static void ota_run() {
  g_ota_want = false;
  if (!info.sta) {
    ui_ota_note("no wifi");
    return;
  }

  g_ota_busy = true;
  ui_ota_progress(0);

  HTTPClient http;
  http.setTimeout(20000);
  http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
  bool ok = false;
  int code = -1;

  if (http.begin(g_ota_url)) {
    code = http.GET();
    int len = http.getSize();
    Serial.printf("[ota] GET %d len %d\n", code, len);
    if (code == 200 && len > 0 && Update.begin((size_t)len)) {
      WiFiClient *s = http.getStreamPtr();
      uint8_t *buf = (uint8_t *)malloc(2048);
      size_t done = 0;
      int last = -1;
      while (buf && done < (size_t)len) {
        size_t want = (size_t)len - done;
        if (want > 2048) want = 2048;
        size_t got = s->readBytes(buf, want);
        if (!got) break;
        if (Update.write(buf, got) != got) break;
        done += got;
        int pct = (int)((uint64_t)done * 100 / (uint64_t)len);
        if (pct != last) {
          last = pct;
          ui_ota_progress(pct);
        }
        // 每块让一下：不 delay，IDLE 任务喂不到狗，20 秒的阻塞必然触发 WDT
        delay(1);
      }
      if (buf) free(buf);
      ok = (done == (size_t)len) && Update.end(true);
      if (!ok) Serial.printf("[ota] write failed: %s\n", Update.errorString());
    } else if (code == 200) {
      Serial.printf("[ota] skip: len=%d begin=%s\n", len, Update.errorString());
    }
    http.end();
  } else {
    Serial.println("[ota] http.begin failed");
  }

  if (ok) {
    prefs.putString("otv", g_ota_stamp);
    snprintf(g_ota_have, sizeof(g_ota_have), "%s", g_ota_stamp);
    Serial.println("[ota] ok -> restart");
    ui_ota_progress(100);
    ui_ota_note("installed - rebooting");
    delay(1200);
    ESP.restart();
  }

  g_ota_busy = false;
  Serial.printf("[ota] failed (http %d)\n", code);
  ui_ota_note("update failed - see serial");
}

static void h_ota() {
  if (!th_check(bearer())) {
    send_err(401, "bad_token", "token invalid");
    return;
  }
  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain"))) {
    send_err(400, "bad_frame", "bad json");
    return;
  }
  const char *u = doc["u"] | "";
  const char *v = doc["v"] | "";
  if (!*u) {
    send_err(400, "no_url", "u required");
    return;
  }
  net_ota_begin(u, v);
  send_json(200, "{\"ok\":true}");
}

// ---------------------------------------------------------------------------
void net_begin() {
  prefs.begin("buddy", false);

  {
    // 上次 OTA 刷进来的构建戳：设置页拿它和桥接广告的 otv 比对，判断是否最新
    String ov = prefs.getString("otv", "");
    snprintf(g_ota_have, sizeof(g_ota_have), "%s", ov.c_str());
  }

  uint8_t mac[6];
  WiFi.macAddress(mac);
  snprintf(g_devid, sizeof(g_devid), "%02X%02X%02X%02X", mac[2], mac[3], mac[4], mac[5]);

  uint8_t th[32];
  if (prefs.getBytes("th", th, 32) == 32) {
    memcpy(g_th, th, 32);
    g_has_th = true;
    info.paired = true;
    String c = prefs.getString("client", "");
    strncpy(info.client, c.length() ? c.c_str() : "desktop", sizeof(info.client) - 1);
    info.client_at = millis();
  }

  info.batt = 255;
  g_boot = millis();

  wx_load();

  sta_try();
  if (!g_sta_tried) ap_on();

  if (MDNS.begin("agentdeck")) {
    MDNS.addService("http", "tcp", 80);
    info.mdns = true;
  }

  server.on("/api/hello",  HTTP_GET,  h_hello);
  server.on("/api/state",  HTTP_POST, h_state);
  server.on("/api/revoke", HTTP_POST, h_revoke);
  server.on("/api/wifi",   HTTP_POST, h_wifi);
  server.on("/api/ota",    HTTP_POST, h_ota);
  server.onNotFound(h_notfound);

  // 必须先声明才拿得到：ESP32 的 WebServer 只会把 collectHeaders() 里列出的
  // 自定义头暴露给 header()。漏了这一步，header("X-AgentDeck-Token") 永远
  // 返回空 → 每一条带令牌的推送都被判 401，设备屏幕上就永远
  // "waiting for the bridge"（而配对本身是设备主动连过来，所以看着是成功的）。
  static const char *TH_KEYS[] = { "X-AgentDeck-Token", "X-Buddy-Token" };
  server.collectHeaders(TH_KEYS, 2);

  server.begin();
  Serial.println("[net] http :80");
}

void net_tick() {
  server.handleClient();
  if (g_ota_want) ota_run();   // 阻塞 20~40 秒，期间屏幕由 ui_ota_progress 自己催

  wl_status_t st = WiFi.status();
  bool up = (st == WL_CONNECTED);

  if (up) {
    String ip = WiFi.localIP().toString();
    strncpy(info.ip, ip.c_str(), sizeof(info.ip) - 1);
    if (!info.sta) {
      info.sta = true;
      strncpy(info.ssid, WiFi.SSID().c_str(), sizeof(info.ssid) - 1);
      // 设备是 HTTP server：modem sleep 一开，办公室 AP 几秒后就不给它派包，
      // 表现是 hello 前 5 秒 200、之后全超时，桥接 pushFail 涨、屏上真 OFFLINE。
      // 这块屏插着电，省那点射频电不值。
      WiFi.setSleep(false);
      // 刚连上给桥接一段宽限：还没推过也别立刻当假死。
      if (!g_last_http_ms) g_last_http_ms = millis();
      Serial.printf("[net] sta up %s\n", info.ip);
    }
    info.rssi = (int8_t)WiFi.RSSI();
    g_ever_up = true;
    g_last_up = millis();

    // 已配对却 N 秒收不到任何 HTTP：status 仍 CONNECTED 也救不了 PC 推送。
    // 只 reconnect，不开 SoftAP（办公室桌面误进配网更糟）。
    if (g_has_th && g_last_http_ms &&
        (millis() - g_last_http_ms > HTTP_QUIET_MS) &&
        (!g_http_heal_at || millis() - g_http_heal_at > HTTP_HEAL_COOL_MS)) {
      g_http_heal_at = millis();
      g_last_http_ms = millis();
      WiFi.setSleep(false);
      Serial.println("[net] http quiet -> wifi reconnect");
      WiFi.reconnect();
    }
  } else {
    info.sta = false;
    info.rssi = 0;
    if (info.ap) strncpy(info.ip, WiFi.softAPIP().toString().c_str(), sizeof(info.ip) - 1);
    // 失败 STA 后不要 ap_on（wifi_softap_start 会崩）。
    // 也不要 disconnect+begin（会掐死还在握手的正确密码）。
    // 交给 autoReconnect；只打一行日志，别每 tick 刷。
    if (g_sta_tried && !g_ever_up && g_wifi_stage != 1 && !info.ap &&
        millis() - g_boot > 60000) {
      g_boot = millis();
      Serial.printf("[net] sta still down status=%d (waiting)\n", (int)st);
    }
    if (g_ever_up && g_wifi_stage != 1 && !info.ap && g_last_up &&
        millis() - g_last_up > 60000) {
      g_last_up = millis();
      Serial.println("[net] lost 60s -> reconnect");
      WiFi.setAutoReconnect(true);
      WiFi.reconnect();
    }
  }

  // 屏上配网的结果判定
  if (g_wifi_stage == 1) {
    if (up) {
      prefs.putString("ssid", g_try_ssid);
      prefs.putString("pwd", g_try_pwd);
      g_wifi_stage = 2;
      g_sta_tried = true;
      g_ever_up = true;
      info.ap = false;
      WiFi.mode(WIFI_STA);
      Serial.printf("[wifi] ok %s -> %s\n", g_try_ssid, info.ip);
    } else if (millis() > g_wifi_to) {
      int code = (int)st;
      g_wifi_stage = 3;
      g_wifi_fail = (code == WL_CONNECT_FAILED) ? 1
                  : (code == WL_NO_SSID_AVAIL)  ? 2
                  : 3;
      Serial.printf("[wifi] failed status=%d\n", code);
      // 失败也不 disconnect：让用户立刻 Retry / 协议栈继续试
    }
  }

  scan_poll();
  // 配对优先于天气：claim 要占 TCP/堆；未配对去拉 open-meteo 只会 DNS 堵 loop，
  // 还把 :80 弄到桥接 hello 都超时（实测 192.168.1.190:80 timed out）。
  if (g_pair_want) pair_run();
  else if (info.paired) wx_tick();
}

const NetInfo *net_info() { return &info; }

void net_set_battery(uint8_t pct, bool charging) {
  info.batt = pct;
  info.charging = charging;
}

void net_on_frame(net_frame_cb cb) { on_frame = cb; }
void net_on_pair(net_pair_cb cb)  { on_pair  = cb; }
void net_on_pair_done(net_pair_done_cb cb) { on_pair_done = cb; }

void net_unpair() {
  th_clear();
  info.paired = false;
  info.client[0] = 0;
  prefs.remove("client");
  if (on_pair) on_pair(false);
}

bool net_ap_mode() { return info.ap && !info.sta; }

// ---------------------------------------------------------------------------
// 离线时钟页：NTP 时间 + open-meteo 天气
// ---------------------------------------------------------------------------
// 设计取舍：地点由电脑捎来（状态帧的 `wx`），设备只负责按坐标取数。不自己做 IP 定位，
// 因为这台机器的出口 IP 在香港，ip-api 会把它定位到"Kwai Chung"——比没有还糟。
// 取数时机也有讲究：只在电脑安静 30 秒之后才取，正常连着的时候一次都不取，
// 免得每半小时卡一下 loop（HTTPClient 是阻塞的）。
static WxInfo   wx = {};
static float    wx_lat = 24.48f;
static float    wx_lon = 118.09f;
static int8_t   wx_tz  = 8;
static char     wx_city[24] = "Xiamen";
static uint32_t wx_at    = 0;          // 上次成功取到的时间点
static uint32_t wx_tried = 0;          // 上次尝试的时间点（失败也有冷却）
static bool     wx_ntp_on = false;

static void wx_load() {
  wx_lat = prefs.getFloat("wlat", 24.48f);
  wx_lon = prefs.getFloat("wlon", 118.09f);
  wx_tz  = (int8_t)prefs.getChar("wtz", 8);
  String c = prefs.getString("wcity", "Xiamen");
  snprintf(wx_city, sizeof(wx_city), "%s", c.length() ? c.c_str() : "Xiamen");
  strncpy(wx.city, wx_city, sizeof(wx.city) - 1);
  wx.code  = -1;
  wx.age_s = 0xFFFFFFFF;
}

void net_set_location(float lat, float lon, const char *city) {
  if (!(lat > -90.0f && lat < 90.0f) || !(lon > -180.0f && lon < 180.0f)) return;

  char want_city[24];
  snprintf(want_city, sizeof(want_city), "%s", (city && city[0]) ? city : wx_city);

  bool moved = (fabsf(lat - wx_lat) > 0.01f) || (fabsf(lon - wx_lon) > 0.01f) ||
               (strcmp(want_city, wx_city) != 0);
  if (!moved) return;

  wx_lat = lat;
  wx_lon = lon;
  snprintf(wx_city, sizeof(wx_city), "%s", want_city);
  strncpy(wx.city, wx_city, sizeof(wx.city) - 1);
  // 只在地点真变了才写 NVS：每个状态帧都写会把 flash 写坏
  prefs.putFloat("wlat", wx_lat);
  prefs.putFloat("wlon", wx_lon);
  prefs.putString("wcity", wx_city);
  wx_tried = 0;                 // 下个 tick 立刻重取
  wx.ok = false;
  wx.age_s = 0xFFFFFFFF;
  Serial.printf("[wx] location %.4f,%.4f %s\n", wx_lat, wx_lon, wx_city);
}

const WxInfo *net_wx() {
  wx.age_s = wx.ok ? (millis() - wx_at) / 1000 : 0xFFFFFFFF;
  return &wx;
}

// 取一次天气。阻塞有上限，调用点必须已经确认"电脑安静了"。
// 以前失败路径几乎不打日志，DNS/连接卡住时屏上永远 looking for weather。
bool net_wx_fetch_now() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[wx] skip: no wifi");
    return false;
  }

  char url[192];
  snprintf(url, sizeof(url),
           "http://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f"
           "&current=temperature_2m,weather_code",
           wx_lat, wx_lon);

  Serial.printf("[wx] GET %.4f,%.4f …\n", wx_lat, wx_lon);
  uint32_t t0 = millis();

  // setTimeout 只管读；连接/DNS 另限，否则办公室 DNS 一卡就堵死 loop 几十秒。
  WiFiClient client;
  client.setTimeout(3000);
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(4000);
  http.setReuse(false);
  if (!http.begin(client, url)) {
    client.stop();
    Serial.printf("[wx] begin fail after %lu ms\n", (unsigned long)(millis() - t0));
    return false;
  }
  // 少数 CDN 对空 UA 直接丢；跟浏览器要一下不算犯规。
  http.addHeader("User-Agent", "AgentDeck/0.3");
  http.addHeader("Accept", "application/json");
  int code = http.GET();
  if (code != 200) {
    http.end();
    client.stop();
    Serial.printf("[wx] http %d after %lu ms\n", code, (unsigned long)(millis() - t0));
    return false;
  }
  String body = http.getString();
  http.end();
  client.stop();

  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, body);
  if (err) {
    Serial.printf("[wx] json %s len=%u\n", err.c_str(), (unsigned)body.length());
    return false;
  }
  JsonObject cur = doc["current"];
  if (cur.isNull()) {
    Serial.printf("[wx] no current len=%u\n", (unsigned)body.length());
    return false;
  }

  wx.temp = cur["temperature_2m"] | 0.0f;
  wx.code = (int)(cur["weather_code"] | -1);
  wx.ok   = true;
  wx_at   = millis();
  Serial.printf("[wx] %.1f C code %d %s (%lu ms)\n",
                wx.temp, wx.code, wx_city, (unsigned long)(millis() - t0));
  return true;
}

static bool wx_fetch() { return net_wx_fetch_now(); }

static void wx_tick() {
  uint32_t now = millis();

  if (WiFi.status() == WL_CONNECTED) {
    if (!wx_ntp_on) {
      // 时区照 NVS（默认东八区）。SNTP 只要对上过一次，断电前的时间就够用了。
      configTime((long)wx_tz * 3600L, 0, "ntp.aliyun.com", "ntp1.aliyun.com", "pool.ntp.org");
      wx_ntp_on = true;
    }
    if (!wx.time_ok) {
      struct tm t;
      if (getLocalTime(&t, 0)) {
        wx.time_ok = true;
        Serial.printf("[wx] ntp ok %02d:%02d\n", t.tm_hour, t.tm_min);
      }
    }
  }

  // 电脑还在推帧就不必取：既省电，也不在用户看列表时卡 loop
  uint32_t quiet = info.last_push ? now - info.last_push : now;
  if (quiet < WX_QUIET_MS) return;

  // 配对了却从没收到过帧：桥接多半还在重试。HTTPClient::GET 会把
  // server.handleClient() 堵死好几秒（办公室 DNS/出网失败常见 http -1），
  // 桥接这边就全超时 → quiet 一直很大 → 每分钟再取一次天气 → 真 OFFLINE 死循环。
  // 时钟页的天气可以等第一帧进来之后、电脑真安静了再取。
  if (g_has_th && info.pushes == 0) return;

  uint32_t due = wx.ok ? WX_EVERY_MS : WX_RETRY_MS;
  if (wx_tried && now - wx_tried < due) return;
  wx_tried = now;
  wx_fetch();
  // 阻塞刚结束，把积压的 SYN 赶紧收掉，别让桥接下一次又撞超时
  for (int i = 0; i < 8; i++) server.handleClient();
}
