#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent 额度采集
==============

给屏幕第一页提供「各家的额度还剩多少」。三家三个来源，全都读本机已有的东西，
不额外要用户登录：

  cursor     state.vscdb 里的 accessToken（Electron v10，DPAPI 保护）
             → POST /aiserver.v1.DashboardService/GetCurrentPeriodUsage
             拿到 included usage 百分比 + 本计费周期结束时间
  workbuddy  workbuddy.db 的 session_usage
             没有总额度字段，只有每个会话的 used/size（上下文窗口）和
             每次请求的 credit，所以主指标报上下文占用率
  dsh        DeepSeek 官方余额接口（需要 DEEPSEEK_API_KEY）
             余额是绝对值，没有分母，进度条画成「无上限」样式

刷新策略：后台线程 60 秒一次，HTTP 线程只读缓存，绝不阻塞状态推送。
Cursor 的 token 解密只做一次，解不开就跳过——不猜、不伪造数字。
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

CURSOR_LOCAL_STATE = os.path.expandvars(r"%APPDATA%\Cursor\Local State")
CURSOR_VSCDB = os.path.expandvars(r"%APPDATA%\Cursor\User\globalStorage\state.vscdb")
WB_DB = os.path.expanduser("~/.workbuddy/workbuddy.db")

PERIOD_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
PLAN_INFO_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetPlanInfo"
PROFILE_URL = "https://api2.cursor.sh/auth/full_stripe_profile"
DEEPSEEK_BALANCE = "https://api.deepseek.com/user/balance"

REFRESH_SEC = 60

# 趋势线：屏幕第一页画各家 pct 的走势，需要一段历史。采集线程 60 秒才刷一次，
# 但打点不能跟着刷新的节奏 —— 固件那边是"每 HIST_SEC 存一个样本"，两边规则
# 必须一致，否则预览里的线比真机密。
HIST_N = 40
HIST_SEC = 15.0

_lock = threading.Lock()
_items: list[dict] = []
_stamp = 0.0
_warned: dict[str, str] = {}
_hist: list[dict] = []      # 每个样本 {id: pct}，最老在前
_hist_at = 0.0


# ---------------------------------------------------------------- HTTP

def _http(url: str, data: bytes | None = None, headers: dict | None = None,
          timeout: float = 8.0) -> dict:
    """带代理回退的 JSON 请求。

    exe 从资源管理器启动时不一定继承 shell 里的 HTTPS_PROXY，直连又可能被墙，
    所以先按系统代理试，失败再强制直连一次。
    """
    hdr = {"User-Agent": "AgentDeck/%s" % "0.3.0"}
    hdr.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdr)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError:
        raise
    except Exception:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))


# ---------------------------------------------------------------- Cursor 令牌

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(blob: bytes) -> bytes:
    """Windows DPAPI 解密（ctypes 直调 crypt32，避免依赖 pywin32）。"""
    din = _Blob(len(blob), ctypes.cast(ctypes.create_string_buffer(blob),
                                       ctypes.POINTER(ctypes.c_char)))
    dout = _Blob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(din), None, None, None, None, 0, ctypes.byref(dout))
    if not ok:
        raise OSError("CryptUnprotectData failed")
    return ctypes.string_at(dout.pbData, dout.cbData)


_cursor_tok: str | None = None
_cursor_tok_at = 0.0
_cursor_plan: str | None = None


def _cursor_token() -> str | None:
    """解出 Cursor 的 JWT。

    v10 blob = "v10" + AES-256-GCM(nonce 12 | ciphertext | tag 16)，
    密钥本身在 Local State 里被 DPAPI 包着。这一套是 Chromium 的既定做法，
    Cursor 只是换了个 "cursor-safe-storage:" 前缀。
    """
    global _cursor_tok, _cursor_tok_at
    if _cursor_tok and time.time() - _cursor_tok_at < 1800:
        return _cursor_tok

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        with open(CURSOR_LOCAL_STATE, encoding="utf-8") as f:
            state = json.load(f)
        key = _dpapi(base64.b64decode(state["os_crypt"]["encrypted_key"])[5:])

        con = sqlite3.connect("file:%s?mode=ro" % CURSOR_VSCDB.replace("\\", "/"),
                              uri=True, timeout=2)
        try:
            row = con.execute(
                "select value from ItemTable where key='cursorAuth/accessToken'"
            ).fetchone()
        finally:
            con.close()
        if not row or not row[0]:
            return None

        raw = base64.b64decode(str(row[0]).split(":", 2)[2])
        tok = AESGCM(key).decrypt(raw[3:15], raw[15:], None).decode()
        _cursor_tok, _cursor_tok_at = tok, time.time()
        return tok
    except Exception as e:
        _warned["cursor"] = "token: %s" % e
        return None


