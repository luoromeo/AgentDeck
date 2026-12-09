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
DAY_API = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
    "param={code},day,,,20,qfq"
)
QT_API = "https://qt.gtimg.cn/q={codes}"
CODE_RE = re.compile(r"^(sh|sz)\d{6}$")
# 480 宽图区：多于 ~120 点只浪费 JSON/堆；日K 规格约 20 根
CHART_PTS_MAX = 120
CHART_BARS = 20
CHART_CACHE_TTL = 20.0  # 秒；连点同股别打爆腾讯

_lock = threading.Lock()
_cache: dict[str, Any] = {
    "ix": [],
    "w": [],
    "ts": 0,
    "stale": True,
}
# code+mode -> {at, frame}
_chart_cache: dict[str, dict[str, Any]] = {}
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def _http_get(url: str, timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 AgentDeck/0.3",
            "Referer": "https://finance.qq.com/",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return r.read()


def _hhmm_ok(t: int) -> bool:
    """只要连续竞价时段的点（含开盘 09:30、收盘 15:00）。"""
    return (930 <= t <= 1130) or (1300 <= t <= 1500)


def _decimate(pts: list[list], limit: int) -> list[list]:
    if len(pts) <= limit:
        return pts
    # 均匀抽稀，保留首尾
    out = [pts[0]]
    step = (len(pts) - 1) / (limit - 1)
    for i in range(1, limit - 1):
        out.append(pts[int(round(i * step))])
    out.append(pts[-1])
    return out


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
    raw = _http_get(url, timeout=timeout).decode("utf-8", "replace")
    return parse_minute_json(code, json.loads(raw))


def parse_minute_series(code: str, doc: dict) -> dict[str, Any]:
    """minute/query → {n,p,pct,prev,pts:[[hhmm,price],...]}；失败抛 ValueError。"""
    code = validate_code(code)
    if not doc or doc.get("code") != 0:
        raise ValueError("minute bad code")
    sd = (doc.get("data") or {}).get(code)
    if not isinstance(sd, dict):
        raise ValueError("minute missing data")
    raw_pts = ((sd.get("data") or {}).get("data")) if isinstance(sd.get("data"), dict) else None
    if not isinstance(raw_pts, list) or not raw_pts:
        raise ValueError("minute empty")
    pts: list[list] = []
    for row in raw_pts:
        # "0930 1510.00 479 72329000.00"
        parts = str(row).split()
        if len(parts) < 2:
            continue
        try:
            t = int(parts[0])
            price = float(parts[1])
        except (TypeError, ValueError):
            continue
        if not _hhmm_ok(t):
            continue
        pts.append([t, round(price, 3)])
    if not pts:
        raise ValueError("minute no session pts")
    pts = _decimate(pts, CHART_PTS_MAX)
    name, price, pct, prev = code, pts[-1][1], None, None
    qt = (sd.get("qt") or {}).get(code)
    if isinstance(qt, list) and len(qt) > 4:
        name = str(qt[1] or code)[:12]
        try:
            price = float(qt[3] or price)
            prev = float(qt[4] or 0) or None
        except (TypeError, ValueError):
            pass
        if len(qt) > 32 and qt[32] not in ("", None):
            try:
                pct = float(qt[32])
            except (TypeError, ValueError):
                pct = None
    if pct is None and prev:
        pct = (price - prev) / prev * 100.0
    return {
        "c": code,
        "n": name,
        "p": price,
        "pct": pct,
        "prev": prev,
        "pts": pts,
    }


def parse_day_bars(code: str, doc: dict) -> dict[str, Any]:
    """fqkline day → {n,p,pct,bars:[{o,h,l,c,t},...]} 最近 CHART_BARS 根。"""
    code = validate_code(code)
    if not doc or doc.get("code") != 0:
        raise ValueError("day bad code")
    sd = (doc.get("data") or {}).get(code)
    if not isinstance(sd, dict):
        raise ValueError("day missing data")
    rows = sd.get("qfqday") or sd.get("day")
    if not isinstance(rows, list) or not rows:
        raise ValueError("day empty")
    bars: list[dict[str, Any]] = []
    for row in rows[-CHART_BARS:]:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        try:
            # [date, open, close, high, low, vol]
            o, c, h, l = float(row[1]), float(row[2]), float(row[3]), float(row[4])
        except (TypeError, ValueError):
            continue
        t_s = str(row[0]).replace("-", "")[:8]
        try:
            t = int(t_s)
        except ValueError:
            t = 0
        bars.append({
            "o": round(o, 3), "h": round(h, 3), "l": round(l, 3),
            "c": round(c, 3), "t": t,
        })
    if not bars:
        raise ValueError("day no bars")
    name, price, pct = code, bars[-1]["c"], None
    qt = sd.get("qt")
    # qt 有时是 list（同 minute），有时嵌在别的结构；能取就取
    if isinstance(qt, dict):
        qt = qt.get(code)
    if isinstance(qt, list) and len(qt) > 4:
        name = str(qt[1] or code)[:12]
        try:
            price = float(qt[3] or price)
            prev = float(qt[4] or 0)
            if prev:
                pct = (price - prev) / prev * 100.0
        except (TypeError, ValueError):
            pass
        if len(qt) > 32 and qt[32] not in ("", None):
            try:
                pct = float(qt[32])
            except (TypeError, ValueError):
                pass
    return {"c": code, "n": name, "p": price, "pct": pct, "bars": bars}


def chart_frame(code: str, mode: str = "m") -> dict[str, Any]:
    """组装推给设备的 skd 帧；失败也回 err，让屏上有空态而不是干等。"""
    try:
        code = validate_code(code)
    except ValueError as e:
        return {"t": "skd", "c": str(code or ""), "n": "", "p": None, "pct": None,
                "prev": None, "m": "m", "pts": [], "bars": [], "err": str(e)[:40]}
    mode = "k" if str(mode).lower().startswith("k") else "m"
    key = f"{code}:{mode}"
    now = time.time()
    with _lock:
        hit = _chart_cache.get(key)
        if hit and now - float(hit.get("at") or 0) < CHART_CACHE_TTL:
            return dict(hit["frame"])

    err = ""
    n = code
    p: Any = None
    pct: Any = None
    prev: Any = None  # 昨收：分时图 0 轴（同花顺以昨收为数据零值）
    pts: list = []
    bars: list = []
    # 头价优先用列表缓存（盘中更快、且和列表一致）
    snap = snapshot()
    for row in list(snap.get("ix") or []) + list(snap.get("w") or []):
        if isinstance(row, dict) and row.get("c") == code:
            n = str(row.get("n") or n)[:12]
            p = row.get("p")
            pct = row.get("pct")
            break
    try:
        if mode == "m":
            raw = _http_get(MINUTE_API.replace("{code}", code))
            series = parse_minute_series(code, json.loads(raw.decode("utf-8", "replace")))
            pts = series["pts"]
            n = series.get("n") or n
            p = series.get("p") if series.get("p") is not None else p
            pct = series.get("pct") if series.get("pct") is not None else pct
            prev = series.get("prev")
        else:
            raw = _http_get(DAY_API.replace("{code}", code))
            series = parse_day_bars(code, json.loads(raw.decode("utf-8", "replace")))
            bars = series["bars"]
            n = series.get("n") or n
            p = series.get("p") if series.get("p") is not None else p
            pct = series.get("pct") if series.get("pct") is not None else pct
    except Exception as e:
        err = f"{type(e).__name__}"[:40]
        print(f"[stock] chart {key} failed: {e}", flush=True)

    frame = {
        "t": "skd",
        "c": code,
        "n": n,
        "p": p,
        "pct": pct,
        "prev": prev,
        "m": mode,
        "pts": pts,
        "bars": bars,
        "err": err,
    }
    if not err:
        with _lock:
            _chart_cache[key] = {"at": now, "frame": dict(frame)}
    return frame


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
