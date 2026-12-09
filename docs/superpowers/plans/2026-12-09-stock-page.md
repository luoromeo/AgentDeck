# Stock Page (Replace Pomodoro) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the pomodoro tile with a scrollable A-share stock page (indices strip + watchlist), fed by the PC bridge from Tencent quotes, and remove the global header bar on every page.

**Architecture:** Bridge owns `%APPDATA%\AgentDeck\stocks.json`, polls Tencent `minute/query` like dsh-stock-watch, embeds a compact `sk` object in the existing `st` push frame. Firmware only paints. No device outbound quote fetch. Pomodoro state machine deleted; water reminders stay.

**Tech Stack:** Python 3 stdlib (`urllib`, `json`, `threading`, `tkinter`), Arduino/LVGL 8.4 firmware, `virtual_screen.html` canvas preview. No new pip deps.

**Spec:** [docs/superpowers/specs/2026-12-09-stock-page-design.md](../specs/2026-12-09-stock-page-design.md)

## Global Constraints

- Device remains pure HTTP server; PC pushes state (never reverse the data direction for quotes).
- Changing `firmware/src/ui.cpp` layout **must** sync `bridge/virtual_screen.html` (pixel-aligned).
- CJK / `·` / `%` via `font_mix_*`, never Montserrat for those glyphs.
- No new third-party Python packages beyond optional `bridge/requirements.txt`.
- `ui.cpp` is CRLF; edit with the edit tool (not PowerShell here-strings).
- Do not commit `firmware/src/fonts/*.c`, `.pio/`, `bridge/dist/`, `node_modules`.
- Chinese comments must explain **why**.
- One git commit per task, message focuses on why.

## File map

| File | Responsibility |
|------|----------------|
| `bridge/stock_quotes.py` | Config load/save, code validation, Tencent fetch, cache, `frame()` for wire |
| `bridge/test_stock_quotes.py` | Unit tests for validate/parse/config (stdlib `unittest`) |
| `bridge/agentdeck_bridge.py` | Start quote thread; add `sk` to `wire()`; optional HTTP config routes |
| `bridge/app.py` | Tk “股票” editor (add/remove codes) |
| `firmware/src/model.h` | `StockQuote` + `Buddy` stock fields |
| `firmware/src/proto.cpp` | Parse `sk` from `st` |
| `firmware/src/ui.h` | `UI_V_POMO` → `UI_V_STOCKS` |
| `firmware/src/ui.cpp` | Remove header globally; delete pomo; build/paint stocks page |
| `bridge/virtual_screen.html` | Same layout; drop header; `drawStocks` |
| `AGENTS.md` | Page list text |
| `docs/screens/*.png` | Reshoot after UI change |

---

### Task 1: `stock_quotes.py` + unit tests

**Files:**
- Create: `bridge/stock_quotes.py`
- Create: `bridge/test_stock_quotes.py`

**Interfaces:**
- Produces:
  - `DEFAULT_INDICES = ["sh000001", "sz399001"]`
  - `validate_code(code: str) -> str` — normalize lower; raise `ValueError` if not `^(sh|sz)\d{6}$`
  - `config_path() -> Path` — `%APPDATA%/AgentDeck/stocks.json`
  - `load_config() -> dict` with keys `indices: list[str]`, `watch: list[str]`
  - `save_config(cfg: dict) -> None`
  - `parse_minute_json(code: str, json: dict) -> dict | None` — returns `{c,n,p,pct}` or `None`
  - `fetch_one(code: str, timeout: float = 8.0) -> dict | None`
  - `snapshot() -> dict` — `{ix, w, ts, stale}` ready for wire `sk`
  - `frame() -> dict` — same as snapshot (alias for wire)
  - `start() -> None` / `tick()` — background refresh (10s session / 60s off-hours Beijing)

- [ ] **Step 1: Write failing tests**