def _plan_name() -> str:
    """计划名用 GetPlanInfo 的 planName（"Free" / "Pro"…），比 membershipType 好看且权威。"""
    global _cursor_plan
    tok = _cursor_token()
    if not tok:
        return "-"
    try:
        d = _http(PLAN_INFO_URL, data=b"{}",
                  headers={"Authorization": "Bearer " + tok,
                           "Content-Type": "application/json"}, timeout=8)
        n = str((d.get("planInfo") or {}).get("planName") or "")
        if n:
            _cursor_plan = n
            return n
    except Exception:
        pass
    return _plan_label()


def _plan_label() -> str:
    global _cursor_plan
    if _cursor_plan:
        return _cursor_plan
    tok = _cursor_token()
    if not tok:
        return "-"
    try:
        p = _http(PROFILE_URL, headers={"Authorization": "Bearer " + tok})
        _cursor_plan = str(p.get("membershipType") or "?").title()
    except Exception:
        _cursor_plan = "?"
    return _cursor_plan


def _reset_text(ms: int) -> str:
    if not ms:
        return ""
    left = ms / 1000.0 - time.time()
    if left <= 0:
        return "resetting"
    d = int(left // 86400)
    h = int((left % 86400) // 3600)
    return "resets in %dd %dh" % (d, h) if d else "resets in %dh" % max(h, 1)


# ---------------------------------------------------------------- 三个采集器

def _cursor_item() -> dict | None:
    tok = _cursor_token()
    if not tok:
        return None

    d = _http(PERIOD_URL, data=b"{}",
              headers={"Authorization": "Bearer " + tok,
                       "Content-Type": "application/json"}, timeout=10)
    pu = d.get("planUsage") or {}
    pct = float(pu.get("totalPercentUsed") or 0)

    # 金额单位是「分」，不是美元；displayThreshold 是基点（1/10000），
    # 它不是额度，绝不能拿来当分母（曾经这么写，Free 账号被显示成 $100/$200）。
    spent_cents = pu.get("totalSpend")
    limit_cents = pu.get("limit")          # Free 账号没有这个字段：included 额度是 0

    reset = _reset_text(int(d.get("billingCycleEnd") or 0))
    plan = _plan_name()

    fv, sub = "-", reset
    if spent_cents is not None:
        spent_usd = float(spent_cents) / 100.0
        if limit_cents:
            cap_usd = float(limit_cents) / 100.0
            fv = "$%.2f / $%.2f" % (spent_usd, cap_usd)
            sub = "$%.2f of $%.2f included · %s" % (spent_usd, cap_usd, reset)
        else:
            # 没有 included 额度（Free 就是这种）：只说花了多少，不编分母
            fv = "$%.2f used" % spent_usd
            sub = "$%.2f used · %s" % (spent_usd, reset)

    fs = ("%s · %s" % (plan, reset)) if plan and plan != "-" else reset

    return {
        "id": "cursor",
        "name": "CURSOR",
        "plan": plan,
        "pct": max(0.0, min(100.0, pct)),
        "value": "%d%%" % round(pct),
        "sub": sub,
        "fv": fv,
        "fs": fs,
        "ok": True,
    }


def _workbuddy_item() -> dict | None:
    """WorkBuddy 没有对外额度接口，用上下文窗口占用当额度。

    只算最近 24 小时动过的会话；used/size 是 token，满 300k 就会压缩，
    这是本机能看到的、唯一带分母的消耗指标。
    """
    if not os.path.exists(WB_DB):
        return None

    con = sqlite3.connect("file:%s?mode=ro" % WB_DB.replace("\\", "/"), uri=True, timeout=2)
    try:
        rows = con.execute("select used,size,updated_at from session_usage").fetchall()
    finally:
        con.close()

    cutoff = (time.time() - 86400) * 1000
    live = [r for r in rows if (r[2] or 0) >= cutoff]
    if not live:
        return None

    used, size = max(((int(r[0] or 0), int(r[1] or 1)) for r in live),
                     key=lambda t: t[0] / max(t[1], 1))
    pct = used * 100.0 / max(size, 1)
    return {
        "id": "workbuddy",
        "name": "WORKBUDDY",
        "plan": "ctx",
        "pct": max(0.0, min(100.0, pct)),
        "value": "%.1fk / %dk" % (used / 1000.0, size / 1000),
        "sub": "context · fullest of %d session%s" % (len(live), "" if len(live) == 1 else "s"),
        "fv": "%.1fk / %dk" % (used / 1000.0, size / 1000),
        "fs": ("context window" if len(live) == 1
               else "context · fullest of %d" % len(live)),
        "ok": True,
    }


def _deepseek_key() -> str | None:
    k = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("DSH_API_KEY")
    if k:
        return k.strip()
    for p in ("~/.deepseek/config.json", "~/.dsh/config.json"):
        try:
            with open(os.path.expanduser(p), encoding="utf-8") as f:
                cfg = json.load(f)
            k = cfg.get("api_key") or cfg.get("apiKey")
            if k:
                return str(k).strip()
        except Exception:
            continue
    # DeepSeek 桌面客户端（dsh）把 key 存在 ~/.dsh/.credentials.yaml 的 refs 下。
    # 一行 yaml，不值得为它引 pyyaml，按 key 名抓值即可。
    try:
        with open(os.path.expanduser("~/.dsh/.credentials.yaml"), encoding="utf-8") as f:
            m = re.search(r"^\s*DEEPSEEK_API_KEY\s*:\s*[\"']?([A-Za-z0-9_\-]+)",
                          f.read(), re.M)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _dsh_item() -> dict:
    key = _deepseek_key()
    if not key:
        return {
            "id": "dsh", "name": "DSH", "plan": "-", "pct": -1,
            "value": "no key", "sub": "set DEEPSEEK_API_KEY",
            "fv": "no key", "fs": "no api key on this pc", "ok": False,
        }

    d = _http(DEEPSEEK_BALANCE, headers={"Authorization": "Bearer " + key}, timeout=8)
    infos = d.get("balance_infos") or []
    if not infos:
        return {"id": "dsh", "name": "DSH", "plan": "-", "pct": -1,
                "value": "empty", "sub": "no balance record",
                "fv": "empty", "fs": "no balance record", "ok": False}

    b = infos[0]
    cur = b.get("currency", "CNY")
    total = b.get("total_balance", "0")
    sym = "¥" if cur == "CNY" else ("$" if cur == "USD" else cur + " ")
    # 余额没有分母，进度条留空，靠数字本身说话
    return {
        "id": "dsh", "name": "DSH", "plan": cur, "pct": -1,
        "value": "%s%s" % (sym, total),
        "sub": "balance · %s" % ("available" if d.get("is_available") else "unavailable"),
        "fv": "%s%s" % (sym, total),
        "fs": "balance · %s" % ("available" if d.get("is_available") else "unavailable"),
        "ok": True,
    }


# ---------------------------------------------------------------- 对外

def refresh() -> list[dict]:
    """跑一轮采集。单个失败不影响其它，失败项原样保留在列表里（ok=False）。"""
    global _items, _stamp

    out: list[dict] = []

    for fn, label in ((_cursor_item, "cursor"), (_workbuddy_item, "workbuddy")):
        try:
            it = fn()
            if it:
                out.append(it)
        except Exception as e:
            _warned[label] = str(e)[:120]

    out.append(_deepseek_item_safe())

    with _lock:
        _items = out
        _stamp = time.time()
    return out


def _deepseek_item_safe() -> dict:
    try:
        return _dsh_item()
    except Exception as e:
        _warned["dsh"] = str(e)[:120]
        return {"id": "dsh", "name": "DSH", "plan": "-", "pct": -1,
                "value": "error", "sub": "request failed", "ok": False}


def snapshot() -> dict:
    with _lock:
        items = [dict(i) for i in _items]
        stamp = _stamp
        hist = [dict(s) for s in _hist]
    return {"ts": stamp, "items": items, "warn": dict(_warned), "hist": hist}


def tick() -> None:
    """按 HIST_SEC 给趋势线打一个点。由推送循环每秒调用，内部自己限速。

    规则和固件 proto_feed 里那段一致：同一个 15 秒窗口只存一个样本，最多留
    HIST_N 个；样本按 id 记，所以某一家采集失败时其它几家的历史不会错位。
    """
    global _hist_at
    now = time.time()
    if _hist and now - _hist_at < HIST_SEC:
        return
    with _lock:
        items = [dict(i) for i in _items]
        if not items:
            return
        _hist_at = now
        _hist.append({i["id"]: int(round(i["pct"])) for i in items})
        del _hist[:-HIST_N]


def frame() -> list[dict]:
    """给设备用的精简版：只留 n/p/v/s 四个字段，长度受固件缓冲区限制。"""
    with _lock:
        return [{"n": i["name"], "p": int(round(i["pct"])),
                 "v": str(i.get("fv") or i["value"])[:18],
                 "s": str(i.get("fs") or i["sub"])[:26]} for i in _items]


def start(interval: float = REFRESH_SEC) -> None:
    def loop() -> None:
        while True:
            try:
                refresh()
            except Exception as e:  # pragma: no cover
                _warned["loop"] = str(e)[:120]
            time.sleep(interval)

    threading.Thread(target=loop, name="quota", daemon=True).start()


if __name__ == "__main__":
    import pprint
    import sys
    if "--once" in sys.argv:
        pprint.pprint(refresh())
    else:
        start()
        while True:
            time.sleep(5)
            pprint.pprint(snapshot())
