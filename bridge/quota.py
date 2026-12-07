#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent 额度采集
==============

给屏幕第一页提供「各家的额度还剩多少」。三家三个来源，全都读本机已有的东西，
不额外要用户登录：

  cursor     数据目录（可自定义 user-data-dir）里：优先 state.vscdb 解密 JWT，
             再回退 auth.json。auth.json 可能是旧账号残留，不能抢先。
             → POST /aiserver.v1.DashboardService/GetCurrentPeriodUsage
             拿到 included usage 百分比 + 本计费周期结束时间
  workbuddy  workbuddy.db 的 session_usage
             没有总额度字段，只有每个会话的 used/size（上下文窗口）和
             每次请求的 credit，所以主指标报上下文占用率
  dsh        优先 DSH 登录态（credentials 里 platform grant + x-dsh-auth-token）；
             否则 DEEPSEEK_API_KEY → /user/balance。余额无分母，进度条留空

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

# Cursor 默认目录；真正路径见 _cursor_paths()——很多人用 --user-data-dir 迁走数据。
_CURSOR_DEFAULT_DIR = os.path.expandvars(r"%APPDATA%\Cursor")
_AGENTDECK_DIR = os.path.expandvars(r"%APPDATA%\AgentDeck")
WB_DB = os.path.expanduser("~/.workbuddy/workbuddy.db")

PERIOD_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
PLAN_INFO_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetPlanInfo"
PROFILE_URL = "https://api2.cursor.sh/auth/full_stripe_profile"
DEEPSEEK_BALANCE = "https://api.deepseek.com/user/balance"
# DSH 桌面端登录态走 Platform，不是 OpenAPI sk- key。
# getBalance：x-dsh-auth-token → /api/v0/users/get_user_summary（harness 同源）
DEEPSEEK_PLATFORM_SUMMARY = "https://platform.deepseek.com/api/v0/users/get_user_summary"
DSH_CREDENTIALS = os.path.expanduser("~/.dsh/.credentials.yaml")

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
_cursor_dir: str | None = None
_cursor_dir_at = 0.0


def _remember_cursor_dir(path: str) -> None:
    """下次 Cursor 没开时还能找到迁走的 user-data-dir。"""
    try:
        os.makedirs(_AGENTDECK_DIR, exist_ok=True)
        with open(os.path.join(_AGENTDECK_DIR, "cursor_data_dir.txt"), "w",
                  encoding="utf-8") as f:
            f.write(path)
    except OSError:
        pass


def _cursor_data_dir() -> str:
    """解析 Cursor 真正的用户数据目录。

    本机踩过：默认 %APPDATA%\\Cursor 里只有过期 Free 的 auth.json，
    真·Super 登录态在 E:\\CursorData\\Cursor（启动参数 --user-data-dir）。
    读错目录就会把别人的 0% Free 当成当前配额。
    """
    global _cursor_dir, _cursor_dir_at
    now = time.time()
    if _cursor_dir and now - _cursor_dir_at < 300:
        return _cursor_dir

    candidates: list[str] = []
    for env_key in ("AGENTDECK_CURSOR_DATA", "CURSOR_USER_DATA_DIR"):
        v = os.environ.get(env_key) or ""
        if v.strip():
            candidates.append(os.path.expandvars(v.strip().strip('"')))

    # 正在跑的 Cursor.exe 命令行里抠 --user-data-dir
    try:
        import subprocess
        out = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_Process | "
                "Where-Object { $_.Name -eq 'Cursor.exe' -and $_.CommandLine })."
                "CommandLine",
            ],
            text=True, timeout=8, stderr=subprocess.DEVNULL, errors="replace",
        )
        for line in out.splitlines():
            m = re.search(r'--user-data-dir=(?:"([^"]+)"|(\S+))', line)
            if m:
                candidates.append(m.group(1) or m.group(2))
    except Exception:
        pass

    remembered = os.path.join(_AGENTDECK_DIR, "cursor_data_dir.txt")
    try:
        with open(remembered, encoding="utf-8") as f:
            p = f.read().strip()
            if p:
                candidates.append(p)
    except OSError:
        pass

    candidates.append(_CURSOR_DEFAULT_DIR)

    seen: set[str] = set()
    picked = _CURSOR_DEFAULT_DIR
    for c in candidates:
        c = os.path.normpath(c)
        if not c or c.lower() in seen:
            continue
        seen.add(c.lower())
        # 有 Local State + state.vscdb 才算「真·IDE 配置目录」；
        # 只有 auth.json 的空壳目录（本机 %APPDATA%\Cursor）会骗过明文路径。
        vscdb = os.path.join(c, "User", "globalStorage", "state.vscdb")
        local_state = os.path.join(c, "Local State")
        if os.path.isfile(vscdb) and os.path.isfile(local_state):
            picked = c
            break
        if os.path.isfile(os.path.join(c, "auth.json")) and picked == _CURSOR_DEFAULT_DIR:
            picked = c

    _cursor_dir, _cursor_dir_at = picked, now
    if picked != _CURSOR_DEFAULT_DIR:
        _remember_cursor_dir(picked)
    return picked


