#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 WorkBuddy 自己的会话读成任务行。

WorkBuddy 没有 Cursor 那样的 hook 管道可挂，但状态本来就落在本机两处：

1) `%USERPROFILE%\\.workbuddy\\workbuddy.db` 的 `sessions` 表 —— 会话名、cwd、
   status（pending/active/completed）、模型、session_usage 的上下文用量。
2) `%USERPROFILE%\\.workbuddy\\logs\\YYYY-MM-DD\\*.log` —— 每个会话跑起来后，
   宿主会往日志里打状态机迁移：
   `[SessionRunStateMachine] transition | sessionId=… | event=… | to=model_streaming | lifecycle=running`
   只有这里才知道"正在跑"和"等用户确认"（waiting_for_permission）——
   库里没有这两件事，所以光读库永远显示不出 NEEDS YOU。

两处都只读、都不写；任何异常都当成"这一轮没有 WorkBuddy 任务"，绝不带崩主流程。

用法：
    from wb_tasks import rows
    rows()   ->  [{label, s, a, d, e, n, m, x, sid, ag, _at}, ...]
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

HOME = Path(os.environ.get("USERPROFILE", os.path.expanduser("~")))
DB = HOME / ".workbuddy" / "workbuddy.db"
LOGS = HOME / ".workbuddy" / "logs"

# 状态词必须与 agentdeck_bridge.py 的常量一致
S_IDLE, S_WORK, S_WAIT, S_DONE = "idle", "work", "wait", "done"


# 库里的 status 实际取值是 pending / active / completed（历史上还有 working、
# 以及大写开头的 Completed）。早期版本只认 'working' 和 'completed'，结果
# 未结束的会话一条都查不出来 —— 屏幕上永远看不到 WorkBuddy 的任务。
ST_OPEN = ("working", "active", "pending", "running", "queued")
ST_DONE = ("completed", "complete", "done", "finished", "error", "failed", "cancelled")

WORK_ALIVE = 25 * 60      # 用户最后一次动这个会话（发消息）在 25 分钟内，算还在进行
JUST_TOUCHED = 5 * 60     # 刚碰过（没有 usage 记录时用）：还在起手的窗口
GROW_ALIVE = 10 * 60      # 上下文用量最近 10 分钟还在涨 = 这一轮真的在跑
FIRST_ALIVE = 60          # 进程刚起时，库里 usage 半分钟内写过就算在跑
DONE_VISIBLE = 3 * 60     # 刚完成的留 3 分钟，让屏幕能显示一下"做完了"
OPEN_VISIBLE = 24 * 3600  # 未结束的会话（app 里还开着）最多挂一天，别一直占着屏
RUN_ALIVE = 20 * 60       # 日志说"在跑"最多信 20 分钟（长 tool 调用别误判成闲置）
MAX_ROWS = 8

_lock = threading.Lock()
_cache: list[dict[str, Any]] = []
_cache_at = 0.0
TTL = 3.0

# sid -> (上次看到的 used, 最后一次看到它变化的时间)
#
# 为什么需要这个：sessions.last_activity_at 只在用户发消息时更新，
# 模型跑一长串工具调用（比如编译 8 分钟）时它是不动的 —— 光靠它会
# 把"正在干活"误判成"闲置"。session_usage 每轮模型调用都会刷新 used，
# 所以"used 还在涨"才是真正的在跑信号。
_grow: dict[str, tuple[int, float]] = {}
# sid -> 第一次被看到处于 working 的时刻（用来算"这轮跑了多久"）
_first: dict[str, float] = {}


# ---------------------------------------------------------------------------
# 日志尾巴：状态机只在日志里说话
# ---------------------------------------------------------------------------
#
# 库里的 status 只有 pending/active/completed 三档，粒度到"这个会话还开着"为止；
# "模型正在流式输出"和"卡在等你点确认"这两种状态，只有日志里的
# `[SessionRunStateMachine] transition` 才知道。真实取值：
#   lifecycle: running / preparing / idle / waiting
#   to:        agent_running / model_requesting / model_streaming / preparing /
#              pending / model_done / tool_executing / idle / waiting_for_permission
# 所以这里增量地 tail 日志（只读新写的那几行），把每个会话的最后一次迁移记下来。

LOG_RE = re.compile(
    r"\[(\d{4})/(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2}):(\d{2})"
    r".*?\[SessionRunStateMachine\] transition \| sessionId=([0-9a-fA-F-]{36})"
    r" \| event=(\w+) \| from=(\w+) \| to=(\w+) \| lifecycle=(\w+)"
    r"(?:.*?toolName=(\w+))?"
)

# "这一轮还在跑"的 to 值（模型才铺开、在请求、在流、在跑工具）
RUNNING_TO = {
    "agent_running", "model_requesting", "model_streaming",
    "preparing", "pending", "model_done", "tool_executing",
}

