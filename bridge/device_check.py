#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
设备端点体检
============

按固件 `net.cpp` 的规矩逐条敲一遍设备的四个端点，输出一张对错表。
mirror 假板子（mock_device.py）时用它是回归；刷到真板子之后用它做验收：

    python device_check.py --host 127.0.0.1 --port 8808              # 只查不需要令牌的
    python device_check.py --host 192.168.1.42 --token ad_dev_xxx…   # 令牌可查的项也查

--token 从哪里来：电脑上的 `%APPDATA%\\AgentDeck\\devices.json`，或者配对成功的
那一刻日志里会打印前 12 位。查 `/api/state` 必须带它。

为什么不 pytest：这个项目刻意零依赖（除了 cryptography 这种按需导入的），
一个脚本就能在装机现场跑，不用先装测试框架。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

TIMEOUT = 5.0


def _req(host: str, port: int, path: str, method: str = "GET",
         body: bytes | None = None, token: str = "") -> tuple[int, dict]:
    url = f"http://{host}:{port}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-AgentDeck-Token"] = token
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        raw = e.read()
        code = e.code
    except Exception as e:
        return 0, {"_err": f"{type(e).__name__}: {e}"}
    try:
        return code, json.loads(raw.decode("utf-8", "replace") or "{}")
    except Exception:
        return code, {"_raw": raw[:120].decode("utf-8", "replace")}


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[bool, str, str]] = []

    def check(self, ok: bool, name: str, detail: str = "") -> bool:
        self.rows.append((ok, name, detail))
        print(f"  [{'ok' if ok else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""), flush=True)
        return ok

    def done(self) -> int:
        bad = sum(1 for ok, _, _ in self.rows if not ok)
        print(f"\n  {len(self.rows) - bad}/{len(self.rows)} 通过" + (f"，{bad} 项失败" if bad else ""))
        return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="按固件契约体检一台 AgentDeck 设备")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8808)
    ap.add_argument("--token", default="", help="已配对设备的令牌；不给就跳过需要鉴权的项")
    args = ap.parse_args()
    host, port, token = args.host, args.port, args.token
    rep = Report()

    print(f"\n  体检 {host}:{port}\n")

    # ---- /api/hello ----
    code, hello = _req(host, port, "/api/hello")
    if not rep.check(code == 200, "GET /api/hello -> 200", f"http {code}"):
        if code == 0:
            rep.check(False, "设备连不上", hello.get("_err", ""))
            return rep.done()
    need = ["name", "fw", "model", "paired", "batt", "chg", "ip", "ap"]
    missing = [k for k in need if k not in hello]
    rep.check(not missing, "hello 字段齐全", "缺 " + ",".join(missing) if missing else "")
    name = str(hello.get("name") or "")
    rep.check(name.startswith("AgentDeck-"), "名字是 AgentDeck-<id>", name)
    rep.check(isinstance(hello.get("paired"), bool), "paired 是布尔", repr(hello.get("paired")))
    rep.check(int(hello.get("batt") or 0) in range(0, 102), "batt 在 0..101", str(hello.get("batt")))

    paired = bool(hello.get("paired"))
    print(f"\n  设备自述：paired={paired} fw={hello.get('fw')} model={hello.get('model')} ip={hello.get('ip')}\n")

    # ---- 不存在的端点 ----
    code, body = _req(host, port, "/api/nope")
    rep.check(code == 404, "未知端点 -> 404", f"http {code}")

    # ---- 鉴权：坏令牌必须 401 ----
    code, body = _req(host, port, "/api/state", "POST", b'{"t":"st"}', token="ad_bogus_xxxxxxxx")
    rep.check(code in (401, 403), "坏令牌 -> 401", f"http {code}")

    # ---- 帧的规矩：空帧 / 非 st 帧必须 400 ----
    if token:
        # 固件 h_state 里写的是 body.length() < 8 -> bad_frame。给 5 字节才真的短。
        code, body = _req(host, port, "/api/state", "POST", b'{"t":', token=token)
        rep.check(code == 400 and body.get("err") == "bad_frame",
                  "短帧(5B) -> 400 bad_frame", f"http {code} {body.get('err')}")

        # dt（详情帧）故意不测：它会把真机的详情页打开，只能靠手指关掉，
        # 体检脚本不该给用户留下一屏需要手动收拾的界面。
        # 未知帧类型必须 200：固件 h_state 只判长度，t 不认识就一路走到 proto_feed
        # 被静默忽略。这条以前按 400 写，只在 mock 上成立（mock 曾经比固件严）。
        unknown = json.dumps({"t": "xx", "q": 1, "s": []}).encode()
        code, body = _req(host, port, "/api/state", "POST", unknown, token=token)
        rep.check(code == 200 and body.get("ok") is True,
                  "未知帧类型 -> 200 忽略", f"http {code} {body.get('err')}")

        frame = {
            "t": "st", "q": 2,
            "s": [{"l": "体检", "s": "work", "a": "CHECK", "d": "device_check.py", "e": 1, "n": 1, "m": "", "x": "", "ag": "cu"}],
            "qu": [{"n": "CURSOR", "p": 50, "v": "$1.00 used", "s": "resets in 4d"}],
        }
        code, body = _req(host, port, "/api/state", "POST",
                          json.dumps(frame).encode(), token=token)
        rep.check(code == 200 and body.get("ok") is True, "合法帧 -> 200 ok", f"http {code}")
        print("    （屏幕上此时应出现一行：体检 / WORK / CHECK / device_check.py）", flush=True)

        same = _req(host, port, "/api/state", "POST", json.dumps(frame).encode(), token=token)
        rep.check(same[0] == 200, "同帧重发仍 200（固件不去重 seq，只重画）", f"http {same[0]}")
    else:
        print("  [skip] 需要令牌的项：短帧 / 非 st 帧 / 合法帧 / 同帧重发", flush=True)

    return rep.done()


if __name__ == "__main__":
    raise SystemExit(main())