```python
# bridge/test_stock_quotes.py
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import stock_quotes as sq

SAMPLE = {
    "code": 0,
    "data": {
        "sh600519": {
            "qt": {
                "sh600519": [
                    "1", "贵州茅台", "3", "1680.00", "4", "5", "100", "7", "8", "9",
                    "10", "11", "12", "13", "14", "15", "16", "17", "18", "19",
                    "20", "21", "22", "23", "24", "25", "26", "27", "28", "29",
                    "30", "8.50", "0.52", "1690", "1670", "35", "36", "37",
                ]
            }
        }
    },
}


class TestStockQuotes(unittest.TestCase):
    def test_validate_ok(self):
        self.assertEqual(sq.validate_code("SH600519"), "sh600519")

    def test_validate_bad(self):
        with self.assertRaises(ValueError):
            sq.validate_code("600519")

    def test_parse_minute(self):
        q = sq.parse_minute_json("sh600519", SAMPLE)
        self.assertEqual(q["n"], "贵州茅台")
        self.assertAlmostEqual(q["p"], 1680.0)
        self.assertAlmostEqual(q["pct"], 0.52)

    def test_load_default_indices(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(sq, "config_path", return_value=Path(d) / "stocks.json"):
                cfg = sq.load_config()
        self.assertEqual(cfg["indices"], ["sh000001", "sz399001"])
        self.assertEqual(cfg["watch"], [])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests — expect fail**

Run: `cd bridge; python test_stock_quotes.py -v`  
Expected: `ModuleNotFoundError` or import errors for missing `stock_quotes`.

- [ ] **Step 3: Implement `stock_quotes.py`**

```python
# bridge/stock_quotes.py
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
from zoneinfo import ZoneInfo

DEFAULT_INDICES = ["sh000001", "sz399001"]
MINUTE_API = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}&r=0.1"
CODE_RE = re.compile(r"^(sh|sz)\d{6}$")
TZ_CN = ZoneInfo("Asia/Shanghai")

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
```

Note: if `zoneinfo` / `tzdata` is missing on a frozen Windows build, fall back to `timezone(timedelta(hours=8))` for `_in_session`.

- [ ] **Step 4: Run tests — expect pass**

Run: `cd bridge; python test_stock_quotes.py -v`  
Expected: all OK.

- [ ] **Step 5: Commit**

```bash
git add bridge/stock_quotes.py bridge/test_stock_quotes.py
git commit -m "feat: 股票行情模块（腾讯快照 + 本地自选配置）"
```

---

### Task 2: Wire `sk` into bridge push + HTTP config API

**Files:**
- Modify: `bridge/agentdeck_bridge.py` (`wire()`, `main()`, `Handler`)

**Interfaces:**
- Consumes: `stock_quotes.frame()`, `stock_quotes.start()`, `load_config`, `save_config`, `validate_code`
- Produces: `st` frames include `"sk": {ix,w,ts,stale}`; `GET/POST /stocks`

- [ ] **Step 1: Import and start**

Near other imports add `import stock_quotes`. In `main()` after `quota.start()`:

```python
    stock_quotes.start()
```

- [ ] **Step 2: Extend `wire()`**

```python
        frame = {
            "t": "st",
            # ... existing keys ...
            "sk": stock_quotes.frame(),
        }
```

Omit empty `sk` only if you prefer; prefer always send so firmware can clear stale UI.

- [ ] **Step 3: Add `/stocks` routes in the HTTP handler**

- `GET /stocks` → `{"config": load_config(), "quote": frame()}`
- `POST /stocks` body `{"watch":["sh600519",...]}` or `{"add":"sh600519"}` / `{"remove":"sh600519"}` → validate, `save_config`, optional `refresh_once()`, return config

Keep handlers short; reject bad codes with HTTP 400 and Chinese/English message.

- [ ] **Step 4: Manual smoke**

Run: `python bridge/agentdeck_bridge.py --mock` (or existing app), then:

```bash
curl -s http://127.0.0.1:8788/stocks
curl -s -X POST http://127.0.0.1:8788/stocks -H "Content-Type: application/json" -d "{\"add\":\"sh600519\"}"
```

Expected: JSON with `indices` default + watch containing `sh600519`; `quote.ix` length 2 after first refresh (may be stale briefly).

- [ ] **Step 5: Commit**

```bash
git add bridge/agentdeck_bridge.py
git commit -m "feat: st 帧带上 sk，并提供 /stocks 配置接口"
```

---

### Task 3: Tk window — 股票配置块

**Files:**
- Modify: `bridge/app.py`

**Interfaces:**
- Consumes: `GET/POST http://127.0.0.1:8788/stocks` via existing `http_json` / `http_post`

- [ ] **Step 1: Enlarge window slightly if needed** (`H_BASE` += ~80) so the new block fits without clipping.

- [ ] **Step 2: In `_build`, after devices/pair section, add a “STOCKS” card**

- Label `STOCKS`
- Listbox (or scrolled text) of current `watch` codes
- Entry for new code + buttons `添加` / `删除`
- Show indices as read-only text: `上证 sh000001 · 深成 sz399001`
- On add: `POST {"add": code}`; on delete: selected → `POST {"remove": code}`
- Refresh list from `GET /stocks` in existing `refresh()` tick

