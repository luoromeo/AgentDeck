"""A 股快照：配置 + 腾讯 minute/query（对齐 dsh-stock-watch 字段）。"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

# 打包后的 Windows 可能缺 tzdata；固定 UTC+8 比 ZoneInfo 更稳
try:
    from zoneinfo import ZoneInfo

    TZ_CN = ZoneInfo("Asia/Shanghai")
except Exception:
    TZ_CN = timezone(timedelta(hours=8))

DEFAULT_INDICES = ["sh000001", "sz399001"]
MINUTE_API = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}&r=0.1"
CODE_RE = re.compile(r"^(sh|sz)\d{6}$")

_lock = threading.Lock()
_cache: dict[str, Any] = {
    "ix": [],
    "w": [],
    "ts": 0,
    "stale": True,
}
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home()))) / "AgentDeck"
    return base / "stocks.json"


def validate_code(code: str) -> str:
    c = (code or "").strip().lower()
    if not CODE_RE.match(c):
        raise ValueError("code must look like sh600519 / sz000001")
    return c


def load_config() -> dict:
    path = config_path()
    if not path.is_file():
        return {"indices": list(DEFAULT_INDICES), "watch": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"indices": list(DEFAULT_INDICES), "watch": []}
    ix = []
    for c in (data.get("indices") or DEFAULT_INDICES)[:2]:
        try:
            ix.append(validate_code(c))
        except ValueError:
            pass
    while len(ix) < 2:
        for d in DEFAULT_INDICES:
            if d not in ix:
                ix.append(d)
            if len(ix) >= 2:
                break
    watch = []
    for c in data.get("watch") or []:
        try:
            w = validate_code(c)
            if w not in watch and w not in ix:
                watch.append(w)
        except ValueError:
            pass
    return {"indices": ix[:2], "watch": watch}


def save_config(cfg: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    ix = [validate_code(c) for c in (cfg.get("indices") or DEFAULT_INDICES)[:2]]
    while len(ix) < 2:
        ix.append(DEFAULT_INDICES[len(ix)])
    watch = []
    for c in cfg.get("watch") or []:
        w = validate_code(c)
        if w not in watch and w not in ix:
            watch.append(w)
    path.write_text(
        json.dumps({"indices": ix, "watch": watch}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def parse_minute_json(code: str, doc: dict) -> Optional[dict]:
    if not doc or doc.get("code") != 0:
        return None
    data = doc.get("data") or {}
    sd = data.get(code)
    if not isinstance(sd, dict):
        return None
    qt = (sd.get("qt") or {}).get(code)
    if not isinstance(qt, list) or len(qt) < 35:
        return None
    try:
        price = float(qt[3] or 0)
        pct = float(qt[32] or 0)
    except (TypeError, ValueError):
        return None
    name = str(qt[1] or code)
    return {"c": code, "n": name[:12], "p": price, "pct": pct}


def fetch_one(code: str, timeout: float = 8.0) -> Optional[dict]:
    url = MINUTE_API.replace("{code}", code)
    req = urllib.request.Request(url, headers={"User-Agent": "AgentDeck/0.3"})
    # 不走系统代理，避免 Clash 拐走腾讯域名
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    return parse_minute_json(code, json.loads(raw))


def _in_session(now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(TZ_CN)
    if now.weekday() >= 5:
        return False
    t = now.hour * 60 + now.minute
    # 09:15–11:30, 13:00–15:00
    return (9 * 60 + 15 <= t <= 11 * 60 + 30) or (13 * 60 <= t <= 15 * 60)


def refresh_once() -> None:
    cfg = load_config()
    ix_out, w_out = [], []
    ok_any = False
    for c in cfg["indices"]:
        q = None
        try:
            q = fetch_one(c)
        except Exception:
            q = None
        if q:
            ok_any = True
            ix_out.append(q)
        else:
            ix_out.append({"c": c, "n": c, "p": None, "pct": None})
    for c in cfg["watch"]:
        q = None
        try:
            q = fetch_one(c)
        except Exception:
            q = None
        if q:
            ok_any = True
            w_out.append(q)
        else:
            w_out.append({"c": c, "n": c, "p": None, "pct": None})
    with _lock:
        if ok_any:
            _cache["ix"] = ix_out
            _cache["w"] = w_out
            _cache["ts"] = int(time.time())
            _cache["stale"] = False
        else:
            # 全失败：保留旧 ix/w，只标 stale
            _cache["stale"] = True


def snapshot() -> dict:
    with _lock:
        return {
            "ix": list(_cache["ix"]),
            "w": list(_cache["w"]),
            "ts": int(_cache["ts"]),
            "stale": bool(_cache["stale"]),
        }


def frame() -> dict:
    return snapshot()


def _loop() -> None:
    while not _stop.wait(0):
        try:
            refresh_once()
        except Exception as e:
            print(f"[stock] refresh failed: {type(e).__name__}: {e}", flush=True)
        _stop.wait(10 if _in_session() else 60)


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="stock-quotes", daemon=True)
    _thread.start()