def _cursor_paths() -> tuple[str, str, str]:
    root = _cursor_data_dir()
    return (
        os.path.join(root, "auth.json"),
        os.path.join(root, "Local State"),
        os.path.join(root, "User", "globalStorage", "state.vscdb"),
    )


def _token_from_vscdb(local_state: str, vscdb: str) -> str | None:
    """Local State 的 DPAPI 密钥 + state.vscdb 里 cursorAuth/accessToken。

    新前缀 `cursor-safe-storage:v1:<b64>`，解完仍是 Electron v10 AES-GCM blob。
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    with open(local_state, encoding="utf-8") as f:
        state = json.load(f)
    key = _dpapi(base64.b64decode(state["os_crypt"]["encrypted_key"])[5:])

    con = sqlite3.connect("file:%s?mode=ro" % vscdb.replace("\\", "/"),
                          uri=True, timeout=2)
    try:
        row = con.execute(
            "select value from ItemTable where key='cursorAuth/accessToken'"
        ).fetchone()
    finally:
        con.close()
    if not row or not row[0]:
        return None

    raw_s = row[0]
    if isinstance(raw_s, bytes):
        blob = raw_s
    else:
        s = str(raw_s)
        if s.count(".") == 2 and s.startswith("eyJ"):
            return s
        # cursor-safe-storage:v1:<b64> 或历史形态 …:…:<b64>
        if ":" in s:
            s = s.split(":")[-1]
        blob = base64.b64decode(s)

    if not blob.startswith(b"v10"):
        raise ValueError("unexpected safeStorage magic %r" % blob[:8])
    return AESGCM(key).decrypt(blob[3:15], blob[15:], None).decode()


def _token_from_auth_json(path: str) -> str | None:
    with open(path, encoding="utf-8") as f:
        auth = json.load(f)
    tok = auth.get("accessToken") or auth.get("token")
    if isinstance(tok, str) and tok.count(".") == 2:
        return tok
    return None


def _cursor_token() -> str | None:
    """解出 Cursor 的 JWT。

    顺序刻意是 vscdb → auth.json：本机 auth.json 曾是另一个 Free 账号的明文 JWT，
    API 仍 200，但计划/用量跟 IDE 设置页（Super 周额度）完全对不上。
    """
    global _cursor_tok, _cursor_tok_at, _cursor_plan
    if _cursor_tok and time.time() - _cursor_tok_at < 1800:
        return _cursor_tok

    auth_json, local_state, vscdb = _cursor_paths()
    errs: list[str] = []

    if os.path.isfile(local_state) and os.path.isfile(vscdb):
        try:
            tok = _token_from_vscdb(local_state, vscdb)
            if tok:
                _cursor_tok, _cursor_tok_at = tok, time.time()
                _cursor_plan = None  # 换账号后别沿用旧 plan 缓存
                _warned.pop("cursor", None)
                return tok
        except Exception as e:
            errs.append("vscdb: %s" % e)

    if os.path.isfile(auth_json):
        try:
            tok = _token_from_auth_json(auth_json)
            if tok:
                _cursor_tok, _cursor_tok_at = tok, time.time()
                _cursor_plan = None
                _warned.pop("cursor", None)
                return tok
        except Exception as e:
            errs.append("auth.json: %s" % e)

    if errs:
        _warned["cursor"] = "; ".join(errs)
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

def _cursor_included_pct(d: dict, pu: dict) -> float | None:
    """Cursor 面板上的「included usage %」。

    Cursor 员工确认（forum 2026-08）：displayMessage 用 includedSpend/limit；
    totalPercentUsed / autoPercentUsed 是另一套内部池指标，会跟面板对不上。
    本机 Free 实测：displayMessage=0%，totalPercentUsed=50% —— 用错字段就
    会画半管进度条，看着像还剩一半，其实 included 额度是 0。
    """
    limit = pu.get("limit")
    included = pu.get("includedSpend")
    try:
        lim = float(limit) if limit is not None else 0.0
        if lim > 0 and included is not None:
            return max(0.0, min(100.0, 100.0 * float(included) / lim))
    except (TypeError, ValueError):
        pass

    msg = str(d.get("displayMessage") or "")
    if re.search(r"hit your usage limit", msg, re.I):
        return 100.0
    m = re.search(r"used\s+(\d+(?:\.\d+)?)\s*%", msg, re.I)
    if m:
        return max(0.0, min(100.0, float(m.group(1))))
    return None


def _cursor_item() -> dict | None:
    tok = _cursor_token()
    if not tok:
        return None

    d = _http(PERIOD_URL, data=b"{}",
              headers={"Authorization": "Bearer " + tok,
                       "Content-Type": "application/json"}, timeout=10)
    pu = d.get("planUsage") or {}

    # 进度条跟 Cursor 设置页同一套「included %」，不要用 totalPercentUsed
    pct = _cursor_included_pct(d, pu)
    if pct is None:
        pct = float(pu.get("totalPercentUsed") or 0)

    # 金额单位是「分」，不是美元；displayThreshold 是基点（1/10000），
    # 它不是额度，绝不能拿来当分母（曾经这么写，Free 账号被显示成 $100/$200）。
    spent_cents = pu.get("totalSpend")
    included_cents = pu.get("includedSpend")
    limit_cents = pu.get("limit")          # Free 账号没有这个字段：included 额度是 0
    auto_pct = float(pu.get("autoPercentUsed") or 0)

    reset = _reset_text(int(d.get("billingCycleEnd") or 0))
    plan = _plan_name()

    fv, sub = "-", reset
    if limit_cents:
        # 有 included 上限：主数字用 included/limit（跟面板一致）
        try:
            used_cents = float(included_cents) if included_cents is not None else float(spent_cents or 0)
            cap_usd = float(limit_cents) / 100.0
            used_usd = used_cents / 100.0
            fv = "$%.2f / $%.2f" % (used_usd, cap_usd)
            sub = "$%.2f of $%.2f included · %s" % (used_usd, cap_usd, reset)
        except (TypeError, ValueError):
            fv, sub = "-", reset
    elif spent_cents is not None:
        # Free / 无 included 上限：只报花了多少。Auto 池耗尽时在副标题点明，
        # 否则 0% 进度条 + 静默会让人以为"还能用"。
        spent_usd = float(spent_cents) / 100.0
        fv = "$%.2f used" % spent_usd
        if auto_pct >= 99.5:
            sub = "$%.2f used · Auto empty" % spent_usd
        else:
            sub = "$%.2f used · %s" % (spent_usd, reset)
    else:
        # Super/Ultra 周额度：planUsage 只有百分比，没有美元 included/limit。
        # 跟设置页「Weekly usage limit 36%」对齐，主数字就显示百分比。
        fv = "%d%%" % round(pct)
        sub = ("%s · %s" % (plan, reset)) if plan and plan != "-" else reset

    # fs 上屏只有 26 字符：Free + Auto empty 比 reset 更关键
    if not limit_cents and spent_cents is not None and auto_pct >= 99.5:
        fs = ("%s · Auto empty" % plan) if plan and plan != "-" else "Auto empty"
    else:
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

    used/size 是 token，满 300k 就会压缩——本机能看到的、唯一带分母的消耗指标。
    优先取最近 24h 动过的会话里最满的一条；若都静默了，退回全库最近一条并
    在副标题标年龄（"3d ago"），避免配额页整张卡消失，也避免把僵尸占用当实时。
    """
    if not os.path.exists(WB_DB):
        return None

    con = sqlite3.connect("file:%s?mode=ro" % WB_DB.replace("\\", "/"), uri=True, timeout=2)
    try:
        rows = con.execute("select used,size,updated_at from session_usage").fetchall()
    finally:
        con.close()
    if not rows:
        return None

    now_ms = time.time() * 1000
    cutoff = now_ms - 86400 * 1000
    live = [r for r in rows if (r[2] or 0) >= cutoff]
    stale = False
    if live:
        pick = max(live, key=lambda r: int(r[0] or 0) / max(int(r[1] or 1), 1))
        pool_n = len(live)
    else:
        # 24h 内没人动：宁显示最近一条 + 年龄，也不整卡消失（用户要看配额页）
        pick = max(rows, key=lambda r: r[2] or 0)
        pool_n = 1
        stale = True

    used, size = int(pick[0] or 0), int(pick[1] or 1)
    pct = used * 100.0 / max(size, 1)
    fv = "%.1fk / %dk" % (used / 1000.0, size / 1000)

    if stale:
        age_h = max(0.0, (now_ms - (pick[2] or 0)) / 3600000.0)
        if age_h >= 48:
            age = "%dd ago" % max(1, int(age_h // 24))
        else:
            age = "%dh ago" % max(1, int(age_h))
        sub = "context · last %s" % age
        fs = "context · %s" % age
    elif pool_n == 1:
        sub = "context window"
        fs = "context window"
    else:
        sub = "context · fullest of %d sessions" % pool_n
        fs = "context · fullest of %d" % pool_n

    return {
        "id": "workbuddy",
        "name": "WORKBUDDY",
        "plan": "ctx",
        "pct": max(0.0, min(100.0, pct)),
        "value": fv,
        "sub": sub,
        "fv": fv,
        "fs": fs,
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
        with open(DSH_CREDENTIALS, encoding="utf-8") as f:
            m = re.search(r"^\s*DEEPSEEK_API_KEY\s*:\s*[\"']?([A-Za-z0-9_\-]+)",
                          f.read(), re.M)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _deepseek_account_token() -> str | None:
    """DSH 登录态 grant（platform.deepseek.com），不是 OpenAPI sk- key。

    本机实测：refs.DEEPSEEK_API_KEY 已 401，但 deepseek-account-platform/default
    的 token + 头 x-dsh-auth-token 仍能拉到余额。和 harness 的 getBalance 同源。
    """
    try:
        with open(DSH_CREDENTIALS, encoding="utf-8") as f:
            text = f.read()
        m = re.search(
            r"deepseek-account-platform/default:.*?^\s+token:\s*([A-Za-z0-9_\-]+)",
            text, re.M | re.S,
        )
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _fmt_money(sym: str, raw) -> str:
    """Platform 会回 '4.4480928400000000' 这种尾巴，屏上只留到分。"""
    try:
        return "%s%.2f" % (sym, float(raw))
    except (TypeError, ValueError):
        return "%s%s" % (sym, raw)


def _dsh_from_platform(tok: str) -> dict:
    d = _http(DEEPSEEK_PLATFORM_SUMMARY,
              headers={"x-dsh-auth-token": tok, "Accept": "application/json"},
              timeout=10)
    # Platform 业务错误也常 HTTP 200 + code!=0（例如 40003 登录失效）
    if int(d.get("code") or 0) != 0:
        raise RuntimeError("platform auth %s" % (d.get("msg") or d.get("code")))
    biz = ((d.get("data") or {}).get("biz_data") or {})
    normals = biz.get("normal_wallets") or []
    bonuses = biz.get("bonus_wallets") or []
    if not normals and not bonuses:
        raise RuntimeError("no wallets")

    # 同币种把充值钱包 + 赠送金加总；优先 CNY
    by_cur: dict[str, float] = {}
    for w in list(normals) + list(bonuses):
        cur = str(w.get("currency") or "CNY")
        try:
            by_cur[cur] = by_cur.get(cur, 0.0) + float(w.get("balance") or 0)
        except (TypeError, ValueError):
            continue
    if not by_cur:
        raise RuntimeError("empty wallet amounts")
    cur = "CNY" if "CNY" in by_cur else next(iter(by_cur))
    total = by_cur[cur]
    sym = "¥" if cur == "CNY" else ("$" if cur == "USD" else cur + " ")
    fv = _fmt_money(sym, total)
    return {
        "id": "dsh", "name": "DEEPSEEK", "plan": cur, "pct": -1,
        "value": fv,
        "sub": "balance · account",
        "fv": fv,
        "fs": "balance · account",
        "ok": True,
    }


def _dsh_from_api_key(key: str) -> dict:
    d = _http(DEEPSEEK_BALANCE, headers={"Authorization": "Bearer " + key}, timeout=8)
    infos = d.get("balance_infos") or []
    if not infos:
        return {"id": "dsh", "name": "DEEPSEEK", "plan": "-", "pct": -1,
                "value": "empty", "sub": "no balance record",
                "fv": "empty", "fs": "no balance record", "ok": False}

    b = infos[0]
    cur = b.get("currency", "CNY")
    total = b.get("total_balance", "0")
    sym = "¥" if cur == "CNY" else ("$" if cur == "USD" else cur + " ")
    fv = _fmt_money(sym, total)
    # 余额没有分母，进度条留空，靠数字本身说话
    return {
        "id": "dsh", "name": "DEEPSEEK", "plan": cur, "pct": -1,
        "value": fv,
        "sub": "balance · %s" % ("available" if d.get("is_available") else "unavailable"),
        "fv": fv,
        "fs": "balance · %s" % ("available" if d.get("is_available") else "unavailable"),
        "ok": True,
    }


def _dsh_item() -> dict:
    # 1) DSH 登录态（本机常用、且 sk- key 过期时仍活着）
    tok = _deepseek_account_token()
    if tok:
        try:
            return _dsh_from_platform(tok)
        except Exception as e:
            _warned["dsh"] = "account: %s" % str(e)[:100]

    # 2) OpenAPI sk- key（环境变量 / config / credentials.refs）
    key = _deepseek_key()
    if not key:
        return {
            "id": "dsh", "name": "DEEPSEEK", "plan": "-", "pct": -1,
            "value": "no key", "sub": "sign in DSH or set key",
            "fv": "no key", "fs": "sign in DSH or set key", "ok": False,
        }
    try:
        return _dsh_from_api_key(key)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return {
                "id": "dsh", "name": "DEEPSEEK", "plan": "-", "pct": -1,
                "value": "bad key", "sub": "api key rejected",
                "fv": "bad key", "fs": "api key rejected", "ok": False,
            }
        raise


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
        return {"id": "dsh", "name": "DEEPSEEK", "plan": "-", "pct": -1,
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
