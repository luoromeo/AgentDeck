#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 DSH（DeepSeek Harness）里正在跑的会话读成任务行。

DSH 没有 Cursor 那样的 hook 管道可以挂，但它给每个会话留了一份缓存：

    %USERPROFILE%\\.dsh\\storages\\session_projcache\\sessions\\session-<uuid>.json

里面 `record.identity.cwd` 是工作目录，`record.rows.title.val` 是自动起的标题，
`record.rows.titleInput.val.first.text` 是用户说的第一句话。文件 mtime 就是
最后一次活动时间——正在跑的时候它每秒都在变。

所以"这台机器人是不是在干活"可以直接从文件新鲜度读出来，不用改 DSH 一行代码。

只读、只开文件：任何异常都返回空列表，绝不能让主流程跟着挂。

用法：
    from dsh_tasks import rows
    rows()   ->  [{label, s, a, d, dx, e, n, m, x, sid, ag, _at}, ...]
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

SESS_DIR = Path(os.environ.get("USERPROFILE", os.path.expanduser("~"))) / ".dsh" / "storages" / "session_projcache" / "sessions"

# 状态词必须和 agentdeck_bridge.py 的常量一致
S_IDLE, S_WORK, S_WAIT, S_DONE = "idle", "work", "wait", "done"

WORK_ALIVE = 90.0        # 90 秒内文件还在变 = 这一轮真的在跑
STEP_ALIVE = 10 * 60     # 回合开着、但这一步可能是长工具调用：10 分钟内都算在跑
WAIT_VISIBLE = 12 * 3600 # 在等你回答的会话，放一夜也该还在屏幕上
DONE_VISIBLE = 600.0     # 一轮刚答完的会话留 10 分钟挂 DONE，之后退成 IDLE
IDLE_VISIBLE = 30 * 60   # 停下来的会话留半小时，让屏幕上看得到"刚才那个"
MAX_ROWS = 6

_lock = threading.Lock()
_cache: list[dict[str, Any]] = []
_cache_at = 0.0
TTL = 3.0

# path -> (mtime, label, cwd)：2MB 的会话缓存没必要每 3 秒重新 json.loads 一遍，
# 只有 mtime 变了才重读。
_memo: dict[str, tuple[float, str, str, int, bool, bool]] = {}


def _label_of(doc: dict) -> tuple[str, str, int, bool, bool]:
    """(标签, cwd, 轮次, 回合是否还开着, 是否在等你回答)"""
    rec = doc.get("record") or {}
    cwd = ((rec.get("identity") or {}).get("cwd") or "").strip()
    rows = rec.get("rows") or {}
    title = ((rows.get("title") or {}).get("val") or "").strip()
    first = (((rows.get("titleInput") or {}).get("val") or {}).get("first") or {}).get("text") or ""
    first = " ".join(str(first).split())
    stats = (rows.get("sessionStats") or {}).get("val") or {}
    turns = int(stats.get("turns") or stats.get("lastTurn") or 0)

    # 文件 mtime 只能说明"缓存刚刚被写过"，说明不了 agent 还在干活：一轮结束后
    # 宿主照样会回写（上下文压力、token 统计），90 秒内看过去就是 WORKING ——
    # 用户看到的就是"我没让它做事，屏幕上却写着 working"。
    # 真正权威的是 turnBoundary：一轮开着时 openTurnStartSeq 有值，收尾后变 null，
    # lastStepBoundary.kind 也跟着从 start 变 end。拿它当主信号，mtime 只用来
    # 兜住"开着回合但进程已经没了"（比如会话被杀在半路）这种情况。
    tb = (rows.get("turnBoundary") or {}).get("val") or {}
    busy = tb.get("openTurnStartSeq") is not None
    uq = (((rows.get("userQuestions") or {}).get("val") or {}).get("questions") or {})
    waiting = bool(uq.get("active"))

    # 自动标题常常是英文短语（"Project exploration request"），用户自己说的
    # 第一句话更好认：优先用它，标题放详情里。两样都没有才退到目录名。
    if first:
        return first[:40], cwd, turns, busy, waiting
    if title:
        return title[:40], cwd, turns, busy, waiting
    return (Path(cwd).name if cwd else "dsh session")[:40], cwd, turns, busy, waiting


def _read() -> list[dict[str, Any]]:
    try:
        if not SESS_DIR.is_dir():
            return []
        now = time.time()
        out: list[dict[str, Any]] = []
        files = []
        with os.scandir(SESS_DIR) as it:
            for e in it:
                if not e.name.startswith("session-") or not e.name.endswith(".json"):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                files.append((st.st_mtime, e.path, e.name))
        files.sort(reverse=True)
        for mtime, path, name in files[: MAX_ROWS * 3]:
            age = now - mtime
            hit = _memo.get(path)
            if hit and abs(hit[0] - mtime) < 0.001:
                label, cwd, turns, busy, waiting = hit[1:]
            else:
                try:
                    doc = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
                    label, cwd, turns, busy, waiting = _label_of(doc)
                except Exception:
                    continue
                _memo[path] = (mtime, label, cwd, turns, busy, waiting)
            sid = name[len("session-"):-len(".json")]
            fresh = age <= WORK_ALIVE
            # 等确认的会话不受"半小时窗口"约束：用户可能离开很久才回来点，
            # 而那正是最需要屏幕上还亮着 NEEDS YOU 的时候。
            if waiting:
                if age > WAIT_VISIBLE:      # 12 小时，防止僵尸会话永远挂着
                    continue
            elif age > IDLE_VISIBLE:
                continue
            if waiting:
                # 之前在等确认这件事上加了 `and fresh`：可是"在等你"本身就是
                # 静止的——用户想了 90 秒以上，缓存不再写，状态就掉进下面
                # busy 分支变成 IDLE。屏幕上明明在等确认却写 IDLE，就是这么来的。
                st, action = S_WAIT, "NEEDS YOU"
            elif busy:
                # 一轮里一个工具可能跑好几分钟（编译、装包），缓存不写不等于没在
                # 干活；超过 STEP_ALIVE 还没动静，才当成进程被杀、剩个开着的 turn。
                if age <= STEP_ALIVE:
                    st, action = S_WORK, "WORKING"
                else:
                    st, action = S_IDLE, "IDLE"
            elif age <= DONE_VISIBLE:
                st, action = S_DONE, "DONE"
            else:
                st, action = S_IDLE, "IDLE"
            # 第二行本来写的是工作目录名（"DSH · cursor-buddy"）——那个名字对用户
            # 没有任何意义，而且这个仓库的目录还叫改名前的旧名。换成轮次：看得
            # 出这个会话跑了多深，也和 WB 那边 "WB · <模型>" 的写法一致。
            detail = f"DSH · turn {turns}" if turns else "DSH"
            dx = "\n".join([x for x in (cwd, f"idle {int(age)}s" if st != S_WORK else "live") if x])
            out.append({
                "label": label[:20],
                "s": st,
                "a": action,
                "d": detail[:40],
                "dx": dx,
                "e": 0 if st == S_WORK else int(age),
                "n": 0,
                "m": "",
                "x": "",
                "sid": sid[:8],
                "ag": "ds",
                "_at": mtime,
            })
        # 长期运行别让字典无限涨
        for k in list(_memo):
            if not Path(k).exists():
                _memo.pop(k, None)
        return out
    except Exception:
        return []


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
        print(f"{r['s']:5s} {r['label'][:24]:24s} {r['d']}  ({r['sid']})")
