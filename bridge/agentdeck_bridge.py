#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AgentDeck Bridge
===================

把各家的 Agent 事件转成一条状态流，推给 ESP32 小屏。
Cursor 走 hooks（事件推过来），WorkBuddy 走本地库轮询（见 wb_tasks.py），
DSH 的额度由 quota.py 统一抓。

    Cursor hooks ×N ──curl──> 本服务 ──┬─ USB 串口 ──> ESP32-C6 AMOLED
    WorkBuddy 任务表 ──轮询──┘          └─ WiFi + 令牌 ──> 同一块板

两个关键设计：
  * 多会话：每个 conversation_id 独立一个状态槽，聚合出「谁在等我」。
  * 等待确认：Cursor 没有"等待审批"事件，用 beforeXExecution → afterXExecution
    之间的空窗推断。3 秒没回 = 大概率有个 allow 在等你；超过 30 秒则判定为
    长时间运行的命令，退回 working，避免误报。

两条链路可以同时推：USB 是插上线就用的零配置路径，WiFi 是拔了线之后的路径，
需要先在 device.py 里配对拿到令牌。板子按 seq 去重，重复帧直接丢弃。

用法：
    python agentdeck_bridge.py                 # 自动找 COM 口（VID 303A）
    python agentdeck_bridge.py --port COM7
    python agentdeck_bridge.py --mock          # 不碰串口，只跑状态机 + 网页
    python agentdeck_bridge.py --verbose       # 打印每个原始事件
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import queue
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

import day_stats
import device
import dsh_tasks
import pages
import pairhost
import quota
import stock_quotes
import water
import wb_tasks
from device import DeviceLink, PairError, TokenStore

try:
    import serial  # type: ignore
    from serial.tools import list_ports  # type: ignore

    HAVE_SERIAL = True
except Exception:  # pragma: no cover
    serial = None  # type: ignore
    list_ports = None  # type: ignore
    HAVE_SERIAL = False


# 监听 0.0.0.0：设备在局域网另一头，绑 127.0.0.1 的话它永远连不上。
# 对外暴露的入口只有配对（要 6 位码）和 /api/state（要令牌）；
# /event 是 Cursor 钩子的入口，只认本机回环，见 Handler.do_POST。
HOST = "0.0.0.0"
PORT = 8788
VERSION = "0.3.1"      # 与固件 BUDDY_FW_VERSION 同步
ESP_VID = 0x303A

HERE = os.path.dirname(os.path.abspath(__file__))
SCREEN_HTML = os.path.join(HERE, "virtual_screen.html")

# ---------------------------------------------------------------------------
# OTA：把本机编译好的固件挂到 /fw.bin，让设备自己来拉
#
# 设备是拉的那一方（firmware/src/net.cpp 的 ota_run）：它拿到帧里的 ota 地址，
# 用户点一下才 GET 这个 URL 写进 OTA 分区。所以这里只需要"有文件就挂出来"，
# 没有文件就不带这两个键——设备会显示 no computer，而不是报错。
# ---------------------------------------------------------------------------
FW_BIN = os.path.join(os.path.dirname(HERE), "firmware", ".pio", "build",
                      "amoled216", "firmware.bin")
_FW = {"key": None, "url": "", "stamp": ""}
_LAN_IP = ""


def lan_ip() -> str:
    """本机在局域网里的地址。设备要从这个地址拉文件，127.0.0.1 它够不着。"""
    global _LAN_IP
    if not _LAN_IP:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 53))    # 不发包，只让内核挑一条出网路由
            _LAN_IP = s.getsockname()[0]
            s.close()
        except OSError:
            _LAN_IP = "127.0.0.1"
    return _LAN_IP


def fw_info() -> tuple[str, str]:
    """(下载地址, 构建戳)；没有编译产物时是空串。

    构建戳 = 文件大小 + 修改时间的十六进制。设备只是拿它比对"这一版是不是
    已经刷过"，不做完整性校验——那件事由 Content-Length + Update 自己管。
    """
    try:
        st = os.stat(FW_BIN)
    except OSError:
        return "", ""
    key = (st.st_size, int(st.st_mtime))
    if _FW["key"] != key:
        _FW["key"] = key
        _FW["stamp"] = f"{st.st_size:x}{int(st.st_mtime):x}"[:19]
        _FW["url"] = f"http://{lan_ip()}:{ARGS.http_port}/fw.bin"
    return _FW["url"], _FW["stamp"]

# 打包后找 virtual_screen.html 的顺序：
#   1) exe 同目录（方便改预览不重打包）
#   2) PyInstaller 解出来的 _MEIPASS（onedir 的 _internal）
# 开发态走上面的 HERE，不动。
if getattr(sys, "frozen", False):
    _cands = [
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "virtual_screen.html"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "virtual_screen.html"),
    ]
    for _p in _cands:
        if _p and os.path.isfile(_p):
            SCREEN_HTML = _p
            break

# 状态取值必须与固件 ui.cpp 的枚举一致
S_IDLE, S_THINK, S_WORK, S_WAIT, S_DONE, S_ERR, S_OFF, S_STALE = (
    "idle", "think", "work", "wait", "done", "err", "off", "stale")

URGENCY = {S_ERR: 5, S_WAIT: 4, S_WORK: 3, S_THINK: 2, S_STALE: 2, S_DONE: 1, S_IDLE: 0, S_OFF: 0}

# NEEDS YOU 不再靠"工具发了 3~30 秒没回"猜：长 npm/build 会误报，真弹窗拖过 30s
# 又会退回 work、再变 stale→屏上写成 OFFLINE。改成只认 beforeShell/MCP 闸门事件，
# 工具真正开跑（preToolUse / after*）再清掉。
STALE_SESSION = 45.0   # 单个会话多久没事件算 stale（working/thinking）
STALE_AFTER = 1800.0   # 30 分钟无事件的已收尾会话从列表移除
MAX_SESSIONS = 5       # 屏幕最多显示 5 个会话

# 列表帧里的 detail 只发 40 字符（屏上就一行），但详情页要显示原文。
# 状态机内部多留一些；详情页改成 console 日志后，整段正文预算见 DETAIL_LOG_CHARS。
DETAIL_KEEP = 170
# console 可滚动：推最近 24 行；本机多留 40。跟固件 BUDDY_DETAIL_TEXT / LOG_N 对齐。
LOG_LINES = 24
LOG_LINE_KEEP = 52
DETAIL_LOG_CHARS = 1400
LOG_KEEP = 40

# 离线时钟页的天气地点：电脑在每帧里捎给设备，设备自己按坐标去取天气。
# 不用 IP 定位——这台机器的出口 IP 在香港，ip-api 会把它定位成 Kwai Chung。
# 离线时钟页天气坐标：跟用户常住地走，不是设备 IP 定位（出口常在香港会定错）。
WX = {"lat": 24.48, "lon": 118.09, "city": "Xiamen"}


