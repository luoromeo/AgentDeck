#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PC 侧配对服务（授权方）
======================

方向和 esp32-pager 一致：**PC 出码，设备输码**。

    设备（申请方）                       PC（授权方）
    ─────────────                       ────────────
    UDP 广播 "AD_FIND_V1"  ────────────▶ 8790 应答 {name, ip, port}
    选一台 PC，触摸屏输 6 位码
    POST /pair/claim {code, device} ───▶ 校验 → 生成令牌 → 记住设备地址
                                        ◀── {ok, token, host, port}
    存令牌（只存 SHA-256），之后 PC 按这个地址推状态

为什么授权方是 PC：令牌最终是给 PC 用来"往设备推数据"的凭据，
谁签发谁负责。屏幕只做输入，不需要维护一张 5 分钟轮换的码表。

设备不需要知道 PC 的地址——PC 在 claim 时从 socket 来源拿到设备 IP，
后续推送由 PC 发起。设备只负责收帧，两边职责不重叠。
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid

from device import DeviceRecord, TokenStore

PAIR_CODE_TTL = 300.0      # 5 分钟轮换，与固件一致
PAIR_MAX_FAIL = 5
PAIR_LOCK_SEC = 60.0
DISCOVERY_PORT = 8790
MAGIC = b"AD_FIND_V1"


def lan_ip() -> str:
    """本机在局域网里的地址。UDP connect 只让内核选出口网卡，不实际发包。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 53))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class PairCodes:
    """6 位码 + 5 分钟轮换 + 错误锁定。状态只在 PC 内存里，重启即换新码。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._code = ""
        self._at = 0.0
        self._fails = 0
        self._lock_until = 0.0
        self.rotate()

    def rotate(self) -> str:
        with self._lock:
            self._code = "%06d" % (uuid.uuid4().int % 1_000_000)
            self._at = time.time()
            self._fails = 0
            return self._code

    def current(self) -> dict:
        with self._lock:
            left = max(0.0, PAIR_CODE_TTL - (time.time() - self._at))
            if left <= 0:
                self._code = "%06d" % (uuid.uuid4().int % 1_000_000)
                self._at = time.time()
                left = PAIR_CODE_TTL
            return {
                "code": self._code,
                "left": int(left),
                "locked": self._lock_until > time.time(),
            }

    def check(self, code: str) -> tuple[bool, str, str]:
        """返回 (ok, err, msg)。成功不消耗码——同一块屏重试不该失败。"""
        code = (code or "").strip()
        with self._lock:
            if self._lock_until > time.time():
                return False, "locked", "错误次数太多，等 %d 秒" % int(self._lock_until - time.time())

            left = PAIR_CODE_TTL - (time.time() - self._at)
            if left <= 0:
                self._code = "%06d" % (uuid.uuid4().int % 1_000_000)
                self._at = time.time()
                return False, "expired", "配对码已过期，看电脑上新的 6 位码"

            if code != self._code:
                self._fails += 1
                if self._fails >= PAIR_MAX_FAIL:
                    self._lock_until = time.time() + PAIR_LOCK_SEC
                    self._fails = 0
                    self._code = "%06d" % (uuid.uuid4().int % 1_000_000)
                    self._at = time.time()
                    return False, "locked", "错误次数太多，等一分钟再试"
                return False, "invalid_code", "配对码不对，看电脑上显示的那 6 位"

            return True, "", ""


class PairHost:
    def __init__(self, store: TokenStore, http_port: int) -> None:
        self.store = store
        self.http_port = http_port
        self.codes = PairCodes()
        self.name = socket.gethostname().split(".")[0].upper()
        self._udp: socket.socket | None = None
        self._stop = False
        self.claims = 0

    # ---- 授权：设备拿着码来换令牌 ----
    def claim(self, code: str, device: dict, remote_ip: str) -> dict:
        ok, err, msg = self.codes.check(code)
        if not ok:
            return {"ok": False, "err": err, "msg": msg}

        dev_id = str(device.get("id") or "").strip()
        if not dev_id or len(dev_id) < 4:
            return {"ok": False, "err": "bad_device", "msg": "设备没有自报 ID"}

        host = remote_ip or lan_ip()
        try:
            port = int(device.get("port") or 80)
        except (TypeError, ValueError):
            port = 80

        token = "ad_%s.%s" % (dev_id, uuid.uuid4().hex)
        rec = DeviceRecord(
            id=dev_id,
            name=str(device.get("name") or ("AgentDeck-" + dev_id))[:32],
            host=host,
            port=port,
            token=token,
            paired_at=time.time(),
            fw=str(device.get("fw") or ""),
        )

        old = self.store.get(dev_id)
        if old:
            self.store.remove(dev_id)
        self.store.add(rec)

        self.codes.rotate()      # 一次配对成功就换码，避免被复用
        self.claims += 1

        return {
            "ok": True,
            "token": token,
            "host": lan_ip(),
            "port": self.http_port,
            "pc": self.name,
        }

    # ---- 发现：设备广播，PC 应答 ----
    def start_discovery(self, port: int = DISCOVERY_PORT) -> None:
        def run() -> None:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
            except OSError as e:
                print(f"[discovery] 绑定 {port} 失败：{e}")
                return

            self._udp = s
            s.settimeout(1.0)
            me = lan_ip()
            while not self._stop:
                try:
                    data, addr = s.recvfrom(256)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data.startswith(MAGIC):
                    continue
                body = json.dumps({
                    "v": 1,
                    "name": self.name,
                    "ip": me,
                    "port": self.http_port,
                    "paired": len(self.store) > 0,
                }).encode()
                try:
                    s.sendto(body, addr)
                except OSError:
                    pass

        threading.Thread(target=run, name="discovery", daemon=True).start()

    def stop(self) -> None:
        self._stop = True
        if self._udp:
            try:
                self._udp.close()
            except OSError:
                pass

    def state(self) -> dict:
        c = self.codes.current()
        return {
            "name": self.name,
            "ip": lan_ip(),
            "port": self.http_port,
            "code": c["code"],
            "left": c["left"],
            "locked": c["locked"],
            "claims": self.claims,
            "devices": [r.public() for r in self.store.all()],
        }
