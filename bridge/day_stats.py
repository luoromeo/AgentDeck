# -*- coding: utf-8 -*-
"""今日统计：自然日累加 Cursor / WorkBuddy / DSH，跨天清零。

数据落在 %APPDATA%\\AgentDeck\\day_stats.json（跟 devices.json 同目录）。
桥接每秒 snapshot 时 observe 一次列表行：用 sid 去重记 tasks，用 elapsed/step
的增量累加 time / tools，并盯最长一次。不引入新依赖。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any


def _path() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) / "AgentDeck" if base else Path.home() / ".agentdeck"
    root.mkdir(parents=True, exist_ok=True)
    return root / "day_stats.json"


def _today() -> str:
    return time.strftime("%Y-%m-%d")


class DayStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.day = _today()
        self.tasks = 0
        self.secs = 0
        self.tools = 0
        self.longest = 0
        self._sids: set[str] = set()
        self._elapsed: dict[str, int] = {}
        self._steps: dict[str, int] = {}
        self._dirty = False
        self._saved_at = 0.0
        self._load()

    def _roll(self) -> None:
        d = _today()
        if d == self.day:
            return
        # 跨天：整表清零。昨天的数字留在文件里也没意义——屏上只关心"今天"。
        self.day = d
        self.tasks = self.secs = self.tools = self.longest = 0
        self._sids.clear()
        self._elapsed.clear()
        self._steps.clear()
        self._dirty = True

    def _load(self) -> None:
        try:
            raw = json.loads(_path().read_text(encoding="utf-8"))
        except Exception:
            return
        if raw.get("day") != _today():
            return
        self.day = str(raw["day"])
        self.tasks = int(raw.get("tasks") or 0)
        self.secs = int(raw.get("secs") or 0)
        self.tools = int(raw.get("tools") or 0)
        self.longest = int(raw.get("longest") or 0)
        self._sids = {str(x) for x in (raw.get("sids") or []) if x}

    def _save_unlocked(self, force: bool = False) -> None:
        now = time.time()
        if not force and (not self._dirty or now - self._saved_at < 5.0):
            return
        doc = {
            "day": self.day,
            "tasks": self.tasks,
            "secs": self.secs,
            "tools": self.tools,
            "longest": self.longest,
            # sid 只为重启后继续去重；截到 200 够一天用，避免文件涨。
            "sids": sorted(self._sids)[-200:],
        }
        try:
            p = _path()
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
            self._dirty = False
            self._saved_at = now
        except Exception:
            pass

    def drop_matching(self, pred) -> int:
        """从今日名册里删掉满足条件的 sid（例如 Cursor 子 agent）。

        屏上已经把子 agent 归并到父会话，统计再各算一条就会虚高。
        已累加的 secs/tools 不回滚——改历史增量不划算，只把 TASKS 掰准。
        """
        with self._lock:
            self._roll()
            drop = {s for s in self._sids if pred(s)}
            if not drop:
                return 0
            self._sids -= drop
            for s in drop:
                self._elapsed.pop(s, None)
                self._steps.pop(s, None)
            self.tasks = len(self._sids)
            self._dirty = True
            self._save_unlocked(force=True)
            return len(drop)

    def observe(self, rows: list[dict[str, Any]]) -> None:
        """根据这一帧列表行累加。elapsed/step 只加正增量，会话重启会回落。"""
        with self._lock:
            self._roll()
            for r in rows:
                sid = str(r.get("sid") or r.get("label") or "").strip()
                if not sid:
                    continue
                # 调用方应先滤掉子 agent；这里再挡一道，避免漏网短 id 进名册。
                if r.get("_skip_day"):
                    continue
                if sid not in self._sids:
                    self._sids.add(sid)
                    self.tasks = len(self._sids)
                    self._dirty = True

                e = int(r.get("e") or 0)
                prev = self._elapsed.get(sid, 0)
                if e > prev:
                    self.secs += e - prev
                    self._elapsed[sid] = e
                    if e > self.longest:
                        self.longest = e
                    self._dirty = True
                elif e < prev:
                    self._elapsed[sid] = e

                n = int(r.get("n") or 0)
                prevn = self._steps.get(sid, 0)
                if n > prevn:
                    self.tools += n - prevn
                    self._steps[sid] = n
                    self._dirty = True
                elif n < prevn:
                    self._steps[sid] = n
            self._save_unlocked()

    def frame(self) -> dict[str, int]:
        """固件短键：t/s/c/l。"""
        with self._lock:
            self._roll()
            self._save_unlocked()
            return {
                "t": int(self.tasks),
                "s": int(self.secs),
                "c": int(self.tools),
                "l": int(self.longest),
            }

    def snapshot(self) -> dict[str, Any]:
        f = self.frame()
        return {
            "day": self.day,
            "tasks": f["t"],
            "secs": f["s"],
            "tools": f["c"],
            "longest": f["l"],
        }


DAY = DayStats()