def _clip(s: Any, n: int) -> str:
    if s is None:
        return ""
    s = re.sub(r"\s+", " ", str(s)).strip()
    return s if len(s) <= n else s[: n - 1] + "\u2026"


def _basename(p: Any) -> str:
    if not p:
        return ""
    try:
        return os.path.basename(str(p).replace("\\", "/").rstrip("/"))
    except Exception:
        return str(p)


# 列表标题预算：wire() 里 label 截 20，这里多留一点给详情页。
TITLE_KEEP = 40
# composer 元数据会改，缓存别太久；也别每个 hook 都开一次 sqlite。
_COMPOSER_META_TTL = 30.0
_composer_meta_cache: dict[str, tuple[dict, float]] = {}


def _cursor_composer_meta(sid: str) -> dict:
    """读 Cursor 会话头：侧栏名 + 是不是子 agent。

    子 agent（Task 工具拉起来的 general-purpose 等）有自己的 composerId 和 name，
    侧栏里找不到那一行——hooks 却照样打事件，屏上就会冒出"Store monthly metrics
    memory"这种幽灵会话。发现有 parentComposerId 就归并到父会话。

    来源（Cursor 3.x，本机实测）：
      User/globalStorage/state.vscdb → composerHeaders
      回退 name：cursorDiskKV 键 composerData:<id>
    """
    empty = {"name": "", "parent": "", "subagent": False}
    if not sid or sid == "default":
        return dict(empty)
    now = time.time()
    hit = _composer_meta_cache.get(sid)
    if hit and now - hit[1] < _COMPOSER_META_TTL:
        return dict(hit[0])

    meta = dict(empty)
    try:
        root = quota._cursor_data_dir()
    except Exception:
        root = os.path.expandvars(r"%APPDATA%\Cursor")
    db = os.path.join(root, "User", "globalStorage", "state.vscdb")
    if not os.path.isfile(db):
        return meta

    try:
        import sqlite3
        # 短 id（wire 只留 8 位）也要能对上完整 composerId
        like = sid if len(sid) >= 32 else (sid + "%")
        con = sqlite3.connect(
            "file:%s?mode=ro&immutable=1" % db.replace("\\", "/"),
            uri=True, timeout=2,
        )
        try:
            row = con.execute(
                "select composerId, value from composerHeaders where composerId like ?",
                (like,),
            ).fetchone()
            if row and row[1]:
                raw = row[1]
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", "replace")
                try:
                    o = json.loads(raw) or {}
                except Exception:
                    o = {}
                meta["name"] = str(o.get("name") or "").strip()
                sub = o.get("subagentInfo") or {}
                if isinstance(sub, dict) and sub.get("parentComposerId"):
                    meta["subagent"] = True
                    meta["parent"] = str(sub.get("parentComposerId") or "")
                elif o.get("isBestOfNSubcomposer"):
                    meta["subagent"] = True
            if not meta["name"]:
                # 完整 id 才能查 composerData；短 id 用 headers 里解析到的
                full = row[0] if row else sid
                crow = con.execute(
                    "select value from cursorDiskKV where key=?",
                    ("composerData:%s" % full,),
                ).fetchone()
                if crow and crow[0]:
                    raw = crow[0]
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", "replace")
                    try:
                        meta["name"] = str(
                            (json.loads(raw) or {}).get("name") or ""
                        ).strip()
                    except Exception:
                        pass
        finally:
            con.close()
    except Exception:
        return dict(hit[0]) if hit else meta

    meta["name"] = _clip(meta["name"], TITLE_KEEP)
    _composer_meta_cache[sid] = (dict(meta), now)
    return meta


def _cursor_composer_name(sid: str) -> str:
    return _cursor_composer_meta(sid).get("name") or ""


def _as_dict(v: Any) -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v.strip():
        try:
            d = json.loads(v)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return {}


def describe_tool(name: str, tool_input: Any) -> tuple[str, str]:
    ti = _as_dict(tool_input)
    n = (name or "").lower()

    def pick(*keys: str) -> str:
        for k in keys:
            if ti.get(k):
                return str(ti[k])
        return ""

    # 这里都按 DETAIL_KEEP 留：列表帧在 wire() 里自己截到 40，
    # 详情页（dt）要的是原文——命令、查询词被截成半句就没意义了。
    if "shell" in n or "terminal" in n or "command" in n:
        return "SHELL", _clip(pick("command", "cmd", "command_line"), DETAIL_KEEP)
    if "edit" in n or "write" in n or "apply" in n or "patch" in n:
        return "EDIT", _clip(pick("file_path", "target_file", "path"), DETAIL_KEEP)
    if "read" in n or "fetch" in n or "open" in n:
        return "READ", _clip(pick("file_path", "target_file", "path"), DETAIL_KEEP)
    if "grep" in n or "search" in n or "find" in n:
        return "SEARCH", _clip(pick("query", "pattern", "search_term"), DETAIL_KEEP)
    if "list" in n or "glob" in n:
        return "LIST", _clip(pick("target_directory", "path", "glob_pattern"), DETAIL_KEEP)
    if "delete" in n or n.startswith("rm"):
        return "DELETE", _clip(_basename(pick("file_path", "path")), DETAIL_KEEP)
    if "mcp" in n:
        return "MCP", _clip(name, DETAIL_KEEP)
    if "todo" in n or "plan" in n:
        return "PLAN", ""
    if "web" in n:
        return "WEB", _clip(pick("url", "query"), DETAIL_KEEP)
    return _clip((name or "TOOL").upper(), 10), _clip(json.dumps(ti, ensure_ascii=False), DETAIL_KEEP)


def short_model(m: str) -> str:
    if not m:
        return ""
    low = str(m).lower()
    for key, label in (("opus", "opus"), ("sonnet", "sonnet"), ("haiku", "haiku"),
                       ("composer", "composer"), ("gpt-5", "gpt-5"), ("gpt-4", "gpt-4"),
                       ("gemini", "gemini"), ("grok", "grok")):
        if key in low:
            ver = re.search(r"(\d+(?:\.\d+)?)", low)
            return f"{label} {ver.group(1)}" if ver else label
    return _clip(m, 14)


