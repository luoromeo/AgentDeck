# AgentDeck

一块 2.16 英寸的桌面小屏，把**电脑上那三个 AI 在干什么**摊在桌角：

- 哪个会话在跑、哪个在**等你确认**、哪个已经干完；
- Cursor / WorkBuddy / DeepSeek Harness 的**额度还剩多少**；
- 顺手带两个自己的小功能：**番茄钟**和**喝水提醒**（电脑关了也照常工作）；
- 顶栏顺手显示**电池余量和充电状态**；改完固件**在设置页点一下就升级**，
  不用再插线；按键息屏、长按关机。

屏幕是微雪（Waveshare）2.16" AMOLED 480×480 圆角方屏，ESP32 主控；
电脑端是一个 Python 桌面应用（一个小窗口显示局域网地址 + 配对码 + 托盘图标），
在同一台机器上跑一个 HTTP 桥接服务（默认 `8788`），把状态推给设备。

> 设备是**纯 server**：它不主动连电脑，电脑按设备 IP 推。这样电脑休眠/换网络
> 不会在设备上留下"永久连接失败"的死循环。

| 喝水 | 番茄钟 | 额度 |
|---|---|---|
| ![water](docs/screens/water.png) | ![pomo](docs/screens/pomo-run.png) | ![quota](docs/screens/quota-live.png) |

| 任务 | 设备 | 设置 |
|---|---|---|
| ![tasks](docs/screens/tasks-list.png) | ![devices](docs/screens/devices.png) | ![settings](docs/screens/settings.png) |

## 六个页面（左右滑动，logo 下的小点指示位置）

| # | 页面 | 说明 |
|---|---|---|
| 0 | **Water** | 点一下记一杯，杯数当天累计、落 NVS 断电不丢；**按住 0.7 秒清零**；到点自动滑到这一页 |
| 1 | **Pomodoro** | 25 分钟专注 / 5 分钟休息，点一下开始、**按住 0.7 秒**重置 |
| 2 | **Quota** | 三张卡：Cursor、WorkBuddy、DeepSeek Harness 的余额/已用 |
| 3 | **Tasks** | 会话列表，按 agent 分组；`NEEDS YOU` 在等确认，`WORKING` 在跑 |
| 4 | **Devices** | 已配对设备、在线状态、解绑 |
| 5 | **Settings** | 亮度、喝水间隔、**固件升级**、配对码、重启/清除 |

## 快速开始（电脑端）

```powershell
python bridge\app.py
```

窗口会告诉你三件事：局域网地址（`http://<你的IP>:8788`）、6 位配对码、已配对设备。
点「浏览器打开」能先看一个和硬件**像素级同构**的网页虚拟屏，没有板子也能玩。

固件的编译烧录、以及**换一台电脑怎么从零把环境搭起来**，见
**[docs/setup.md](docs/setup.md)**。

## 固件升级（OTA，不用插线）

第一次当然还是要插 USB 刷（见 `docs/setup.md`）；之后改固件只要：

1. `cd firmware` → `.\build.cmd`（重新编译，桥接会自动认出新的 `firmware.bin`）；
2. 板子滑到 **Settings**，点 **Update firmware** 那一行；
3. 进度条走完、设备自己重启，状态变 `up to date`。

设备是**自己从电脑拉**固件（`http://<电脑IP>:8788/fw.bin`），所以要同一个局域网、
电脑端应用在跑。桥接不在时那一行显示 `no computer`，其它功能照常。

**不会自动升**：电脑重编译不会偷偷刷屏，永远由你在屏上点一下。

## 结构

```
bridge/     PC 端：桌面窗口、桥接服务、虚拟屏网页、各 agent 的采集器
firmware/   ESP32 固件：PlatformIO + Arduino + LVGL 8.4
docs/       设计文档（design.md）、环境配置（setup.md）、截图
```

- `bridge/app.py` — tkinter 窗口 + 托盘，`python app.py` 的入口
- `bridge/agentdeck_bridge.py` — HTTP 服务（`/state` `/event` `/devices` `/pair/*`）、串口推送、推送调度
- `bridge/quota.py` — 从 Cursor 本地库解 JWT 拉额度；`dsh_tasks.py` / `wb_tasks.py` — 读 DSH、WorkBuddy 的会话状态
- `bridge/virtual_screen.html` — 1:1 网页虚拟屏（改固件 UI 必须同步改它）
- `firmware/src/ui.cpp` — 全部界面（六个 tile 页 + 详情/时钟/配对三个覆盖层）
- `firmware/src/net.cpp` — 设备侧 HTTP server、WiFi 配网、NVS 存取
- `firmware/src/proto.cpp` — 电脑推进来的 `st` 短键 JSON 解析

## 文档

- **[docs/setup.md](docs/setup.md)** — 环境配置：新机器从零到能编译、能烧录、能配对
- **[docs/design.md](docs/design.md)** — 设计决策与踩过的坑（含 LVGL、字体、配对协议细节）
- **[AGENTS.md](AGENTS.md)** — 给接手的 AI agent 看的：不变量、验证套路、已知陷阱

## 已知限制

- 只在 Windows 上跑（要读 Cursor / WorkBuddy 的本地 SQLite，还用了 DPAPI 解密钥）。
- 固件两份目标：`amoled216`（ESP32-C6）和 `amoled216s3`（ESP32-S3R8）。两块板长得
  几乎一样但固件**不可互换**，刷之前看丝印。
- `firmware/src/fonts/*.c` 是生成物（约 15MB），不入库；首次构建前先跑 `firmware\gen_fonts.cmd`。
- OTA 要求电脑和板子在同一局域网、且电脑端应用在跑；跨网段/只连 AP 时拉不到固件。

## 许可证

[MIT](LICENSE) © 2026 luoromeo —— 随便用、随便改，保留版权声明即可。

仓库里还带着几份第三方代码，各自遵守自己的许可证：

- `firmware/tools/node_modules/lv_font_conv/`（字模生成器，MIT，自带 `LICENSE`）——
  为了新机器不用联网 `npm i` 才入库的；
- 固件依赖（LVGL、XPowersLib、Arduino_GFX 等）由 PlatformIO 按 `lib_deps` 拉取，不入库；
- `firmware/src/fonts/*.c` 由本机系统字体（微软雅黑/等线）生成，**不入库**，
  因为字模版权随字体走。你自己生成的那份只在本机用。