_tail_off: dict[str, int] = {}       # 日志路径 -> 已读字节
_states: dict[str, dict[str, Any]] = {}   # sid -> {to, lifecycle, tool, at}
LOG_SEED = 512 * 1024                # 首次只读尾部，7MB 的日志不整扫
LOG_KEEP = 26 * 3600                 # 只认 26 小时内的迁移，跨天的别当现在
WAIT_VISIBLE = 12 * 3600             # 等确认最多挂 12 小时（防僵尸）


def _log_files() -> list[Path]:
    if not LOGS.is_dir():
        return []
    out: list[Path] = []
    for back in (0, 1):                      # 今天 + 昨天，跨零点不断档
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - back * 86400))
        sub = LOGS / day
        if sub.is_dir():
            try:
                out.extend(p for p in sorted(sub.glob("*.log")) if p.is_file())
            except OSError:
                pass
    return out


def _tail_logs() -> None:
    """把新写进日志的状态机迁移读进来（增量，只看偏移之后的字节）。"""
    now = time.time()
    for f in _log_files():
        key = str(f)
        try:
            size = f.stat().st_size
        except OSError:
            continue
        off = _tail_off.get(key)
        if off is None:
            off = max(0, size - LOG_SEED)     # 第一次：只吃尾部
        if size <= off:
            if size < off:                   # 文件被截断/轮转
                _tail_off[key] = 0
            continue
        try:
            with open(f, "rb") as fh:
                fh.seek(off)
                chunk = fh.read(size - off)
        except OSError:
            continue
        _tail_off[key] = size
        for ln in chunk.decode("utf-8", "replace").splitlines():
            m = LOG_RE.search(ln)
            if not m:
                continue
            try:
                y, mo, d, hh, mi, ss = (int(m.group(i)) for i in range(1, 7))
                at = time.mktime((y, mo, d, hh, mi, ss, 0, 0, -1))
            except (TypeError, ValueError):
                continue
            if now - at > LOG_KEEP:
                continue
            sid = m.group(7)
            prev = _states.get(sid)
            if prev is not None and prev["at"] > at:
                continue
            _states[sid] = {
                "to": m.group(10),
                "lifecycle": m.group(11),
                "tool": m.group(12) or "",
                "at": at,
            }
    # 老会话别一直留在字典里
    for k in [k for k, v in _states.items() if now - v["at"] > LOG_KEEP]:
        _states.pop(k, None)



def _ms(v: Any) -> float:
    try:
        return float(v) / 1000.0
    except (TypeError, ValueError):
        return 0.0


def _pick_title(title: Any, custom: Any, cwd: Any) -> str:
    for t in (custom, title):
        if isinstance(t, str) and t.strip():
            return " ".join(t.split())
    if isinstance(cwd, str) and cwd:
        return os.path.basename(cwd.rstrip("\\/")) or "workbuddy"
    return "untitled"


def _short_model(m: str, n: int = 12) -> str:
    """固件那一格只有 12 个字符，硬截会得到 "deepseek-v4." 这种破折号结尾。

    先做常见缩写，再在分隔符处截断，别把型号截成半截。
    """
    m = (m or "").replace("deepseek", "ds").replace("-flash", "")
    if len(m) <= n:
        return m
    cut = m[:n]
    for sep in ("-", ".", " "):
        i = cut.rfind(sep)
        if i > 0:
            cut = cut[:i]
    return cut or m[:n]


def _k(n: int) -> str:
    """12345 -> "12.3k"；300000 -> "300k"；小于 1000 原样。"""
    if n >= 100000:
        return str(int(round(n / 1000.0))) + "k"
    if n >= 1000:
        return "%.1fk" % (n / 1000.0)
    return str(n)


def _kind(status: Any) -> str:
    """把库里的 status 归成 open / done / ""（不认识的一律不显示）。"""
    s = str(status or "").strip().lower()
    if s in ST_OPEN:
        return "open"
    if s in ST_DONE:
        return "done"
    return ""