# --------------------------------------------------------------------------
# 单个会话
# --------------------------------------------------------------------------
@dataclass
class Session:
    sid: str
    project: str = "agent"
    # 会话名：Cursor composerHeaders/composerData 的 name。空则退回 project。
    title: str = ""
    title_at: float = 0.0
    model: str = ""
    status: str = S_IDLE
    action: str = ""
    detail: str = ""
    step: int = 0
    run_start: Optional[float] = None
    frozen: Optional[float] = None
    pending_at: Optional[float] = None
    pending_kind: str = ""
    note: str = ""
    last_event: float = 0.0
    first_seen: float = 0.0
    label: str = ""
    # 详情页 console：一行一条过程，最新在下。不是给列表用的。
    logs: list = field(default_factory=list)

    def log(self, kind: str, text: str = "") -> None:
        """追加一条 console 行。满了丢最旧的。"""
        hhmm = time.strftime("%H:%M")
        kind = _clip((kind or "").upper(), 10)
        body = _clip(text or "", LOG_LINE_KEEP)
        line = f"{hhmm}  {kind}" + (f"  {body}" if body else "")
        self.logs.append(line)
        if len(self.logs) > LOG_KEEP:
            del self.logs[:-LOG_KEEP]

    def console_text(self) -> str:
        """点开详情时推给设备的正文：最后 LOG_LINES 行，换行拼接。"""
        lines = self.logs[-LOG_LINES:] if self.logs else []
        if not lines:
            # 还没记过日志：至少把当前动作摊成一行，别让详情页空白
            kind = self.action or self.eff_status().upper()
            body = self.detail or ""
            if kind or body:
                lines = [f"{time.strftime('%H:%M')}  {_clip(kind, 10)}"
                         + (f"  {_clip(body, LOG_LINE_KEEP)}" if body else "")]
        text = "\n".join(lines)
        return text[:DETAIL_LOG_CHARS]

    def ensure_title(self, force: bool = False) -> None:
        # 允许定期刷新：用户在侧栏改名后，列表别一直显示旧名
        if (not force and self.title
                and time.time() - self.title_at < _COMPOSER_META_TTL):
            return
        name = _cursor_composer_name(self.sid)
        if name:
            self.title = name
            self.title_at = time.time()

    def elapsed(self) -> int:
        if self.frozen is not None:
            return int(self.frozen)
        if self.run_start is None:
            return 0
        return max(0, int(time.time() - self.run_start))

    def eff_status(self) -> str:
        """WAIT 以 status 为准（beforeShell/MCP 写入）；过期的 work/think 标 stale。"""
        # 审批态本身就表示"卡在弹窗"，别 45s 无事件就改成 stale——用户可能还在读命令。
        if self.status == S_WAIT:
            return S_WAIT
        if self.status in (S_WORK, S_THINK) and time.time() - self.last_event > STALE_SESSION:
            return S_STALE
        return self.status

    def clear_pending(self) -> None:
        self.pending_at = None
        self.pending_kind = ""


