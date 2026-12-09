#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 Cursor 的 hooks 接到 AgentDeck Bridge 上。

做的事：
  1. 在 %USERPROFILE%\\.cursor\\hooks\\ 写一个 agentdeck-hook.cmd
     它只负责用 python.exe 跑 hook_client.py（负责输出合法 JSON）
  2. 合并写入 %USERPROFILE%\\.cursor\\hooks.json，原文件自动备份
  3. 安装后自动跑一次契约自检（管道喂一个 preToolUse，验证输出是合法 JSON）
  4. --autostart 顺手把桥接服务挂到开机启动（pythonw，无黑窗）

用法：
    python hooks_install.py              # 安装 hooks
    python hooks_install.py --autostart  # 安装 hooks + 开机自启桥接服务
    python hooks_install.py --remove     # 卸载（只删我们加的条目）
    python hooks_install.py --status     # 看看现在装了什么
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

CURSOR_DIR = Path(os.environ.get("USERPROFILE", os.path.expanduser("~"))) / ".cursor"
HOOKS_JSON = CURSOR_DIR / "hooks.json"
HOOKS_DIR = CURSOR_DIR / "hooks"
HOOK_CMD = HOOKS_DIR / "agentdeck-hook.cmd"
BRIDGE_DIR = Path(__file__).resolve().parent
HOOK_CLIENT = BRIDGE_DIR / "hook_client.py"
BRIDGE = BRIDGE_DIR / "agentdeck_bridge.py"
MARK = "agentdeck-hook"
# 改名（2026-12-06 Cursor Buddy → AgentDeck）之前的标记。老 hooks.json 里存的是
# cursor-buddy-hook.cmd 的绝对路径，认不出来就会留下指向已删除脚本的条目 ——
# Cursor 每次事件都执行失败。必须和老名字一起清理。
LEGACY_MARKS = ("cursor-buddy-hook",)
MARKS = (MARK,) + LEGACY_MARKS


def is_ours(entry) -> bool:
    blob = json.dumps(entry, ensure_ascii=False)
    return any(m in blob for m in MARKS)

# beforeShellExecution / beforeMCPExecution 是审批闸门：stdout 里**绝不能**带
# permission。回 {} 等于旁听——Cursor 自己的 allowlist / 弹窗照旧；回 allow 会
# 替你批准，回 ask 又会每条都弹。我们要它们，只是为了在弹窗期间把屏幕改成
# NEEDS YOU（以前靠 pre→post 空窗猜，长命令会误报、真审批又会拖成 stale）。
# 仍然不要加 beforeReadFile / subagentStart。
EVENTS = [
    "sessionStart",
    "sessionEnd",
    "beforeSubmitPrompt",
    "afterAgentThought",
    "afterAgentResponse",
    "preToolUse",
    "postToolUse",
    "postToolUseFailure",
    "beforeShellExecution",
    "afterShellExecution",
    "beforeMCPExecution",
    "afterMCPExecution",
    "afterFileEdit",
    "preCompact",
    "stop",
]

# hook 默认超时（秒），给足桥接服务不可达时的余量
HOOK_TIMEOUT = 10


def find_python() -> Path:
    """保留：桥接服务本身用 python 跑，这里只做可用性提示。"""
    for c in (Path(r"C:\Python313\python.exe"), Path(r"C:\Python312\python.exe")):
        if c.exists():
            return c
    return Path(sys.executable)


def cmd_body() -> str:
    """hook 脚本：curl 转发事件 + 按事件名回吐合法 JSON。

    纯 ASCII。事件名通过命令行参数传入（hooks.json 里每条命令带自己的事件名），
    这样脚本不需要解析 stdin，也就省掉一次 Python 启动
    （本机 python.exe 冷启动 335ms，curl 只有 40ms）。

    关键：curl 失败时我们照样输出 JSON —— 桥接服务挂了也不能让 Cursor 卡住。
    """
    return (
        "@echo off\r\n"
        "rem AgentDeck hook: forward event to local bridge, then print the JSON\r\n"
        "rem response Cursor expects. Empty stdout is treated as invalid JSON and\r\n"
        "rem blocks permission-gated tool calls, so every path must echo something.\r\n"
        'set "EV=%~1"\r\n'
        "curl -s -m 2 --connect-timeout 1 -H \"Content-Type: application/json\" "
        "--data-binary @- http://127.0.0.1:8788/event >nul 2>&1\r\n"
        'if /I "%EV%"=="preToolUse" goto :allow\r\n'
        'if /I "%EV%"=="beforeSubmitPrompt" goto :cont\r\n'
        "rem beforeShell/MCP and everything else: empty object = observe only\r\n"
        "echo {}\r\n"
        "goto :eof\r\n"
        ":allow\r\n"
        'echo {"permission":"allow"}\r\n'
        "goto :eof\r\n"
        ":cont\r\n"
        'echo {"continue":true}\r\n'
        "goto :eof\r\n"
    )


