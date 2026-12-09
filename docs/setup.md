# 环境配置：从一台干净的电脑到「屏幕上出现内容」

这份文档的目标：你在**另一台 Windows 电脑**上（或者换了一个 AI agent 接手）能独立
把 AgentDeck 跑起来。按顺序做完四步就行，每步末尾都有「怎么确认这步对了」。

| 步骤 | 干什么 | 耗时 | 需要下载 |
|---|---|---|---|
| 1 | 跑起电脑端（能看到虚拟屏） | 5 分钟 | Python 依赖约 20MB |
| 2 | 装固件构建环境 | 20–40 分钟 | PlatformIO + ESP32 框架约 1.5GB |
| 3 | 生成字模 + 编译 + 烧录 | 10 分钟 | — |
| 4 | 设备配网 + 配对 | 3 分钟 | — |

> 只改电脑端（`bridge/`）可以只做第 1 步。只改界面（`firmware/src/ui.cpp`）需要 1+2+3，
> 但不需要重新配网（实测刷机不清 NVS 里的 WiFi 凭据和令牌）。

---

## 0. 你需要准备好的东西

| 项 | 说明 |
|---|---|
| 操作系统 | Windows 10/11 x64。**只能 Windows**：要读 Cursor / WorkBuddy 的本地 SQLite，还用 DPAPI 解 Cursor 的密钥 |
| 板子 | 微雪 ESP32-**C6**-Touch-AMOLED-2.16 或 ESP32-**S3**-Touch-AMOLED-2.16（双麦款）。**看丝印**，两块板固件不可互换 |
| 线 | USB-C **数据线**（很多线只供电，会表现为"设备管理器里没有 COM 口"） |
| Python | 3.10+（本机实测 3.13.2） |
| Node.js | 18+（只用于生成中文字模，一次性） |

---

## 1. 电脑端（bridge）

### 1.1 装依赖

```powershell
cd <仓库根>
python -m pip install -r bridge\requirements.txt
```

四个依赖**全部可选**，缺了只是掉功能，不会启动失败：

| 包 | 缺了会怎样 |
|---|---|
| `pyserial` | 不能用 USB 直连推帧，只剩 WiFi 链路 |
| `pystray` + `Pillow` | 没有托盘，关窗口就是退出 |
| `cryptography` | 解不开 Cursor 的本地 JWT，配额页没有 Cursor 那张卡 |

### 1.2 跑起来

```powershell
python bridge\app.py
```

会弹一个 840×526 的小窗口，上面写着三件事：局域网地址、6 位配对码（5 分钟轮换）、
已配对设备列表。**不要关这个窗口**，它就是桥接服务本身（端口 `8788`，UDP 发现 `8790`）。

第一次运行 Windows 会弹防火墙授权 —— **必须勾「专用网络」并允许**，否则：
- 设备广播 `AD_FIND_V1` 到 UDP 8790 找不到这台电脑 → 配不上对；
- 局域网里别的机器打不开虚拟屏。

### 1.3 确认这步对了

```powershell
curl http://127.0.0.1:8788/health
curl http://127.0.0.1:8788/state
```

- `/health` 返回 `{"ok": true, ...}`。
- `/state` 返回一个 JSON：里面有 `sessions`（从 Cursor / WorkBuddy / DSH 抓到的会话）、
  `quota`（三家额度）。**空数组是正常的** —— 说明这三个 agent 当前没有活着的会话。

打开 `http://127.0.0.1:8788/` 就是网页虚拟屏，和真机像素级同构。没板子也能改 UI：
它和 `firmware/src/ui.cpp` 是同一套版式的两份实现，**改一边必须改另一边**。

> 抓包/调试用：`AGENTDECK_LINK_DEBUG=1 python bridge\app.py` 会把每次推送打成日志。

---

## 2. 固件构建环境（PlatformIO + pioarduino）

### 2.1 装 PlatformIO Core

```powershell
python -m pip install -U platformio
pio --version          # 本机实测 Core 6.2.0
```

### 2.2 关键：用独立的 core 目录

```powershell
setx PLATFORMIO_CORE_DIR "%USERPROFILE%\.pio-core-c3"
```

