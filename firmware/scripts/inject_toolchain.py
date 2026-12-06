"""
把交叉工具链目录注入构建环境的 PATH。

为什么需要这个：pioarduino 平台在 Windows 上装包失败时，包目录虽然被我们
手动补齐（见 docs/design.md §15），但 PlatformIO 的包注册流程被跳过，编译器
目录不会自动进 PATH，于是 SCons 报 "'xtensa-esp32s3-elf-g++' 不是内部或外部
命令"。这里在构建开始前无条件补一次，位置固定在 PLATFORMIO_CORE_DIR 下，
跟包目录同级，换机器只需改环境变量。

板子从 S3 换成 C6 之后，编译器也从 xtensa 换成 riscv32 —— 两个都探，
探到哪个补哪个（C6 是 riscv32-esp-elf）。
"""

Import("env")  # noqa: F821  (SCons 注入)

import os
from pathlib import Path

# (包目录, 子目录候选, 用来判断的编译器名)
CANDIDATES = [
    ("toolchain-riscv32-esp", ("riscv32-esp-elf/bin", "bin"), "riscv32-esp-elf-g++.exe"),
    ("toolchain-xtensa-esp-elf", ("xtensa-esp-elf/bin", "bin"), "xtensa-esp32s3-elf-g++.exe"),
]


def _find(pkg_name: str, subs: tuple[str, ...], probe: str) -> Path | None:
    core = os.environ.get("PLATFORMIO_CORE_DIR")
    roots = [Path(core)] if core else []
    roots.append(Path.home() / ".platformio")

    for root in roots:
        pkg = root / "packages" / pkg_name
        for sub in subs:
            cand = pkg / sub
            if (cand / probe).exists():
                return cand
    return None


found = []
for pkg_name, subs, probe in CANDIDATES:
    bin_dir = _find(pkg_name, subs, probe)
    if bin_dir:
        # SCons 用 env["ENV"]["PATH"] 派生给子进程，两个都补上最稳妥
        env.PrependENVPath("PATH", str(bin_dir))
        env["ENV"]["PATH"] = str(bin_dir) + os.pathsep + env["ENV"].get("PATH", "")
        found.append(bin_dir.name)
        print(f"[inject_toolchain] PATH += {bin_dir}")

if not found:
    print("[inject_toolchain] 警告：未找到 riscv32/xtensa 工具链，编译可能失败")
