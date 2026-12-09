# AGENTS.md — 给接手的 AI agent

你先读这个，再读 `docs/design.md`（每个设计决定的原因都在里面），
环境从零搭起来看 `docs/setup.md`。

## 这是什么

产品对外名 **Deck**（仓库仍叫 AgentDeck）。一块 480×480 的桌面小屏
（微雪 [ESP32-C6](https://www.waveshare.com/esp32-c6-touch-amoled-2.16.htm) /
[S3](https://www.waveshare.com/esp32-s3-touch-amoled-2.16.htm)-Touch-AMOLED-2.16
+ LVGL 8.4；env `amoled216` / `amoled216s3`），显示电脑上三个 AI agent
（Cursor / WorkBuddy / DeepSeek Harness）在干什么、额度还剩多少，外加 A 股行情
和喝水提醒。电脑端是 Python 桌面应用（tkinter 窗口 + HTTP 桥接，端口 `8788`；
打包产物 `bridge\dist\Deck\Deck.exe`）。配置目录仍是 `%APPDATA%\AgentDeck\`。

## 语言与风格

- 用户说中文，回复用中文。代码注释也是中文，且**必须写"为什么"**，不是复述代码。
  现有代码里那些长注释（LVGL 为什么发不出 LONG_PRESSED、为什么 CE 的 memory_type 不能写）
  是刻意留下的，别删。
- 不要引入新依赖。电脑端除了 `bridge/requirements.txt` 那四个可选包，全是标准库；
  固件端 `lib_deps` 已经固定，加库要考虑 flash 和 LVGL 堆。

## 七条硬约束

1. **改 `firmware/src/ui.cpp` 的版面，必须同改 `bridge/virtual_screen.html`。**
   两者是同一套版式的两份实现，网页虚拟屏要和真机像素级同构，用户靠它免刷机调 UI。
   坐标、字号、颜色都要对齐。

2. **中文/`·`/`¥` 一律用 `font_mix_12/14/16/18/20()`，不要用 `&lv_font_montserrat_*`。**
   Montserrat 只有 0x20–0x7E，汉字和 `·` 会静默渲染成空白（不报错，只是看不见）。
   `firmware/src/fonts/*.c` 是生成物、不入库，由 `firmware\gen_fonts.cmd` 生成。

3. **设备是纯 HTTP server，电脑主动推。** 不要改成"设备去连电脑"：
   电脑休眠/换网络会在设备上留下永久连接失败。
   设备侧只有 5 个路由：`/api/hello` `/api/state` `/api/revoke` `/api/wifi` `/api/ota`。
   （`/api/ota` 是唯一的例外方向：电脑只下发 URL，固件在 `net_tick()` 里自己去拉
   `fw.bin` —— 那是 File Transfer，不是长连接。）

4. **烧录用 `-e amoled216`（或 `-e amoled216s3`），永远不要不带 `-e`。**
   不带 `-e` 会把两个 env 都构建，最后一个（S3）会被刷进 C6，白等 4 分钟。
   C6 的 env 里**绝不能出现** `board_build.arduino.memory_type`（没有 PSRAM，启动即崩）。

5. **`firmware/src/ui.cpp` 是 CRLF 行尾。** 用 PowerShell here-string 做多行
   `.Replace()` 会静默不生效；用 `edit` 工具或显式 `` `r`n ``。

6. **`touch_cb()` 里那个"保持窗口"不能删。** CST92xx 是报告制：`getPoint()` 返回 0
   既可能是松手、也可能是这一轮没新报告；而且它在抬起帧之后 22~27ms 还会补发一帧
   同坐标的"按下"，LVGL 会当成第二次点击（键盘一次输入两个字符）。
   `TP_HOLD_MS 55` 就是为了把这帧并进同一次按压（design.md §34 有实测数据）。
   同理**不要**顺手打开 `TP_MIN_PRESS_MS` / `TP_RELEASE_GAP`：它们会吞掉真实的
   短按和快速连按。

7. **OTA 只能是"设备拉 + 用户点"，不许改成自动推送升级。** 桥接每秒推帧，电脑一
   重编译 `otv` 就变；若"看到新版本就刷"，重编译一次屏幕自己刷一遍，刷到一半断网
   就是砖。所以：`POST /api/ota` 只置标志、`ota_run()` 在 `net_tick()` 里跑、
   设置页那行必须用户点。**别删 `#ota` 串口命令**——真机没法远程点屏幕，它是唯一
   能验证整条链路的办法。下载循环里每块 `delay(1)` 也不能去掉（不 delay 会 WDT 复位）。
   design.md §35 有完整原因和实测日志。

## 构建 / 刷机 / 验证

```powershell
firmware\build.cmd                 # 编译（C6）
firmware\flash.cmd COM7            # 烧录；第二参数 s3 换板子
```

手动敲命令时必须先设编码，否则 esptool 的方块进度条在 GBK 控制台抛
`UnicodeEncodeError`，上传会卡死在 `Uploading stub flasher...`：

```powershell
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'
```

**屏幕没有截图能力**（QSPI 屏只写不读）。验证版面靠串口 `#dump`：

```powershell
python .testenv\grab_dump_warm.py COM7 out.txt 16   # 先空等 16 秒再 dump
```

**坑**：直接开 COM 口会按 DTR/RTS 复位设备，抓到的必然是开机空界面。
必须用上面这个"热抓"脚本，否则你会误判成"UI 全没了"。

**要量"卡不卡"就用 `#bench`**（串口发一行即可，等 `[net] sta up` 之后 10 秒再发）：

```powershell
python .testenv\bench.py COM7          # 自动等联网、发 #bench、打印结果
```

它先空刷一次热字形缓存，再量一次整屏 `lv_refr_now()`，然后自己发起一次带动画的
翻页，统计帧数/平均/最大耗时。改渲染相关的东西前后各跑一次，别凭感觉说"快了"。
（当前基线见 design.md §36。）

电脑端：

```powershell
python bridge\app.py                            # 起窗口 + 桥接
curl http://127.0.0.1:8788/state                # 看当前状态
AGENTDECK_LINK_DEBUG=1 python bridge\app.py     # 看每次推送
```

## 目录速查

```
bridge/app.py                 tkinter 窗口 + 托盘 + 后台线程
bridge/agentdeck_bridge.py    HTTP 服务、推送调度、USB CDC 推送
bridge/pairhost.py            配对：PC 出码、UDP 8790 发现、发令牌
bridge/device.py              设备记录、令牌存储（只存 SHA-256）
bridge/quota.py               三家额度（Cursor 走本地库 + DPAPI + AESGCM 解 JWT）
bridge/dsh_tasks.py           DeepSeek Harness 会话状态
bridge/wb_tasks.py            WorkBuddy 会话状态（读 .workbuddy/workbuddy.db）
bridge/virtual_screen.html    1:1 网页虚拟屏（改 UI 必须同步这里）
firmware/src/ui.cpp           全部界面：6 个 tile 页 + 详情/时钟/配对三个覆盖层
firmware/src/net.cpp          设备侧 HTTP server、WiFi 配网、NVS
firmware/src/proto.cpp        电脑推进来的短键 JSON（st）解析
firmware/include/pin_config.h 两代板子的脚位（按 CONFIG_IDF_TARGET_* 分支）
```

`.shot/`、`.testenv/` 是本机调试产物，**已在 .gitignore 里**，不进仓库。
`.testenv` 里的脚本（`grab_dump_warm.py`、`probe_*.py`、`test_dsh_states.py`）很好用，
但只在这台机器上有；要从别处引用就把命令写清楚。

## 状态语义（容易搞错，已经错过一次）

`bridge/dsh_tasks.py` 里：**"在等你确认" 优先于"数据是否新鲜"**。
用户等确认时就是静止的，缓存不写是正常的 —— 早期版本把"不新鲜"判成 IDLE，
于是"在等我确认却显示 IDLE"。现在的顺序是 `waiting → WORKING → IDLE`，
配了三个窗口：`STEP_ALIVE = 10*60`（长工具调用别误判）、`WAIT_VISIBLE = 12h`（清僵尸）。

三个 agent 的本地库都**没有**可写入的审批通道（查过 WorkBuddy 的 17 张表、DSH 的
storages），所以"在屏幕上点头就批准"需要绕路（推前台/发按键），目前**没做**。

## 页面顺序（tileview 的列号）

`ui.h`：`WATER 0 / STOCKS 1 / QUOTA 2 / TASKS 3 / DEVICES 4 / SETTINGS 5`，配对页 `9`。
（今日统计页已删。）改顺序只需改 `ui.h`（跳转全用符号名），但要同步
`virtual_screen.html` 的页码边界与 `PAGE_NAME` 数组、以及每页的 `dots`。

## 提交

- 一次提交只做一件事，message 写"为什么"，不写"改了哪些行"。
- 别提交 `firmware/src/fonts/*.c`、`.pio/`、`bridge/dist/`、`bridge/build/`。
- 动过界面就带一张 `docs/screens/*.png` 的更新（虚拟屏截图即可）。

## 重新生成 docs/screens 里的图

截图是**网页虚拟屏**渲的，不是真机。两个查询参数专为这件事留：

- `?fake=1` —— 换成一整套脱敏样本数据（真实会话标题里带项目名和工作目录，截图
  直接公开不合适）；
- `?shot=1` —— 只留 480×480 那块屏（去掉边框和右侧面板），截出来正好是屏。

```powershell
$edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
$base = "file:///<repo>/bridge/virtual_screen.html"
& $edge --headless=new --disable-gpu --hide-scrollbars --no-first-run `
  --user-data-dir="$env:TEMP\edgeshot" --virtual-time-budget=3000 `
  --window-size=480,480 --screenshot="docs\screens\quota-live.png" `
  "$base?page=2&fake=1&shot=1"
```

页码：0 Water / 1 Stocks / 2 Quota / 3 Tasks / 4 Devices / 5 Settings，
另外 `&cups=3` 定杯数。（今日统计页已删，Devices/Settings 顺延。）

管理端 README 用图在 `docs/screens/admin-*.png`，由
`docs/screens/_admin_preview.html?tab=connect|stocks|pages` 渲出（示意壳，不是真 tk 窗）：

```powershell
$edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
& $edge --headless=new --disable-gpu --hide-scrollbars --no-first-run `
  --user-data-dir="$env:TEMP\edgeshot-admin" --virtual-time-budget=3000 `
  --window-size=1100,680 --screenshot="docs\screens\admin-connect.png" `
  "file:///<repo>/docs/screens/_admin_preview.html?tab=connect"
```
