#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AgentDeck 桌面应用
=====================

原生窗口（tkinter）+ 后台桥接服务 + 托盘图标。

为什么不用内嵌浏览器窗口：pywebview 6.2.1 + WebView2 在这台机器上渲染不出任何内容
（连纯本地 HTML 都白屏，Chromium 报 "Failed to unregister class Chrome_WidgetWin_0"）。
而这个窗口的唯一职责就是把地址告诉用户 —— 它必须 100% 可靠，所以用原生控件画。

高 DPI：启动即声明 per-monitor DPI 感知，并按实际 DPI 同时放大窗口与字体，
否则 150% 缩放的屏上会被系统位图拉伸，字发虚、窗口尺寸对不上。

窗口职责（B2 壳）：
  左：虚拟屏预览（Edge --app 嵌进左区；裁掉自绘标题栏，可滑动）
  右：连接 / 自选 / 页面 三 Tab —— 管理在应用，设备只展示

用法：
    python app.py                # 开发
    Deck.exe                   # 打包后
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

import pages
import stock_quotes
import water

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

APP_NAME = "Deck"  # 对外产品名；仓库/APPDATA 目录仍叫 AgentDeck


def _asset_path(*parts: str) -> Path:
    """开发态用 bridge/；打包后先 exe 旁，再 _MEIPASS（和 virtual_screen 同一套顺序）。"""
    rel = Path(*parts)
    cands: list[Path] = []
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / rel)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cands.append(Path(meipass) / rel)
    cands.append(HERE / rel)
    for p in cands:
        if p.is_file():
            return p
    return cands[0]
PORT = 8788
BASE = f"http://127.0.0.1:{PORT}"
VERSION = "0.3.1"      # 与固件 BUDDY_FW_VERSION 同步

# 左虚拟屏区 + 右管理 Tab；逻辑坐标，再乘 DPI scale
W_BASE = 1080
H_BASE = 640

# 页面 Tab：与 pages.APP_PAGES / 固件 UI_V_* 对齐（SETTINGS 钉尾不可关）
PAGE_LABELS = {
    "water": "喝水",
    "stocks": "股票",
    "quota": "额度",
    "tasks": "任务",
    "devices": "设备",
}

LOG_PATH = Path(os.environ.get("APPDATA", str(Path.home()))) / "AgentDeck" / "app.log"


def enable_dpi_awareness() -> None:
    """必须在 Tk() 之前调用；已经声明过会失败，忽略即可。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def set_app_user_model_id() -> None:
    """否则任务栏会跟 python.exe 绑在一起，一直显示软盘/蟒蛇默认图标。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Deck.Desktop")
    except Exception:
        pass


# Win32 LoadImage 句柄要挂住，否则被回收后任务栏又变回默认图标
_HICON_KEEP: list[int] = []


def _open_log():
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        f = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
    except OSError:
        return open(os.devnull, "w")
    f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    return f


LOG = _open_log()
if sys.stdout is None or getattr(sys, "frozen", False):
    sys.stdout = LOG
if sys.stderr is None or getattr(sys, "frozen", False):
    sys.stderr = LOG


