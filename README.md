# AgentDeck

一块 2.16 英寸的桌面小屏，把**电脑上那三个 AI 在干什么**摊在桌角：

- 哪个会话在跑、哪个在**等你确认**、哪个已经干完；
- Cursor / WorkBuddy / DeepSeek Harness 的**额度还剩多少**；
- A 股指数 + 自选行情（自选在电脑上管，屏上只展示）；
- 顺手带**喝水提醒**（电脑关了也照常工作）；
- 改完固件在设置页**点一下就升级**，不用再插线；按键息屏、长按关机。

屏幕是微雪（Waveshare）2.16" AMOLED 480×480 圆角方屏，ESP32 主控；
电脑端是一个 Python 桌面应用：左边虚拟屏预览，右边 **连接 / 自选 / 页面** 三个管理 Tab，
背后跑 HTTP 桥接（默认 `8788`），把状态推给设备。

> 设备是**纯 server**：它不主动连电脑，电脑按设备 IP 推。这样电脑休眠/换网络
> 不会在设备上留下「永久连接失败」的死循环。  
> **管理在应用、设备只展示**——自选、页序、home 都在电脑上改；设备保留配对、WiFi、
> 亮度、OTA、Forget WiFi、Reboot。

| 喝水 | 股票 | 额度 |
|---|---|---|
| ![water](docs/screens/water.png) | ![stocks](docs/screens/stocks.png) | ![quota](docs/screens/quota-live.png) |

| 任务 | 设备 | 设置 |
|---|---|---|
| ![tasks](docs/screens/tasks-list.png) | ![devices](docs/screens/devices.png) | ![settings](docs/screens/settings.png) |

## 设备页面（左右滑动）

默认顺序如下；可在桌面应用「页面」Tab 里显隐、调序、设 home。**SETTINGS 始终钉在末尾**，关不掉。

| 默认 # | 页面 | 说明 |
|---|---|---|
| 0 | **Water** | 点一下记一杯，杯数当天累计、落 NVS；**按住约 0.7 秒清零**；到点自动滑到这一页 |
| 1 | **Stocks** | 上证 / 深成指数 + 自选列表；点一只看分时 / 日 K（昨收为 0 轴） |
| 2 | **Quota** | 三张卡：Cursor、WorkBuddy、DeepSeek Harness 的余额/已用（**默认 home**） |
| 3 | **Tasks** | 会话列表，按 agent 图标区分；`Needs you` 在等确认，`Working` 在跑 |
| 4 | **Devices** | 本机 WiFi、地址、电量、已连电脑名等 |
| 5 | **Settings** | 亮度、**固件升级**、Forget WiFi / Reboot、关于（喝水间隔改在电脑「页面」Tab） |

页序存在电脑 `%APPDATA%\AgentDeck\pages.json`，随状态帧 `st.pg` / `st.ph` 推到设备；
设备 NVS 缓存最近一次，断网仍可按上次版式滑动。

## 桌面管理端

```powershell
python bridge\app.py          # 开发
bridge\pack.cmd               # 打成 dist\AgentDeck\AgentDeck.exe（含应用图标）
```

应用图标是暖彩变形 **D**（`bridge/assets/app_icon.*`，可用 `python bridge\gen_app_icon.py` 重生成）。
窗口是 **左屏右控**：左边点开 480×480 虚拟屏预览（Edge `--app`），右边三个 Tab 管连接、自选和页序。

| 连接 | 自选 | 页面 |
|---|---|---|
| ![admin-connect](docs/screens/admin-connect.png) | ![admin-stocks](docs/screens/admin-stocks.png) | ![admin-pages](docs/screens/admin-pages.png) |

| Tab | 做什么 |
|---|---|
| **连接** | 局域网 / 本机地址（点一下复制）、6 位配对码与倒计时、换码、已配对设备列表与解除；打开虚拟屏预览 |
| **自选** | 搜索代码/名称添加、列表上移/下移/删除；屏上股票页顺序即这里的顺序 |
| **页面** | 喝水提醒间隔（`st.we` 推设备）、勾选功能页、上下调序、设 home；SETTINGS 灰底钉尾不可关；保存后下一帧推到设备 |