**为什么必须单独一个目录**：pioarduino 平台安装时会把 `platforms/espressif32`
整个替换掉，触发 Windows 的批量删除保护而失败（design.md §15 坑 2）。仓库里的
`firmware/build.cmd`、`firmware/flash.cmd` 已经默认指向 `%USERPROFILE%\.pio-core-c3`，
`firmware/scripts/inject_toolchain.py` 也按这个变量找工具链，所以设一次就够了。

### 2.3 编译（第一次会拉 1.5GB，慢）

```powershell
firmware\build.cmd
```

它等价于：

```powershell
cd <仓库根>
python -m platformio run -d firmware -e amoled216
```

**`-e amoled216` 不能省。** 不带 `-e` 时 PlatformIO 会把两个 env 都构建一遍，而
`flash.cmd` 会把最后一个（S3 的镜像）刷到 C6 上，报
`This chip is ESP32-C6, not ESP32-S3. Wrong chip argument?` —— 白等 4 分钟。

### 2.4 五个已知的坑（按踩到的顺序）

先直接跑 2.3，报错再对号入座。

| # | 现象 | 根因 | 处理 |
|---|---|---|---|
| 1 | `esp32-hal-periman.h` 找不到 | 官方 `espressif32` 平台最高只到 core 2.0.17，GFX 1.6+ 要 core 3.x | `platformio.ini` 已固定 pioarduino `55.03.33`（= core 3.3.3，与微雪官方一致），别改回官方平台 |
| 2 | 装平台时批量删除被拦 | 平台替换触发删除配额 | `PLATFORMIO_CORE_DIR` 指独立目录（2.2） |
| 3 | `Failed to install Python dependencies` | GitHub 拉 `platformio-core` zip 超时 | 挂代理/手动下 zip，再 `uv pip install <本地zip>` 装进 `<core>\penv` |
| 4 | `'xtensa-esp32s3-elf-g++' 不是内部或外部命令` / `riscv32-esp-elf-g++` 找不到 | 工具链包的二进制被静默跳过（只剩元数据），且包注册被跳过 → 不进 PATH | 手动下工具链（xtensa **396MB**、riscv32）解压到 `<core>\packages\toolchain-*\`；`scripts/inject_toolchain.py` 会在构建前把 bin 目录注入 PATH |
| 5 | `lv_conf.h: No such file` | LVGL 默认去 `libdeps/lv_conf.h` 找 | `build_flags` 里已有 `-DLV_CONF_INCLUDE_SIMPLE -Iinclude`（指向 `firmware/include/lv_conf.h`） |

坑 4 之后可能还差一步：`<core>\platforms\espressif32\` 里有两处本地补丁（平台重装会丢）：

1. `platform.py` 的 `install_tool()` 前置一个分支：包目录里已有 `.piopm` 就直接注册路径
   并返回 `True`，跳过网络安装和版本校验（否则 scons 的版本号 4.41101 vs 4.40801 会被
   判成不匹配，然后无限重装）。
2. `builder/penv_setup.py`：依赖复检失败降级为 warning（Git Bash / MSYS 下 pip 会直接
   拒绝运行，"MSys/Mingw is not supported"，跟工具链无关）。

### 2.5 确认这步对了

`firmware\build.cmd` 末尾出现：

```
RAM:   [==        ]  ...
Flash: [======    ]  ...
SUCCESS
EXIT=0
```

产物在 `firmware\.pio\build\amoled216\firmware.bin`（约 700KB）。

---

## 3. 字模 + 烧录

### 3.1 生成中文字模（**第一次必做**）

`firmware/src/fonts/*.c` 不入库（约 15MB，且字模版权随 Windows 系统字体），
所以新克隆的仓库第一次链接会报 `undefined reference to cb_cjk_12` 之类。

```powershell
firmware\gen_fonts.cmd
```

它跑五遍 `tools/gen_cjk_font.py --size 12|14|16|18|20`，用 `node tools/node_modules/lv_font_conv`
（已随仓库提供，**不用 `npm i`**）从 `C:\Windows\Fonts\Deng.ttf`（缺了退 `msyh.ttc`、`simhei.ttf`）
生成 GB2312 一级字库 + 符号区。五档字号对应 `fonts.h` 里的 `font_mix_12/14/16/18/20()`，
**少一档就链接不过**。

### 3.2 烧录

板子进下载模式：**按住 BOOT → 点一下 RESET → 松开 BOOT**。（C6 上电即进下载模式，
通常不用按。）

```powershell
firmware\flash.cmd COM7        # ESP32-C6 板
firmware\flash.cmd COM7 s3     # ESP32-S3 板
```

正常输出最后是 `SUCCESS` + `Took ~80 seconds`。

> **两个必须知道的点**
> 1. 脚本里设了 `PYTHONIOENCODING=utf-8` / `PYTHONUTF8=1`。手动敲命令时也要设，
>    否则 esptool 的方块进度条在 GBK 控制台上抛 `UnicodeEncodeError`，上传会**卡在
>    "Uploading stub flasher..."** 再也不动。
> 2. 端口被占用是最常见的失败：先关掉 Arduino IDE 串口监视器、PlatformIO monitor、
>    以及任何正在读 COM 的脚本（本项目 `.testenv\grab_dump_warm.py` 也算）。

### 3.3 确认这步对了

```powershell
python -c "import serial;s=serial.Serial('COM7',115200,timeout=1);print(s.readline())"
```

或者直接看板子：开机约 2 秒后出现配对页 / 上次停的那一页。
串口还会打一行 LVGL 堆余量，**`free` 不要低于 8K**：

```
[ui] LVGL mem used 81824 / 98304 free 16480 biggest 16468 frag 1%
```

（`LV_MEM_SIZE` 是 `firmware/include/lv_conf.h` 里的 96KB。这一屏的控件全是开机就建好的，
所以启动后的数字就是峰值 —— 加页面/加控件后如果 free 掉到 8K 以下，得先调大这个值。）

### 3.4 以后升级：不用插线（OTA）

第一次刷完之后，改固件只有两步：

```powershell
cd firmware
.\build.cmd          # 编译；桥接会自动认出新的 firmware.bin（大小+mtime 变了）
```

然后在板子上滑到 **Settings**，点 **Update firmware** 那一行。进度条走完设备自己重启，
状态会变成 `up to date`。

原理：设备反过来从电脑拉 `http://<电脑IP>:8788/fw.bin`（桥接把
`firmware/.pio/build/amoled216/firmware.bin` 直接挂在这个路由上）。所以：

- 板子和电脑要**同一个局域网**，电脑端应用得在跑（不在时那行显示 `no computer`）；
- **不会自动升级**：电脑重编译不会偷偷刷屏，永远要在屏上点一下；
- 刷坏了怎么办：长按 KEY 关机、按住 BOOT 再上电进下载模式，USB 重刷一次就回来
  （`Update.end()` 校验不过不会切分区，正常断网不会变砖）。

串口验证（不想去点屏幕时）：`#ota` 等同于点一下那一行，日志长这样：

```
[ota] GET 200 len 4201568
[ota] ok -> restart
```

---

## 4. 配网 + 配对

### 4.1 配网（设备第一次开机 / 换了 WiFi）

设备连不上已存的 WiFi 时会自己开热点，屏幕和串口都会显示：

```
[net] ap Deck-4648  192.168.4.1
```

热点名是 `Deck-` + MAC 后两字节；默认密码 **`buddy1234`**（固件写死，不是你家 WiFi 密码）。

1. 手机或电脑连这个热点（密码 `buddy1234`）；
2. 在屏上扫局域网热点、输密码（或浏览器开 `http://192.168.4.1`，若固件仍带配网页）；
3. 设备连上你的局域网后，串口打 `[net] sta up 192.168.x.x`。

> 只支持 **2.4GHz**（ESP32-C6/S3 的射频没有 5GHz）。5GHz-only 的 SSID 会表现为
> "输对了密码也连不上"。
>
> 想换 WiFi：设备设置页有「重新配网」，会清掉 `ssid/pwd` 再开热点。

### 4.2 配对

方向是**电脑出码、设备输码**：

```
设备 ──UDP 广播 "AD_FIND_V1"──▶ 8790（电脑应答 {name, ip, port}）
设备 ──POST /pair/claim {code, device}──▶ 电脑校验 → 发令牌
```

1. 电脑窗口上那 6 位码（5 分钟轮换）；
2. 设备配对页输码（点数字键盘，勾确认）；
3. 成功后设备自动跳到 **Quota** 页，电脑窗口的设备列表出现这台设备（在线 = 绿点）。

设备**不需要知道电脑 IP**：电脑在 claim 的时候从 socket 来源拿到设备 IP，之后主动推。
所以两边只要在同一个子网、且电脑的 UDP 8790 没被防火墙挡住。

### 4.3 确认整条链路通了

```powershell
curl http://127.0.0.1:8788/devices
```

应能看到你的设备（`id` / `ip` / `online: true` / `tokenHash`）。设备上 Tasks 页应该
开始出现会话，Quota 页出现三张卡。

---

## 5. 日常改动后的验证套路

| 改了什么 | 怎么验证 |
|---|---|
| `bridge/*.py` | 重启 `python bridge\app.py`；`curl /state`；打开虚拟屏 |
| `bridge/virtual_screen.html` | 浏览器刷新即可（`node --check` 先过一遍语法） |
| `firmware/src/ui.cpp` | **同时改** `virtual_screen.html` → `build.cmd` → `flash.cmd` |
| 版面/坐标 | 烧进去后 `#dump`，看控件树 + 坐标（见下） |

**屏幕上没有截图能力**（QSPI 屏只写不读），所以验证版面靠串口 dump：

```powershell
# 打开 COM 口会让设备复位（DTR/RTS），必须等它启动完再抓，否则抓到的是开机空界面
python .testenv\grab_dump_warm.py COM7 out.txt 16
```

它先空等 16 秒，再往串口写 `#dump`（`firmware/src/main.cpp` 的 `poll_serial()` 只认这一个
命令），把当前控件树连坐标一起打出来。越界、重叠、字号太小都能从坐标直接算出来。

---

## 6. 故障排查

| 现象 | 大概是什么 |
|---|---|
| 窗口起来了，`/state` 里 `sessions` 一直空 | 三个 agent 确实没在跑；或 Cursor / WorkBuddy / DSH 的本地库路径不对（`quota.py` 里是硬编码的 `%APPDATA%` / `%USERPROFILE%` 路径） |
| 设备连上 WiFi 了，但配不上对 | 防火墙挡了 UDP 8790；或设备在另一个子网（例如路由器开了访客网络/AP 隔离） |
| 配对成功但设备一直 OFFLINE | 电脑换了网络/设备 IP 变了；电脑窗口里删掉设备重新配对（推送目标地址在配对时固定下来） |
| 设备反复重启 / 开机花屏 | 固件与板子不匹配（C6 镜像刷进 S3 或反之）。重新按丝印选 env 烧 |
| 开机后界面空白、日志 `LVGL mem used` 接近 98304 | LVGL 堆爆了，调大 `lv_conf.h` 的 `LV_MEM_SIZE` |
| 中文显示成空格 | 字模没生成（§3.1），或某处直接用了 `&lv_font_montserrat_*` 而不是 `font_mix_*()` |
| 上传卡在 `Connecting...` | 没进下载模式 / 线只供电 / 端口被占 |
| 上传卡在 `Uploading stub flasher...` | 没设 `PYTHONIOENCODING=utf-8`（GBK 控制台炸在进度条上） |

---

## 7. 交接清单（换电脑 / 换 agent 时按这个问）

1. `python bridge\app.py` 起得来吗？`/health` 通吗？
2. `firmware\build.cmd` 能 `SUCCESS` 吗？（不能就先查 §2.4 五个坑）
3. `firmware\gen_fonts.cmd` 跑过吗？（`firmware/src/fonts/` 里有 5 个 `.c`）
4. 板子是 C6 还是 S3？（丝印）刷的是哪个 env？
5. 设备配上网了吗？`/devices` 里有 `online: true` 吗？

改代码之前请先读 `AGENTS.md`（不变量与陷阱）和 `docs/design.md`（每个决定的原因）。
