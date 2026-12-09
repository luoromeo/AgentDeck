# Deck

> 仓库仍叫 [AgentDeck](https://github.com/luoromeo/AgentDeck)；产品对外名称是 **Deck**。

一块 2.16" 桌面小屏，把电脑上三个 AI（Cursor / WorkBuddy / DeepSeek Harness）
在干什么、额度还剩多少摊在桌角，顺带 A 股行情和喝水提醒。

**硬件**（微雪 Waveshare，两款固件不可互换）：

| 板型 | 丝印 | 本仓库 env | 说明 |
|---|---|---|---|
| [ESP32-C6-Touch-AMOLED-2.16](https://www.waveshare.com/esp32-c6-touch-amoled-2.16.htm) | **C6** | `amoled216` | 默认目标；无 PSRAM |
| [ESP32-S3-Touch-AMOLED-2.16](https://www.waveshare.com/esp32-s3-touch-amoled-2.16.htm) | **S3** | `amoled216s3` | 双麦款；8MB PSRAM |

都是 480×480 QSPI AMOLED（CO5300）+ 电容触摸。Wiki：[C6](https://docs.waveshare.net/ESP32-C6-Touch-AMOLED-2.16/) · [S3](https://docs.waveshare.com/ESP32-S3-Touch-AMOLED-2.16)。

电脑端是 Windows 桌面应用（桥接默认 `8788`），**主动把状态推给设备**——设备是纯
HTTP server，不反连电脑，所以休眠 / 换网络不会在屏上留下「永久连不上」。

> **管理在应用、设备只展示**：自选、页序、home、喝水间隔都在电脑上改；
> 设备保留配对、WiFi、亮度、点一下 OTA、Forget WiFi、Reboot。

最新安装包：[Releases](https://github.com/luoromeo/AgentDeck/releases)（当前 `v0.3.1`）。

| 喝水 | 股票 | 额度 |
|---|---|---|
| ![water](docs/screens/water.png) | ![stocks](docs/screens/stocks.png) | ![quota](docs/screens/quota-live.png) |

| 任务 | 设备 | 设置 |
|---|---|---|
| ![tasks](docs/screens/tasks-list.png) | ![devices](docs/screens/devices.png) | ![settings](docs/screens/settings.png) |

---

## 5 分钟上手（Release）

适合：手里已有上面两款板之一、想先跑起来。还要 Windows 10/11 x64、USB-C **数据线**、
同一局域网（2.4GHz Wi‑Fi）。

### 1. 下载

打开 [Releases](https://github.com/luoromeo/AgentDeck/releases/latest)，下载：

| 文件 | 用途 |
|---|---|
| `*-windows-x64.zip` | 电脑端（整包解压后运行 **`Deck.exe`**） |
| `*-firmware-amoled216-c6.bin` | **ESP32-C6-Touch-AMOLED-2.16**（丝印 C6） |
| `*-firmware-amoled216s3.bin` | **ESP32-S3-Touch-AMOLED-2.16**（丝印 S3，双麦） |

两块板外形几乎一样，固件**不可互换**——先看丝印再下 bin。  
（`v0.3.1` 的 zip 里若仍是旧名 `AgentDeck.exe`，用下一版 Release；从源码 `bridge\pack.cmd` 打出来已是 `Deck.exe`。）

### 2. 首次 USB 刷固件

进下载模式：**按住 BOOT → 点一下 RESET → 松开 BOOT**。设备管理器里应出现
`COMx`（没有口多半是「只供电」的线）。

本机已装 Python + `esptool` 时（没有就 `pip install esptool`）：

```powershell
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'   # GBK 控制台必设，否则上传卡住
# C6：
python -m esptool --chip esp32c6 -p COM7 write_flash 0x10000 .\AgentDeck-0.3.1-firmware-amoled216-c6.bin
# S3：把 chip 换成 esp32s3，bin 换成 amoled216s3 那份
```

把 `COM7` 换成你的口。从源码一键刷（会编译）见 [docs/setup.md §3](docs/setup.md)。

### 3. 跑电脑端

解压 zip，**整个文件夹一起留着**，双击 `Deck.exe`（不要只拷单个 exe）。

第一次 Windows 会问防火墙——**勾「专用网络」并允许**。否则设备 UDP 发现
（`8790`）找不到这台电脑，配对会失败。

### 4. 配对

1. 板子开机进配对页，扫描到你的电脑后选中，输入管理窗「连接」Tab 上的 **6 位配对码**；
2. 成功后窗里「已配对设备」应显示 **online**，屏上开始刷额度 / 任务等。

没板子也可先玩：窗口左侧点开虚拟屏预览（和真机像素级同构）。

---

## 日常怎么用

### 电脑：左屏右控

| 连接 | 自选 | 页面 |
|---|---|---|
| ![admin-connect](docs/screens/admin-connect.png) | ![admin-stocks](docs/screens/admin-stocks.png) | ![admin-pages](docs/screens/admin-pages.png) |

| Tab | 做什么 |
|---|---|
| **连接** | 局域网地址（点复制）、配对码与倒计时、换码、已配对设备 / 解除；打开虚拟屏 |
| **自选** | 搜代码或名称添加；上移 / 下移 = 屏上股票列表顺序；删除 |
| **页面** | 喝水提醒间隔；勾选功能页、调序、设 **首页**；SETTINGS 钉尾不可关 |

关窗口会藏到托盘（右键可退出）。配置仍在 `%APPDATA%\AgentDeck\`（目录名未改，避免丢配对）。

### 屏幕

- **左右滑**翻页；默认落地页是 **额度**（可在「页面」Tab 改 home）。
- **喝水**：点一下 +1 杯；**按住约 0.7 秒清零**；到点会自动滑到这一页。
- **股票**：看指数 + 自选；**点一只**看分时 / 日 K（昨收为 0 轴）。
- **任务**：按 agent 图标区分；`Needs you` = 在等你确认，`Working` = 在跑。
- **设置**：亮度、**Update firmware**（点一下才升）、Forget WiFi / Reboot。

---

## 设备页面一览

默认顺序如下；可在「页面」Tab 显隐、调序、设 home。**SETTINGS 始终钉在末尾**。

| # | 页面 | 说明 |
|---|---|---|
| 0 | Water | 记杯 / 长按清零；到点提醒 |
| 1 | Stocks | 指数 + 自选；点进分时 / 日 K |
| 2 | Quota | Cursor / WorkBuddy / DSH 额度（**默认 home**） |
| 3 | Tasks | 会话列表 |
| 4 | Devices | WiFi、地址、电量、已连电脑 |
| 5 | Settings | 亮度、OTA、Forget WiFi、Reboot、关于 |

页序随状态帧推到设备；断网时设备用 NVS 里上次的版式继续滑。

---

## 以后升级固件（OTA，不用插线）

第一次仍要 USB；之后：

1. 电脑端在跑，且和板子同一局域网（Release 解压运行即可；开发则 `build.cmd` 后桥接会挂上新 `firmware.bin`）；
2. 屏滑到 **Settings**，点 **Update firmware**；
3. 进度走完，设备重启，显示 `up to date`。

设备**自己拉** `http://<电脑IP>:8788/fw.bin`。桥接不在时显示 `no computer`。

**不会自动升**——重编译或换包不会偷偷刷屏，必须你在屏上点一下。

---

## 从源码开发

```powershell
python -m pip install -r bridge\requirements.txt
python bridge\app.py              # 开发跑窗口 + 桥接
bridge\pack.cmd                   # 打 dist\Deck\Deck.exe
firmware\build.cmd                # 编 C6；加 -e amoled216s3 编 S3
firmware\flash.cmd COM7           # 烧录；S3 板第二参数加 s3
```

从零装 PlatformIO、字模、坑位说明：**[docs/setup.md](docs/setup.md)**。

```
bridge/     桌面窗口、HTTP 桥接、虚拟屏、各 agent 采集
firmware/   ESP32 固件（PlatformIO + LVGL 8.4）
docs/       setup / design / 截图
```

改 `firmware/src/ui.cpp` 必须同步 `bridge/virtual_screen.html`（两套同构版式）。

---

## 已知限制

- **仅 Windows**（要读 Cursor / WorkBuddy 本地库，并用 DPAPI 解密钥）。
- C6 / S3 固件不可互换；刷之前看丝印。
- `firmware/src/fonts/*.c` 不入库，源码构建前先 `firmware\gen_fonts.cmd`。
- OTA 要同局域网且电脑端在跑。
- 喝水**间隔**以电脑为准推送；**杯数**只在设备 NVS。

## 文档

- [docs/setup.md](docs/setup.md) — 新机器从零编译、烧录、配对
- [docs/design.md](docs/design.md) — 设计决策与坑
- [AGENTS.md](AGENTS.md) — 给接手 AI 的不变量与验证套路

## 许可证

[MIT](LICENSE) © 2026 luoromeo

第三方：`firmware/tools/node_modules/lv_font_conv/`（MIT，为免 `npm i` 入库）；
固件依赖由 PlatformIO 拉取；字模由本机系统字体生成、**不入库**。