虚拟屏与真机**像素级同构**（`bridge/virtual_screen.html`）：改固件 UI 必须同步改它。
没有板子也能靠预览调版式。`8788` 网页仍可手开，只作开发旁路，日常管理走应用窗口即可。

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

- `bridge/app.py` — tkinter 管理壳（左虚拟屏 + 三 Tab）+ 托盘，`python app.py` 的入口
- `bridge/gen_app_icon.py` / `assets/app_icon.*` — 应用图标（exe / 任务栏 / 托盘）
- `bridge/agentdeck_bridge.py` — HTTP 服务（`/state` `/pages` `/stocks` `/devices` `/pair/*`）、串口推送、推送调度
- `bridge/pages.py` — 屏幕滑动页版式（`pages.json` → `st.pg` / `st.ph`；默认 home=`quota`）
- `bridge/stock_quotes.py` — A/ETF 行情、自选配置、分时/日 K 序列
- `bridge/water.py` — 喝水提醒间隔（`water.json` → `st.we`）；杯数仍只在设备 NVS
- `bridge/quota.py` — 从 Cursor 本地库解 JWT 拉额度；`dsh_tasks.py` / `wb_tasks.py` — 读 DSH、WorkBuddy 会话状态
- `bridge/virtual_screen.html` — 1:1 网页虚拟屏（改固件 UI 必须同步改它）
- `firmware/src/ui.cpp` — 全部界面（功能页 + SETTINGS + 详情/时钟/配对覆盖层）
- `firmware/src/net.cpp` — 设备侧 HTTP server、WiFi 配网、NVS 存取
- `firmware/src/proto.cpp` — 电脑推进来的 `st` 短键 JSON 解析（含 `pg`/`ph`/`we`）

## 文档

- **[docs/setup.md](docs/setup.md)** — 环境配置：新机器从零到能编译、能烧录、能配对
- **[docs/design.md](docs/design.md)** — 设计决策与踩过的坑（含 LVGL、字体、配对协议细节）
- **[docs/superpowers/specs/2026-12-09-bridge-admin-display-design.md](docs/superpowers/specs/2026-12-09-bridge-admin-display-design.md)** — 管理在应用、设备只展示
- **[AGENTS.md](AGENTS.md)** — 给接手的 AI agent 看的：不变量、验证套路、已知陷阱

## 已知限制

- 只在 Windows 上跑（要读 Cursor / WorkBuddy 的本地 SQLite，还用了 DPAPI 解密钥）。
- 固件两份目标：`amoled216`（ESP32-C6）和 `amoled216s3`（ESP32-S3R8）。两块板长得
  几乎一样但固件**不可互换**，刷之前看丝印。
- `firmware/src/fonts/*.c` 是生成物（约 15MB），不入库；首次构建前先跑 `firmware\gen_fonts.cmd`。
- OTA 要求电脑和板子在同一局域网、且电脑端应用在跑；跨网段/只连 AP 时拉不到固件。
- 喝水**间隔**以电脑 `water.json` 为准推到设备；**杯数**仍只在设备本地记。SETTINGS 不再改间隔，避免双入口。

## 许可证

[MIT](LICENSE) © 2026 luoromeo —— 随便用、随便改，保留版权声明即可。

仓库里还带着几份第三方代码，各自遵守自己的许可证：

- `firmware/tools/node_modules/lv_font_conv/`（字模生成器，MIT，自带 `LICENSE`）——
  为了新机器不用联网 `npm i` 才入库的；
- 固件依赖（LVGL、XPowersLib、Arduino_GFX 等）由 PlatformIO 按 `lib_deps` 拉取，不入库；
- `firmware/src/fonts/*.c` 由本机系统字体（微软雅黑/等线）生成，**不入库**，
  因为字模版权随字体走。你自己生成的那份只在本机用。
