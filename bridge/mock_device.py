#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模拟设备（假板子）
=================

板子还没到的时候，用它把配对与推送的完整链路跑通。
端点刻意和固件 `firmware/src/net.cpp` 一一对应 —— 这就是固件侧的协议说明书：

    GET  /api/hello        设备自述（不需要令牌）
    POST /api/state        收状态帧（要令牌）
    POST /api/revoke       作废令牌，退回配对页
    POST /api/wifi         收 WiFi 凭据（真板子存完就重启）

配对方向（2026-12-06 反转）：**电脑出码、设备输码**。
所以设备是申请方，这个脚本要主动把码交给电脑：

    python mock_device.py --claim 123456                  # 电脑上显示的 6 位
    python mock_device.py --claim 123456 --pc 192.168.1.10:8788

和真板子的差别只有一个：屏幕是控制台文字。

⚠ 这台假板子不实现"设备出码"的旧端点（/api/pair）。那个方向已经废弃，
  留着它会让 mock 和固件各说一套，测出来的"配对成功"在真机上是假的。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEVICE_NAME = "AgentDeck-MOCK"
FW_VERSION = "0.1.0-mock"
BOARD_NAME = "AMOLED-2.16"
MIN_FRAME_BYTES = 8        # 固件 h_state 里就是这条门槛，别放宽


