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
  左：虚拟屏预览入口（Edge --app 托管 virtual_screen.html，等比缩放示意）
  右：连接 / 自选 / 页面 三 Tab —— 管理在应用，设备只展示

用法：
    python app.py                # 开发
    AgentDeck.exe              # 打包后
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
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

import pages
import stock_quotes

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

APP_NAME = "AgentDeck"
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
    "stats": "今日",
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


def open_edge_app(url: str, size: str = "520,560") -> Optional[subprocess.Popen]:
    """Edge 的 --app 模式：没有地址栏，看起来就是一个独立应用窗口。

    返回 Popen 以便主窗知道预览还在不在；失败返回 None。
    """
    for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(exe):
            try:
                return subprocess.Popen(
                    [exe, f"--app={url}", f"--window-size={size}"],
                    close_fds=True,
                )
            except OSError:
                continue
    return None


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
        self._vs_proc: Optional[subprocess.Popen] = None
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

    def _fit_lan(self) -> None:
        """地址太长会被卡片裁掉，按容器宽度自动降字号，保证 :端口 永远看得见。"""
        import tkinter.font as tkfont
        text = self.lb_lan.cget("text")
        maxw = max(self.lb_lan.winfo_width(), self.px(560)) - self.px(8)
        size = 22
        f = tkfont.Font(family=self.mono, size=size, weight="bold")
        while size > 12 and f.measure(text) > maxw:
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

        # ---- 顶端
        top = tk.Frame(wrap, bg=BG)
        top.pack(fill="x")
        self.dot = tk.Canvas(top, width=p(12), height=p(12), bg=BG, highlightthickness=0, bd=0)
        self.dot.pack(side="left", pady=(p(6), 0))
        self.dot_id = self.dot.create_oval(p(2), p(2), p(11), p(11), fill=DIM, outline="")
        tk.Label(top, text=APP_NAME, bg=BG, fg=TEXT, font=(F_UI, 17, "bold")).pack(
            side="left", padx=(p(9), 0))
        tk.Label(top, text=f"v{VERSION}", bg=BG, fg=DIM, font=(F_UI, 10)).pack(
            side="right", pady=(p(6), 0))

        body = tk.Frame(wrap, bg=BG)
        body.pack(fill="both", expand=True, pady=(p(10), 0))

        # ---- 左：虚拟屏（逻辑 480²，显示随区等比）
        left = tk.Frame(body, bg=BG, width=p(480))
        left.pack(side="left", fill="both", expand=False)
        left.pack_propagate(False)
        tk.Label(left, text="虚拟屏", bg=BG, fg=DIM, font=(F_UI, 9),
                 anchor="w").pack(fill="x")
        self.vs_host = tk.Frame(left, bg=BG)
        self.vs_host.pack(fill="both", expand=True, pady=(p(4), 0))
        self.vs_host.bind("<Configure>", self._on_vs_host_resize)
        self.vs_canvas = tk.Canvas(self.vs_host, bg=CARD, highlightthickness=1,
                                   highlightbackground=LINE, cursor="hand2")
        self.vs_canvas.bind("<Button-1>", lambda e: self.open_virtual_screen())
        self.vs_hint = self.vs_canvas.create_text(
            0, 0, text="点击打开预览", fill=MUTED, font=(F_UI, 12), justify="center")
        self._vs_side = 0
        self.root.after(50, self._layout_vs_square)

        # ---- 右：三 Tab
        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(p(16), 0))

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
        self.lb_lan = tk.Label(box, text="connecting…", bg=CARD, fg=TEXT,
                               font=(mono, 16, "bold"), anchor="w", cursor="hand2")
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
        self._button(brow, "打开虚拟屏", self.open_virtual_screen).pack(side="left")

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

        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        tk.Label(left, text="自选（屏上顺序）", bg=BG, fg=DIM, font=(F_UI, 9),
                 anchor="w").pack(fill="x")
        list_row = tk.Frame(left, bg=BG)
        list_row.pack(fill="both", expand=True, pady=(p(4), 0))
        self.stock_list = tk.Listbox(
            list_row, bg=CARD2, fg=TEXT, selectbackground=BLUE,
            selectforeground="#ffffff", highlightthickness=0, relief="flat",
            font=(mono, 11), activestyle="none", exportselection=False)
        self.stock_list.pack(side="left", fill="both", expand=True)
        sb = tk.Scrollbar(list_row, command=self.stock_list.yview)
        sb.pack(side="left", fill="y")
        self.stock_list.config(yscrollcommand=sb.set)
        sort_col = tk.Frame(list_row, bg=BG)
        sort_col.pack(side="left", fill="y", padx=(p(8), 0))
        self._button(sort_col, "上移", self.do_stock_move_up).pack(fill="x", pady=(0, p(6)))
        self._button(sort_col, "下移", self.do_stock_move_down).pack(fill="x", pady=(0, p(6)))
        self._button(sort_col, "删除", self.do_stock_remove).pack(fill="x")

        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(p(12), 0))
        tk.Label(right, text="搜索添加", bg=BG, fg=DIM, font=(F_UI, 9),
                 anchor="w").pack(fill="x")
        srow = tk.Frame(right, bg=BG)
        srow.pack(fill="x", pady=(p(4), p(6)))
        self.ent_stock = tk.Entry(
            srow, bg=CARD2, fg=TEXT, insertbackground=TEXT,
            relief="flat", font=(mono, 11))
        self.ent_stock.pack(side="left", ipady=p(5), fill="x", expand=True, padx=(0, p(8)))
        self.ent_stock.bind("<KeyRelease>", self._on_stock_query)
        self.ent_stock.bind("<Return>", lambda e: self.do_stock_add())
        self._button(srow, "添加", self.do_stock_add, primary=True).pack(side="left")
        self.stock_hits = tk.Listbox(
            right, bg=CARD2, fg=TEXT, selectbackground=BLUE,
            selectforeground="#ffffff", highlightthickness=0, relief="flat",
            font=(mono, 10), activestyle="none", exportselection=False)
        self.stock_hits.pack(fill="both", expand=True)
        self.stock_hits.bind("<Double-Button-1>", lambda e: self.do_stock_add_hit())
        self.stock_hits.bind("<Return>", lambda e: self.do_stock_add_hit())

        self.lb_stock_msg = tk.Label(
            parent, text="输入代码或名称搜索；上移/下移改屏上顺序",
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
        self._layout_vs_square()

    def _layout_vs_square(self) -> None:
        host = self.vs_host
        try:
            w = max(host.winfo_width(), 1)
            h = max(host.winfo_height(), 1)
        except Exception:
            return
        side = max(self.px(160), min(w, h) - self.px(8))
        if abs(side - self._vs_side) < 2:
            return
        self._vs_side = side
        self.vs_canvas.place(relx=0.5, rely=0.5, anchor="center", width=side, height=side)
        self.vs_canvas.coords(self.vs_hint, side / 2, side / 2)
        alive = self._vs_proc is not None and self._vs_proc.poll() is None
        self.vs_canvas.itemconfig(
            self.vs_hint,
            text="预览已打开\n点击重新打开" if alive else "点击打开\n480×480 预览")

    def open_virtual_screen(self) -> None:
        # Edge --app：本机 WebView2 白屏过，产品路径靠它；退出后点左区可再开。
        url = self.local_url
        size = f"{max(480, self._vs_side + 40)},{max(520, self._vs_side + 80)}"
        proc = open_edge_app(url, size=size)
        if proc is None:
            webbrowser.open(url)
            self.vs_canvas.itemconfig(self.vs_hint, text="已用浏览器打开")
            return
        self._vs_proc = proc
        self._layout_vs_square()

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
            self.ent_stock.delete(0, "end")
            self.stock_hits.delete(0, "end")
            self._stock_hits = []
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

    def _stock_line(self, code: str, quote_w: Optional[list] = None) -> str:
        name = ""
        price = ""
        pct = ""
        if quote_w:
            for r in quote_w:
                if isinstance(r, dict) and r.get("c") == code:
                    name = r.get("n") or ""
                    p = r.get("p")
                    pc = r.get("pct")
                    if isinstance(p, (int, float)):
                        price = f"{p:.2f}"
                    if isinstance(pc, (int, float)):
                        pct = f"{pc:+.2f}%"
                    break
        if not name:
            try:
                for h in stock_quotes.search_stocks(code[-6:], limit=5):
                    if h.get("code") == code:
                        name = h.get("name") or ""
                        break
            except Exception:
                pass
        # 定宽：代码名 | 价 | 涨跌，扫一眼能对上屏
        left = f"{code}  {name}".ljust(22)
        return f"{left}  {price:>8}  {pct:>8}".rstrip()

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
        lines = [self._stock_line(c, qw) for c in watch]
        self.stock_list.delete(0, "end")
        for line in lines:
            self.stock_list.insert("end", line)

    # ------------------------------------------------------------------ 页面版式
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

        online = local is not None
        self.dot.itemconfig(self.dot_id, fill=GREEN if online else RED)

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
        tk = self.tk
        mono = self.mono
        p = self.px
        for w in self.dev_body.winfo_children():
            w.destroy()

        if not devs:
            tk.Label(self.dev_body, text="设备输码成功后，这里会显示它的 IP",
                     bg=CARD, fg=DIM, font=(F_UI, 10), anchor="w").pack(fill="x")
            return

        for d in devs[:6]:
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

        if len(devs) > 6:
            tk.Label(self.dev_body, text=f"还有 {len(devs) - 6} 台",
                     bg=CARD, fg=DIM, font=(F_UI, 9), anchor="w").pack(fill="x", pady=(p(4), 0))

    def do_revoke_device(self, did: str) -> None:
        res = http_post("/devices/revoke", {"id": did}, timeout=3.0)
        if not res or not res.get("ok"):
            self.lb_hint.config(text="解除失败", fg=RED)
            return
        notice = res.get("notice") or "已解除配对"
        self.lb_hint.config(text=str(notice), fg=GREEN)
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
        _MUTEX = k.CreateMutexW(None, 0, "Global\\AgentDeck.App")
        if ctypes.get_last_error() == 183:        # ERROR_ALREADY_EXISTS
            _bring_existing_window()
            return False
    except Exception:
        pass                                      # 拿不到锁就放行，别把程序挡死
    return True


# ---------------------------------------------------------------------------
def start_tray(app: AgentDeckApp) -> None:
    try:
        import pystray
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((9, 9, 55, 55), outline=(59, 130, 246, 255), width=7)
        d.ellipse((28, 28, 36, 36), fill=(59, 130, 246, 255))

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
    start_tray(app)
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