# ---------------------------------------------------------------------------
# 服务侧
# ---------------------------------------------------------------------------
def http_json(path: str, timeout: float = 1.2) -> Optional[dict]:
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def http_post(path: str, payload: Optional[dict] = None, timeout: float = 1.5) -> Optional[dict]:
    # 400 也要读 body：自选加失败时 bridge 用 msg 说明原因，吞掉就只剩「桥接未响应」
    try:
        data = json.dumps(payload or {}).encode()
        req = urllib.request.Request(BASE + path, data=data,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return None
    except Exception:
        return None


def bridge_alive(timeout: float = 0.8) -> bool:
    try:
        with urllib.request.urlopen(BASE + "/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def run_bridge() -> None:
    try:
        import agentdeck_bridge
        sys.argv = ["agentdeck_bridge.py"]
        agentdeck_bridge.main()
    except Exception:
        import traceback
        traceback.print_exc()


def lan_ip() -> str:
    """走 UDP connect 让内核挑真实出口网卡，不发包。和 /local 里同一套逻辑。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 53))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _edge_exe() -> Optional[str]:
    for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(exe):
            return exe
    return None


def open_edge_app(url: str, size: str = "520,560",
                  user_data_dir: Optional[str] = None) -> Optional[subprocess.Popen]:
    """Edge --app。预览用独立 user-data-dir，避免跟日常浏览器抢配置档。"""
    exe = _edge_exe()
    if not exe:
        return None
    args = [exe, f"--app={url}", f"--window-size={size}", "--disable-features=TranslateUI"]
    if user_data_dir:
        args.append(f"--user-data-dir={user_data_dir}")
    try:
        return subprocess.Popen(args, close_fds=True)
    except OSError:
        return None


# 左区预览：真 Edge 才能滑动；用 SetParent + SetWindowRgn 裁掉 --app 自绘标题栏。
_user32 = ctypes.windll.user32 if sys.platform == "win32" else None
_gdi32 = ctypes.windll.gdi32 if sys.platform == "win32" else None
if _user32 is not None:
    _WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    _user32.EnumWindows.argtypes = [_WNDENUMPROC, ctypes.c_void_p]
    _user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    _user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
    _user32.SetParent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.SetParent.restype = ctypes.c_void_p
    _user32.MoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_bool]
    _user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _user32.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    _user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.IsWindow.argtypes = [ctypes.c_void_p]
    _user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t]
    _user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
    try:
        _user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
        _user32.GetDpiForWindow.restype = ctypes.c_uint
    except Exception:
        pass
    if _gdi32 is not None:
        _gdi32.CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        _gdi32.CreateRectRgn.restype = ctypes.c_void_p


def _close_stray_vs_windows() -> None:
    """清掉残留 Edge --app（标题正好 Deck；主窗带端口号不误伤）。"""
    if _user32 is None:
        return
    victims: list[int] = []

    def _enum(hwnd, _lparam):
        title = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, title, 256)
        if (title.value or "") in ("Deck", "AgentDeck"):  # 旧预览标题兼容清理
            victims.append(int(hwnd))
        return True

    _user32.EnumWindows(_WNDENUMPROC(_enum), 0)
    for hwnd in victims:
        try:
            _user32.PostMessageW(hwnd, 0x0010, 0, 0)
        except Exception:
            pass
    if victims:
        time.sleep(0.35)


def _find_toplevel_hwnd(pid: int, timeout_s: float = 10.0,
                        prefer_title: str = "Deck") -> Optional[int]:
    if _user32 is None or pid <= 0:
        return None
    deadline = time.time() + timeout_s

    def _scan() -> int:
        best = 0
        best_area = 0
        preferred = 0
        preferred_area = 0

        def _enum(hwnd, _lparam):
            nonlocal best, best_area, preferred, preferred_area
            if not _user32.IsWindowVisible(hwnd):
                return True
            out = ctypes.c_ulong()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(out))
            if int(out.value) != pid:
                return True
            rect = wintypes.RECT()
            if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
            if area < 160 * 160:
                return True
            title = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, title, 256)
            if prefer_title and prefer_title in (title.value or ""):
                if area > preferred_area:
                    preferred_area = area
                    preferred = int(hwnd)
            if area > best_area:
                best_area = area
                best = int(hwnd)
            return True

        _user32.EnumWindows(_WNDENUMPROC(_enum), 0)
        return preferred or best

    while time.time() < deadline:
        hwnd = _scan()
        if hwnd:
            return hwnd
        time.sleep(0.15)
    return None


def _edge_title_px(hwnd: int) -> int:
    """--app 自绘标题大约 32 CSS px；按窗 DPI 换成物理像素。"""
    dpi = 96
    try:
        if _user32 is not None:
            dpi = int(_user32.GetDpiForWindow(hwnd)) or 96
    except Exception:
        pass
    return max(28, int(round(32 * dpi / 96.0)))


def _embed_vs_hwnd(hwnd: int, parent: int, x: int, y: int, side: int) -> int:
    """嵌进 parent，裁掉顶部自绘标题；返回 title_h 供后续 MoveWindow。"""
    if _user32 is None or _gdi32 is None or not hwnd or not parent:
        return 0
    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    WS_CHILD = 0x40000000
    WS_VISIBLE = 0x10000000
    WS_POPUP = 0x80000000
    WS_CAPTION = 0x00C00000
    WS_THICKFRAME = 0x00040000
    WS_BORDER = 0x00800000
    WS_SYSMENU = 0x00080000
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    SWP_FRAMECHANGED = 0x0020
    SWP_NOZORDER = 0x0004
    SWP_SHOWWINDOW = 0x0040

    title_h = _edge_title_px(hwnd)
    _user32.SetParent(hwnd, parent)
    style = _user32.GetWindowLongW(hwnd, GWL_STYLE)
    style = (style & ~WS_POPUP & ~WS_CAPTION & ~WS_THICKFRAME & ~WS_BORDER & ~WS_SYSMENU)
    style |= WS_CHILD | WS_VISIBLE
    _user32.SetWindowLongW(hwnd, GWL_STYLE, style)
    ex = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
    _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
    # 窗体比可见区高出 title_h，再 Rgn 掉顶栏——内容与左区正方形对齐且可点可滑
    _user32.SetWindowPos(
        hwnd, 0, x, y - title_h, side, side + title_h,
        SWP_FRAMECHANGED | SWP_NOZORDER | SWP_SHOWWINDOW)
    rgn = _gdi32.CreateRectRgn(0, title_h, side, side + title_h)
    if rgn:
        _user32.SetWindowRgn(hwnd, rgn, True)
    _user32.ShowWindow(hwnd, 5)  # SW_SHOW
    return title_h


def _move_vs_hwnd(hwnd: int, x: int, y: int, side: int, title_h: int) -> None:
    if _user32 is None or _gdi32 is None or not hwnd:
        return
    _user32.MoveWindow(hwnd, x, y - title_h, side, side + title_h, True)
    rgn = _gdi32.CreateRectRgn(0, title_h, side, side + title_h)
    if rgn:
        _user32.SetWindowRgn(hwnd, rgn, True)

# ---------------------------------------------------------------------------
# 配色 / 字体
# ---------------------------------------------------------------------------
BG = "#0a0a0c"
CARD = "#141419"
CARD2 = "#1b1b22"
LINE = "#26262e"
TEXT = "#ececf1"
MUTED = "#8b8b96"
DIM = "#5b5b66"
GREEN = "#22c55e"
AMBER = "#f59e0b"
RED = "#ef4444"
BLUE = "#2563eb"
BLUE_HI = "#3b82f6"

F_UI = "Microsoft YaHei UI"


def pick_mono(root) -> str:
    try:
        import tkinter.font as tkfont
        fams = set(tkfont.families(root))
    except Exception:
        fams = set()
    for f in ("Cascadia Mono", "Consolas", "Courier New"):
        if f in fams:
            return f
    return "TkFixedFont"


class AgentDeckApp:
    def __init__(self) -> None:
        import tkinter as tk

        enable_dpi_awareness()

        self.tk = tk
        self.tray = None
        self.quitting = False
        self.lan_url = f"http://{lan_ip()}:{PORT}/"
        self.local_url = f"http://127.0.0.1:{PORT}/"
        self._rot_busy = False
        self._hid_hint = False      # 首次最小化时提示一次"退出在托盘右键"
        self._vs_busy = False
        self._vs_proc: Optional[subprocess.Popen] = None
        self._vs_hwnd: int = 0
        self._vs_title_h: int = 0
        self._dev_sig: Optional[tuple] = None  # 设备列表签名；不变就不重绘，避免每秒闪
        self._stock_search_after = None
        self._stock_hits: list[dict[str, str]] = []
        self._stock_watch: list[str] = []
        self._page_vars: dict[str, Any] = {}
        self._page_home = None       # StringVar
        self._page_rows: dict[str, Any] = {}
        self._tab = "connect"

        root = self.root = tk.Tk()
        dpi = root.winfo_fpixels("1i") or 96.0
        self.scale = max(1.0, dpi / 96.0)
        root.tk.call("tk", "scaling", dpi / 72.0)

        root.title(f"{APP_NAME} · 127.0.0.1:{PORT}")
        root.configure(bg=BG)
        root.geometry(f"{self.px(W_BASE)}x{self.px(H_BASE)}")
        root.minsize(self.px(920), self.px(560))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        # 最小化按钮也藏托盘，别在任务栏留一个软盘图标
        root.bind("<Unmap>", self.on_unmap)
        self._icon_photos = _apply_window_icon(root)

        self.mono = pick_mono(root)
        self._build()
        root.update_idletasks()
        print(f"[ui] dpi={dpi:.0f} scale={self.scale:.2f} want={self.px(W_BASE)}x{self.px(H_BASE)} "
              f"now={root.winfo_width()}x{root.winfo_height()} "
              f"req={root.winfo_reqwidth()}x{root.winfo_reqheight()} "
              f"screen={root.winfo_screenwidth()}x{root.winfo_screenheight()}", flush=True)
        self._center()
        root.update_idletasks()
        print(f"[ui] after center: {root.winfo_width()}x{root.winfo_height()} "
              f"geom={root.geometry()}", flush=True)
        try:
            self._fit_lan()
        except Exception as exc:
            print(f"[ui] fit_lan failed: {type(exc).__name__}: {exc}", flush=True)
        self.refresh()

    # ------------------------------------------------------------------ 尺寸
    def px(self, n: float) -> int:
        return int(round(n * self.scale))

    def _center(self) -> None:
        r = self.root
        w, h = self.px(W_BASE), self.px(H_BASE)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        # 尺寸和位置一次给全：只给 "+x+y" 时 Tk 有时会沿用尚未生效的 1x1 requested size
        r.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - self.px(20))}")

    def _fit_lan(self, _event=None) -> None:
        """按卡片实际宽度缩字号；以前用 max(..., 560) 会在窄右栏误判太宽，端口被裁掉。"""
        import tkinter.font as tkfont
        text = self.lb_lan.cget("text") or ""
        try:
            # 用卡片宽，别用 label 自己的（未布局完时常是 1）
            maxw = int(self.lan_box.winfo_width()) - self.px(28)
        except Exception:
            maxw = 0
        if maxw < self.px(80):
            try:
                maxw = int(self.lb_lan.winfo_width()) - self.px(8)
            except Exception:
                maxw = self.px(200)
        size = 14
        f = tkfont.Font(family=self.mono, size=size, weight="bold")
        while size > 9 and f.measure(text) > maxw:
            size -= 1
            f.configure(size=size)
        self.lb_lan.config(font=(self.mono, size, "bold"))

    # ------------------------------------------------------------------ 布局
    def _build(self) -> None:
        tk = self.tk
        root = self.root
        mono = self.mono
        p = self.px

        wrap = tk.Frame(root, bg=BG)
        wrap.pack(fill="both", expand=True, padx=p(16), pady=p(12))

        # 顶栏品牌 /「虚拟屏」标签都去掉：窗口标题栏已有名字，左区标签占高还抢视线
        body = tk.Frame(wrap, bg=BG)
        body.pack(fill="both", expand=True)

        # ---- 左：虚拟屏。宽度跟正方形对齐，避免屏右侧空一截顶着管理区
        left = tk.Frame(body, bg=BG, width=p(360))
        left.pack(side="left", fill="y", expand=False)
        left.pack_propagate(False)
        self.vs_left = left
        self.vs_host = tk.Frame(left, bg=BG)
        self.vs_host.pack(fill="both", expand=True)
        self.vs_host.bind("<Configure>", self._on_vs_host_resize)
        # 占位：Edge 嵌好后藏起；失败可点重试
        self.vs_canvas = tk.Canvas(self.vs_host, bg=CARD, highlightthickness=1,
                                   highlightbackground=LINE, cursor="hand2")
        self.vs_canvas.bind("<Button-1>", lambda e: self.reload_virtual_screen())
        self.vs_hint = self.vs_canvas.create_text(
            0, 0, text="预览加载中…", fill=MUTED, font=(F_UI, 12), justify="center")
        self._vs_side = 0
        self.root.after(50, self._layout_vs_square)
        self.root.after(600, self.reload_virtual_screen)

        # ---- 右：三 Tab
        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(p(8), 0))

        tabbar = tk.Frame(right, bg=BG)
        tabbar.pack(fill="x")
        self._tab_btns: dict[str, Any] = {}
        for key, label in (("connect", "连接"), ("stocks", "自选"), ("pages", "页面")):
            b = tk.Button(
                tabbar, text=label, relief="flat", bd=0, cursor="hand2",
                font=(F_UI, 11, "bold"), padx=p(16), pady=p(6),
                command=lambda k=key: self._select_tab(k))
            b.pack(side="left", padx=(0, p(6)))
            self._tab_btns[key] = b

        self.tab_host = tk.Frame(right, bg=BG)
        self.tab_host.pack(fill="both", expand=True, pady=(p(8), 0))
        self.tab_connect = tk.Frame(self.tab_host, bg=BG)
        self.tab_stocks = tk.Frame(self.tab_host, bg=BG)
        self.tab_pages = tk.Frame(self.tab_host, bg=BG)
        self._build_tab_connect(self.tab_connect)
        self._build_tab_stocks(self.tab_stocks)
        self._build_tab_pages(self.tab_pages)
        self._select_tab("connect")

        self.lb_foot = tk.Label(wrap, text="", bg=BG, fg=DIM, font=(F_UI, 9), anchor="w")
        self.lb_foot.pack(fill="x", pady=(p(10), 0))

    def _build_tab_connect(self, parent) -> None:
        tk = self.tk
        mono = self.mono
        p = self.px

        tk.Label(parent, text="局域网地址", bg=BG, fg=DIM, font=(F_UI, 9),
                 anchor="w").pack(fill="x")
        box = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        box.pack(fill="x", pady=(p(4), 0))
        self.lan_box = box
        box.bind("<Configure>", self._fit_lan)
        self.lb_lan = tk.Label(box, text="connecting…", bg=CARD, fg=TEXT,
                               font=(mono, 14, "bold"), anchor="w", cursor="hand2")
        self.lb_lan.pack(fill="x", padx=p(14), pady=(p(10), 0))
        self.lb_lan.bind("<Button-1>", lambda e: self.copy_url(self.lan_url))
        row = tk.Frame(box, bg=CARD)
        row.pack(fill="x", padx=p(14), pady=(p(2), p(10)))
        self.lb_local = tk.Label(
            row, text=f"本机  http://127.0.0.1:{PORT}", bg=CARD, fg=MUTED,
            font=(mono, 10), anchor="w", cursor="hand2")
        self.lb_local.pack(side="left")
        self.lb_local.bind("<Button-1>", lambda e: self.copy_url(self.local_url))
        self.lb_hint = tk.Label(row, text="点地址即复制", bg=CARD, fg=DIM, font=(F_UI, 9))
        self.lb_hint.pack(side="right")

        tk.Label(parent, text="配对码", bg=BG, fg=DIM, font=(F_UI, 9),
                 anchor="w").pack(fill="x", pady=(p(12), 0))
        pcard = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        pcard.pack(fill="x", pady=(p(4), 0))
        pt = tk.Frame(pcard, bg=CARD)
        pt.pack(fill="x", padx=p(14), pady=(p(8), 0))
        tk.Label(pt, text="设备上输这 6 位", bg=CARD, fg=MUTED, font=(F_UI, 10)).pack(side="left")
        self.lb_left = tk.Label(pt, text="", bg=CARD, fg=MUTED, font=(F_UI, 10))
        self.lb_left.pack(side="right")
        self.lb_code = tk.Label(pcard, text="— — —", bg=CARD, fg=GREEN,
                                font=(mono, 32, "bold"), anchor="w")
        self.lb_code.pack(fill="x", padx=p(14), pady=(0, p(8)))

        brow = tk.Frame(parent, bg=BG)
        brow.pack(fill="x", pady=(p(10), 0))
        self._button(brow, "换配对码", self.do_rotate, primary=True).pack(side="left")
        self._button(brow, "浏览器打开", self.do_open_browser).pack(side="left", padx=p(8))
        self._button(brow, "重载预览", self.reload_virtual_screen).pack(side="left")

        dnote = tk.Frame(parent, bg=BG)
        dnote.pack(fill="x", pady=(p(12), p(4)))
        tk.Label(dnote, text="已配对设备", bg=BG, fg=DIM, font=(F_UI, 9)).pack(side="left")
        self.lb_dev_n = tk.Label(dnote, text="", bg=BG, fg=MUTED, font=(F_UI, 9))
        self.lb_dev_n.pack(side="right")
        devcard = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        devcard.pack(fill="both", expand=True)
        self.dev_body = tk.Frame(devcard, bg=CARD)
        self.dev_body.pack(fill="both", expand=True, padx=p(14), pady=p(10))

    def _build_tab_stocks(self, parent) -> None:
        tk = self.tk
        mono = self.mono
        p = self.px

        self.lb_stock_ix = tk.Label(
            parent, text="顶部指数（固定）上证 · 深成",
            bg=BG, fg=MUTED, font=(F_UI, 10), anchor="w")
        self.lb_stock_ix.pack(fill="x")

        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, pady=(p(6), 0))

        head = tk.Frame(body, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="自选（屏上顺序）", bg=BG, fg=DIM, font=(F_UI, 9),
                 anchor="w").pack(side="left")
        # 默认只露按钮；点开再出输入+下拉，避免右侧常驻空大框
        self.btn_stock_add = self._button(
            head, "＋ 添加", self._stock_search_open, primary=True)
        self.btn_stock_add.pack(side="right")

        self.stock_search_panel = tk.Frame(
            body, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        self._stock_search_open_flag = False
        srow = tk.Frame(self.stock_search_panel, bg=CARD)
        srow.pack(fill="x", padx=p(8), pady=(p(8), p(4)))
        self.ent_stock = tk.Entry(
            srow, bg=CARD2, fg=TEXT, insertbackground=TEXT,
            relief="flat", font=(mono, 11))
        self.ent_stock.pack(side="left", ipady=p(5), fill="x", expand=True, padx=(0, p(8)))
        self.ent_stock.bind("<KeyRelease>", self._on_stock_query)
        self.ent_stock.bind("<Return>", lambda e: self.do_stock_add())
        self.ent_stock.bind("<Escape>", lambda e: self._stock_search_close())
        self._button(srow, "取消", self._stock_search_close).pack(side="left")
        # 固定高度当「下拉」；没结果时也别占半屏
        self.stock_hits = tk.Listbox(
            self.stock_search_panel, bg=CARD2, fg=TEXT, selectbackground=BLUE,
            selectforeground="#ffffff", highlightthickness=0, relief="flat",
            font=(mono, 10), activestyle="none", exportselection=False, height=7)
        self.stock_hits.pack(fill="x", padx=p(8), pady=(0, p(8)))
        self.stock_hits.bind("<Double-Button-1>", lambda e: self.do_stock_add_hit())
        self.stock_hits.bind("<Return>", lambda e: self.do_stock_add_hit())

        list_row = tk.Frame(body, bg=BG)
        list_row.pack(fill="both", expand=True, pady=(p(6), 0))
        self.stock_list_row = list_row
        # 外框 + 内边距：Listbox 本身贴边，靠这层把字和边框拉开
        list_wrap = tk.Frame(
            list_row, bg=CARD2, highlightbackground=LINE, highlightthickness=1)
        list_wrap.pack(side="left", fill="both", expand=True)
        self.stock_list = tk.Listbox(
            list_wrap, bg=CARD2, fg=TEXT, selectbackground=BLUE,
            selectforeground="#ffffff", highlightthickness=0, relief="flat", bd=0,
            font=(mono, 11), activestyle="none", exportselection=False)
        self.stock_list.pack(fill="both", expand=True, padx=p(10), pady=p(8))
        # 不挂滚动条：自选通常几行，常驻灰槽只占地方；条目多了仍可用滚轮
        sort_col = tk.Frame(list_row, bg=BG)
        sort_col.pack(side="left", fill="y", padx=(p(6), 0))
        self._button(sort_col, "上移", self.do_stock_move_up).pack(fill="x", pady=(0, p(6)))
        self._button(sort_col, "下移", self.do_stock_move_down).pack(fill="x", pady=(0, p(6)))
        self._button(sort_col, "删除", self.do_stock_remove).pack(fill="x")

        self.lb_stock_msg = tk.Label(
            parent, text="点「添加」搜代码/名称；上移/下移改屏上顺序",
            bg=BG, fg=DIM, font=(F_UI, 9), anchor="w")
        self.lb_stock_msg.pack(fill="x", pady=(p(8), 0))
        # 主窗摘要已去掉；保留属性以免旧刷新路径 AttributeError
        self.lb_stock_summary = self.lb_stock_msg

    def _build_tab_pages(self, parent) -> None:
        tk = self.tk
        p = self.px
        tk.Label(
            parent,
            text="勾选显示、上移/下移排序、点「首页」；SETTINGS 钉在末尾不可关",
            bg=BG, fg=MUTED, font=(F_UI, 9), anchor="w", wraplength=p(480),
            justify="left").pack(fill="x")

        # 喝水间隔：设备 SETTINGS 已撤，只在桥接改，下一帧 st.we 推过去
        wcard = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        wcard.pack(fill="x", pady=(p(10), 0))
        wtop = tk.Frame(wcard, bg=CARD)
        wtop.pack(fill="x", padx=p(12), pady=(p(10), p(4)))
        tk.Label(wtop, text="喝水提醒间隔", bg=CARD, fg=TEXT,
                 font=(F_UI, 11, "bold"), anchor="w").pack(side="left")
        self.lb_water_msg = tk.Label(wtop, text="", bg=CARD, fg=DIM, font=(F_UI, 9))
        self.lb_water_msg.pack(side="right")
        wrow = tk.Frame(wcard, bg=CARD)
        wrow.pack(fill="x", padx=p(12), pady=(0, p(10)))
        self._water_every = tk.IntVar(value=water.DEFAULT_EVERY)
        self._water_btns: dict[int, Any] = {}
        for mins, label in ((30, "30 分"), (45, "45 分"), (60, "60 分"), (0, "关闭")):
            b = tk.Button(
                wrow, text=label, relief="flat", bd=0, cursor="hand2",
                font=(F_UI, 10, "bold"), padx=p(12), pady=p(6),
                command=lambda m=mins: self._set_water_every(m))
            b.pack(side="left", padx=(0, p(6)))
            self._water_btns[mins] = b
        self._refresh_water_btns()

        self.pages_list = tk.Frame(parent, bg=BG)
        self.pages_list.pack(fill="both", expand=True, pady=(p(8), 0))
        self._page_home = tk.StringVar(value=pages.DEFAULT_HOME)
        self._page_order: list[str] = list(pages.DEFAULT_PAGES)
        self._rebuild_page_rows()

        # SETTINGS 钉尾
        pin = tk.Frame(parent, bg=CARD2, highlightbackground=LINE, highlightthickness=1)
        pin.pack(fill="x", pady=(p(8), 0))
        tk.Label(pin, text="  SETTINGS · 设置（设备能力，始终显示）",
                 bg=CARD2, fg=DIM, font=(F_UI, 10), anchor="w").pack(
                     fill="x", padx=p(8), pady=p(8))

        brow = tk.Frame(parent, bg=BG)
        brow.pack(fill="x", pady=(p(10), 0))
        self._button(brow, "保存版式", self.do_pages_save, primary=True).pack(side="left")
        self._button(brow, "恢复默认", self.do_pages_reset).pack(side="left", padx=p(8))
        self.lb_pages_msg = tk.Label(brow, text="", bg=BG, fg=DIM, font=(F_UI, 9))
        self.lb_pages_msg.pack(side="left", padx=p(10))
        self._load_pages_editor()
        self._load_water_editor()

    def _select_tab(self, key: str) -> None:
        self._tab = key
        for k, fr in (("connect", self.tab_connect),
                      ("stocks", self.tab_stocks),
                      ("pages", self.tab_pages)):
            if k == key:
                fr.pack(fill="both", expand=True)
            else:
                fr.pack_forget()
        for k, b in self._tab_btns.items():
            on = k == key
            b.config(bg=BLUE if on else CARD2, fg="#ffffff" if on else TEXT,
                     activebackground=BLUE_HI if on else "#242430")

    def _on_vs_host_resize(self, _event=None) -> None:
        self._sync_vs_left_width()
        self._layout_vs_square()

    def _sync_vs_left_width(self) -> None:
        """左列宽度贴正方形边长，去掉屏与管理区之间的空白。"""
        try:
            h = max(self.vs_host.winfo_height(), 1)
        except Exception:
            return
        if h < self.px(120):
            return
        want = h + self.px(4)
        try:
            if abs(int(self.vs_left.winfo_width()) - want) <= 2:
                return
            self.vs_left.configure(width=want)
        except Exception:
            pass

    def _vs_square_geom(self) -> tuple[int, int, int]:
        """相对 vs_host 的居中正方形 (x, y, side)。"""
        host = self.vs_host
        try:
            w = max(host.winfo_width(), 1)
            h = max(host.winfo_height(), 1)
        except Exception:
            return 0, 0, self.px(160)
        side = max(self.px(160), min(w, h) - self.px(4))
        x = max(0, (w - side) // 2)
        y = max(0, (h - side) // 2)
        return x, y, side

    def _layout_vs_square(self) -> None:
        x, y, side = self._vs_square_geom()
        self._vs_side = side
        embedded = bool(self._vs_hwnd) and self._vs_alive()
        if embedded:
            try:
                self.vs_canvas.place_forget()
            except Exception:
                pass
            _move_vs_hwnd(self._vs_hwnd, x, y, side, self._vs_title_h or _edge_title_px(self._vs_hwnd))
        else:
            self.vs_canvas.place(relx=0.5, rely=0.5, anchor="center",
                                 width=side, height=side)
            self.vs_canvas.coords(self.vs_hint, side / 2, side / 2)

    def _vs_alive(self) -> bool:
        try:
            if self._vs_hwnd and _user32 is not None and not _user32.IsWindow(self._vs_hwnd):
                return False
            return self._vs_proc is not None and self._vs_proc.poll() is None
        except Exception:
            return False

    def _vs_stop(self) -> None:
        hwnd, self._vs_hwnd = self._vs_hwnd, 0
        proc, self._vs_proc = self._vs_proc, None
        self._vs_title_h = 0
        if hwnd and _user32 is not None:
            try:
                _user32.ShowWindow(hwnd, 0)
            except Exception:
                pass
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def reload_virtual_screen(self) -> None:
        """左区嵌可交互虚拟屏（滑动切页）；裁掉 Edge --app 标题栏。"""
        if self._vs_busy or self.quitting:
            return
        self._vs_busy = True
        self.vs_canvas.itemconfig(self.vs_hint, text="预览加载中…", fill=MUTED)
        self._layout_vs_square()

        def work() -> None:
            err = ""
            try:
                self._vs_stop()
                _close_stray_vs_windows()
                for _ in range(40):
                    if self.quitting:
                        return
                    if bridge_alive(0.2):
                        break
                    time.sleep(0.1)
                else:
                    err = "桥接未就绪\n点击重试"
                    return
                url = f"{self.local_url}?shot=1"
                udir = str(Path(os.environ.get("TEMP", ".")) / "AgentDeck-vs-edge")
                try:
                    Path(udir).mkdir(parents=True, exist_ok=True)
                except Exception:
                    pass
                side = max(480, int(self._vs_side or 480))
                proc = open_edge_app(url, size=f"{side},{side}", user_data_dir=udir)
                if proc is None:
                    err = "未找到 Edge\n点击用浏览器打开"
                    return
                self._vs_proc = proc
                hwnd = _find_toplevel_hwnd(proc.pid, timeout_s=10.0)
                if not hwnd:
                    err = "预览窗口未出现\n点击重试"
                    self._vs_stop()
                    return

                def attach() -> None:
                    if self.quitting:
                        return
                    try:
                        parent = int(self.vs_host.winfo_id())
                        self.root.update_idletasks()
                        gx, gy, gs = self._vs_square_geom()
                        self._vs_title_h = _embed_vs_hwnd(hwnd, parent, gx, gy, gs)
                        self._vs_hwnd = hwnd
                        try:
                            self.vs_canvas.place_forget()
                        except Exception:
                            pass
                    except Exception as e:
                        print(f"[ui] embed vs failed: {type(e).__name__}: {e}", flush=True)
                        self.vs_canvas.itemconfig(
                            self.vs_hint, text="内嵌失败\n点击重试", fill=RED)
                        self._layout_vs_square()

                self.root.after(0, attach)
            finally:
                def done() -> None:
                    self._vs_busy = False
                    if err:
                        if "浏览器" in err:
                            try:
                                webbrowser.open(f"{self.local_url}?shot=1")
                            except Exception:
                                pass
                        self.vs_canvas.itemconfig(self.vs_hint, text=err, fill=AMBER)
                        self._layout_vs_square()
                self.root.after(0, done)

        threading.Thread(target=work, name="vs-embed", daemon=True).start()

    def open_virtual_screen(self) -> None:
        # 兼容旧入口
        self.reload_virtual_screen()

    def _button(self, parent, text, cmd, primary=False):
        tk = self.tk
        p = self.px
        bg = BLUE if primary else CARD2
        fg = "#ffffff" if primary else TEXT
        hover = BLUE_HI if primary else "#242430"
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                      activebackground=hover, activeforeground=fg,
                      font=(F_UI, 10, "bold" if primary else "normal"),
                      relief="flat", bd=0, padx=p(16), pady=p(8), cursor="hand2",
                      highlightthickness=0)
        b.bind("<Enter>", lambda e: b.config(bg=hover))
        b.bind("<Leave>", lambda e: b.config(bg=bg))
        return b

    def open_stocks_window(self) -> None:
        # 兼容旧入口：自选已迁入主窗 Tab
        self._select_tab("stocks")
        self._refresh_stock_window()

    def _stock_win_alive(self) -> bool:
        try:
            return bool(self.stock_list.winfo_exists())
        except Exception:
            return False

    def _stock_search_open(self) -> None:
        if not self._stock_win_alive():
            return
        if self._stock_search_open_flag:
            try:
                self.ent_stock.focus_set()
            except Exception:
                pass
            return
        self._stock_search_open_flag = True
        try:
            self.btn_stock_add.pack_forget()
        except Exception:
            pass
        # 插在列表上方，像下拉展开
        try:
            self.stock_search_panel.pack(
                fill="x", pady=(self.px(6), 0), before=self.stock_list_row)
        except Exception:
            self.stock_search_panel.pack(fill="x", pady=(self.px(6), 0))
        self.ent_stock.delete(0, "end")
        self.stock_hits.delete(0, "end")
        self._stock_hits = []
        self.lb_stock_msg.config(text="输入代码或名称，点选或回车添加 · Esc 取消", fg=DIM)
        try:
            self.ent_stock.focus_set()
        except Exception:
            pass

    def _stock_search_close(self) -> None:
        if not self._stock_win_alive():
            return
        self._stock_search_open_flag = False
        if self._stock_search_after is not None:
            try:
                self.root.after_cancel(self._stock_search_after)
            except Exception:
                pass
            self._stock_search_after = None
        try:
            self.stock_search_panel.pack_forget()
        except Exception:
            pass
        try:
            self.ent_stock.delete(0, "end")
            self.stock_hits.delete(0, "end")
        except Exception:
            pass
        self._stock_hits = []
        try:
            self.btn_stock_add.pack(side="right")
        except Exception:
            pass
        self.lb_stock_msg.config(text="点「添加」搜代码/名称；上移/下移改屏上顺序", fg=DIM)

    def _on_stock_query(self, _event=None) -> None:
        # 200ms 防抖：跟 dsh-stock-watch 一样，打字过程中别每键打一次盘
        if not self._stock_win_alive():
            return
        if self._stock_search_after is not None:
            try:
                self.root.after_cancel(self._stock_search_after)
            except Exception:
                pass
        self._stock_search_after = self.root.after(200, self._run_stock_search)

    def _run_stock_search(self) -> None:
        self._stock_search_after = None
        if not self._stock_win_alive():
            return
        q = (self.ent_stock.get() or "").strip()
        self.stock_hits.delete(0, "end")
        self._stock_hits = []
        if not q:
            return
        res = http_json(f"/stocks?q={urllib.parse.quote(q)}", timeout=2.0)
        rows = (res or {}).get("rows") if isinstance(res, dict) else None
        if not isinstance(rows, list):
            self.lb_stock_msg.config(text="搜索失败（桥接未响应？）", fg=RED)
            return
        watch = set((res.get("config") or {}).get("watch") or [])
        self._stock_hits = [r for r in rows if isinstance(r, dict) and r.get("code")]
        for r in self._stock_hits:
            code = r["code"]
            name = r.get("name") or ""
            mark = "  ·已添加" if code in watch else ""
            self.stock_hits.insert("end", f"{code}  {name}{mark}")
        if not self._stock_hits:
            self.lb_stock_msg.config(text=f"没有匹配「{q}」", fg=AMBER)
        else:
            self.lb_stock_msg.config(
                text=f"{len(self._stock_hits)} 条候选，双击添加", fg=DIM)

    def do_stock_add_hit(self) -> None:
        if not self._stock_win_alive():
            return
        sel = self.stock_hits.curselection()
        if not sel or sel[0] >= len(self._stock_hits):
            self.lb_stock_msg.config(text="先在候选里选一条", fg=AMBER)
            return
        self._stock_add_code(self._stock_hits[sel[0]]["code"])

    def do_stock_add(self) -> None:
        if not self._stock_win_alive():
            self.open_stocks_window()
            return
        sel = self.stock_hits.curselection()
        if sel and sel[0] < len(self._stock_hits):
            self.do_stock_add_hit()
            return
        code = (self.ent_stock.get() or "").strip()
        if not code:
            self.lb_stock_msg.config(text="输入代码或名称搜索，或选中候选添加", fg=AMBER)
            return
        if not re.fullmatch(r"(?i)(sh|sz)?\d{6}", code) and self._stock_hits:
            self._stock_add_code(self._stock_hits[0]["code"])
            return
        self._stock_add_code(code)

    def _stock_add_code(self, code: str) -> None:
        res = http_post("/stocks", {"add": code}, timeout=12.0)
        if not res or not res.get("ok"):
            msg = (res or {}).get("msg") if isinstance(res, dict) else None
            if self._stock_win_alive():
                self.lb_stock_msg.config(text=msg or "添加失败（桥接未响应？）", fg=RED)
            return
        cfg = res.get("config") or {}
        quote = res.get("quote") if isinstance(res, dict) else None
        try:
            shown = stock_quotes.validate_code(code)
        except Exception:
            shown = code
        if self._stock_win_alive():
            self._stock_search_close()
            self.lb_stock_msg.config(text=f"已添加 {shown}", fg=GREEN)
        self._render_stocks(cfg, quote)

    def do_stock_remove(self) -> None:
        if not self._stock_win_alive():
            return
        sel = self.stock_list.curselection()
        if not sel:
            self.lb_stock_msg.config(text="先选中一行再删", fg=AMBER)
            return
        idx = sel[0]
        if idx >= len(self._stock_watch):
            return
        code = self._stock_watch[idx]
        res = http_post("/stocks", {"remove": code}, timeout=12.0)
        if not res or not res.get("ok"):
            msg = (res or {}).get("msg") if isinstance(res, dict) else None
            self.lb_stock_msg.config(text=msg or "删除失败", fg=RED)
            return
        self.lb_stock_msg.config(text=f"已删除 {code}", fg=GREEN)
        self._render_stocks(res.get("config") or {}, res.get("quote"))

    def do_stock_move_up(self) -> None:
        self._stock_move(-1)

    def do_stock_move_down(self) -> None:
        self._stock_move(1)

    def _stock_move(self, delta: int) -> None:
        # 顺序就是屏上滚动顺序；整表回写 watch，避免只改本地不落盘
        if not self._stock_win_alive():
            return
        sel = self.stock_list.curselection()
        if not sel:
            self.lb_stock_msg.config(text="先选中要调序的一行", fg=AMBER)
            return
        i = sel[0]
        j = i + delta
        if j < 0 or j >= len(self._stock_watch):
            return
        watch = list(self._stock_watch)
        watch[i], watch[j] = watch[j], watch[i]
        res = http_post("/stocks", {"watch": watch}, timeout=12.0)
        if not res or not res.get("ok"):
            msg = (res or {}).get("msg") if isinstance(res, dict) else None
            self.lb_stock_msg.config(text=msg or "排序保存失败", fg=RED)
            return
        self._render_stocks(res.get("config") or {}, res.get("quote"))
        try:
            self.stock_list.selection_clear(0, "end")
            self.stock_list.selection_set(j)
            self.stock_list.see(j)
        except Exception:
            pass
        self.lb_stock_msg.config(text="顺序已更新", fg=GREEN)

    @staticmethod
    def _disp_w(s: str) -> int:
        # 等宽字体里汉字占两格；ljust 按码点算会把左栏垫太宽，涨跌幅被裁掉
        return sum(
            2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            for ch in s)

    @classmethod
    def _pad_disp(cls, s: str, width: int) -> str:
        return s + " " * max(0, width - cls._disp_w(s))

    @classmethod
    def _clip_disp(cls, s: str, width: int) -> str:
        out = []
        w = 0
        for ch in s:
            cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if w + cw > width:
                break
            out.append(ch)
            w += cw
        return "".join(out)

    def _stock_row(self, code: str,
                   quote_w: Optional[list] = None) -> tuple[str, Optional[float]]:
        """返回 (展示行, 涨跌幅)；涨跌幅给着色用（A 股红涨绿跌）。"""
        name = ""
        price = ""
        pct = ""
        pc_val: Optional[float] = None
        if quote_w:
            for r in quote_w:
                if isinstance(r, dict) and r.get("c") == code:
                    name = r.get("n") or ""
                    p = r.get("p")
                    pc = r.get("pct")
                    if isinstance(p, (int, float)):
                        price = f"{p:.2f}"
                    if isinstance(pc, (int, float)):
                        pc_val = float(pc)
                        pct = f"{pc_val:+.2f}%"
                    break
        if not name:
            try:
                for h in stock_quotes.search_stocks(code[-6:], limit=5):
                    if h.get("code") == code:
                        name = h.get("name") or ""
                        break
            except Exception:
                pass
        # 左栏按「显示宽度」对齐到 20，右贴价格+涨跌幅，避免中间空洞和尾部裁切
        left = self._pad_disp(f"{code}  {self._clip_disp(name, 8)}", 20)
        return f"{left}{price:>7}{pct:>8}", pc_val

    @staticmethod
    def _stock_pct_color(pc: Optional[float]) -> str:
        # A 股习惯：红涨绿跌；平盘用次要色
        if pc is None:
            return TEXT
        if pc > 0:
            return RED
        if pc < 0:
            return GREEN
        return MUTED

    def _refresh_stock_window(self) -> None:
        res = http_json("/stocks", timeout=2.0) or {}
        cfg = res.get("config") if isinstance(res.get("config"), dict) else {}
        self._render_stocks(cfg, res.get("quote"))

    def _render_stocks(self, cfg: dict[str, Any],
                       quote: Optional[dict[str, Any]] = None) -> None:
        watch = list(cfg.get("watch") or [])
        ix = cfg.get("indices") or ["sh000001", "sz399001"]
        self._stock_watch = watch
        if not self._stock_win_alive():
            return
        if len(ix) >= 2:
            label = f"顶部指数（固定）上证 {ix[0]} · 深成 {ix[1]}"
        else:
            label = "顶部指数（固定）—"
        try:
            self.lb_stock_ix.config(text=label)
        except Exception:
            pass
        qw = []
        if isinstance(quote, dict):
            qw = quote.get("w") or []
        self.stock_list.delete(0, "end")
        for c in watch:
            line, pc = self._stock_row(c, qw)
            self.stock_list.insert("end", line)
            try:
                self.stock_list.itemconfig(
                    self.stock_list.size() - 1, fg=self._stock_pct_color(pc))
            except Exception:
                pass

    # ------------------------------------------------------------------ 页面版式
    def _load_water_editor(self) -> None:
        cfg = http_json("/water", timeout=1.5)
        data = (cfg or {}).get("config") if isinstance(cfg, dict) else None
        if not isinstance(data, dict):
            data = water.load()
        try:
            self._water_every.set(int(data.get("every", water.DEFAULT_EVERY)))
        except Exception:
            self._water_every.set(water.DEFAULT_EVERY)
        self._refresh_water_btns()

    def _refresh_water_btns(self) -> None:
        cur = int(self._water_every.get())
        for mins, b in self._water_btns.items():
            on = mins == cur
            b.config(bg=BLUE if on else CARD2, fg="#ffffff" if on else TEXT,
                     activebackground=BLUE_HI if on else "#242430")

    def _set_water_every(self, minutes: int) -> None:
        res = http_post("/water", {"every": minutes}, timeout=3.0)
        if not res or not res.get("ok"):
            self.lb_water_msg.config(text="保存失败", fg=RED)
            return
        cfg = res.get("config") if isinstance(res.get("config"), dict) else {"every": minutes}
        self._water_every.set(int(cfg.get("every", minutes)))
        self._refresh_water_btns()
        label = {0: "已关闭", 30: "30 分钟", 45: "45 分钟", 60: "60 分钟"}.get(
            int(self._water_every.get()), "已保存")
        self.lb_water_msg.config(text=label, fg=GREEN)

    def _load_pages_editor(self) -> None:
        cfg = http_json("/pages", timeout=1.5)
        if not cfg or not isinstance(cfg.get("config"), dict):
            cfg = {"config": pages.load()}
        data = cfg["config"]
        order = [p for p in (data.get("pages") or []) if p in pages.APP_PAGES]
        if not order:
            order = list(pages.DEFAULT_PAGES)
        self._page_order = order
        home = data.get("home") or pages.DEFAULT_HOME
        if home not in order:
            home = order[0]
        self._page_home.set(home)
        self._rebuild_page_rows()

    def _rebuild_page_rows(self) -> None:
        tk = self.tk
        p = self.px
        for w in self.pages_list.winfo_children():
            w.destroy()
        self._page_vars = {}
        self._page_rows = {}
        enabled = set(self._page_order)
        # 先按当前顺序画已启用的，再画未启用的（勾上会进末尾前）
        rest = [pid for pid in pages.APP_PAGES if pid not in enabled]
        draw = list(self._page_order) + rest
        for pid in draw:
            row = tk.Frame(self.pages_list, bg=CARD,
                           highlightbackground=LINE, highlightthickness=1)
            row.pack(fill="x", pady=p(2))
            self._page_rows[pid] = row
            var = tk.BooleanVar(value=pid in enabled)
            self._page_vars[pid] = var
            cb = tk.Checkbutton(
                row, variable=var, bg=CARD, fg=TEXT, activebackground=CARD,
                activeforeground=TEXT, selectcolor=CARD2,
                highlightthickness=0, command=lambda i=pid: self._on_page_toggle(i))
            cb.pack(side="left", padx=(p(6), 0))
            tk.Label(row, text=PAGE_LABELS.get(pid, pid), bg=CARD, fg=TEXT,
                     font=(F_UI, 11), width=6, anchor="w").pack(side="left")
            rb = tk.Radiobutton(
                row, text="首页", variable=self._page_home, value=pid,
                bg=CARD, fg=MUTED, activebackground=CARD, activeforeground=TEXT,
                selectcolor=CARD2, highlightthickness=0, font=(F_UI, 9))
            rb.pack(side="left", padx=p(8))
            self._button(row, "↑", lambda i=pid: self._page_move(i, -1)).pack(
                side="right", padx=(0, p(4)))
            self._button(row, "↓", lambda i=pid: self._page_move(i, 1)).pack(
                side="right", padx=(0, p(4)))

    def _on_page_toggle(self, pid: str) -> None:
        on = bool(self._page_vars[pid].get())
        if on:
            if pid not in self._page_order:
                self._page_order.append(pid)
        else:
            if pid in self._page_order:
                self._page_order = [x for x in self._page_order if x != pid]
            if not self._page_order:
                # 至少留一页：把刚关的加回去
                self._page_order = [pid]
                self._page_vars[pid].set(True)
                self.lb_pages_msg.config(text="至少保留一页", fg=AMBER)
                return
            if self._page_home.get() == pid:
                self._page_home.set(self._page_order[0])
        self._rebuild_page_rows()

    def _page_move(self, pid: str, delta: int) -> None:
        if pid not in self._page_order:
            self.lb_pages_msg.config(text="先勾选再调序", fg=AMBER)
            return
        i = self._page_order.index(pid)
        j = i + delta
        if j < 0 or j >= len(self._page_order):
            return
        self._page_order[i], self._page_order[j] = self._page_order[j], self._page_order[i]
        self._rebuild_page_rows()

    def do_pages_save(self) -> None:
        order = [pid for pid in self._page_order if self._page_vars.get(pid) and
                 self._page_vars[pid].get()]
        if not order:
            self.lb_pages_msg.config(text="至少保留一页", fg=AMBER)
            return
        home = self._page_home.get()
        if home not in order:
            home = order[0]
        res = http_post("/pages", {"pages": order, "home": home}, timeout=2.0)
        if not res or not res.get("ok"):
            msg = (res or {}).get("msg") if isinstance(res, dict) else None
            self.lb_pages_msg.config(text=msg or "保存失败", fg=RED)
            return
        cfg = res.get("config") or {}
        self._page_order = list(cfg.get("pages") or order)
        self._page_home.set(cfg.get("home") or home)
        self._rebuild_page_rows()
        self.lb_pages_msg.config(text="已保存 · 下一帧推到设备", fg=GREEN)

    def do_pages_reset(self) -> None:
        self._page_order = list(pages.DEFAULT_PAGES)
        self._page_home.set(pages.DEFAULT_HOME)
        self._rebuild_page_rows()
        self.lb_pages_msg.config(text="已恢复默认（未保存）", fg=MUTED)

    # ------------------------------------------------------------------ 动作
    def copy_url(self, url: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.lb_hint.config(text=f"已复制 {url}", fg=GREEN)
            self.root.after(2600, lambda: self.lb_hint.config(text="点地址即复制", fg=DIM))
        except Exception:
            self.lb_hint.config(text="复制失败，请手动选中", fg=RED)

    def do_open_browser(self) -> None:
        webbrowser.open(self.local_url)

    def do_open_window(self) -> None:
        self.open_virtual_screen()

    def do_rotate(self) -> None:
        if self._rot_busy:
            return
        self._rot_busy = True
        self.lb_hint.config(text="正在换码…", fg=MUTED)
        res = http_post("/pair/rotate")
        self._rot_busy = False
        if res is None:
            self.lb_hint.config(text="换码失败：服务没响应", fg=RED)
        else:
            self.refresh_once()

    def hide_to_tray(self) -> None:
        """窗口从任务栏消失，只留托盘小图标。

        iconify 会在任务栏留一个按钮（用户截图里那个软盘），重复且占地方；
        withdraw 才是真·托盘驻留。退出仍只有托盘右键 → 退出。
        """
        if self.tray is None or self.quitting:
            return
        self.root.withdraw()
        if not self._hid_hint:
            self._hid_hint = True
            try:
                self.tray.notify("已隐藏到托盘。需要时点小图标打开；退出：右键 → 退出。", APP_NAME)
            except Exception:
                pass          # 气泡提示失败无所谓，行为本身不变

    def on_close(self) -> None:
        """点 × 藏到托盘，不退出。托盘没起来时才允许 × 真退出。"""
        if self.tray is not None and not self.quitting:
            self.hide_to_tray()
            return
        self.quit_app()

    def on_unmap(self, event) -> None:
        # 点任务栏最小化也会 Unmap；state==iconic 才是最小化，
        # 别把 withdraw / 切虚拟桌面误当成最小化。
        if event.widget is not self.root or self.quitting:
            return
        try:
            if self.root.state() == "iconic":
                self.hide_to_tray()
        except Exception:
            pass

    def show_window(self, icon=None, item=None) -> None:
        try:
            self.root.deiconify()      # withdraw / iconify 都能还原
            self.root.state("normal")
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    def quit_app(self, icon=None, item=None) -> None:
        """托盘菜单"退出"：真的关服务、关窗口、结束进程。

        注意 Tk 只能在主线程操作 —— 托盘回调跑在 pystray 的线程里，
        直接 destroy 会抛 TclError（窗口关不掉、服务还在跑），所以用 after(0)
        把销毁动作丢回主线程；再用一个定时器兜底，保证一定退出。
        """
        if self.quitting:
            return
        self.quitting = True
        try:
            self._vs_stop()
        except Exception:
            pass
        try:
            if self.tray is not None:
                self.tray.stop()
        except Exception:
            pass
        try:
            self.root.after(0, self.root.destroy)
        except Exception:
            pass
        threading.Timer(0.8, lambda: os._exit(0)).start()

    # ------------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        if self.quitting:
            return
        self.refresh_once()
        self.root.after(1000, self.refresh)

    def refresh_once(self) -> None:
        local = http_json("/local")
        pair = http_json("/pair/code")

        if local:
            url = local.get("url") or self.lan_url
            if url != self.lan_url or self.lb_lan.cget("text") != url:
                self.lan_url = url
                self.lb_lan.config(text=url, fg=TEXT)
                self._fit_lan()
            ip = local.get("ip") or "?"
            self.lb_foot.config(text=f"● 服务在线 · {ip}:{PORT} · 设备发现 UDP 8790 · 每秒刷新")
        else:
            self.lb_lan.config(text="桥接服务未响应", fg=RED, font=(self.mono, 18, "bold"))
            self.lb_foot.config(text="● 服务离线 · 正在重连；若持续，检查 8788 端口是否被占用")

        if pair:
            code = str(pair.get("code") or "")
            locked = bool(pair.get("locked"))
            self.lb_code.config(text=f"{code[:3]} {code[3:]}" if code else "— — —",
                                fg=(AMBER if locked else GREEN) if code else DIM)

            left = int(pair.get("left") or 0)
            mm, ss = divmod(max(left, 0), 60)
            self.lb_left.config(
                text="输错过多，已锁定" if locked else f"{mm:02d}:{ss:02d} 后自动换",
                fg=RED if locked else (AMBER if left < 60 else MUTED),
            )

            devs = pair.get("devices") or []
            self.lb_dev_n.config(text=f"{len(devs)} 台已配对" if devs else "还没有设备")
            self._render_devices(devs)
        else:
            self.lb_code.config(text="— — —", fg=DIM)
            self.lb_left.config(text="", fg=MUTED)
            self.lb_dev_n.config(text="")
            self._render_devices([])

        stocks = http_json("/stocks")
        if stocks and isinstance(stocks.get("config"), dict):
            self._render_stocks(stocks["config"], stocks.get("quote"))

    def _render_devices(self, devs: list[dict[str, Any]]) -> None:
        # 每秒 refresh 会打到这里；字段没变就别 destroy，否则整行闪成鬼影
        shown = list(devs or [])[:6]
        sig = tuple(
            (str(d.get("id") or ""),
             str(d.get("name") or "")[:18],
             str(d.get("host") or ""),
             int(d.get("port") or 0),
             bool(d.get("online")))
            for d in shown
        ) + (("__more__", len(devs or [])),)
        if sig == self._dev_sig:
            return
        self._dev_sig = sig

        tk = self.tk
        mono = self.mono
        p = self.px
        for w in self.dev_body.winfo_children():
            w.destroy()

        if not shown:
            tk.Label(self.dev_body, text="设备输码成功后，这里会显示它的 IP",
                     bg=CARD, fg=DIM, font=(F_UI, 10), anchor="w").pack(fill="x")
            return

        for d in shown:
            row = tk.Frame(self.dev_body, bg=CARD)
            row.pack(fill="x", pady=p(2))
            on = bool(d.get("online"))
            dot = tk.Canvas(row, width=p(10), height=p(10), bg=CARD, highlightthickness=0, bd=0)
            dot.pack(side="left", pady=(p(5), 0))
            dot.create_oval(p(1), p(1), p(9), p(9), fill=GREEN if on else DIM, outline="")

            tk.Label(row, text=(d.get("name") or "device")[:18], bg=CARD, fg=TEXT,
                     font=(F_UI, 10), anchor="w").pack(side="left", padx=(p(8), 0))

            did = str(d.get("id") or "")
            if did:
                self._button(
                    row, "解除",
                    lambda i=did: self.do_revoke_device(i)).pack(side="right", padx=(p(6), 0))

            host = d.get("host") or "?"
            port = d.get("port")
            tk.Label(row, text=f"{host}:{port}" if port else str(host), bg=CARD, fg=MUTED,
                     font=(mono, 9)).pack(side="right")
            tk.Label(row, text="online" if on else "offline", bg=CARD,
                     fg=GREEN if on else DIM, font=(F_UI, 9)).pack(side="right", padx=(0, p(8)))

        n = len(devs or [])
        if n > 6:
            tk.Label(self.dev_body, text=f"还有 {n - 6} 台",
                     bg=CARD, fg=DIM, font=(F_UI, 9), anchor="w").pack(fill="x", pady=(p(4), 0))
    def do_revoke_device(self, did: str) -> None:
        res = http_post("/devices/revoke", {"id": did}, timeout=3.0)
        if not res or not res.get("ok"):
            self.lb_hint.config(text="解除失败", fg=RED)
            return
        notice = res.get("notice") or "已解除配对"
        self.lb_hint.config(text=str(notice), fg=GREEN)
        self._dev_sig = None  # 强制下一帧重画列表
        self.refresh_once()


# ---------------------------------------------------------------------------
def _bring_existing_window() -> bool:
    """把已经在跑的那个实例的窗口还原到前台（可能是最小化/托盘状态）。"""
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.FindWindowW.restype = ctypes.c_void_p
        u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        hwnd = u.FindWindowW(None, f"{APP_NAME} · 127.0.0.1:{PORT}")
        if not hwnd:
            return False
        u.ShowWindow(hwnd, 9)                     # SW_RESTORE：最小化也能还原
        if not u.SetForegroundWindow(hwnd):
            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p),
                            ("dwFlags", ctypes.c_uint), ("uCount", ctypes.c_uint),
                            ("dwTimeout", ctypes.c_uint)]
            fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 3 | 12, 3, 0)
            u.FlashWindowEx(ctypes.byref(fi))     # 抢不到前台就闪任务栏按钮
        return True
    except Exception:
        return False


_MUTEX = None          # 全局持有：一旦被回收，互斥体就释放了


def claim_single_instance() -> bool:
    """False = 已有实例在跑（已尝试把它唤到前台），本进程应直接退出。

    没有它的话：点 × 最小化到托盘后再双击 exe，会多出一个窗口和一个托盘图标，
    到时候"退出"只关掉其中一个，剩下的还在后台占着 8788。
    """
    global _MUTEX
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        _MUTEX = k.CreateMutexW(None, 0, "Global\\Deck.App")
        if ctypes.get_last_error() == 183:        # ERROR_ALREADY_EXISTS
            _bring_existing_window()
            return False
    except Exception:
        pass                                      # 拿不到锁就放行，别把程序挡死
    return True


# ---------------------------------------------------------------------------
def _apply_window_icon(root) -> list:
    """任务栏/标题栏换掉 Tk 默认软盘。返回 PhotoImage 列表防止被 GC 收掉。"""
    kept: list = []
    ico = _asset_path("assets", "app_icon.ico")
    png = _asset_path("assets", "app_icon.png")
    ico_s = str(ico.resolve()) if ico.is_file() else ""
    try:
        if ico_s:
            root.iconbitmap(ico_s)
    except Exception:
        try:
            if ico_s:
                root.iconbitmap(default=ico_s)
        except Exception:
            pass
    try:
        from PIL import Image, ImageTk
        if png.is_file():
            # 多尺寸给 iconphoto：任务栏常用 32，标题栏更小
            for s in (16, 32, 48, 256):
                im = Image.open(png).convert("RGBA").resize(
                    (s, s), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(im)
                root.iconphoto(True, photo)
                kept.append(photo)
    except Exception:
        pass
    # Tk 的 iconbitmap 在部分 Win11 上不改任务栏；再走 WM_SETICON 钉死
    if sys.platform == "win32" and ico_s:
        try:
            root.update_idletasks()
            hwnd = int(root.winfo_id())
            user32 = ctypes.windll.user32
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            ICON_SMALL, ICON_BIG = 0, 1

            def _load(w: int, h: int) -> int:
                handle = user32.LoadImageW(
                    0, ico_s, IMAGE_ICON, w, h, LR_LOADFROMFILE)
                if handle:
                    _HICON_KEEP.append(handle)
                return int(handle or 0)

            small = _load(16, 16) or _load(32, 32)
            big = _load(32, 32) or _load(256, 256) or small
            if big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
            if small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
        except Exception:
            pass
    return kept


def _tray_image():
    """托盘优先用设计好的 app_icon；缺文件才退回旧蓝圈，避免托盘直接挂掉。"""
    from PIL import Image, ImageDraw

    png = _asset_path("assets", "app_icon.png")
    if png.is_file():
        return Image.open(png).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((9, 9, 55, 55), outline=(59, 130, 246, 255), width=7)
    d.ellipse((28, 28, 36, 36), fill=(59, 130, 246, 255))
    return img


def start_tray(app: AgentDeckApp) -> None:
    try:
        import pystray

        img = _tray_image()

        menu = pystray.Menu(
            pystray.MenuItem("显示窗口", app.show_window, default=True),
            pystray.MenuItem("在浏览器中打开", lambda i, it: app.do_open_browser()),
            pystray.MenuItem("换配对码", lambda i, it: app.do_rotate()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", app.quit_app),
        )
        app.tray = pystray.Icon("agentdeck", img, APP_NAME, menu)
        threading.Thread(target=app.tray.run, name="tray", daemon=True).start()
    except Exception:
        import traceback
        traceback.print_exc()
        app.tray = None


def main() -> int:
    # 必须在创建任何窗口之前：否则 Win11 任务栏一直显示 python/Tk 软盘图标
    set_app_user_model_id()

    if not claim_single_instance():
        print("[app] 已有实例在运行，已把它唤到前台；本进程退出", flush=True)
        return 0

    if not bridge_alive():
        threading.Thread(target=run_bridge, name="bridge", daemon=True).start()
        for _ in range(60):
            if bridge_alive(0.3):
                break
            time.sleep(0.1)
        else:
            print("[warn] 桥接服务没起来，窗口会显示离线；看 app.log", flush=True)

    app = AgentDeckApp()
    # 窗口真正映射后再钉一次，避免首次 paint 又被 Tk 默认图标盖掉
    def _reicon() -> None:
        app._icon_photos = _apply_window_icon(app.root)
    try:
        app.root.after(200, _reicon)
    except Exception:
        pass
    start_tray(app)
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