# --------------------------------------------------------------------------
# 多会话聚合
# --------------------------------------------------------------------------
class Machine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.sessions: dict[str, Session] = {}
        self.seq = 0

    def _canonical_sid(self, raw_sid: str) -> str:
        """子 agent 的 composerId 归并到父会话，避免屏上冒出侧栏没有的幽灵行。"""
        sid = raw_sid or "default"
        meta = _cursor_composer_meta(sid)
        parent = meta.get("parent") or ""
        if meta.get("subagent") and parent:
            return parent
        return sid

    def _session(self, ev: dict) -> Session:
        raw = ev.get("conversation_id") or ev.get("session_id") or "default"
        sid = self._canonical_sid(raw)
        s = self.sessions.get(sid)
        if s is None:
            roots = ev.get("workspace_roots") or []
            proj = _basename(roots[0]) if isinstance(roots, list) and roots else ""
            s = Session(sid=sid, project=proj or "agent", first_seen=time.time())
            self.sessions[sid] = s
        elif not s.project or s.project in ("agent", "cursor"):
            roots = ev.get("workspace_roots") or []
            if isinstance(roots, list) and roots:
                s.project = _basename(roots[0]) or s.project
        # hooks 不带会话名；每次事件顺手从本机 composerHeaders 对齐侧栏名
        s.ensure_title()
        return s

    def on_event(self, ev: dict) -> None:
        with self._lock:
            s = self._session(ev)
            s.last_event = time.time()
            if ev.get("model"):
                s.model = short_model(ev["model"])
            self._apply(s, (ev.get("hook_event_name") or ev.get("event") or "").strip(), ev)
            self.seq += 1
            self._prune()

    def _apply(self, s: Session, name: str, ev: dict) -> None:
        if not name:
            return

        if name == "sessionStart":
            s.status = S_IDLE
            s.action, s.detail, s.note = "", "", ""
            s.step, s.run_start, s.frozen = 0, None, None
            s.logs.clear()
            s.log("START")
            s.clear_pending()
            return

        if name == "beforeSubmitPrompt":
            if s.run_start is None:
                s.run_start, s.frozen, s.step = time.time(), None, 0
            s.status = S_THINK
            s.action = "PROMPT"
            s.detail = _clip(ev.get("prompt", ""), DETAIL_KEEP)
            # 标题跟 Cursor 侧栏走，不拿 prompt 冒充；这里顺手刷一次库里的 name
            s.ensure_title(force=True)
            s.note = ""
            s.log("PROMPT", s.detail)
            s.clear_pending()
            return

        if name in ("afterAgentThought", "afterAgentResponse"):
            if s.run_start is None:
                s.run_start, s.frozen = time.time(), None
            s.status = S_THINK
            s.action = "THINKING" if name == "afterAgentThought" else "RESPONDING"
            s.detail = _clip(ev.get("text", ""), DETAIL_KEEP)
            # THINK/RESPOND 正文太长也太碎：console 只记动作，详情仍保留原文给列表第二行
            s.log("THINK" if name == "afterAgentThought" else "REPLY")
            s.clear_pending()
            return

        # 审批闸门：Cursor 弹窗出现前就会打到这里。stdout 回 {}，不改原生审批；
        # 状态直接写成 WAIT，等 preToolUse / after* 证明已经放行再回到 work。
        if name in ("beforeShellExecution", "beforeMCPExecution"):
            if s.run_start is None:
                s.run_start, s.frozen = time.time(), None
            if name == "beforeShellExecution":
                kind, detail = "SHELL", _clip(ev.get("command", ""), DETAIL_KEEP)
            else:
                kind, detail = "MCP", _clip(ev.get("tool_name"), 40)
            s.status = S_WAIT
            s.action, s.detail = kind, detail
            s.step += 1
            s.note = ""
            s.log("ASK", detail)
            s.pending_at = time.time()
            s.pending_kind = kind
            return

        if name == "preToolUse":
            if s.run_start is None:
                s.run_start, s.frozen = time.time(), None
            # 工具真正开跑（含用户刚点了允许）：清掉 NEEDS YOU
            kind, detail = describe_tool(ev.get("tool_name") or "", ev.get("tool_input"))
            s.status = S_WORK
            s.action, s.detail = kind, detail
            s.step += 1
            s.note = ""
            s.log(kind, detail)
            s.clear_pending()
            return

        if name in ("postToolUse", "afterMCPExecution", "afterShellExecution", "postToolUseFailure"):
            if name == "afterShellExecution":
                d = ev.get("duration")
                s.action = "SHELL"
                s.detail = _clip(ev.get("command", ""), DETAIL_KEEP) + (f"  {int(d) / 1000:.1f}s" if d else "")
                s.log("SHELL", s.detail)
            if name == "postToolUseFailure":
                s.note = "tool failed"
                s.log("FAIL", _clip(ev.get("error_message") or "tool failed", LOG_LINE_KEEP))
            else:
                s.note = ""
            s.clear_pending()
            s.status = S_WORK
            return

        if name == "afterFileEdit":
            if s.run_start is None:
                s.run_start, s.frozen = time.time(), None
            s.status = S_WORK
            s.action = "EDIT"
            s.detail = _clip(_basename(ev.get("file_path")), 40)
            s.step += 1
            s.log("EDIT", s.detail)
            s.clear_pending()
            return

        if name == "preCompact":
            s.status = S_THINK
            s.action = "COMPACTING"
            s.detail = "context window"
            s.log("COMPACT", "context window")
            return

        if name == "subagentStart":
            s.status = S_WORK
            s.action = "SUBAGENT"
            s.detail = _clip(ev.get("agent_name") or ev.get("description") or "", 40)
            s.log("SUBAGENT", s.detail)
            return

        if name == "stop":
            st = (ev.get("status") or "completed").lower()
            s.status = S_ERR if st == "error" else (S_DONE if st == "completed" else S_IDLE)
            # aborted 表示"上一轮被打断"，不是当前有故障：空闲时不摆动作词，免得读成报错
            s.action = {"completed": "COMPLETED", "error": "ERROR"}.get(st, "")
            s.detail = _clip(ev.get("error_message") or "", DETAIL_KEEP)
            if s.action:
                s.log(s.action, s.detail)
            s.clear_pending()
            if st != "aborted":
                s.frozen = float(s.elapsed())
            return

        if name == "sessionEnd":
            s.status = S_IDLE
            s.action, s.detail = "SESSION END", _clip((ev.get("reason") or "").upper(), 20)
            s.step, s.run_start, s.frozen = 0, None, None
            s.log("END", s.detail)
            s.clear_pending()
            return

    def _prune(self) -> None:
        now = time.time()
        for sid, s in list(self.sessions.items()):
            if now - s.last_event > STALE_AFTER and s.status in (S_IDLE, S_DONE):
                self.sessions.pop(sid, None)
                continue
            # 桥接重启前已经记进 sessions 的子 agent：侧栏没有，列表里也不该留
            meta = _cursor_composer_meta(sid)
            if meta.get("subagent"):
                self.sessions.pop(sid, None)

    def snapshot(self) -> dict:
        with self._lock:
            items = sorted(self.sessions.values(), key=lambda s: s.first_seen)
            # 优先 Cursor 侧栏会话名；同名再加序号。没有才退回工作区目录名。
            seen: dict[str, int] = {}
            for s in items:
                s.ensure_title()
                base = s.title or s.project or "agent"
                seen[base] = seen.get(base, 0) + 1
                s.label = base if seen[base] == 1 else f"{base} {seen[base]}"

            rows = sorted(items, key=lambda s: (-URGENCY.get(s.eff_status(), 0), -s.last_event))[:MAX_SESSIONS]
            cur = [{
                "label": s.label, "s": s.eff_status(), "a": s.action, "d": s.detail,
                # dx：详情页 console 日志（多行）；列表第二行仍用截断后的 d。
                "dx": s.console_text(),
                "e": s.elapsed(), "n": s.step, "m": s.model, "x": s.note, "sid": s.sid[:8],
                "ag": "cu", "_at": s.last_event,
            } for s in rows]

            # WorkBuddy 自己的会话（没有 hook，读本地库）并进来：
            # 两家的任务对用户是同一件事——"哪些还在跑、哪个在等我"，
            # 所以在同一张表里按紧急度 + 新鲜度排，而不是分成两页。
            # DSH 也一样：它没有 hook 可挂，但会话缓存的文件 mtime 就是活动时间，
            # 见 dsh_tasks.py。三家的行共用同一套状态词。
            merged = sorted(cur + wb_tasks.rows() + dsh_tasks.rows(),
                            key=lambda r: (-URGENCY.get(r["s"], 0), -r.get("_at", 0)))[:MAX_SESSIONS]
            # 副标题不再加 CU/WB/DSH 前缀：行首已有品牌图标（design.md §19）。
            # 今日统计：子 agent 不进 TASKS。屏上已归并到父会话，再各算一条会虚高
            # （今天就因此从十几涨到 20）。secs/tools 跟父会话走即可。
            day_rows = []
            for r in merged:
                if r.get("ag") == "cu" and _cursor_composer_meta(str(r.get("sid") or "")).get("subagent"):
                    continue
                day_rows.append(r)
            day_stats.DAY.observe(day_rows)
            for r in merged:
                r.pop("_at", None)
            sessions = merged

            # 没有任务 ≠ 掉线。电脑就在这儿、桥接也在跑，只是这会儿没有东西在跑，
            # 所以给 idle 而不是 off：屏幕上的 OFFLINE 只该表示"帧真的断了"
            # （固件用 last_rx 超时自己判）。
            agg = sessions[0]["s"] if sessions else S_IDLE
            return {
                "seq": self.seq,
                "agg": agg,
                "total": len(sessions),
                "needs": sum(1 for r in sessions if r["s"] == S_WAIT),
                "errs": sum(1 for r in sessions if r["s"] == S_ERR),
                "sessions": sessions,
                "connected": bool(cur or sessions),
                "day": day_stats.DAY.snapshot(),
            }

    def wire(self) -> dict:
        """给固件的紧凑帧，键名越短越好。

        qu 是配额：60 秒才变一次，但跟着每秒的心跳走，固件不用单独做定时器，
        也省掉一条「配额帧」的协议分支。si 是短 id：用户点开某条会话时，
        设备在 /api/state 的回执里只说"要看哪个 si"，我们再用 detail() 回一帧 dt。
        """
        d = self.snapshot()
        frame = {
            "t": "st",
            "q": d["seq"],
            "s": [{"si": (r.get("sid") or "")[:11],
                   "l": r["label"][:20], "s": r["s"], "a": r["a"][:10], "d": r["d"][:40],
                   "e": r["e"], "n": r["n"], "m": r["m"][:12], "x": r["x"][:24],
                   "ag": r.get("ag", "cu")} for r in d["sessions"]],
            "qu": quota.frame(),
            # 离线时钟页的天气地点。每帧都带：设备只在变化时才写 NVS，
            # 所以重复发送没有代价，而这样桥接重启/换城市都能自愈。
            "wx": {"la": WX["lat"], "lo": WX["lon"], "c": WX["city"]},
            # 股票页：空也发，固件靠 sk_on 清掉陈旧行，而不是"缺键就留旧值"。
            "sk": stock_quotes.frame(),
        }
        # 滑动页序：电脑 pages.json 为真相；SETTINGS 由固件钉尾，不进 pg。
        frame.update(pages.wire_fields())
        # 喝水间隔：电脑 water.json → st.we；杯数仍只在设备记。
        frame.update(water.wire_fields())
        # OTA：有编译产物才广告（没有就整两个键都不出现，设备显示 no computer）
        ota_url, ota_stamp = fw_info()
        if ota_url:
            frame["ota"] = ota_url
            frame["otv"] = ota_stamp
        return frame

    def detail(self, sid: str) -> Optional[dict]:
        """一帧 dt：设备点开的那条会话的完整内容（列表里只发 40 字符）。

        找不到就返回 None —— 会话可能刚好被清掉了，那就不回；
        设备端现在会先用列表第二行本地打开，所以丢帧也不会再是空白页。
        """
        sid = (sid or "").strip()
        if not sid:
            return None
        d = self.snapshot()
        for r in d["sessions"]:
            rsid = (r.get("sid") or "").strip()
            if not rsid:
                continue
            # 固件 BUDDY_SID_LEN=12、桥接常截到 8：两边谁短就按短的比
            if rsid != sid and not rsid.startswith(sid) and not sid.startswith(rsid):
                continue
            # dx = console 日志（Cursor）或元数据多行（WB/DSH）
            body = (r.get("dx") or r.get("d") or "").strip()
            if not body:
                body = (r.get("a") or "").strip() or "(no detail)"
            return {
                "t": "dt", "sid": rsid,
                "l": r["label"][:20], "s": r["s"], "a": r["a"][:10],
                "d": body[:DETAIL_LOG_CHARS], "m": r["m"][:12], "x": r["x"][:60],
                "n": r["n"], "e": r["e"],
            }
        return None