class Board:
    """设备侧状态。真板子上这些字段在 NVS 里。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.token_hash = ""
        self.device_id = ""
        self.paired_at = 0.0
        self.last_frame: dict = {}
        self.pushes = 0
        self.rejected = 0
        # 详情页：want_row 是"下一帧回执里我要看第几行"（模拟用户点了一下），
        # detail 是电脑回过来的那一帧 dt。
        self.want_row: int | None = None
        self.detail: dict = {}

    def paired(self) -> bool:
        with self.lock:
            return bool(self.token_hash)

    def adopt(self, token: str, device_id: str) -> None:
        """配对成功后把令牌的 sha256 存起来（真板子写 NVS，断电不丢）。"""
        with self.lock:
            self.token_hash = hashlib.sha256(token.encode()).hexdigest()
            self.device_id = device_id
            self.paired_at = time.time()

    def forget(self) -> None:
        with self.lock:
            self.token_hash = ""
            self.device_id = ""
    
    def check(self, token: str) -> bool:
        if not token or not self.token_hash:
            return False
        got = hashlib.sha256(token.encode()).hexdigest()
        return hmac.compare_digest(got, self.token_hash)


BOARD = Board()


def _cw(ch: str) -> int:
    """一个字符占几列。中文（W/F）占 2 列。"""
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _w(s: str) -> int:
    return sum(_cw(ch) for ch in s)


def _pad(s: str, width: int) -> str:
    """按显示宽度左对齐。超宽时逐字符截断，所以不会切开半个汉字。"""
    out, used = [], 0
    for ch in s:
        w = _cw(ch)
        if used + w > width:
            break
        out.append(ch)
        used += w
    return "".join(out) + " " * (width - used)


_last_paint = ""


def draw_screen(frame: dict) -> None:
    """把状态帧打印成一块 480×480 屏该有的样子（控制台版）。

    顺序和固件 tasks 页一致：标题计数 → 每行一个会话 → 配额条。
    """
    global _last_paint
    rows = frame.get("s") or []
    seq = frame.get("q")
    name = BOARD.device_id or "unpaired"
    out = [f"┌─ {DEVICE_NAME}  id={name}  seq={seq}  {len(rows)} agent(s) " + "─" * 6]
    if not rows:
        out.append("│  (empty — 没有会话在跑)")
    for r in rows:
        flag = "*" if str(r.get("s")) == "wait" else " "
        label = str(r.get("l", ""))
        status = str(r.get("s", "")).upper()
        action = (str(r.get("a") or "") or "-")
        detail = str(r.get("d") or "")
        el = int(r.get("e") or 0)
        step = int(r.get("n") or 0)
        stamp = "%d:%02d" % (el // 60, el % 60)
        line = "│ %s %s %s %s %s %s" % (
            flag, _pad(label, 18), _pad(status, 6), _pad(action, 10), _pad(detail, 26), stamp)
        out.append(line + (f" · {step}" if step else ""))
    # qu 是数组（固件 proto.cpp 里 JsonArray qa = doc["qu"]），每项 n/p/v/s。
    # p = 百分比，-1 表示这一项量不出来（固件同样按 -1 处理）。
    qu = frame.get("qu") or []
    if isinstance(qu, list) and qu:
        parts = []
        for it in qu:
            if not isinstance(it, dict):
                continue
            seg = f"{it.get('n') or '?'} {it.get('v') or ''}".strip()
            p = it.get("p")
            if isinstance(p, int) and p >= 0:
                seg += f" {p}%"
            parts.append(seg)
        out.append("│ QUOTA " + " | ".join(parts))
    out.append("└" + "─" * 44)
    if len(rows) > 4:
        out.append(f"   ⚠ {len(rows)} 个会话超过固件上限 BUDDY_MAX_SESSIONS=4，真机只显示前 4 个")
    text = "\n".join(out)
    # 真板子每收到一帧都重画（proto.cpp 只把 q 存进 model.seq，不做去重），
    # 这里只在画面真的变了才打印，否则桥接每秒推一次会把控制台刷爆。
    if text == _last_paint:
        return
    _last_paint = text
    print(text, flush=True)


def draw_detail(frame: dict) -> None:
    """详情页（控制台版）：固件是盖在列表上的一整屏。"""
    label = str(frame.get("l") or "-")
    status = str(frame.get("s") or "").upper()
    action = str(frame.get("a") or "-")
    text = str(frame.get("d") or "")
    model = str(frame.get("m") or "")
    note = str(frame.get("x") or "")
    el = int(frame.get("e") or 0)
    step = int(frame.get("n") or 0)
    out = [f"┌─ DETAIL  {status}  {el // 60}:{el % 60:02d} " + "─" * 20,
           f"│ {label}",
           "│"]
    # 真机 16 号字、宽 412 且 LONG_WRAP：这里按列宽折行，中文算 2 列。
    # 正文里可能自带 \n（WorkBuddy 那边的正文是"用量 / 未读 / 目录"三行拼的），
    # 换行要当成硬换行，而且每一行都得带上左边框，否则框就断了。
    width = 64
    for para in (text or "(no detail)").split("\n"):
        line, used = "", 0
        if not para:
            out.append("│")
            continue
        for ch in para:
            w = _cw(ch)
            if used + w > width:
                out.append("│ " + line)
                line, used = "", 0
            line += ch
            used += w
        if line:
            out.append("│ " + line)
    out.append("│")
    out.append("│ " + "  ·  ".join(x for x in
               [action, f"step {step}" if step else "", model, note] if x))
    out.append("│ (tap anywhere to close)")
    out.append("└" + "─" * 44)
    print("\n".join(out), flush=True)


# --------------------------------------------------------------------------
# 设备侧申请配对（对应固件 net_pair_submit）
# --------------------------------------------------------------------------
def claim(pc: str, code: str) -> int:
    """把电脑上显示的 6 位码交上去，换回令牌。"""
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if len(digits) != 6:
        print("  [claim] 配对码必须是 6 位数字")
        return 2

    dev_id = BOARD.device_id or ("dev_" + secrets.token_hex(6))
    payload = {
        "code": digits,
        "device": {"id": dev_id, "name": DEVICE_NAME, "port": 8808, "fw": FW_VERSION},
    }
    url = f"http://{pc}/pair/claim"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace") or "{}")
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            body = json.loads(e.read().decode("utf-8", "replace") or "{}")
        except Exception:
            body = {}
    except Exception as e:
        print(f"  [claim] 连不上电脑 {url}：{type(e).__name__}")
        return 3

    if status == 200 and body.get("token"):
        BOARD.adopt(body["token"], dev_id)
        print(f"\n  [paired] id={dev_id}  pc={body.get('pc') or pc}"
              f"  令牌前 12 位={body['token'][:12]}…", flush=True)
        return 0

    msg = {
        "invalid_code": "码不对，看电脑上刷出来的那 6 位",
        "locked": "错误次数太多，电脑端锁了一分钟",
        "expired": "码过期了，电脑上会自己换新的",
        "bad_device": "设备 id 不被接受",
    }.get(body.get("err") or "", body.get("msg") or "配对失败")
    print(f"  [claim] 失败：{msg}  (http {status})")
    return 1


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentDeck-Mock/0.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _token(self) -> str:
        return (self.headers.get("X-AgentDeck-Token")
                or self.headers.get("X-Buddy-Token")
                or "").strip()

    def _raw(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _body(self) -> dict:
        try:
            d = json.loads(self._raw().decode("utf-8", "replace") or "{}")
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/hello":
            # 真板子报的是 STA 拿到的地址；这里绑的是 0.0.0.0，就报本连接用的那个地址
            ip = self.server.server_address[0]
            if ip in ("", "0.0.0.0"):
                ip = self.connection.getsockname()[0]
            # 字段与固件 h_hello 完全一致：少一个字段，PC 侧的 probe 就会判成"不是设备"
            return self._send(200, {
                "name": DEVICE_NAME,
                "fw": FW_VERSION,
                "model": BOARD_NAME,
                "paired": BOARD.paired(),
                "batt": 100,
                "chg": True,
                "ip": ip,
                "ap": False,
            })
        return self._send(404, {"ok": False, "err": "not_found"})

    def do_POST(self):
        path = self.path.split("?")[0]

        if path == "/api/state":
            if not BOARD.check(self._token()):
                BOARD.rejected += 1
                return self._send(401, {"ok": False, "err": "bad_token", "msg": "token invalid"})
            raw = self._raw()
            if len(raw) < MIN_FRAME_BYTES:      # 固件 h_state：body.length() < 8 -> bad_frame
                return self._send(400, {"ok": False, "err": "bad_frame", "msg": "empty frame"})
            try:
                frame = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                return self._send(400, {"ok": False, "err": "bad_frame", "msg": "empty frame"})
            if not isinstance(frame, dict):
                return self._send(400, {"ok": False, "err": "bad_frame", "msg": "empty frame"})

            # dt 是详情帧：固件 proto.cpp 里和 st 并列处理，同样要令牌、同样算一次推送
            if frame.get("t") == "dt":
                BOARD.pushes += 1
                BOARD.detail = frame
                draw_detail(frame)
                return self._send(200, {"ok": True})

            if frame.get("t") != "st":
                # 固件 h_state 不校验 t（只判长度），未知类型会一路走到 proto_feed 被静默忽略，
                # 照样回 200。这里以前回 400，于是 device_check 在 mock 上绿、到真机上红。
                return self._send(200, {"ok": True})
            BOARD.pushes += 1
            BOARD.last_frame = frame
            if frame.get("q") is None:
                # 固件这边无所谓（doc["q"] | 0 == 0），但说明桥接发了个 null —— 值得看一眼
                print(f"  [warn] 帧里没有 q：{raw[:90]!r}", flush=True)
            draw_screen(frame)

            # 模拟"用户点开了第 N 行"：回执里带上 want，电脑下一帧回 dt。
            # 真固件是触摸事件触发 ui_take_want()，这里靠 --tap 或运行中输入 t 触发。
            with BOARD.lock:
                want_row, BOARD.want_row = BOARD.want_row, None
            if want_row is not None:
                rows = frame.get("s") or []
                if 0 <= want_row < len(rows):
                    sid = str(rows[want_row].get("si") or "")
                    if sid:
                        print(f"  [tap] 请求第 {want_row} 行的详情 sid={sid}", flush=True)
                        return self._send(200, {"ok": True,
                                                "want": {"k": "d", "sid": sid}})
                print(f"  [tap] 第 {want_row} 行没有 sid，忽略", flush=True)
            return self._send(200, {"ok": True})

        if path == "/api/revoke":
            # 固件是 `if (g_has_th && !th_check(bearer()))`：没配对时不需要令牌，重复解除是幂等的
            if BOARD.token_hash and not BOARD.check(self._token()):
                return self._send(401, {"ok": False, "err": "bad_token", "msg": "token invalid"})
            BOARD.forget()
            print("\n  [revoked] 回到配对页：在电脑上取新码，然后 --claim <码>", flush=True)
            return self._send(200, {"ok": True})

        if path == "/api/wifi":
            cfg = self._body()
            ssid = str(cfg.get("ssid") or "")[:32]
            pwd = str(cfg.get("pwd") or "")[:64]
            if not ssid:
                return self._send(400, {"ok": False, "err": "bad_ssid", "msg": "ssid empty"})
            # 真板子这里写 NVS 然后 ESP.restart()；mock 只报一声
            print(f"\n  [wifi] 收到凭据 ssid='{ssid}' pwd={'*' * len(pwd)}"
                  f" → 真机上会存进 NVS 并重启", flush=True)
            return self._send(200, {"ok": True, "reboot": True})

        return self._send(404, {"ok": False, "err": "not_found"})


class Srv(ThreadingHTTPServer):
    daemon_threads = True
    # 默认 True 会让第二个 mock 悄悄绑上同一个端口，于是请求被两个进程随机瓜分：
    # 一半推送打在有新令牌的那个上、一半打在旧的上，看到的就是满屏 401 和"配对成功
    # 但不显示"。真机上不存在这种情形，但调试时它能耗掉一整天，所以这里宁可起不来。
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> int:
    ap = argparse.ArgumentParser(description="模拟 AgentDeck 设备（端点与固件一致）")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8808)
    ap.add_argument("--claim", help="电脑上显示的 6 位配对码：启动后立刻申请配对")
    ap.add_argument("--pc", default="127.0.0.1:8788", help="电脑地址 host:port，默认 127.0.0.1:8788")
    ap.add_argument("--id", help="固定设备 id（真板子的 id 来自 MAC，重启不变；调试时固定它省得设备列表越攒越多）")
    ap.add_argument("--tap", type=int, metavar="N",
                    help="收到下一帧列表后，就当作用户点开了第 N 行（0 起）："
                         "回执里带 want，电脑会补一帧 dt。运行中输入 0-3 也可以再点一次")
    args = ap.parse_args()

    if args.id:
        BOARD.device_id = args.id.strip()[:24]

    srv = Srv((args.host, args.port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    print(f"\n  AgentDeck 模拟设备  http://{args.host}:{args.port}", flush=True)
    print(f"  端点  GET /api/hello  POST /api/state  POST /api/revoke  POST /api/wifi", flush=True)
    if not BOARD.paired():
        print(f"\n  还没配对。等电脑出码后：\n"
              f"    python mock_device.py --claim <6 位码> --pc {args.pc}\n", flush=True)

    if args.claim:
        claim(args.pc, args.claim)

    if args.tap is not None:
        BOARD.want_row = max(0, args.tap)
        print(f"  已排好：下一帧列表后点开第 {BOARD.want_row} 行", flush=True)

    # 运行时敲 0-3 就当"手指点了一下那一行"，敲 q 退出
    def _stdin_taps() -> None:
        for line in sys.stdin:
            s = line.strip()
            if not s:
                continue
            if s in ("q", "quit", "exit"):
                print("\n[bye]", flush=True)
                os._exit(0)
            if s.isdigit():
                BOARD.want_row = int(s)
                print(f"  [tap] 下一帧点开第 {s} 行", flush=True)

    if sys.stdin and sys.stdin.isatty():
        threading.Thread(target=_stdin_taps, name="taps", daemon=True).start()
        print("  提示：输入 0-3 可模拟点开某一行看详情，q 退出\n", flush=True)

    try:
        while True:
            time.sleep(1)
            if not BOARD.paired():
                continue
    except KeyboardInterrupt:
        print("\n[bye]")
    finally:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
