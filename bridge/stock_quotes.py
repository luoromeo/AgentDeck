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
# minute/query 常被腾讯 WAF 501；qt.gtimg.cn 是公开行情串，字段稳定、可批量。
MINUTE_API = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}&r=0.1"
QT_API = "https://qt.gtimg.cn/q={codes}"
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
    """接受 sh600519 / sz000001；纯 6 位按沪深规则自动补前缀。

    对齐 dsh-stock-watch：0/3/1→sz，6/5→sh（含 ETF）。
    """
    c = (code or "").strip().lower()
    if re.fullmatch(r"\d{6}", c):
        if c[0] in ("0", "1", "3"):
            c = "sz" + c
        elif c[0] in ("5", "6"):
            c = "sh" + c
        else:
            raise ValueError("6 位代码无法判断市场，请写成 sh/sz + 6 位")
    if not CODE_RE.match(c):
        raise ValueError("代码格式：sh600519 / sz000001，或直接填 6 位")
    return c


# 本地 A 股 / ETF 池（来自 dsh-stock-watch），按代码或名称子串搜；懒加载一次。
_POOL: Optional[list[dict[str, str]]] = None
_POOL_LOCK = threading.Lock()
SEARCH_LIMIT = 50


def _pool_path(name: str) -> Path:
    return Path(__file__).resolve().parent / "data" / name


def _load_pool_file(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(text)
    except Exception:
        return []
    out: list[dict[str, str]] = []
    if not isinstance(data, list):
        return out
    for row in data:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code:
            continue
        out.append({"code": code, "name": name})
    return out


def stock_pool() -> list[dict[str, str]]:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            return _POOL
        # A 股在前、ETF 随后——跟 dsh-stock-watch 搜索顺序一致
        rows = _load_pool_file(_pool_path("a_stocks.json"))
        rows.extend(_load_pool_file(_pool_path("etf_stocks.json")))
        _POOL = rows
        return _POOL


def search_stocks(q: str, limit: int = SEARCH_LIMIT) -> list[dict[str, str]]:
    """代码/名称子串匹配，返回 [{code: sh600519, name: ...}]，最多 limit 条。"""
    needle = (q or "").strip().lower()
    if not needle:
        return []
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for s in stock_pool():
        raw = s["code"]
        name = s.get("name") or ""
        if needle not in raw.lower() and needle not in name.lower():
            continue
        try:
            code = validate_code(raw)
        except ValueError:
            continue
        if code in seen:
            continue
        seen.add(code)
        rows.append({"code": code, "name": name})
        if len(rows) >= limit:
            break
    return rows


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


def parse_qt_body(raw: bytes) -> dict[str, dict]:
    """解析 qt.gtimg.cn 的 v_sh600519=\"1~名~码~现价~昨收~...\" 串。"""
    out: dict[str, dict] = {}
    text = raw.decode("gbk", "replace")
    for line in text.split(";"):
        line = line.strip()
        if not line or "=" not in line:
            continue
        left, right = line.split("=", 1)
        code = left.replace("v_", "").strip().lower()
        if not CODE_RE.match(code):
            continue
        # 去掉外层引号
        right = right.strip().strip('"').strip("'")
        parts = right.split("~")
        if len(parts) < 5:
            continue
        try:
            price = float(parts[3] or 0)
            prev = float(parts[4] or 0)
        except (TypeError, ValueError):
            continue
        pct = None
        # 优先用接口自带涨跌幅（约在 32）；缺则用现价/昨收推
        if len(parts) > 32 and parts[32] not in ("", None):
            try:
                pct = float(parts[32])
            except (TypeError, ValueError):
                pct = None
        if pct is None and prev:
            pct = (price - prev) / prev * 100.0
        name = str(parts[1] or code)
        out[code] = {"c": code, "n": name[:12], "p": price, "pct": pct}
    return out


def fetch_many(codes: list[str], timeout: float = 8.0) -> dict[str, dict]:
    codes = [validate_code(c) for c in codes]
    if not codes:
        return {}
    url = QT_API.replace("{codes}", ",".join(codes))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 AgentDeck/0.3",
            "Referer": "https://finance.qq.com/",
        },
    )
    # 不走系统代理，避免 Clash 拐走腾讯域名
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        raw = r.read()
    return parse_qt_body(raw)


def fetch_one(code: str, timeout: float = 8.0) -> Optional[dict]:
    code = validate_code(code)
    # 先走 qt（批量同源）；minute/query 作兜底，WAF 通了还能用上
    try:
        got = fetch_many([code], timeout=timeout)
        if code in got:
            return got[code]
    except Exception:
        pass
    url = MINUTE_API.replace("{code}", code)
    req = urllib.request.Request(url, headers={"User-Agent": "AgentDeck/0.3"})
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
    codes = list(cfg["indices"]) + list(cfg["watch"])
    got: dict[str, dict] = {}
    try:
        got = fetch_many(codes)
    except Exception as e:
        print(f"[stock] qt fetch failed: {type(e).__name__}: {e}", flush=True)
        # 批量挂了再逐只兜底（含 minute/query）
        for c in codes:
            try:
                q = fetch_one(c)
                if q:
                    got[c] = q
            except Exception:
                pass
    ix_out, w_out = [], []
    ok_any = False
    for c in cfg["indices"]:
        q = got.get(c)
        if q:
            ok_any = True
            ix_out.append(q)
        else:
            ix_out.append({"c": c, "n": c, "p": None, "pct": None})
    for c in cfg["watch"]:
        q = got.get(c)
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
        # 盘中 3s：对齐交易所 L1 / 同花顺普通盘口快照；再短对腾讯源没收益还易限流。
        # 盘后 60s：价不动，别空打。
        _stop.wait(3 if _in_session() else 60)


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="stock-quotes", daemon=True)
    _thread.start()