MACHINE = Machine()

# 启动时清掉今天名册里残留的子 agent 短 id（修复前已经写进 day_stats.json 的那些）。
# 不在 observe 热路径里每秒扫一遍 composerHeaders，开机一次够了。
try:
    _dropped = day_stats.DAY.drop_matching(
        lambda sid: bool(_cursor_composer_meta(sid).get("subagent"))
    )
    if _dropped:
        print("[day_stats] dropped %d subagent sid(s) from today" % _dropped)
except Exception as e:
    print("[day_stats] scrub skipped: %s" % e)

# 已配对设备（Windows 上是 %APPDATA%\AgentDeck\devices.json）
STORE = TokenStore()
def _stock_chart(code: str, mode: str = "m"):
    return stock_quotes.chart_frame(code, mode)


DEVLINK = DeviceLink(STORE, MACHINE.wire, MACHINE.detail, _stock_chart)

# PC 侧配对服务（出码 + 发现应答）。http_port 在 main 里按实际端口补上。
PAIRHOST: pairhost.PairHost | None = None

# 设备往串口上打的原样日志（含 `#dump` 的控件树）。桥接是这台机器上唯一持有 COM8
# 的进程，所以调固件时必须能从这里借道 —— 否则为了抓一次 dump 就得把桥接杀掉，
# 而杀掉再打开端口会让设备复位（DTR/RTS 接在复位脚上），永远只能看到"刚开机"那一眼。
DEV_LINES: "collections.deque[str]" = collections.deque(maxlen=6000)
DEV_LOCK = threading.Lock()