def _read() -> list[dict[str, Any]]:
    if not DB.exists():
        return []
    now = time.time()
    try:
        _tail_logs()          # 状态机（在跑 / 等你确认）只有日志里有
    except Exception:
        pass
    con = None
    try:
        con = sqlite3.connect(str(DB), timeout=1.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=1")           # 保证只读，连误写的机会都不给
        cur = con.execute(
            "SELECT s.id, s.title, s.custom_title, s.cwd, s.status, s.model,"
            "       s.last_activity_at, s.updated_at, s.unread, s.context_window,"
            "       s.is_background_automation,"
            "       u.used AS used, u.size AS size, u.updated_at AS uu"
            "  FROM sessions s"
            "  LEFT JOIN session_usage u ON u.session_id = s.id"
            " WHERE (s.deleted_at IS NULL OR s.deleted_at <= 0)"
            " ORDER BY s.last_activity_at DESC"
            " LIMIT 16"
        )
        out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for r in cur.fetchall():
            last = _ms(r["last_activity_at"]) or _ms(r["updated_at"])
            age = now - last if last else 1e9
            status = (r["status"] or "").lower()
            kind = _kind(status)

            sid = str(r["id"])
            seen_ids.add(sid)
            used = int(r["used"] or 0)
            uu = _ms(r["uu"])                      # session_usage.updated_at（落盘的活跃证据）
            prev = _grow.get(sid)
            if prev is None:
                # 刚启动时没有对比基准：只有库里写着"半分钟内用过"才算在跑，
                # 否则等下一轮真的看到 used 变化再说（避免刚启动就误报）。
                grow_at = uu if (uu and now - uu < FIRST_ALIVE) else 0.0
            elif used != prev[0]:
                grow_at = now
            else:
                grow_at = prev[1]
            _grow[sid] = (used, grow_at)
            growing = grow_at and (now - grow_at) < GROW_ALIVE

            if not kind:
                continue
            if kind == "done":
                # 完成的只露个脸：3 分钟后就不该再占屏了
                if age > DONE_VISIBLE:
                    continue
                st = S_DONE
                action, detail_tail = "DONE", "done"
                _first.pop(sid, None)
                elapsed = 0
            else:
                # 未结束的会话：优先级是 日志状态机 > 用量在涨 > 刚被碰过。
                # 只看库会漏掉"等用户确认"——那个状态压根不落库，只在日志里。
                lg = _states.get(sid)
                lg_age = now - lg["at"] if lg else 1e9
                waiting = bool(lg) and lg_age <= WAIT_VISIBLE and (
                    lg["to"] == "waiting_for_permission" or lg["lifecycle"] == "waiting")
                running = bool(lg) and lg_age < RUN_ALIVE and lg["to"] in RUNNING_TO
                if waiting:
                    st = S_WAIT
                    action = "NEEDS YOU"
                    tool = lg.get("tool") or ""
                    detail_tail = "asking you" if tool == "AskUserQuestion" else (tool or "needs you")
                elif running:
                    st = S_WORK
                    action, detail_tail = "WORKING", "working"
                elif growing or age <= JUST_TOUCHED:
                    st = S_WORK
                    action, detail_tail = "WORKING", "working"
                elif age <= OPEN_VISIBLE:
                    # app 里还开着、但确实很久没动了：显示成 IDLE，别装作在跑
                    st = S_IDLE
                    action, detail_tail = "IDLE", "open"
                else:
                    continue
                if st == S_WORK:
                    started = _first.setdefault(sid, now)
                    elapsed = int(min(now - started, 35999))
                else:
                    _first.pop(sid, None)
                    elapsed = 0

            title = _pick_title(r["title"], r["custom_title"], r["cwd"])
            model = (r["model"] or "").strip()
            # 等确认的那行要写清"在等什么"，写模型名没用（那行右边已经写着 NEEDS YOU 了）
            if st == S_WAIT:
                d = f"WB · {detail_tail}"
            else:
                d = f"WB · {model}" if model else f"WB · {detail_tail}"

            # 详情页要的正文。WorkBuddy 的库里有会话元数据、没有消息正文，
            # 所以能给的实话就是"上下文用了多少 / 几条没读 / 在哪个目录"，
            # 而不是把模型名重复一遍（那个在页脚已经有一份了）。
            bits = []
            used = int(r["used"] or 0)
            size = int(r["size"] or 0) or int(r["context_window"] or 0)
            if used:
                bits.append("context %s / %s" % (_k(used), _k(size)) if size else
                            "context %s" % _k(used))
            unread = int(r["unread"] or 0)
            if unread > 0:
                bits.append("%u unread" % unread)
            cwd = r["cwd"] if isinstance(r["cwd"], str) else ""
            if cwd:
                bits.append(cwd)
            dx = "\n".join(bits)

            out.append({
                "label": title[:20],
                "s": st,
                "a": action,
                "d": d[:40],
                "dx": dx,
                "e": elapsed,
                "n": 0,
                "m": _short_model(model),
                "x": "",
                "sid": sid[:8],
                "ag": "wb",
                "_at": last,
            })
        # 长期运行别让字典无限涨：只保留这一轮见到的会话
        for k in list(_grow):
            if k not in seen_ids:
                _grow.pop(k, None)
        for k in list(_first):
            if k not in seen_ids:
                _first.pop(k, None)
        return out
    except Exception:
        # 库被锁 / schema 变了 / 权限问题：这一轮就当没有 WorkBuddy 任务
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def rows() -> list[dict[str, Any]]:
    global _cache, _cache_at
    now = time.time()
    with _lock:
        if now - _cache_at < TTL:
            return list(_cache)
        _cache = _read()[:MAX_ROWS]
        _cache_at = now
        return list(_cache)


if __name__ == "__main__":
    for r in rows():
        print(f"{r['s']:5s} {r['label'][:24]:24s} {r['d']}")