Keep styling consistent with existing CARD/BG/MUTED colors. No emoji.

- [ ] **Step 3: Manual check**

Run: `python bridge/app.py`  
Add `sz000001`, see it in the list; remove it.

- [ ] **Step 4: Commit**

```bash
git add bridge/app.py
git commit -m "feat: 桥接窗口可增删自选股"
```

---

### Task 4: Firmware model + proto parse `sk`

**Files:**
- Modify: `firmware/src/model.h`
- Modify: `firmware/src/proto.cpp`

**Interfaces:**
- Produces: `Buddy` fields for stocks; `proto_feed` fills them from `doc["sk"]`

- [ ] **Step 1: Extend `model.h`**

```cpp
#define BUDDY_MAX_STOCKS  24
#define BUDDY_SCODE_LEN   12
#define BUDDY_SNAME_LEN   16

struct StockRow {
  char  code[BUDDY_SCODE_LEN];
  char  name[BUDDY_SNAME_LEN];
  float price;     // NAN = missing
  float pct;       // NAN = missing
};

// inside Buddy:
  bool     sk_on;
  bool     sk_stale;
  StockRow sk_ix[2];
  uint8_t  sk_wn;
  StockRow sk_w[BUDDY_MAX_STOCKS];
```

Initialize `sk_on=false` wherever Buddy is zeroed today.

- [ ] **Step 2: Parse in `proto.cpp` after `ds` block**

```cpp
  JsonObject sk = doc["sk"];
  if (!sk.isNull()) {
    m->sk_on = true;
    m->sk_stale = sk["stale"] | false;
    JsonArray ix = sk["ix"];
    for (uint8_t i = 0; i < 2; i++) {
      m->sk_ix[i].code[0] = 0;
      m->sk_ix[i].name[0] = 0;
      m->sk_ix[i].price = NAN;
      m->sk_ix[i].pct = NAN;
    }
    uint8_t i = 0;
    if (!ix.isNull()) {
      for (JsonObject it : ix) {
        if (i >= 2) break;
        copy_utf8(m->sk_ix[i].code, sizeof(m->sk_ix[i].code), it["c"] | "");
        copy_utf8(m->sk_ix[i].name, sizeof(m->sk_ix[i].name), it["n"] | "");
        if (!it["p"].isNull()) m->sk_ix[i].price = (float)(it["p"] | 0.0);
        if (!it["pct"].isNull()) m->sk_ix[i].pct = (float)(it["pct"] | 0.0);
        i++;
      }
    }
    JsonArray wa = sk["w"];
    uint8_t n = 0;
    if (!wa.isNull()) {
      for (JsonObject it : wa) {
        if (n >= BUDDY_MAX_STOCKS) break;
        copy_utf8(m->sk_w[n].code, sizeof(m->sk_w[n].code), it["c"] | "");
        copy_utf8(m->sk_w[n].name, sizeof(m->sk_w[n].name), it["n"] | "");
        m->sk_w[n].price = it["p"].isNull() ? NAN : (float)(it["p"] | 0.0);
        m->sk_w[n].pct = it["pct"].isNull() ? NAN : (float)(it["pct"] | 0.0);
        n++;
      }
    }
    m->sk_wn = n;
  }
```

Include `<math.h>` if `NAN` needs it.

- [ ] **Step 3: Build firmware (compile-only check)**

Run: `firmware\build.cmd`  
Expected: SUCCESS (UI still old; OK).

- [ ] **Step 4: Commit**

```bash
git add firmware/src/model.h firmware/src/proto.cpp
git commit -m "feat: 固件模型解析 st.sk 行情快照"
```

---

### Task 5: Rename page + remove pomodoro + global header + stocks UI

**Files:**
- Modify: `firmware/src/ui.h`
- Modify: `firmware/src/ui.cpp` (large; keep CRLF)
- Grep/fix any `UI_V_POMO` / `pomo_` references in `main.cpp` etc.

**Interfaces:**
- Consumes: `Buddy.sk_*`
- Produces: tile column 1 paints stocks; no pomo; no global header chrome

- [ ] **Step 1: `ui.h`**

```cpp
#define UI_V_WATER     0
#define UI_V_STOCKS    1   // was POMO
#define UI_V_QUOTA     2
...
```

Update the comment (water → stocks → quota…).

- [ ] **Step 2: Global header removal**

In `mk_head` / page builders: stop creating brand label, battery (`build_batt` attach), online pill, and top HR for **all** pages. Keep page content; shift first content Y up by ~56–64px (match former head block). Remove or no-op `hdr_apply` / `batt_apply` calls from `ui_apply`/`ui_tick` if objects gone.