# --------------------------------------------------------------------------
# 串口
# --------------------------------------------------------------------------
class SerialLink:
    def __init__(self, port: Optional[str], baud: int) -> None:
        self.port = port
        self.baud = baud
        self.q: "queue.Queue[dict]" = queue.Queue(maxsize=64)
        self.conn = None
        self._stop = threading.Event()
        self.warned = False
        self.thread = threading.Thread(target=self._run, name="serial", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _find_port(self) -> Optional[str]:
        if not HAVE_SERIAL:
            return None
        ports = list(list_ports.comports())
        for p in ports:
            if p.vid == ESP_VID:
                return p.device
        named = [p.device for p in ports if p.device]
        return named[0] if len(named) == 1 else None

    def _open(self) -> bool:
        if not HAVE_SERIAL:
            return False
        port = self.port or self._find_port()
        if not port:
            return False
        try:
            self.conn = serial.Serial(port, self.baud, timeout=0, write_timeout=0.4)
            # ESP32 的 USB-Serial/JTAG 把 DTR/RTS 接到了复位和下载模式上：pyserial 一打开
            # 端口就把两根线拉高，等于给设备来了一次复位（拉错组合还会进下载模式）。
            # 打开后立刻放开，设备才不会一插线就重启。
            self.conn.dtr = False
            self.conn.rts = False
            time.sleep(0.15)
            self.conn.reset_input_buffer()
            self.port = port
            print(f"[serial] 已连接 {port} @ {self.baud}", flush=True)
            return True
        except Exception as e:
            if not self.warned:
                print(f"[serial] 打开 {port} 失败：{e}", flush=True)
                self.warned = True
            self.conn = None
            return False

    def _close(self) -> None:
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass
        self.conn = None

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.conn is None and not self._open():
                time.sleep(1.5)
                continue
            try:
                item = self.q.get(timeout=1.0)
            except queue.Empty:
                continue
            line = json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
            try:
                self.conn.write(line.encode("utf-8"))
            except Exception as e:
                print(f"[serial] 写失败，重连：{e}", flush=True)
                self._close()
                time.sleep(0.8)
        self._close()

    def send(self, item: dict) -> None:
        try:
            self.q.put_nowait(item)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.q.put_nowait(item)
            except Exception:
                pass

    def poll_input(self) -> list[dict]:
        out: list[dict] = []
        if not self.conn:
            return out
        try:
            while self.conn.in_waiting:
                raw = self.conn.readline()
                if not raw:
                    break
                try:
                    out.append(json.loads(raw.decode("utf-8", "replace")))
                except Exception:
                    # 设备打的调试日志（`[ui] ...`、`[net] ...`）不是 JSON，但很有用：
                    # 存进环形缓冲，`/devlog` 和 `/dump` 都从这里取。
                    line = raw.decode("utf-8", "replace").rstrip()
                    with DEV_LOCK:
                        DEV_LINES.append(line)
                    a = globals().get("ARGS")
                    if a is not None and getattr(a, "verbose", False):
                        print(f"[dev] {line}", flush=True)
        except Exception:
            self._close()
        return out


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def _body(raw: bytes) -> dict:
    try:
        d = json.loads(raw.decode("utf-8", "replace") or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _port(v: Any) -> int:
    try:
        n = int(v)
        return n if 1 <= n <= 65535 else 80
    except (TypeError, ValueError):
        return 80


def _err(handler, status: int, code: str, msg: str) -> None:
    handler._send(status, json.dumps({"ok": False, "err": code, "msg": msg},
                                     ensure_ascii=False).encode())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentDeck/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes = b"", ctype: str = "application/json") -> None:
        self.send_response(code)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/state":
            snap = MACHINE.snapshot()
            snap["quota"] = quota.snapshot()
            # 网页预览的离线时钟页要用同一份地点（设备是从帧里的 wx 拿的）
            snap["wx"] = dict(WX)
            # 虚拟屏股票页跟真机同一份 sk（wire 帧里也有）
            snap["sk"] = stock_quotes.frame()
            snap["pages"] = pages.load()
            snap["water"] = water.load()
            return self._send(200, json.dumps(snap, ensure_ascii=False).encode())
        if path == "/pages":
            return self._send(200, json.dumps(
                {"ok": True, "config": pages.load()}, ensure_ascii=False).encode())
        if path == "/water":
            return self._send(200, json.dumps(
                {"ok": True, "config": water.load()}, ensure_ascii=False).encode())
        if path == "/quota":
            return self._send(200, json.dumps(quota.snapshot(), ensure_ascii=False).encode())
        if path in ("/", "/index.html"):
            try:
                with open(SCREEN_HTML, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                return self._send(500, b'{"error":"virtual_screen.html missing"}')
        # 虚拟屏品牌图标（Tasks/Quota 行徽章）
        if path.startswith("/assets/") and ".." not in path:
            name = os.path.basename(path)
            if name.endswith(".png"):
                for root in (
                    os.path.join(HERE, "assets"),
                    os.path.join(os.path.dirname(SCREEN_HTML), "assets"),
                    os.path.join(getattr(sys, "_MEIPASS", ""), "assets"),
                ):
                    fp = os.path.join(root, name)
                    if os.path.isfile(fp):
                        with open(fp, "rb") as f:
                            return self._send(200, f.read(), "image/png")
                return self._send(404, b'{"error":"asset missing"}')

        if path == "/fw.bin":
            # 设备拿 HTTPClient 直接拉整包（约 4MB）。一次读进内存发出去：
            # 这点开销比流式发送 + Range 处理的复杂度划算得多。
            try:
                with open(FW_BIN, "rb") as f:
                    data = f.read()
            except OSError:
                return _err(self, 404, "no_bin", "firmware.bin 还没编译（先 pio run）")
            return self._send(200, data, "application/octet-stream")
        if path == "/health":
            return self._send(200, b'{"ok":true}')
        if path == "/devlog":
            # 设备串口输出的最后若干行（`[ui]`、`[net]`、`#dump` 都在里面）
            try:
                n = int((self.path.split("?n=")[1] if "?n=" in self.path else "200"))
            except ValueError:
                n = 200
            with DEV_LOCK:
                lines = list(DEV_LINES)[-max(1, min(n, 6000)):]
            return self._send(200, ("\n".join(lines) + "\n").encode(),
                              "text/plain; charset=utf-8")
        if path == "/reset":
            # 复位设备（不用拔线）：ESP32-C6 的 USB-Serial/JTAG 把 RTS 接在复位上。
            # 设备被卡住、或改完固件想让它重跑时用得上。
            link = globals().get("LINK")
            conn = getattr(link, "conn", None) if link else None
            if conn is None:
                return self._send(503, b'{"error":"no serial link"}')
            try:
                conn.dtr = False
                conn.rts = True
                time.sleep(0.15)
                conn.rts = False
            except Exception as e:
                return self._send(500, f'{{"error":"reset failed: {e}"}}'.encode())
            return self._send(200, b'{"ok":true}')
        if path == "/dump":
            # 借桥接已经握着的 COM8 打一次 `#dump`：不关端口、不复位设备。
            link = globals().get("LINK")
            conn = getattr(link, "conn", None) if link else None
            if conn is None:
                return self._send(503, b'{"error":"no serial link"}')
            with DEV_LOCK:
                DEV_LINES.clear()
            try:
                conn.write(b"#dump\n")
            except Exception as e:
                return self._send(500, f'{{"error":"write failed: {e}"}}'.encode())
            deadline = time.time() + 8.0
            got: list[str] = []
            while time.time() < deadline:
                with DEV_LOCK:
                    got = list(DEV_LINES)
                if any(ln.strip() == "#end" for ln in got):
                    break
                time.sleep(0.1)
            return self._send(200, ("\n".join(got) + "\n").encode(),
                              "text/plain; charset=utf-8")
        if path == "/local":
            # 给应用界面用：告诉用户"本机桥接在哪"，他才能把设备指过来。
            # 走 UDP connect 让内核选出真实出口网卡，不实际发包。
            import socket as _s
            ip = "127.0.0.1"
            try:
                _u = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
                _u.connect(("8.8.8.8", 53))
                ip = _u.getsockname()[0]
                _u.close()
            except OSError:
                pass
            body = {
                "ip": ip,
                "port": ARGS.http_port,
                "url": f"http://{ip}:{ARGS.http_port}/",
                "host": "127.0.0.1",
                "version": VERSION,
            }
            return self._send(200, json.dumps(body, ensure_ascii=False).encode())
        if path == "/pair/code":
            return self._send(200, json.dumps(PAIRHOST.state(), ensure_ascii=False).encode())
        if path == "/devices":
            usb = globals().get("LINK")
            body = {
                "devices": [r.public() for r in STORE.all()],
                "link": {
                    "usb": bool(usb and getattr(usb, "conn", None)),
                    "usbPort": getattr(usb, "port", None) if usb else None,
                    "wifiCount": len(STORE),
                    "pushOk": DEVLINK.push_ok,
                    "pushFail": DEVLINK.push_fail,
                    "storePath": str(STORE.path),
                },
            }
            return self._send(200, json.dumps(body, ensure_ascii=False).encode())
        if path == "/stocks":
            # ?q= 走本地 A/ETF 池子串搜索（对齐 dsh-stock-watch 添加筛选）
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            q = (qs.get("q") or [""])[0].strip()
            body = {
                "config": stock_quotes.load_config(),
                "quote": stock_quotes.frame(),
            }
            if q:
                body["rows"] = stock_quotes.search_stocks(q)
            return self._send(200, json.dumps(body, ensure_ascii=False).encode())
        if path == "/stocks/chart":
            # 虚拟屏点自选预览分时/日K；真机走 want→skd，不经过这条
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            code = (qs.get("code") or [""])[0].strip()
            mode = (qs.get("mode") or ["m"])[0].strip() or "m"
            fr = stock_quotes.chart_frame(code, mode)
            return self._send(200, json.dumps(fr, ensure_ascii=False).encode())
        return self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        path = self.path.split("?")[0]

        if path == "/event":
            # 开了 0.0.0.0 之后，这个入口不能谁都能推状态。钩子只在本机跑。
            cli = self.client_address[0] if self.client_address else ""
            if cli not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                return self._send(403, b'{"error":"local only"}')
            try:
                ev = json.loads(raw.decode("utf-8", "replace") or "{}")
            except Exception:
                ev = {}
            if isinstance(ev, dict) and ev:
                # hooks_install.py 的契约自检也会打到这个端口。它发的是假事件，
                # 放进去会在屏上留下 "READING PROMPT: hi" / "tmp" 这种幽灵任务。
                if ev.get("__selftest") is True:
                    return self._send(204)
                MACHINE.on_event(ev)
                if ARGS.verbose:
                    d = MACHINE.snapshot()
                    print(f"[hook] {ev.get('hook_event_name', '?'):22s} "
                          f"n={d['total']} needs={d['needs']} agg={d['agg']}", flush=True)
                LINK.send(MACHINE.wire())
            return self._send(204)

        if path == "/sim":
            try:
                cfg = json.loads(raw.decode() or "{}")
            except Exception:
                cfg = {}
            threading.Thread(target=run_demo, daemon=True).start()
            return self._send(200, b'{"ok":true}')

        if path == "/pair/rotate":
            PAIRHOST.codes.rotate()
            return self._send(200, json.dumps(PAIRHOST.state(), ensure_ascii=False).encode())

        if path == "/pair/probe":
            cfg = _body(raw)
            host = str(cfg.get("host") or "").strip()
            port = _port(cfg.get("port"))
            if not host:
                return _err(self, 400, "no_host", "先填设备 IP")
            try:
                info = device.probe(host, port)
            except PairError as e:
                return _err(self, e.status, e.code, e.message)
            return self._send(200, json.dumps({"ok": True, **info}, ensure_ascii=False).encode())

        if path == "/pair/confirm":
            # 旧方向（设备出码、PC 输码）已废弃：设备固件不再提供 /api/pair。
            # 保留这个分支只为给老版本前端一个明确提示，而不是 404。
            return _err(self, 410, "gone",
                        "配对方向已改：看电脑上显示的 6 位码，在这块屏上输入")

        if path == "/pair/claim":
            # 设备（屏幕）拿着码来换令牌。授权方是这台电脑。
            cfg = _body(raw)
            code = str(cfg.get("code") or "")
            dev = cfg.get("device") or {}
            if not isinstance(dev, dict):
                dev = {}
            ip = self.client_address[0] if self.client_address else ""
            res = PAIRHOST.claim(code, dev, ip)
            if not res.get("ok"):
                return self._send(401 if res.get("err") != "locked" else 429,
                                  json.dumps(res, ensure_ascii=False).encode())
            print(f"[pair] 已授权 {dev.get('name') or dev.get('id')} @ {ip}", flush=True)
            # 新令牌到手：立刻丢掉旧的退避，下一帧就用它试一次。
            # 否则刚配对完可能要等最多 15 秒才见到第一帧，用户会以为"配上了但屏幕没反应"。
            did = str((dev or {}).get("id") or "")
            if did and "DEVLINK" in globals():
                DEVLINK.reset_backoff(did)
            return self._send(200, json.dumps(res, ensure_ascii=False).encode())

        if path in ("/devices/revoke", "/devices/remove"):
            cfg = _body(raw)
            did = str(cfg.get("id") or "")
            rec = STORE.get(did)
            if not rec:
                return _err(self, 404, "not_found", "没有这台设备")
            notice = ""
            if path == "/devices/revoke":
                try:
                    device.revoke(rec.host, rec.port, rec.token)
                except PairError as e:
                    # 设备不在线也要能本地解除，否则用户会卡在死循环里
                    notice = f"设备当时不在线（{e.message}），已只在本机解除"
            STORE.remove(did)
            print(f"[pair] 已解除 {rec.name} @ {rec.host}", flush=True)
            return self._send(200, json.dumps({"ok": True, "notice": notice},
                                              ensure_ascii=False).encode())

        if path == "/stocks":
            # 自选增删写 %APPDATA%\AgentDeck\stocks.json；指数位固定，UI 不改 indices。
            cfg = _body(raw)
            cur = stock_quotes.load_config()
            watch = list(cur.get("watch") or [])
            try:
                if "watch" in cfg and isinstance(cfg["watch"], list):
                    watch = []
                    for c in cfg["watch"]:
                        w = stock_quotes.validate_code(str(c))
                        if w not in watch and w not in cur["indices"]:
                            watch.append(w)
                if cfg.get("add"):
                    w = stock_quotes.validate_code(str(cfg["add"]))
                    if w in cur["indices"]:
                        return _err(self, 400, "is_index", "这是指数代码，不用加进自选")
                    if w not in watch:
                        watch.append(w)
                if cfg.get("remove"):
                    w = stock_quotes.validate_code(str(cfg["remove"]))
                    watch = [x for x in watch if x != w]
            except ValueError as e:
                return _err(self, 400, "bad_code", str(e))
            stock_quotes.save_config({"indices": cur["indices"], "watch": watch})
            # 立刻刷一次，避免等盘中 10s / 盘后 60s 才上屏
            try:
                stock_quotes.refresh_once()
            except Exception as e:
                print(f"[stock] refresh after save: {e}", flush=True)
            body = {
                "ok": True,
                "config": stock_quotes.load_config(),
                "quote": stock_quotes.frame(),
            }
            return self._send(200, json.dumps(body, ensure_ascii=False).encode())

        if path == "/pages":
            # 应用「页面」Tab 保存版式；下一帧 st 就会带新的 pg/ph。
            cfg = _body(raw)
            try:
                saved = pages.save(cfg if isinstance(cfg, dict) else {})
            except ValueError as e:
                return _err(self, 400, "bad_pages", str(e))
            return self._send(200, json.dumps(
                {"ok": True, "config": saved}, ensure_ascii=False).encode())

        if path == "/water":
            cfg = _body(raw)
            try:
                saved = water.save(cfg if isinstance(cfg, dict) else {})
            except ValueError as e:
                return _err(self, 400, "bad_water", str(e))
            return self._send(200, json.dumps(
                {"ok": True, "config": saved}, ensure_ascii=False).encode())

        return self._send(404, b'{"error":"not found"}')


# --------------------------------------------------------------------------
# 演示：三个并行会话，其中一个卡在审批
# --------------------------------------------------------------------------
A = {"conversation_id": "c-a", "workspace_roots": ["C:/work/photo-dedupe"], "model": "claude-4.5-sonnet"}
B = {"conversation_id": "c-b", "workspace_roots": ["C:/work/agentdeck"], "model": "claude-4.5-sonnet"}
C = {"conversation_id": "c-c", "workspace_roots": ["C:/work/nas-photos"], "model": "gpt-5-codex"}


def _mix(base: dict, **kw) -> dict:
    d = dict(base)
    d.update(kw)
    return d


DEMO = [
    (0.0, _mix(A, hook_event_name="sessionStart")),
    (0.2, _mix(B, hook_event_name="sessionStart")),
    (0.4, _mix(C, hook_event_name="sessionStart")),
    (0.8, _mix(B, hook_event_name="beforeSubmitPrompt", prompt="把状态页做成 240 画布")),
    (1.5, _mix(B, hook_event_name="preToolUse", tool_name="edit_file",
               tool_input={"file_path": "src/ui.cpp"})),
    (1.8, _mix(B, hook_event_name="afterFileEdit", file_path="src/ui.cpp")),
    (2.2, _mix(C, hook_event_name="beforeSubmitPrompt", prompt="按 EXIF 归档照片")),
    (2.6, _mix(C, hook_event_name="preToolUse", tool_name="grep_search",
               tool_input={"query": "DateTimeOriginal"})),
    (2.9, _mix(C, hook_event_name="postToolUse")),
    (3.2, _mix(C, hook_event_name="stop", status="completed")),
    (3.6, _mix(A, hook_event_name="beforeSubmitPrompt", prompt="删掉重复照片")),
    (4.0, _mix(A, hook_event_name="beforeShellExecution", command="rm -rf ./dupes")),
    (12.0, _mix(A, hook_event_name="afterShellExecution", command="rm -rf ./dupes", duration=120)),
    (12.6, _mix(A, hook_event_name="stop", status="completed")),
]


def run_demo() -> None:
    print("[sim] 三个并行会话演示（photo-dedupe 会从 working 变 needs you）", flush=True)
    t0 = time.time()
    for delay, ev in DEMO:
        time.sleep(max(0.0, delay - (time.time() - t0)))
        MACHINE.on_event(ev)
        LINK.send(MACHINE.wire())
        d = MACHINE.snapshot()
        print(f"[sim] {d['total']} sessions  agg={d['agg']:5s} needs={d['needs']}  "
              + " | ".join(f"{r['label']}:{r['s']}" for r in d["sessions"]), flush=True)


# --------------------------------------------------------------------------
ARGS = argparse.Namespace(verbose=False, mock=False, port=None, baud=115200)
LINK: SerialLink


class QuietServer(ThreadingHTTPServer):
    """网页每秒轮询、浏览器切页都会主动断连，这是正常行为，不该打一整屏 traceback。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[0]
        if exc and issubclass(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> int:
    global ARGS, LINK

    ap = argparse.ArgumentParser(description="Agent 状态 → ESP32 小屏桥接服务（Cursor / WorkBuddy / DSH，支持多会话）")
    ap.add_argument("--port", help="串口，如 COM7；只有加 --serial 才会用到")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--serial", action="store_true",
                    help="打开 USB 串口直连（默认关：设备一律走 WiFi）")
    ap.add_argument("--mock", action="store_true",
                    help="不打开串口（现在也是默认行为，留着兼容老命令）")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--http-port", type=int, default=PORT)
    ap.add_argument("--wx-lat", type=float, default=WX["lat"],
                    help="离线时钟页的天气纬度（默认厦门 24.48）")
    ap.add_argument("--wx-lon", type=float, default=WX["lon"],
                    help="离线时钟页的天气经度（默认厦门 118.09）")
    ap.add_argument("--wx-city", default=WX["city"],
                    help="屏上显示的天气城市名（默认 Xiamen）")
    ARGS = ap.parse_args()

    WX["lat"], WX["lon"], WX["city"] = ARGS.wx_lat, ARGS.wx_lon, ARGS.wx_city

    # 默认只走 WiFi：设备用配对令牌打 /state 拉数据，PC 这边不需要握着串口。
    # 想直连 USB 调试（拿 #dump、看设备日志）再加 --serial。
    if not ARGS.serial:
        ARGS.mock = True


    if not HAVE_SERIAL and not ARGS.mock:
        print("[warn] 未安装 pyserial，以 mock 方式运行（网页可用，串口不可用）", flush=True)
        print("       python -m pip install pyserial", flush=True)
        ARGS.mock = True

    LINK = SerialLink(ARGS.port, ARGS.baud)
    if not ARGS.mock:
        LINK.start()

    DEVLINK.start()
    quota.start()   # 后台 60s 采集，HTTP 线程只读缓存
    stock_quotes.start()  # 盘中 3s / 盘后 60s 刷腾讯快照，wire() 只读缓存

    global PAIRHOST
    PAIRHOST = pairhost.PairHost(STORE, ARGS.http_port)
    PAIRHOST.start_discovery()

    # Windows 上 SO_REUSEADDR 允许两个进程同时绑同一端口，会导致请求被旧进程抢走。
    # 关掉它，让第二个实例直接失败，而不是悄悄抢端口。
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        srv = QuietServer((ARGS.host, ARGS.http_port), Handler)
    except OSError as e:
        print(f"\n[fatal] 端口 {ARGS.http_port} 被占用：{e}")
        print("        可能上一个桥接服务还没退出。查一下再杀：")
        print(f"        PowerShell: Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
              f"Where-Object {{ $_.CommandLine -match 'agentdeck_bridge' }} | % {{ Stop-Process -Id $_.ProcessId -Force }}")
        return 2
    srv.daemon_threads = True

    print()
    print("  AgentDeck Bridge  ·  multi-session")
    lan = pairhost.lan_ip()
    print(f"  虚拟屏幕  http://127.0.0.1:{ARGS.http_port}/")
    print(f"  局域网    http://{lan}:{ARGS.http_port}/   （设备走这个）")
    print(f"  事件入口  http://127.0.0.1:{ARGS.http_port}/event   （仅本机，钩子用）")
    print(f"  串口      {'不用（仅 WiFi 连接）' if ARGS.mock else (ARGS.port or '自动探测 303A:xxxx')}")
    print(f"  WiFi 设备 {len(STORE)} 台已配对"
          + (f"（{', '.join(r.name for r in STORE.all())}）" if len(STORE) else ""))
    pc = PAIRHOST.state()
    print(f"  配对码    {pc['code'][:3]}-{pc['code'][3:]}  "
          f"（屏幕配对时输这 6 位，5 分钟轮换）")
    print(f"  发现端口  UDP {pairhost.DISCOVERY_PORT}")
    print("  Ctrl+C 退出\n")

    threading.Thread(target=srv.serve_forever, daemon=True).start()

    last_seq = -1
    last_hb = 0.0
    try:
        while True:
            now = time.time()
            quota.tick()
            d = MACHINE.snapshot()
            if d["seq"] != last_seq and d["sessions"]:
                last_seq = d["seq"]
                head = d["sessions"][0]
                print(f"  {time.strftime('%H:%M:%S')}  {d['total']} sessions  "
                      f"needs={d['needs']}  top={head['label']}:{head['s']} {head['a']}", flush=True)
            if now - last_hb > 5.0:
                last_hb = now
                hb = MACHINE.wire()
                hb["t"] = "hb"
                LINK.send(hb)

            # 设备往串口上打的每一行都得读走。ESP32 的 USB CDC 发送缓冲（约 256 字节）
            # 满了以后，设备那头 Serial.printf() 会阻塞在写里 —— 表现就是屏幕卡住不动、
            # 顶栏变 OFFLINE，看着像设备死了，其实是 PC 这边没人收它的话。
            # 这里只负责排空；有 JSON 上行消息才交给上层。
            for up in LINK.poll_input():
                if ARGS.verbose:
                    print(f"[dev] {up}", flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\n[bye] 退出")
    finally:
        LINK.stop()
        DEVLINK.stop()
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
