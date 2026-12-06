"""局域网设备层：令牌存储、状态推送。

配对方向（2026-12-06 修正）
--------------------------
与 esp32-pager 一致：**电脑出码、设备输码**。设备是申请方，电脑是授权方。

这里只负责配对之后的半段：电脑拿着设备地址和令牌，把状态帧 POST 过去。
配对本身在 pairhost.py（出码 / 校验 / UDP 发现应答）。

为什么设备仍要跑 HTTP 服务：数据方向没有反过来。设备是显示端，
让它每秒轮询电脑不如让电脑推——电脑知道设备地址，且一帧只要 1ms。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

TOKEN_PREFIX = "ad_"
PROBE_TIMEOUT = 3.0
PUSH_TIMEOUT = 2.0
PUSH_INTERVAL = 1.0
BACKOFF_MAX = 15.0

# 设 AGENTDECK_LINK_DEBUG=1 可以在日志里看到每次推送的 HTTP 码与令牌前缀。
# 排查"屏幕停住不动"时这是第一手证据：401（令牌不对）、超时、还是根本没在推。
LINK_DEBUG = bool(os.environ.get("AGENTDECK_LINK_DEBUG"))


class PairError(RuntimeError):
    """可以展示给用户的配对错误。"""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _opener() -> urllib.request.OpenerDirector:
    """发往设备的请求必须直连，不能走系统代理。

    Windows 上只要 `HTTP_PROXY` 在（Clash / v2ray 之类很常见），urllib 会把
    发往 192.168.x.x 的请求也塞给代理：代理碰不到局域网里的设备，回一个
    502，于是设备永远收不到帧，屏上就一直是 "waiting for the bridge"。
    配对是设备主动连过来，所以看起来"配对成功但推不进去"，很难查。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post(url: str, payload: dict, token: str = "", timeout: float = 6.0) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-AgentDeck-Token", token)
    try:
        with _opener().open(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except Exception:
            body = {}
        return e.code, body
    except Exception as e:
        raise PairError("unreachable", f"连不上设备（{e.__class__.__name__}）", 503)


def _get(url: str, timeout: float = 3.0, token: str = "") -> tuple[int, dict]:
    req = urllib.request.Request(url, method="GET")
    if token:
        req.add_header("X-AgentDeck-Token", token)
    try:
        with _opener().open(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except Exception:
            body = {}
        return e.code, body
    except Exception as e:
        raise PairError("unreachable", f"连不上设备（{e.__class__.__name__}）", 503)


@dataclass
class DeviceRecord:
    id: str
    name: str
    host: str
    port: int
    token: str
    paired_at: float
    fw: str = ""
    last_seen: float = 0.0
    online: bool = False
    last_error: str = ""
    # 最近一次成功推送的序号，用于判断设备是否落后
    seq: int = 0

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "host": self.host,
            "port": self.port,
            "fw": self.fw,
            "pairedAt": self.paired_at,
            "lastSeen": self.last_seen,
            "online": self.online,
            "lastError": self.last_error,
            "seq": self.seq,
            # 令牌指纹（sha256 前 12 位）：出"令牌失效"时拿它和设备侧对照，
            # 一眼看出是桥上换了令牌，还是设备存的不是这个令牌。
            "tokenHash": hashlib.sha256(self.token.encode()).hexdigest()[:12],
        }


def _legacy_root() -> Optional[Path]:
    """改名前的数据目录（Cursor Buddy）。只在迁移时读它。"""
    base = os.environ.get("APPDATA")
    return (Path(base) / "CursorBuddy") if base else (Path.home() / ".cursor-buddy")


def default_store_path() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) / "AgentDeck" if base else Path.home() / ".agentdeck"
    return root / "devices.json"