Devices page previously showed battery in a row — keep that row; only the top chrome goes away.

- [ ] **Step 3: Delete pomodoro**

Remove `build_pomo`, `pomo_*` state, `pomo_busy` hooks in clock logic, settings references if any, and `#bench` dependencies on pomo if present. Replace `build_pomo(tiles[UI_V_STOCKS])` with `build_stocks`.

- [ ] **Step 4: `build_stocks` / `stocks_paint`**

Layout (no header):

- Y≈16–70: two columns — left `sk_ix[0]`, right `sk_ix[1]`; name 14 muted; price+pct 18–20; colors `#EF4444` up / `#22C55E` down / `C_DIM` flat or missing (`—`)
- Below: scrollable list parent (`lv_obj` scrollable) filling to dots; each row ~46px: name, code small, price, pct
- If `!sk_on` or empty: muted “waiting for quotes…”
- If `sk_stale`: small “延时” near indices

Use `font_mix_14/16/18` for CJK names.

- [ ] **Step 5: Build + flash**

Run:

```powershell
firmware\build.cmd
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'; firmware\flash.cmd COM9
```

Expected: SUCCESS; device boots; page 1 shows indices strip + list (may wait for bridge).

- [ ] **Step 6: Commit**

```bash
git add firmware/src/ui.h firmware/src/ui.cpp firmware/src/main.cpp
git commit -m "feat: 股票页替换番茄钟，并去掉全局顶栏"
```

---

### Task 6: Virtual screen sync + docs screenshots

**Files:**
- Modify: `bridge/virtual_screen.html`
- Modify: `AGENTS.md` (page names)
- Update: `docs/screens/` shots (`?page=1&fake=1&shot=1`, plus another page proving no header)

- [ ] **Step 1: HTML**

- Remove `pageHead` AgentDeck/battery/pill from paired pages (or make `drawHead` a no-op).
- Replace `drawPomo` with `drawStocks` matching firmware geometry.
- `PAGE_NAME[1] = 'Stocks'`.
- Fake state: include `sk` sample under `FAKE_STATE`.
- Drop pomo query params / handlers.

- [ ] **Step 2: Reshoot**

```powershell
$edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
$base = ([Uri](Resolve-Path bridge\virtual_screen.html).Path).AbsoluteUri
& $edge --headless=new --disable-gpu --hide-scrollbars --no-first-run `
  --user-data-dir="$env:TEMP\edgeshot" --virtual-time-budget=4000 `
  --window-size=480,480 --screenshot="$PWD\docs\screens\stocks.png" `
  "$base?page=1&fake=1&shot=1"
```

- [ ] **Step 3: AGENTS.md** — page list `POMO` → `STOCKS` / Stocks.

- [ ] **Step 4: Commit**

```bash
git add bridge/virtual_screen.html AGENTS.md docs/screens/stocks.png
git commit -m "docs: 虚拟屏与截图对齐股票页，去掉顶栏"
```

---

### Task 7: End-to-end verification

- [ ] **Step 1:** Start bridge (`python bridge/app.py` or packed exe after rebuild if you ship exe).
- [ ] **Step 2:** Confirm `/stocks` and device `online`; swipe to stocks page — indices filled, add a watch code on PC, see row within ~10–60s.
- [ ] **Step 3:** Disconnect WAN briefly — `stale`/延时 appears; reconnect recovers.
- [ ] **Step 4:** Confirm water/pomodoro: water still works; no pomo page or due-swipe.
- [ ] **Step 5:** Optional pack: `bridge\pack.cmd` if distributing exe.

No commit required unless fixes arise; fix-forward with focused commits.

---

## Self-review (plan vs spec)

| Spec requirement | Task |
|------------------|------|
| Replace pomo with stocks | 5 |
| Indices side-by-side in old header band | 5, 6 |
| Scrollable watchlist | 5, 6 |
| PC config → `stocks.json` | 1, 2, 3 |
| Default sh000001 / sz399001 | 1 |
| Tencent minute/query like dsh-stock-watch | 1 |
| `sk` on `st` push | 2, 4 |
| Remove global header all pages | 5, 6 |
| stale / per-row failure | 1, 5 |
| virtual_screen sync | 6 |
| No DSH binding / no K-line | honored (YAGNI) |
| Water kept | 5 explicitly |

No TBD placeholders. Types: `frame()` → `sk` dict; firmware `StockRow` matches `c/n/p/pct`.