def hook_command(event: str) -> str:
    """Cursor 用 shell 执行命令；带引号的全路径 + 事件名作参数。"""
    return f'"{HOOK_CMD}" {event}'


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"[warn] {path} 解析失败（{e}），将按空配置合并，原文件已备份")
        return {}


def strip_ours(doc: dict) -> dict:
    hooks = doc.get("hooks") or {}
    for name in list(hooks.keys()):
        entries = hooks[name]
        if not isinstance(entries, list):
            continue
        kept = [e for e in entries if not is_ours(e)]
        if kept:
            hooks[name] = kept
        else:
            hooks.pop(name, None)
    if not hooks:
        doc.pop("hooks", None)
    return doc


def selftest() -> bool:
    """管道喂 payload，验证每个事件都输出合法 JSON（不卡死 Cursor 的唯一保证）。

    每个 payload 都带 `__selftest`：这些假事件一样会走 curl 打到正在运行的桥接，
    不标记的话屏上就会多出 "READING PROMPT: hi"、"tmp" 这种根本不存在的任务，
    而且要挂到自然过期才消失。桥接看到这个标记直接丢弃。
    """
    samples = [
        ({"hook_event_name": "preToolUse", "tool_name": "Shell", "__selftest": True,
          "conversation_id": "selftest", "workspace_roots": [r"C:\tmp"]},
         lambda o: o.get("permission") == "allow"),
        ({"hook_event_name": "postToolUse", "tool_name": "Shell", "__selftest": True},
         lambda o: isinstance(o, dict)),
        ({"hook_event_name": "beforeSubmitPrompt", "prompt": "hi", "__selftest": True},
         lambda o: o.get("continue") is True),
        # 审批闸门必须是旁听：stdout 里不能出现 permission，否则会改 Cursor 原生弹窗
        ({"hook_event_name": "beforeShellExecution", "command": "echo hi",
          "__selftest": True, "conversation_id": "selftest"},
         lambda o: isinstance(o, dict) and "permission" not in o),
        ({"hook_event_name": "beforeMCPExecution", "tool_name": "x",
          "__selftest": True, "conversation_id": "selftest"},
         lambda o: isinstance(o, dict) and "permission" not in o),
    ]
    ok = True
    for payload, check in samples:
        name = payload["hook_event_name"]
        try:
            cp = subprocess.run(
                ["cmd", "/c", str(HOOK_CMD), name],
                input=json.dumps(payload).encode(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
            )
            out = cp.stdout.decode("utf-8", "replace").strip()
            parsed = json.loads(out) if out else None
            good = parsed is not None and check(parsed)
            print(f"  [{'ok' if good else 'FAIL'}] {name:20s} -> {out or '(空输出!)'}")
            ok = ok and good
        except Exception as e:
            print(f"  [FAIL] {name:20s} -> {type(e).__name__}: {e}")
            ok = False
    return ok


def install(autostart: bool) -> int:
    HOOKS_DIR.mkdir(parents=True, exist_ok=True)
    HOOK_CMD.write_text(cmd_body(), encoding="ascii", newline="")
    print(f"[ok] hook 脚本：{HOOK_CMD}")

    # 改名前的脚本留在同一目录会误导人（而且旧 hooks.json 条目就指着它），顺手删掉
    for legacy in HOOKS_DIR.glob("cursor-buddy-hook.cmd"):
        legacy.unlink(missing_ok=True)
        print(f"[ok] 清掉改名前的 {legacy.name}")

    doc = load_json(HOOKS_JSON)
    if HOOKS_JSON.exists():
        bak = HOOKS_JSON.with_suffix(f".json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(HOOKS_JSON, bak)
        print(f"[ok] 原配置已备份：{bak.name}")

    doc = strip_ours(doc)
    doc["version"] = doc.get("version", 1)
    hooks = doc.setdefault("hooks", {})
    for name in EVENTS:
        arr = hooks.get(name)
        if not isinstance(arr, list):
            arr = []
            hooks[name] = arr
        arr.append({"command": hook_command(name), "timeout": HOOK_TIMEOUT})

    tmp = HOOKS_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(HOOKS_JSON)
    print(f"[ok] 已注册 {len(EVENTS)} 个事件 → {HOOKS_JSON}")

    print("\n契约自检（stdout 必须是非空合法 JSON）：")
    passed = selftest()
    if not passed:
        print("\n[fatal] 自检失败，已自动回滚（避免 Cursor 每个工具调用都被判无效响应）")
        remove()
        return 1

    if autostart:
        add_autostart()

    print("\n下一步：完全退出 Cursor 再打开（Settings → Hooks 应能看到这些条目）。")
    return 0


def remove() -> int:
    doc = load_json(HOOKS_JSON)
    doc = strip_ours(doc)
    if doc.get("hooks"):
        HOOKS_JSON.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[ok] 已从 {HOOKS_JSON.name} 移除 AgentDeck 条目（保留你的其他 hooks）")
    else:
        if HOOKS_JSON.exists():
            HOOKS_JSON.unlink()
        print("[ok] hooks.json 已无其他内容，删除")
    for cmd in (HOOK_CMD, HOOKS_DIR / "cursor-buddy-hook.cmd"):
        if cmd.exists():
            cmd.unlink()
            print(f"[ok] 删除 {cmd.name}")
    return 0


def status() -> int:
    print(f"hooks.json : {'存在' if HOOKS_JSON.exists() else '不存在'}  {HOOKS_JSON}")
    print(f"hook 脚本  : {'存在' if HOOK_CMD.exists() else '不存在'}  {HOOK_CMD}")
    doc = load_json(HOOKS_JSON)
    hooks = doc.get("hooks") or {}
    mine = [k for k, v in hooks.items() if any(is_ours(e) for e in (v if isinstance(v, list) else [v]))]
    print(f"已注册事件 : {len(mine)} 个" + (f"  {', '.join(sorted(mine))}" if mine else ""))
    others = [k for k in hooks if k not in mine]
    if others:
        print(f"其他 hooks : {', '.join(sorted(others))}")
    lnk = startup_lnk()
    print(f"开机自启   : {'已启用' if lnk.exists() else '未启用'}  {lnk}")
    pe = packed_exe()
    print(f"打包 exe   : {'存在  ' + str(pe) if pe else '未打包  跑 bridge\\pack.cmd → dist\\Deck\\Deck.exe'}")
    return 0


# ---- 自启 ----------------------------------------------------------------
def startup_lnk() -> Path:
    appdata = Path(os.environ.get("APPDATA", ""))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "AgentDeck.lnk"


def packed_exe() -> Path | None:
    """优先用打包好的 Deck.exe，避免开机还依赖本机 Python。"""
    cands = [
        BRIDGE_DIR / "dist" / "Deck" / "Deck.exe",
        BRIDGE_DIR / "dist" / "AgentDeck" / "AgentDeck.exe",  # 旧包名兼容
        BRIDGE_DIR / "Deck.exe",
        BRIDGE_DIR / "AgentDeck.exe",
    ]
    for p in cands:
        if p.is_file():
            return p
    return None


def add_autostart() -> None:
    lnk = startup_lnk()
    packed = packed_exe()
    if packed:
        # 目录版 exe：无 Arguments，工作目录就是它自己的文件夹
        target, args, wd = packed, "", str(packed.parent)
    else:
        pyw = Path(sys.executable).with_name("pythonw.exe")
        target = pyw if pyw.exists() else Path(sys.executable)
        args = f'"{BRIDGE}"'
        wd = str(BRIDGE_DIR)
    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');"
        "$s.TargetPath='{exe}';"
        "$s.Arguments='{args}';"
        "$s.WorkingDirectory='{wd}';"
        "$s.IconLocation='{exe}';"
        "$s.Save()"
    ).format(lnk=lnk, exe=target, args=args.replace("'", "''"), wd=wd)
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        print(f"[ok] 开机自启已创建：{lnk.name} → {target}")
    except Exception as e:
        print(f"[warn] 创建自启失败：{e}\n       可手动把 {target} 放进启动项")


def main() -> int:
    ap = argparse.ArgumentParser(description="安装/卸载 AgentDeck 的 Cursor hooks")
    ap.add_argument("--remove", action="store_true", help="卸载 hooks")
    ap.add_argument("--status", action="store_true", help="查看当前状态")
    ap.add_argument("--autostart", action="store_true", help="同时设置桥接服务开机自启")
    a = ap.parse_args()
    if a.status:
        return status()
    if a.remove:
        return remove()
    return install(a.autostart)


if __name__ == "__main__":
    sys.exit(main())