def migrate_legacy_dir() -> None:
    """把改名前的 devices.json 搬到新目录（一次性，幂等）。

    2026-12-06 Cursor Buddy → AgentDeck：目录名一换，老配对记录就等于"凭空消失"，
    用户看到的是"设备全没了，还得重新配对"。所以宁可搬一次文件。
    只看 devices.json —— 日志不值得搬，旧目录留着也无害。
    任何异常都吞掉：迁移失败不能拖累桥接启动。
    """
    try:
        old = _legacy_root()
        if old is None:
            return
        old_file = old / "devices.json"
        new_file = default_store_path()
        if not old_file.is_file() or new_file.exists():
            return
        new_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_file), str(new_file))
    except Exception:
        pass


class TokenStore:
    """已配对设备列表。令牌是明文（PC 必须用它来认证），只存应用私有目录。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        if path is None:
            migrate_legacy_dir()   # 必须在 load() 之前：否则读不到搬过来的老配对记录
        self.path = Path(path) if path else default_store_path()
        self._lock = threading.RLock()
        self._items: dict[str, DeviceRecord] = {}
        self.load()

    def load(self) -> None:
        with self._lock:
            self._items.clear()
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            for d in raw.get("devices", []):
                try:
                    self._items[d["id"]] = DeviceRecord(
                        id=d["id"], name=d.get("name", "AgentDeck"),
                        host=d.get("host", ""), port=int(d.get("port", 80)),
                        token=d.get("token", ""), paired_at=float(d.get("pairedAt", 0)),
                        fw=d.get("fw", ""), last_seen=float(d.get("lastSeen", 0)),
                    )
                except (KeyError, TypeError, ValueError):
                    continue

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            doc = {"version": 1,
                   "devices": [{**r.public(), "token": r.token} for r in self._items.values()]}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def all(self) -> list[DeviceRecord]:
        with self._lock:
            return list(self._items.values())

    def get(self, device_id: str) -> Optional[DeviceRecord]:
        with self._lock:
            return self._items.get(device_id)

    def add(self, rec: DeviceRecord) -> None:
        with self._lock:
            self._items[rec.id] = rec
            self.save()

    def remove(self, device_id: str) -> bool:
        with self._lock:
            had = self._items.pop(device_id, None) is not None
            if had:
                self.save()
            return had

    def update(self, rec: DeviceRecord) -> None:
        """只回写"运行状态"，绝不覆盖身份字段。

        推送线程手里攥着的是某一刻的记录；如果它 401 了就把整个对象写回去，
        就会把刚配对成功的新令牌换成旧令牌 —— 之后每一帧都 401，屏幕永久停住，
        而且看起来一切正常（日志安静、进程还在）。所以这里按字段合并：
        token / host / port / paired_at 只能由配对流程改。
        """
        with self._lock:
            cur = self._items.get(rec.id)
            if cur is None:
                # 记录已经被删了（用户解除配对）：不要把它的状态写回来复活
                return
            cur.online = rec.online
            cur.last_error = rec.last_error
            cur.last_seen = rec.last_seen
            cur.seq = rec.seq

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


# --------------------------------------------------------------------------
# 配对
# --------------------------------------------------------------------------
def probe(host: str, port: int = 80) -> dict:
    """确认对面是一块 AgentDeck 设备，返回它的自述信息。"""
    st, body = _get(f"http://{host}:{port}/api/hello", timeout=PROBE_TIMEOUT)
    if st != 200 or "name" not in body:
        raise PairError("not_a_device", "这个地址不是 AgentDeck 设备", 404)
    return body


def revoke(host: str, port: int, token: str = "") -> bool:
    """让设备作废令牌并退回配对页。

    设备已经 401（令牌本来就不认了）也算解除成功——目的达到了。
    """
    st, body = _post(f"http://{host}:{port}/api/revoke", {}, token=token,
                     timeout=PROBE_TIMEOUT)
    if st == 200 and body.get("ok"):
        return True
    if st == 401:
        return True
    err = body.get("err") or "revoke_failed"
    raise PairError(err, body.get("msg") or "设备没有响应解除请求", st if st >= 400 else 400)


class DeviceLink:
    """后台线程：每秒把状态帧推给每一台已配对设备。

    断线不删记录、不清令牌——设备可能只是拔了电。连续失败就退避到 15 秒。
    """

    def __init__(self, store: TokenStore, wire_fn, detail_fn=None) -> None:
        self.store = store
        self.wire_fn = wire_fn
        self.detail_fn = detail_fn          # sid -> 一帧 dt（设备点开详情时用）
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="device-link", daemon=True)
        self._backoff: dict[str, float] = {}
        self._next_try: dict[str, float] = {}
        self.last_push_at = 0.0
        self.push_ok = 0
        self.push_fail = 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        warn_at = 0.0
        while not self._stop.wait(PUSH_INTERVAL):
            # 整个循环体兜一层：任何一条脏数据都不许把这个线程带走。
            # 线程一死，屏幕就永久停在最后一帧，而且没有任何报错——最难查的那种故障。
            try:
                recs = self.store.all()
                if not recs:
                    continue
                try:
                    frame = self.wire_fn()
                except Exception as e:
                    now = time.time()
                    if now - warn_at > 60:          # 限流：出问题要看得见，但不能刷爆日志
                        warn_at = now
                        print(f"[link] 组帧失败：{type(e).__name__}: {e}", flush=True)
                    continue
                now = time.time()
                for rec in recs:
                    if self._next_try.get(rec.id, 0) > now:
                        continue
                    self._push(rec, frame)
            except Exception as e:
                print(f"[link] 推送循环异常：{type(e).__name__}: {e}", flush=True)
                time.sleep(1.0)

    def _push(self, rec: DeviceRecord, frame: dict) -> None:
        try:
            st, body = _post(f"http://{rec.host}:{rec.port}/api/state", frame,
                             token=rec.token, timeout=PUSH_TIMEOUT)
            if LINK_DEBUG:
                print(f"[link] {rec.id} -> {st} token={rec.token[:14]}…", flush=True)
            if st == 401:
                rec.online = False
                rec.last_error = "令牌失效"
                self._mark(rec)
                self._grow(rec.id)
                return
            if st != 200:
                raise RuntimeError(f"HTTP {st}")

            # 设备是纯 server，它想说"我要看详情"只能借这条回执。
            # 回执里的 want 是一次性的：读到就回一帧 dt，读不到就算了。
            want = body.get("want") if isinstance(body, dict) else None
            if isinstance(want, dict) and want.get("k") == "d" and want.get("sid"):
                self._send_detail(rec, str(want["sid"]))

            rec.online = True
            rec.last_error = ""
            rec.last_seen = time.time()
            rec.seq = int(frame.get("q") or 0)
            self._mark(rec)
            self._backoff.pop(rec.id, None)
            self._next_try.pop(rec.id, None)
            self.last_push_at = rec.last_seen
            self.push_ok += 1
        except Exception as e:
            rec.online = False
            rec.last_error = str(e)[:60]
            self._mark(rec)
            self._grow(rec.id)
            self.push_fail += 1

    def _send_detail(self, rec: DeviceRecord, sid: str) -> None:
        """补一帧 dt。失败就当没发生：用户再点一次列表还会再说一遍。"""
        if not self.detail_fn:
            return
        try:
            fr = self.detail_fn(sid)
            if not fr:
                return
            _post(f"http://{rec.host}:{rec.port}/api/state", fr,
                  token=rec.token, timeout=PUSH_TIMEOUT)
        except Exception:
            pass

    def _mark(self, rec: DeviceRecord) -> None:
        """记一笔状态。写盘失败不能连累推送线程。"""
        try:
            self.store.update(rec)
        except Exception:
            pass

    def _grow(self, device_id: str) -> None:
        cur = self._backoff.get(device_id, 1.0)
        nxt = min(cur * 2.0, BACKOFF_MAX)
        self._backoff[device_id] = nxt
        self._next_try[device_id] = time.time() + nxt

    def reset_backoff(self, device_id: str) -> None:
        self._backoff.pop(device_id, None)
        self._next_try.pop(device_id, None)
