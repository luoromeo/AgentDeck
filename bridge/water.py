"""喝水提醒间隔：电脑为真相，经 st.we 推到设备。

杯数仍只在设备上记（NVS）；间隔以前塞在设备 SETTINGS，容易和电脑各改各的。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# 0 = 关；与固件 water_cycle / NVS 同一组合法值
ALLOWED = (0, 30, 45, 60)
DEFAULT_EVERY = 45


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home()))) / "AgentDeck"
    return base / "water.json"


def _normalize(every: Any) -> dict[str, int]:
    try:
        e = int(every)
    except (TypeError, ValueError):
        e = DEFAULT_EVERY
    if e not in ALLOWED:
        e = DEFAULT_EVERY
    return {"every": e}


def default_config() -> dict[str, int]:
    return {"every": DEFAULT_EVERY}


def load() -> dict[str, int]:
    path = config_path()
    if not path.is_file():
        return default_config()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default_config()
    if not isinstance(data, dict):
        return default_config()
    return _normalize(data.get("every"))


def save(cfg: dict[str, Any]) -> dict[str, int]:
    norm = _normalize((cfg or {}).get("every"))
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(norm, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return norm


def wire_fields(cfg: dict[str, int] | None = None) -> dict[str, int]:
    c = cfg or load()
    return {"we": int(c["every"])}
