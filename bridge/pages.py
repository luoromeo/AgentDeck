"""屏幕滑动页版式：电脑为真相，经 st.pg / st.ph 推到设备。

见 docs/superpowers/specs/2026-12-09-bridge-admin-display-design.md
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# 可配置应用功能页（SETTINGS 不在此列，固件钉尾）
# stats（今日统计）已下线：屏上几乎不看，还占固件 LVGL 堆
APP_PAGES = ("water", "stocks", "quota", "tasks", "devices")
DEFAULT_PAGES = list(APP_PAGES)
DEFAULT_HOME = "quota"


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home()))) / "AgentDeck"
    return base / "pages.json"


def _normalize(pages: list[str], home: str) -> dict[str, Any]:
    """去重、过滤非法 id；保证至少一页；home 必须落在 pages 内。"""
    seen: set[str] = set()
    out: list[str] = []
    for raw in pages:
        p = str(raw or "").strip().lower()
        if p not in APP_PAGES or p in seen:
            continue
        seen.add(p)
        out.append(p)
    if not out:
        out = list(DEFAULT_PAGES)
    h = str(home or "").strip().lower()
    if h not in out:
        # 优先额度页作落地；否则第一页
        h = DEFAULT_HOME if DEFAULT_HOME in out else out[0]
    return {"pages": out, "home": h}


def default_config() -> dict[str, Any]:
    return {"pages": list(DEFAULT_PAGES), "home": DEFAULT_HOME}


def load() -> dict[str, Any]:
    path = config_path()
    if not path.is_file():
        return default_config()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default_config()
    if not isinstance(data, dict):
        return default_config()
    pages = data.get("pages")
    if not isinstance(pages, list):
        pages = list(DEFAULT_PAGES)
    home = data.get("home") or DEFAULT_HOME
    return _normalize(pages, str(home))


def save(cfg: dict[str, Any]) -> dict[str, Any]:
    pages = cfg.get("pages") if isinstance(cfg, dict) else None
    if not isinstance(pages, list) or not pages:
        raise ValueError("pages 不能为空")
    home = cfg.get("home") if isinstance(cfg, dict) else DEFAULT_HOME
    norm = _normalize([str(x) for x in pages], str(home or DEFAULT_HOME))
    if not norm["pages"]:
        raise ValueError("没有合法的应用页")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(norm, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return norm


def wire_fields(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """塞进 st 帧的短键。"""
    c = cfg or load()
    return {"pg": list(c["pages"]), "ph": c["home"]}
