# AgentDeck（原 Cursor Buddy）· 设计说明

> **2026-12-06 项目更名：Cursor Buddy → AgentDeck。** 这块屏早就不只服务 Cursor 了
> （还有 WorkBuddy 和 DSH），名字里带厂商会越读越别扭。正文历史章节保留当时的名字，
> 对照表见文末 §25。
>
> 硬件：微雪 **AMOLED 2.16** 系列，同一份源码支持两块板（按芯片分支，见 `include/pin_config.h`）：
> - **ESP32-C6-Touch-AMOLED-2.16**（C6 · 单核 RISC-V 160MHz · 512KB SRAM · **无 PSRAM** / 16MB Flash）→ `env:amoled216`，默认目标
> - **ESP32-S3-Touch-AMOLED-2.16**（S3R8 · 双核 LX7 240MHz · **8MB PSRAM** / 16MB Flash · 双麦款）→ `env:amoled216s3`
>
> 两代共同外设：480×480 AMOLED **CO5300** QSPI · CST9220 触摸 · QMI8658 六轴 · PCF85063 RTC · AXP2101 电源。
> 差异不只是脚位：**C6 没有 PSRAM，也没有屏 RST 脚（复位靠 AXP2101 的 ALDO3 断电重上电）**。
> 目标：把 Cursor Agent 的运行状态放到一块实体屏上，扫一眼就知道它卡在哪一步。
> 状态：v1 设计已确认（全英文界面 / 触摸要装 / P2 纳入计划）

---

## 1. 边界

**做**：只读监控 Cursor Agent 的本地状态，实时显示。
**不做**：

| 不做的事 | 原因 |
|---|---|
| token / 费用统计 | Cursor hooks 不吐 token；只能扒本地 sqlite，Cursor 一升级就废 |
| 远程控制 Agent（暂停/继续/批准） | 只读最安全，避免手滑把长任务点停 |
| 云端同步、多机 | 单人单机，无收益 |
| 中文界面 | 480 屏上 CJK 字库要额外 1~2MB flash 和排版工作，v1 全英文 |

---

## 2. 数据流

```
Cursor Agent 事件
      │  hooks.json 注册 → 每个事件同步唤起一个 cmd
      ▼
agentdeck-hook.cmd        （按事件回吐合法 JSON，bridge 挂了也不拖住 Agent）
      │  curl --data-binary @-  POST 127.0.0.1:8788/event
      ▼
agentdeck_bridge.py              状态机：几十个细碎事件 → 6 个状态
      │  串口 JSON 行（115200，USB CDC）
      ▼
ESP32-S3 固件                480×480 帧缓冲（8MB PSRAM）→ QSPI 推 CO5300
```

旁路：浏览器 `http://127.0.0.1:8788/` 渲染同一套像素，板子没到也能验收 UI。

**为什么 hook 侧用 cmd + curl 而不是 Python**：hooks 是同步调用，本机 python.exe 冷启动实测 **335ms**（杀软扫描），会直接拖慢 Agent 每一步；curl 启动 40ms，整条 hook 实测 **57~71ms**。

**hook 必须打印 JSON（硬约束）**：Cursor 约定「退出码 0 时 stdout 必须是合法 JSON」，空 stdout 会被判为 `returned invalid JSON`，而 `preToolUse` 这类权限 hook 拿到无效响应会**直接阻塞工具调用**。所以脚本按事件分别输出：`preToolUse → {"permission":"allow"}`、`beforeSubmitPrompt → {"continue":true}`、其余 `{}`。安装脚本内置契约自检，自检不过自动回滚。

**故意不注册 `beforeShellExecution` / `beforeMCPExecution`**：这两个是审批闸门，hook 一开口就会改变 Cursor 原生行为——返回 `allow` 等于替你自动批准所有命令，返回 `ask` 又会让每条命令都强制弹窗。"在等确认"改由 `preToolUse → postToolUse` 的时间空窗推断。

---

## 3. 功能清单

### P0 · 第一版必须能上桌
| # | 功能 | 验收标准 |
|---|---|---|
| 1 | 实时状态 | 从 Cursor 触发到屏幕变色 < 150ms |
| 2 | 当前动作 | 显示 `shell: <cmd>` / `edit: <file>` / `read` / `search` / `mcp` |
| 3 | 计时与步数 | 本轮耗时 mm:ss 自走；工具调用计数 |
| 4 | 上下文 | 模型短名、项目名 |
| 5 | **多会话** | 每个 `conversation_id` 独立状态槽，同屏最多 5 个，按紧急度排序 |
| 6 | **需要你** | 工具发起后 3s 未回 → 琥珀全屏告警 + 命令原文 + 提示音 |
| 7 | **诚实状态** | 电脑在但 20s 无更新 → `stale` 灰环，绝不伪装成在跑 |
| 8 | 连接感知 | 15s 无心跳 → OFFLINE；USB 重插自动恢复 |
| 9 | 收尾态 | 完成绿色对勾 / 报错红色叉，下次提交自动回 thinking |
| 10 | 虚拟屏 | 浏览器 1:1 预览，与硬件同一套坐标 |
| 11 | 一键装/卸 | hooks 合并写入并备份；`--remove` 完全回滚 |
| 12 | 开机自启 | pythonw 无窗口常驻 |

### P1 · 用顺手
| # | 功能 | 说明 |
|---|---|---|
| 13 | 触摸翻页 | 5 页：状态 / 事件流 / 今日统计 / 设备 / 告警（自动） |
| 14 | 事件流 | 最近 8 条工具调用，最新置顶高亮，可滑动看更早 |
| 15 | 今日统计 | 任务数、总耗时、调用数、最长任务；NVS 持久化，跨天清零 |
| 16 | 近 7 天柱状图 | 每日耗时条形图，今天高亮 |
| 17 | 自动息屏 | 空闲 3 分钟降亮度至 10%，触摸或新事件唤醒 |
| 18 | 亮度调节 | 长按 1.5s 进入，左右滑动 5 档 |
| 19 | **防烧屏** | 整帧每 10 分钟偏移 1px（±3px 循环），静置久也不留残影 |

### P2 · 锦上添花
| # | 功能 | 说明 |
|---|---|---|
| 20 | 拿起唤醒 | QMI8658 加速度阈值触发 |
| 21 | 翻转免打扰 | 屏幕朝下 = 全黑 + 呼吸点，出错才亮红 |
| 22 | 声音提示 | ES8311 + 扬声器焊点，完成/报错两种短音 |
| 23 | WiFi 直连 | 板子不插线，UDP 广播状态；USB 仍在时优先 USB |
| 24 | 窗口跳转 | 点屏幕把对应的 Cursor 窗口调到前台（按项目路径匹配） |

**节奏**：P0 先落地跑通（板子到手当周能上桌），P1 在 P0 稳定后一页一页加，P2 看兴趣。每阶段都是可运行状态，不做半成品。

---

## 4. 状态机

Cursor 事件 → 屏幕状态的映射（`bridge/agentdeck_bridge.py` 实现）：

| Cursor hook | 屏幕状态 | 动作文案 |
|---|---|---|
| `sessionStart` | idle | — |
| `beforeSubmitPrompt` | think | `reading prompt` |
| `afterAgentThought` | think | `thinking` |
| `afterAgentResponse` | think | `responding` |
| `preToolUse` | work | `<KIND>` + 目标 |
| `postToolUse` / `postToolUseFailure` | work | 同上，失败加标记 |
| `beforeShellExecution` / `afterShellExecution` | work | `SHELL` + 命令 |
| `beforeMCPExecution` / `afterMCPExecution` | work | `MCP` + 工具名 |
| `afterFileEdit` | work | `EDIT` + 文件名 |
| `preCompact` | think | `compacting` |
| `subagentStart` | work | `SUBAGENT` |
| `stop` (completed) | done | `completed` |
| `stop` (error) | err | 错误摘要 |
| `stop` (aborted) | idle | `aborted` |
| `sessionEnd` | idle | `session end` |
| 15s 无心跳 | off | `offline` |

状态色：

| 状态 | 色 | 环的表现 |
|---|---|---|
| idle | 蓝 `#3B82F6` | 静止细环 |
| think | 紫 `#A855F7` | 快转、短弧 |
| work | 青 `#22D3EE` | 慢转、长弧 |
| wait | 琥珀 `#F59E0B` | 双弧呼吸 |
| done | 绿 `#22C55E` | 满环 + 对勾 |
| err | 红 `#EF4444` | 满环 + 叉 |
| off | 灰 `#6B7280` | 虚线环 |
| stale | 深灰 `#4B5563` | 环变暗 + `stale` 小字，不假装在跑 |

---

## 4.5 多会话

同时开多个 Cursor 窗口时，一个 `conversation_id` 一个状态槽。

**聚合规则**
- 主屏显示按紧急度排序的前 5 个：`err(5) > wait(4) > work(3) > think(2) > done(1) > idle(0)`
- 单会话 → 大字环版式；≥2 会话 → 列表版式（自动切换，不需要手动选）
- 顶部左：`N agents`；右：`M needs you`（琥珀）/ `K error`（红）

**会话身份**
- 精确：`workspace_roots[0]` 的项目名 + `conversation_id`
- 同一项目开两个窗口 → 显示 `photo-dedupe` 与 `photo-dedupe 2`（按首次出现排序）
- Cursor 不暴露窗口句柄，这是能达到的最细粒度

**「需要你」的判定**
- 依据：`beforeShellExecution` / `beforeMCPExecution` / `preToolUse` 与对应 `after*` 之间的空窗
- 3s ≤ 空窗 ≤ 30s → `wait`（大概率在等你点 allow）
- 空窗 > 30s → 判定为长命令，退回 `work`，避免 `npm build` 被误报成等待
- 局限：这是推断不是硬信号。Cursor 若改变审批流程，阈值需要重新标定

**stale（诚实状态）**
- 心跳还在但该会话 20s 没有新事件 → 灰环 + `stale`，不显示成"正在运行"
- 借鉴 AgentMeter 的原则：过期数据绝不伪装成实时

---

## 5. UI 规范

### 版面（逻辑画布 240×240，2× 放大到 480）
| 区域 | 坐标（逻辑） | 内容 |
|---|---|---|
| 顶栏 | y 0–24 | 左：项目名（大写 10px）；右：连接点 + `usb`/`off` |
| 主环 | 圆心 (120,104) r=52 | 状态环 + 环内状态词（14px） |
| 动作 | y 168–176 | 动作词 13px，下方细节 10px |
| 分隔 | y 201 | 1px 细线 |
| 底栏 | y 219 | 左：模型；中：`step N`；右：mm:ss |

### 字体
- 状态词、动作词：FreeSansBold12pt7b（点阵级清晰）
- 细节、底栏：FreeSans9pt7b
- 全部 ASCII，非 ASCII 字符渲染为 `·`，避免乱码方块

### 画布：逻辑栅格 240，渲染到 480
下面的坐标都写在 240×240 的逻辑栅格里——**这只是排版栅格，不是硬件限制**：ESP32-S3R8 有 8MB PSRAM，480×480×2B = 450KB 整帧装得下，甚至可以双缓冲。用 2 倍栅格的收益是坐标好算、字号阶梯整齐；真正约束帧率的是 QSPI 带宽，所以刷新策略是**脏矩形局部推送**，不整屏重画。

### 分页（5 页，环形切换）
| 页 | 标题 | 内容 |
|---|---|---|
| 1 | 状态 | 单会话：大环 + 状态词 + 动作 + 计时；多会话：列表（左色条 + 项目名 + 动作 + 时长） |
| 2 | 事件流 | `Events` · 一屏 6 行：`14:32  SHELL  npm run build  1.2s`；最新行高亮，失败行标红 |
| 3 | 今日统计 | 四卡（tasks / time / tool calls / longest）+ 近 7 天柱状图 + 工具分布 |
| 4 | 设备 | 电量条 + 亮度 + 链路 + 面板型号 + 固件 + 运行时长 + 像素位移开关 |
| 5 | 告警 | 全屏琥珀：`needs you` + 会话名 + 命令原文 + 排队数量；不可手动切入，自动出现 |

告警页优先级最高：一旦有 `wait`，无论当前在哪一页都接管；触摸任意位置退出（仅关闭本页，不替你点 allow）。

### 版面尺度（逻辑 240 × 240）
- 左右安全边距 16，内容宽 208
- 主标题 20px，正文 16px，次要 13px，最小不低于 12px（换算到面板为 24px+）
- 列表行高 28（逻辑），一行只放 3 个信息：类型、目标、结果
- 颜色只用于状态；工具类型用字重和灰阶区分，避免一屏五六种颜色

### 手势
| 手势 | 行为 |
|---|---|
| 轻点左/右 1/3 | 上一页 / 下一页 |
| 轻点中间 1/3 | 回状态页 |
| 长按 1.5s | 进亮度环，左右滑 5 档，松手保存 |
| 双击 | 静音开关（右上角出 🔇 图标） |
| 拿起（IMU） | 唤醒息屏 |
| 翻转朝下 | 免打扰：全黑 + 右下呼吸点，仅 err 时亮红 |

---

## 6. 通信协议

串口（USB CDC，逻辑 115200，实际由 USB 决定）**一行一个 JSON**，`\n` 结尾。

### PC → 设备
```json
{"t":"st","s":"work","m":"sonnet 4.5","a":"EDIT","d":"dedupe.py","n":7,"e":42,"p":"photo-dedupe","x":"","q":31}
```
| 键 | 含义 |
|---|---|
| `t` | `st` 状态变更 / `hb` 心跳（每 5s） |
| `s` | 状态：idle think work wait done err off |
| `m` | 模型短名 |
| `a` | 动作词（大写，≤10 字符） |
| `d` | 细节（文件名/命令，≤48 字符） |
| `n` | 累计工具调用数 |
| `e` | 本轮耗时（秒，整数） |
| `p` | 项目名 |
| `x` | 附加标记（如 `tool failed`） |
| `q` | 序号，设备用来丢弃过期帧 |

### 设备 → PC（P1 起）
```json
{"t":"ack","q":31}            // 收到帧
{"t":"btn","k":"tap_left"}    // 触摸/按键（用于 PC 端响应）
{"t":"ping"}                  // 设备侧心跳，PC 据此判断板子在线
```

超时：PC 连续 15s 未收到 `ping` → 认为板子离线（不影响 Cursor）；设备连续 15s 未收到 `hb` → 显示 OFFLINE。

---

## 7. 固件技术方案

| 项 | 选择 | 理由 |
|---|---|---|
| 框架 | Arduino core 3.3.x（ESP32-S3）+ PlatformIO | 与微雪官方示例同版本。关键参数：`board = esp32-s3-devkitc-1`、`board_build.arduino.memory_type = qio_opi`（官方 sdkconfig：QIO Flash + **OCT PSRAM @80MHz**）、16MB Flash |
| 显示 | GFX Library for Arduino `Arduino_CO5300`（QSPI） | S3 2.16 官方规格就是 CO5300 |
| 帧缓冲 | 480×480×2B 整帧放 PSRAM，脏矩形推送 | 8MB PSRAM 足够双缓冲 |
| 触摸 | SensorLib `TouchDrvCST92xx`（I2C SCL14/SDA15，INT 11，RST 40） | 与 PMU / IMU / RTC / Codec 共用 I2C |
| 电源 | XPowersLib，AXP2101，必须开 ALDO1/2/3/4 + DC1 | 少开 ALDO2（DSI_PWR_EN）屏幕就是黑的 |
| 音频 | ES8311（I2S 播放，GPIO46 功放使能）+ ES7210（双麦采集） | 完成/报错提示音；双麦留着做 PTT |
| RTC | SensorLib PCF85063（INT 13） | 跨天统计要用真实日期 |
| JSON | ArduinoJson 7 | 流式解析，省内存 |
| 存储 | NVS（Preferences） | 统计、亮度、静音状态 |

### 引脚（S3 版，取自微雪规格表）
| 项 | GPIO |
|---|---|
| I2C SCL / SDA | 14 / 15 |
| 触摸 INT / RST | 11 / 40 |
| 屏幕 QSPI CS / SCLK / D0–D3 / RST | 12 / 38 / 4 / 5 / 6 / 7 / 39（官方 `pin_config.h`） |
| IMU INT1 / INT2 | 17 / 21 |
| 音频 I2S（ES7210 + ES8311）/ 功放 | 9 / 10 / 42 / 45，功放使能 46 |
| RTC INT | 13 |
| 按键 BOOT / KEY / PWR | 0 / 18 / PMU |
| microSD CMD/CLK/D0/CS | 1 / 2 / 3 / 41 |

### 面板型号风险（已收敛）
S3 版规格书写明 **CO5300 + CST9220**；SH8601 是另一块板（C6 版）的驱动。之前记的"文档与代码不一致"是两代产品混看导致的，现在默认走 CO5300，只留一个编译开关兜底异常批次。

---

## 8. 里程碑

| 阶段 | 交付 | 前置 |
|---|---|---|
| M0（已完成） | 桥接服务 + hooks 装卸 + 虚拟屏 | 无 |
| M1 | 固件点亮：状态页 + 串口收帧 + 计时 | 板子到手，官方示例能跑通 |
| M2 | 触摸翻页 + 事件流 + 自动息屏 | M1 |
| M3 | 统计页 + 7 天图 + RTC | M2 |
| M4 | IMU + 声音 + WiFi 直连 | M3 |

---

## 9. 已知风险

1. **hook 的 stdout 契约**：退出码 0 但 stdout 为空 = `invalid JSON`，权限 hook 会阻塞工具调用。所有分支必须 `echo` 合法 JSON；安装器自带自检，失败自动回滚。
2. **Cursor 版本升级**：hooks 事件名可能变。桥接服务对未知事件静默忽略，不报错不阻塞。
3. **QSPI 带宽**：8MB PSRAM 解决了内存，但推全屏 450KB 仍然慢。刷新必须脏矩形，禁止 60fps 全屏重画（AMOLED 长时间高亮还有烧屏风险）。
4. **USB 串口被占用**：串口监视器开着时桥接服务打不开端口；提示用户关掉 Arduino 监视器。

---

## 10. 参考项目（设计与工程取舍的来源）

| 项目 | 关系 | 借了什么 |
|---|---|---|
| [Clawdmeter](https://github.com/HermannBjorgvin/Clawdmeter) | 同类产品（它做 C6 版，我们做 S3 版） | 它的 C6 无 PSRAM 降级思路我们不背了；但"needs attention 作为一等状态并配提示音"照抄 |
| [AgentMeter](https://github.com/prabhavalabs/agentmeter) | 480×480 AMOLED 桌面 agent 看板 | 六态状态语汇（waiting/live/reconnecting/**stale**/unavailable/error）；**诚实状态**原则；可滚动列表 + 触摸看详情；**AMOLED 像素位移**与分级亮度 |
| [esp32-pager](https://github.com/LjfsGitHub/esp32-pager) | 同款板 + Cursor ACP + Windows 桥 | 证明「设备端看审批」这条路可行；我们只读、不代点，but 命令原文要原样显示 |
| [claude-desktop-buddy-esp32](https://github.com/vthinkxie/claude-desktop-buddy-esp32) | 同款板的显示驱动实现 | SH8601 vendor init、2× 流式推屏、AXP2101 必须开 ALDO2 否则黑屏 |

**不借的**：不用它们的角色动画与美术资源；不做它们那套 BLE 配对流程（我们用 USB，插上即用）。

---

## 11. 设计自检

- 单会话和多会话是否都成立？→ 是，主屏自动切换版式。
- 一眼能否看出"哪个完成了、哪个在等我"？→ 列表按紧急度排序 + 顶端 `needs you` 计数 + 告警页接管。
- 信息是否只用一个通道表达？→ 状态用颜色，对象用文字，不靠颜色区分"是谁"。
- 断线、过期、长命令是否会被误读？→ off / stale / wait 三态区分，wait 超过 30s 自动降级。

---

## 12. 硬件更正与 esp32-pager 评估（2026-12-05）

**更正**：本文档早期版本按 ESP32-**C6** 版设计，实际是 **ESP32-S3** 版（双麦款）。两代产品外设不同，微雪明确要求固件不可互换。受影响结论已就地修正：

| 项 | 原（C6，错） | 现（S3，对） |
|---|---|---|
| 内存 | 无 PSRAM，只能 240 画布 | 8MB PSRAM，480×480 整帧可放 |
| 面板 | CO5300 / SH8601 混批次 | **CO5300 + CST9220** |
| 引脚 | 8/7 I2C、5/11 触摸 | **14/15 I2C、11/40 触摸** |
| 音频 | 仅 ES8311 + 焊点 | **ES7210 双麦 + ES8311 + 功放**（提示音/PTT 免焊） |

**esp32-pager 能不能直接用？**
- 硬件上**能**：它的 `main` 分支就是 ESP32-S3-Touch-AMOLED-2.16。
- 但它走 **ACP**：自己拉起 `…\pager-agents\cursor\dist-package\index.js acp` 进程，cwd 固定 `pager_workspace`，屏幕上显示的是**它自己那个会话**——你看不到桌面上并排开着的几个 Cursor 窗口。
- 它的长处是设备端**批准/拒绝**、语音 PTT、CPU/GPU、WiFi 配对；构建走 ESP-IDF 5.5 + Brookesia 整包。

**结论**：要"手表遥控器"就用它；要"多窗口状态灯"就用本项目。两者端口不冲突（8788 / 8765），可以并存。

---

## 12.1 双目标（2026-12-06）：C6 和 S3 都支持

上一节把固件改成了 S3 单目标，但手上这块可能是 C6 版。两块板长得几乎一样、
外设同名，**脚位和内存完全不同**，微雪也明确说固件不可互换。所以不再二选一，
改成一份源码两个 env：

| 项 | ESP32-C6 版（`env:amoled216`） | ESP32-S3 版（`env:amoled216s3`） |
|---|---|---|
| 芯片 | 单核 RISC-V 160MHz | 双核 Xtensa LX7 240MHz |
| 内存 | 512KB SRAM，**无 PSRAM** | 8MB PSRAM |
| QSPI | CS 15 / SCLK 0 / D0–D3 1/2/3/4 | CS 12 / SCLK 38 / D0–D3 4/5/6/7 |
| 屏复位 | **无 RST 脚**：AXP2101 ALDO3 断电→上电 | GPIO39 |
| I2C | SDA 8 / SCL 7 | SDA 15 / SCL 14 |
| 触摸 | RST 11 / INT 5 | RST 40 / INT 11 |
| LVGL 缓冲 | 1/10 屏 ×2（各 46KB，内部 RAM） | 1/5 屏 ×2（各 90KB） |
| 按键 | BOOT 9 / KEY 10 | KEY 18 |

实现要点：
- `include/pin_config.h` 用 `CONFIG_IDF_TARGET_*` 选分支，并自己 `#include <sdkconfig.h>`（不能依赖 .cpp 的包含顺序）。
- `main.cpp` 用 `BUDDY_LCD_RST_VIA_PMU` 决定要不要走 ALDO3 断电复位，用 `BUDDY_FB_DIV` 决定缓冲大小。
- 型号文案走 `BUDDY_BOARD_NAME` / `BUDDY_CHIP_LABEL`，不再写死芯片名。
- C6 编译器是 riscv32-esp-elf 14.2.0（`-std=gnu++2b` 需要 GCC 13+）。`~/.platformio` 里若留着 Arduino 2.x 时代的 8.4.0，务必别让它抢在前面。

编译验证（2026-12-06）：两个 env 均通过 —— C6 RAM 31.0% / Flash 25.7%；S3 RAM 31.9% / Flash 24.9%。

---

## 13. 固件实现要点（取自微雪官方 Arduino 示例）

### 屏幕初始化（最可能卡住的地方）
```cpp
// S3：CS 12 / SCLK 38 / D0-3 4,5,6,7 / RST 39
// C6：CS 15 / SCLK 0  / D0-3 1,2,3,4 / RST 无（PMIC ALDO3 断电复位）
Arduino_DataBus *bus = new Arduino_ESP32QSPI(LCD_CS, LCD_SCLK, LCD_SDIO0, LCD_SDIO1, LCD_SDIO2, LCD_SDIO3);
Arduino_CO5300 *gfx = new Arduino_CO5300(bus, LCD_RESET, 0/*rotation*/, 480, 480);
// 必须先让 AXP2101 打开 ALDO1/2/3/4 + DC1，再 gfx->begin()
```
两条必须记住：
1. **AXP2101 不开 ALDO2（DSI_PWR_EN）就是全黑**——不是排线问题、不是面板型号问题。
2. **重绘区域必须偶数对齐**：LVGL 要挂 `rounder_cb`（x1/y1 向下取偶、x2/y2 向上取偶），否则 QSPI 推屏会撕裂/花边。官方示例里有这段，最容易漏。

### 刷新策略
- LVGL 部分缓冲：480×100 ×2（约 180KB，放 PSRAM）
- `flush_cb` 里只推脏区 `gfx->draw16bitRGBBitmap(area->x1, area->y1, ...)`
- 不做整屏重画：QSPI 带宽吃不消，AMOLED 常亮还会烧屏

### 串口协议（与 8788 桥接服务一致）
| 方向 | 报文 |
|---|---|
| PC→板 | `{"t":"s","a":"work","n":[{"p":"photo-dedupe","s":"work","x":"edit x.py"}],"need":1,"seq":42}` |
| PC→板 | `{"t":"e","k":"SHELL","d":"npm run build","ok":1}` |
| 板→PC | `{"t":"ack","seq":42}`，桥接服务据此判断在线 |

### 与 esp32-pager 的分工
| 参考它的（同款板验证过） | 我们自己写的 |
|---|---|
| 引脚、AXP2101 供电时序、CO5300 初始化、触摸 CST9220 | 五页 UI、状态机、多会话列表、告警页 |
| WiFi 配网 + 6 位配对码 + WSS 的思路（P2 再上） | 数据源换成本地 hooks，不是 ACP |
| QSPI 时序与偶数对齐约束 | 串口协议（由 8788 桥接服务定义） |

**不采用**：Brookesia 应用框架、ACP 会话管理、设备端审批（我们只读，不替你点 allow）。

---

## 14. 工程结构（当前实况）

```
cursor-buddy/
├─ bridge/                     PC 端（Python 3 标准库，无第三方依赖）
│  ├─ agentdeck_bridge.py          状态机 + /event 入口 + 串口推送 + 虚拟屏服务
│  ├─ virtual_screen.html      1:1 网页虚拟屏（与硬件同一套像素和配色）
│  └─ hooks_install.py         hooks 安装/卸载 + stdout 契约自检
├─ firmware/                   ESP32-S3 固件（PlatformIO + Arduino + LVGL 8.4）
│  ├─ platformio.ini           qio_opi / 16MB Flash / 依赖库
│  ├─ include/pin_config.h     官方引脚（唯一可信来源）
│  ├─ include/lv_conf.h        LVGL 配置（16bit 色深，字体 12–32）
│  └─ src/
│     ├─ main.cpp              上电顺序、屏幕初始化、串口行缓冲
│     ├─ proto.cpp             解析 bridge 的 st 帧（ArduinoJson 7）
│     ├─ model.h               状态枚举与配色，与 bridge 严格对齐
│     └─ ui.cpp                状态页（大环）/ 多会话列表 / 告警徽标
└─ docs/design.md              本设计
```

### 常用命令
```bat
:: 桥接服务（无板时自动 mock，网页可用）
python cursor-buddy\bridge\agentdeck_bridge.py --port COM7

:: 编译
python -m platformio run -d cursor-buddy\firmware

:: 烧录
python -m platformio run -d cursor-buddy\firmware -t upload --upload-port COM7

:: hooks 装卸
python cursor-buddy\bridge\hooks_install.py --status
python cursor-buddy\bridge\hooks_install.py --remove
```

---

## 14. 工程结构（当前实况）

```
cursor-buddy/
├─ bridge/                     PC 端（Python 3 标准库，无第三方依赖）
│  ├─ agentdeck_bridge.py          状态机 + /event 入口 + 串口推送 + 虚拟屏服务
│  ├─ virtual_screen.html      1:1 网页虚拟屏（与硬件同一套像素和配色）
│  └─ hooks_install.py         hooks 安装/卸载 + stdout 契约自检
├─ firmware/                   ESP32-S3 固件（PlatformIO + Arduino + LVGL 8.4）
│  ├─ platformio.ini           qio_opi / 16MB Flash / 依赖库
│  ├─ include/pin_config.h     官方引脚（唯一可信来源）
│  ├─ include/lv_conf.h        LVGL 配置（16bit 色深，字体 12–32）
│  └─ src/
│     ├─ main.cpp              上电顺序、屏幕初始化、串口行缓冲
│     ├─ proto.cpp             解析 bridge 的 st 帧（ArduinoJson 7）
│     ├─ model.h               状态枚举与配色，与 bridge 严格对齐
│     └─ ui.cpp                状态页（大环）/ 多会话列表 / 告警徽标
└─ docs/design.md              本设计
```

### 常用命令
```bat
:: 桥接服务（无板时自动 mock，网页可用）
python cursor-buddy\bridge\agentdeck_bridge.py --port COM7

:: 编译
python -m platformio run -d cursor-buddy\firmware

:: 烧录
python -m platformio run -d cursor-buddy\firmware -t upload --upload-port COM7

:: hooks 装卸
python cursor-buddy\bridge\hooks_install.py --status
python cursor-buddy\bridge\hooks_install.py --remove
```

---

## 15. 固件构建环境（已跑通，2026-12-05）

### 结论：编译通过
```
firmware.bin   725,456 B  (708 KB)
firmware.elf  15,724,540 B
bootloader.bin / partitions.bin  已生成
```

一键命令（项目内 `firmware/build.cmd` / `firmware/flash.cmd`）：
```bat
firmware\build.cmd              :: 编译（默认 C6）
firmware\build.cmd -e amoled216s3   :: 编译 S3 版
firmware\flash.cmd COM7          :: 烧录（默认 C6）
firmware\flash.cmd COM7 s3       :: 烧录 S3 版
```
脚本内部用 `PLATFORMIO_CORE_DIR`（默认 `%USERPROFILE%\.pio-core-c3`），不依赖当前 shell 类型。
**C6 还需要 riscv32-esp-elf 14.2.0 工具链**（`-std=gnu++2b` 要 GCC 13+，Arduino 2.x 时代的 8.4.0 不行）。

### 为什么单独一个 core 目录
pioarduino 平台安装时会把 `platforms/espressif32` 整个替换掉，触发本地批量删除保护。
用独立目录 `.pio-core-c3` 与官方 PlatformIO 完全隔离，互不干扰。

### 五个坑（按踩到的顺序）
| # | 现象 | 根因 | 处理 |
|---|---|---|---|
| 1 | `esp32-hal-periman.h` 找不到 | 官方 espressif32 平台最高 core 2.0.17，GFX 1.6+ 要 3.x | 换 pioarduino `55.03.33`（= core 3.3.3，与微雪官方一致） |
| 2 | 装平台时批量删除被拦 | 平台替换触发删除配额 | `PLATFORMIO_CORE_DIR` 指向独立目录 |
| 3 | `Failed to install Python dependencies` | GitHub 拉 `platformio-core` zip 超时 | 代理下好 zip，`uv pip install <本地zip>` 装进 penv |
| 4 | `'xtensa-esp32s3-elf-g++' 不是内部或外部命令` | 工具链包只剩元数据（150MB 二进制被静默跳过），且包注册被跳过 → 不进 PATH | 手动下载 396MB 工具链解压到 `packages/toolchain-xtensa-esp-elf/`；`scripts/inject_toolchain.py` 在构建前注入 PATH |
| 5 | `lv_conf.h: No such file` | LVGL 默认到 `libdeps/lv_conf.h` 找 | `build_flags` 加 `-DLV_CONF_INCLUDE_SIMPLE -Iinclude` |

### 对平台脚本的两处本地补丁
都在 `~/.pio-core-c3/platforms/espressif32/`，平台重装会丢失，需重打：
1. `platform.py` `install_tool()` 前置分支：包目录已有 `.piopm` 就直接注册路径返回 True，
   跳过网络安装与版本校验（否则 scons 版本号 4.41101 vs 4.40801 会被判不匹配而重装）。
2. `builder/penv_setup.py`：依赖复检失败降级为 warning。Git Bash / MSYS 下 pip 会
   直接拒绝运行（"MSys/Mingw is not supported"），与工具链无关。

### 依赖包现状（全部手动补齐）
| 包 | 版本 | 来源 |
|---|---|---|
| toolchain-xtensa-esp-elf | 14.2.0+20250730 | crosstool-NG release（396MB） |
| tool-esptoolpy | 5.1.0 | pioarduino/esptool release |
| tool-mklittlefs | 3.2.0 | Jason2866 release |
| tool-scons | 4.41101.0 | 平台自带 |
| framework-arduinoespressif32(-libs) | 3.3.3 | pioarduino registry |

---

## 16. 产品形态：一块固件，电脑是一个应用（2026-12-06 修订）

### 先纠正一个前提：ESP32 上没有"装 app"这回事

微雪官方固件里那个图标桌面（AI Chat / FacTest / Compass / Gallery）不是 Android，
那些图标是**编译进同一份固件**的 LVGL 页面。刷我们的固件就是整体替换它，
不存在"刷完微雪固件再装一个 Cursor Buddy 上去"。

理论上还有另一条路：把微雪官方源码拉下来，把我们的页面加进它的 launcher 里，
做成"微雪桌面 + 一个 Cursor Buddy 图标"。但代价是要跟他们的工程耦合，
而且那块桌面本身没有保留价值（AI Chat 要联网、Gallery 要 SD 卡、Compass 是演示）。
**收益接近零，不做。**

### 设备端：两块屏，不是启动器

既然只有一块固件，就不需要 launcher 这一层。省掉一次点击，也省掉一堆页面。

```
开机 → 有落盘令牌？
        ├─ 有   → QUOTA（各家额度，第一眼就知道还剩多少）
        └─ 没有 → PAIR（找电脑 + 输 6 位码，唯一一屏）

已配对后：左右滑动切换
        QUOTA ←→ TASKS ←→ DEVICES ←→ SETTINGS
```

- **PAIR 不在滑动序列里**。它要么是唯一一屏（未配对），要么根本不存在。
  把它做成可滑到的一页会让人以为"可以随时重新配对"，而令牌是单客户端独占的。
- **QUOTA 是第一页，TASKS 是第二页**（2026-12-06 改）。原来的第一页是会话列表，
  但"现在能不能继续干活"取决于额度：额度耗尽时，会话再多也没用。会话列表退到第二页，
  因为它一整天都在变，随时瞟一眼就行，不需要占着首屏。
- 页脚四个小圆点，告诉用户"还能往左右滑"——圆角方屏没有其他可用的提示。

### 额度页：三家的真实来源

| 家 | 来源 | 指标 | 精度 |
|---|---|---|---|
| Cursor | `state.vscdb` 的 accessToken（Electron v10 / DPAPI）解出 JWT，再调 `GetCurrentPeriodUsage` | included usage 百分比 + 周期结束日 | 实时 |
| WorkBuddy | `workbuddy.db` 的 `session_usage` | 上下文窗口 used/size（唯一带分母的本机指标） | 实时 |
| dsh | `DEEPSEEK_API_KEY` / `~/.deepseek|.dsh/config.json` / `~/.dsh/.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` → `/user/balance` | 余额（没有分母，进度条留空） | 实时 |

三条都读本机已有的凭据，不额外要用户登录。取不到就把那一行标成 `no key` / `error`，
**绝不编造数字**——一块显示假额度的屏比不显示更糟。

### 电脑端：常驻托盘的桌面应用
| 项 | 选择 | 理由 |
|---|---|---|
| 壳 | pywebview（WebView2） | 复用已有 HTML 界面，不重写；Windows 10/11 自带运行时 |
| 托盘 | pystray + Pillow | 关窗口不收工，桥接服务必须继续收 hook |
| 打包 | PyInstaller onefile | 双击即用，不要求目标机器装 Python |
| 单实例 | 端口探测 | 已有一个在跑就只开窗口，不重复起服务 |

**配对只能在应用里做**，不是网页里。诚实地说：安全性差别有限——两者都在本机，都能访问 127.0.0.1。
真正的收益是三条：
1. 令牌落在 `%APPDATA%\AgentDeck\devices.json`，而不是浏览器 localStorage（后者任何同源脚本都能读）。
2. 桥接服务由应用托管，配对成功后立刻开始推送，不需要你另外开终端。
3. 关窗口不等于断连，托盘退出才是真的退出——避免"以为在监控、其实早关了"。

### 两条链路的关系
```
USB 串口  ── 零配置，插上即用，优先
WiFi      ── 需要配对，拔线后接管，两者可同时推
```
板子按帧里的 `q`（seq）去重：同一帧从两条路各到一次，第二次直接丢。所以不需要互斥，
也不需要"USB 优先"这种开关——谁先到用谁，重复的无害。

---

## 17. 配对协议

### 端点（设备侧，板子是服务端）
| 方法 | 路径 | 认证 | 说明 |
|---|---|---|---|
| GET | `/api/hello` | 无 | 自述：`name` `fw` `paired` `api` |
| POST | `/api/pair` | 无 | `{"code":"482913","client":"pc-name"}` → `{"ok":true,"token":"cb_…","deviceId":"dev_…"}` |
| POST | `/api/state` | `X-AgentDeck-Token` | 收状态帧，回 `{"ok":true}` |
| POST | `/api/revoke` | `X-AgentDeck-Token` | 作废令牌，回配对页 |

### 码与令牌
| 项 | 规则 |
|---|---|
| 码 | 6 位数字，设备生成，**只在屏幕上**显示 |
| 有效期 | 5 分钟，到期自动换新码 |
| 次数 | 错 5 次锁 60 秒，重新生成才解锁 |
| 一次性 | 配对成功即作废，不能复用 |
| 令牌 | `cb_<deviceId>.<32B random>`，高熵 |
| 存储 | 设备只存 SHA-256；电脑存明文（要用它认证），落在应用私有目录 |
| 撤销 | 设备作废 + 电脑删记录；设备不在线也允许本地解除 |

### 方向：跟 pager 一致，设备是申请方（2026-12-06 改）

最初做反了——设备出码、电脑输码。用户指出这不对：**"配对"的主体应该是设备**，
pager 也是让设备去输电脑上显示的码。改回同一套语义：

| | 值 |
|---|---|
| 谁生成码 | **电脑**（应用里显示，5 分钟轮换） |
| 谁输码 | **设备**（触摸数字键盘） |
| 谁批准 | **电脑**（校验码后签发令牌） |
| 运行期谁推数据 | 电脑 → 设备（HTTP POST `/api/state`） |

为什么最后一行不跟着反过来：配对方向和数据方向是两件事。设备是"显示端"，
让它主动拉状态就要每秒一次 HTTP 轮询，功耗和延迟都更差；而电脑本来就知道设备地址，
推一帧只要 1ms。**配对由设备发起（谁申请谁），数据由电脑推送（谁产出谁）**。

代价是设备必须有一个数字键盘页面。值得——它把"谁配谁"这件事变得没有歧义，
而且 pager 已经证明这块 480×480 的屏点 3×4 键盘是舒服的。

### 发现
设备向 `255.255.255.255:8790` 广播 `CB_FIND_V1`，电脑回
`{name, ip, port, paired}`。3 秒收应答，最多列 4 台。

不用 mDNS 的原因是电脑侧注册 mDNS 要额外依赖（zeroconf），而 UDP 广播用标准库就能收，
不需要装任何东西、也不吃防火墙的"允许入站"提示以外的东西。

**发现不参与信任**——决定"能不能连"的始终是那 6 位码。

---

## 18. 配对链路（2026-12-06 实测，方向已修正）

板子还没到，先用脚本模拟设备走完整条链路：

```
GET  /pair/code                       → {code: "757713", left: 293}
POST /pair/claim  码 000000           → 401 invalid_code
POST /pair/claim  码 757713           → ok，token cb_AABBCCDD.1c…，pc "LUOROMEO"
GET  /devices                         → 列表出现 AgentDeck-AABBCCDD @ 127.0.0.1:80
GET  /pair/code                       → 647320（配对成功即换码）
UDP  127.0.0.1:8790 "CB_FIND_V1"      → {name: LUOROMEO, ip: 192.168.5.6, port: 8788}
```

顺手修了一个真 bug：设备被删掉后，推送线程手里的旧 `DeviceRecord` 会在下一轮失败时
`update()` 回内存，列表里"复活"（文件其实已经删干净）。`TokenStore.update` 现在只更新
已存在的 id，不再凭空写回。

断线策略：连续失败按 1→2→4→8→15 秒退避，令牌 401 时标记离线但不删记录——
设备可能只是拔了电，插回来应该自己恢复，不该要求重新配对。

## 19. 任务数据源：第二家 → WorkBuddy（2026-12-06）

配额早就是三家（dsh / cursor / workbuddy），任务页此前只有 Cursor——因为只有它挂了 hook。
WorkBuddy 没有可挂的 hook，但它的会话状态本来就落在本地库里：

```
%USERPROFILE%\.workbuddy\workbuddy.db
  sessions       status(working/completed) · title/custom_title · model · last_activity_at(ms)
  session_usage  used/size · updated_at   ← 每轮模型调用都会刷新
```

`bridge/wb_tasks.py` 只读打开（`PRAGMA query_only=1`），把 working/completed 的会话映成任务行，
和 Cursor 的会话**合并进同一张表**按"紧急度 → 新鲜度"排序。理由：对用户来说"谁还在跑、谁在等我"
是一件事，不该分成两页看。只有两家同时有任务时，才给 Cursor 行加 `CU · ` 前缀（否则单跑 Cursor 时
每条命令都多个没用的前缀）。

**"真的在跑"怎么判**：`sessions.last_activity_at` 只在用户发消息时更新，模型连跑一串工具调用
（比如编译 8 分钟）期间它是冻住的——只看它会把"正在干活"误判成"闲置"。所以用
`session_usage.used` 是否还在涨：涨 = 真在跑；连 `updated_at` 都超过 10 分钟没动才判定为闲置。
实测有效：另一个后台会话 25 秒内 used 从 166267 涨到 171986，设备上就确实亮着 WORKING。

## 20. 中文字型（2026-12-06）

中文标题/中文 SSID 在 LVGL 默认 Montserrat 下是空白，所以自带一份 CJK 字模：

- `firmware/tools/gen_cjk_font.py`：字表不依赖网络，直接从 **GB2312** 解码生成
  （1–9 区符号 + 16–55 区一级汉字 3755 字，共 4532 字形），调 `lv_font_conv` 出 LVGL 8.4 格式。
- 生成 **12 / 16 / 20** 三个字号（对应界面上实际用到的槽位），4bpp + 压缩存储，
  合计约 1.3MB flash（16MB 里可接受）。
- `src/fonts/fonts.c`：拷一份 `lv_font_montserrat_*` 再把 `fallback` 指向中文模，
  得到 `font_mix_12/16/20()` —— 拉丁字母保持原度量（版面不会因换字体而错位），汉字自动回落。
- 配套两个必须改的地方：
  1. `proto.cpp` 的 `copy_ascii` 会把所有非 ASCII 字节换成 `.`，中文到屏上就是一串点；改成
     `copy_utf8`，按 UTF-8 序列整字拷贝，放不下整个字就丢掉（宁可少一个字也不留半个乱码）。
  2. `BUDDY_LABEL_LEN` 等按"字符数"定的缓冲要按字节放大 3 倍（21→64、47→128），
     否则中文标题会被从中间截断。

编译结果（C6）：Flash 46.3%（3.04MB / 6.5MB），RAM 31.3%。首次编译约 9 分钟（三个字模文件
各 2–4MB 源码），之后增量 2–3 分钟。

## 21. 桌面端窗口：WebView2 → 原生控件（2026-12-06）

现象：双击 `AgentDeck.exe` 出来一个纯黑窗口，标题只有 "AgentDeck"，看不到任何地址 ——
而"把地址告诉用户"恰恰是这个窗口唯一的职责。

排查记录（避免以后重走）：

1. `msedge --headless=new --screenshot` 渲染 `http://127.0.0.1:8788/` → 页面完全正常
   （配额卡、进度条、任务行都在），排除网页本身的问题。
2. pywebview 加载一段纯本地 HTML（一个红色 Hello）→ **同样白屏**，排除跨域、
   服务未就绪、页面 JS 报错。
3. `evaluate_js` 探不到输出，Chromium 侧日志给
   `Failed to unregister class Chrome_WidgetWin_0. Error = 1411`；
   追加 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--disable-gpu` 无效。
   → pywebview 6.2.1 + WebView2 158 在这台机器上渲染层是坏的。

结论：**关键信息不能依赖 WebView2 显示**。改用 tkinter 原生窗口（GDI 绘制，无浏览器运行时），
exe 也不再引入 pywebview。

窗口内容（按重要性）：

- 局域网地址大号显示 + 本机地址小号，**点地址即复制**到剪贴板
- 6 位配对码（3-3 分开）+ 倒计时；低于 60s 变橙，锁定变红
- 已配对设备的 IP 与 online/offline
- 三个动作：在浏览器打开 / 独立窗口打开（`msedge --app=`，无地址栏）/ 换配对码
- 底部：服务在线状态、端口、UDP 8790

两个必须记住的坑：

1. **DPI**：系统是 150% 缩放（物理 2560×1600 / 逻辑 1707×1067）。必须先
   `SetProcessDpiAwareness(2)`，再取 `winfo_fpixels("1i")/96` 作为 scale
   **同时放大窗口尺寸与所有 padding**；否则字被系统位图拉伸发虚，窗口尺寸和截图都对不上。
2. **Tk geometry**：只给 `"+x+y"` 时，若窗口尚未 map，Tk 会沿用错误的 requested size，
   把窗口压成标题栏大小（实测 237×39 = 标题文字宽度）。尺寸与位置必须一次给全：
   `geometry(f"{w}x{h}+{x}+{y}")`。

验证手段（重要）：

- `GetWindowRect` + `PrintWindow(hwnd, hdc, 2)` 抓窗口**自身**内容，不受窗口层级/遮挡影响，
  这是本次能确认 exe 显示正确的关键；`bridge/_printwin.py` 是个一次性小工具。
- `ImageGrab` 抓屏前必须先声明 DPI 感知，否则 150% 缩放下只会抓到窗口左上 2/3，
  看起来像"内容被裁"。

## 22. 配额页的语义修正（2026-12-06）

用户质疑"额度看着不对、是不是 mock"。核对结论：**数字全是真的**，错在文案与语义混装。

| 条目 | 真实来源 | 语义 |
|---|---|---|
| CURSOR `50%` `$100 / $200` | `GetCurrentPeriodUsage`：`totalPercentUsed=50` `totalSpend=100` `displayThreshold=200` `billingCycleEnd` | **已用**一半，不是"还剩一半" |
| WORKBUDDY `114.0k / 300k` | `workbuddy.db` · `session_usage.used/size` | **上下文窗口占用**，会随对话涨、压缩后回落（实测 172.7k → 98.2k） |
| DSH `no key` | 无 `DEEPSEEK_API_KEY` | 不编数字，进度条留空 |

改了两处：
1. 页标题 `what's left` → `usage`。原文案与 Cursor 的"已用 50%"方向相反，是"看着不对"的直接原因。
2. WorkBuddy 副标题 `context · N sessions` → `context · fullest of N`：百分比取的是**最满的那条会话**，
   不是几条合计，写 `N sessions` 会让人误读成加总。单会话时写 `context window`。
3. 顺手修 bug：`_workbuddy_item()` 原本 24h 内没活跃会话时 `or rows` 回退到全部历史，
   会把几轮前早该压缩掉的旧占用当当前值显示；改为直接返回 None（宁可不显示）。

## 23. 关闭 / 最小化 / 退出（2026-12-06）

行为约定：

- **点 ×** → `iconify()`，最小化到任务栏（任务栏保留按钮，点一下回来）。不是退出，桥接服务和设备连接都不受影响。
- **托盘图标右键 → 退出** → 真正结束：停托盘、`root.after(0, root.destroy)`、0.8s 后 `os._exit(0)` 兜底。
- **托盘双击/左键** → 还原窗口（`deiconify` + `state("normal")` + `lift`）。

三个必须注意的点：

1. **不能用 `withdraw()`**：那样窗口连任务栏按钮一起消失，用户会以为程序已经退了，
   找不到才去再双击 exe。要"最小化"就用 `iconify()`。
2. **Tk 只能在主线程操作**：托盘菜单回调跑在 pystray 的线程里，直接 `destroy()` 会抛 TclError，
   结果窗口关不掉、服务还在跑（最坏情况：用户以为退了，任务管理器里还在）。
   必须 `root.after(0, root.destroy)` 把销毁动作丢回主线程；`CLEAN-EXIT` 实测通过。
3. **单实例**：`CreateMutexW("Global\\CursorBuddy.App")`，第二次启动检测到 `ERROR_ALREADY_EXISTS`
   就把已有窗口 `ShowWindow(SW_RESTORE)` 唤到前台然后自己退出。
   没有这条，最小化到托盘后再双击 exe 会多出一个窗口 + 一个托盘图标，"退出"只关掉其中一个，
   另一个继续占着 8788。

托盘菜单：显示窗口 / 在浏览器中打开 / 换配对码 / ─── / 退出。首次最小化时弹一次气泡
提示"退出：右键托盘图标 → 退出"，只在第一次，不反复打扰。

## 24. 配额金额单位错误（2026-12-06，Free 账号暴露）

用户截图 Cursor 面板显示 **Free Plan**，而我们的配额卡写着 `$100 / $200` —— 免费版不可能有 $200，
于是回头核对接口文档：

```
Amounts: cents (divide by 100 for dollars)     ← 金额是「分」
displayThreshold: 200  // basis points         ← 这个是基点，不是额度
```

原来的代码把 `totalSpend` 当美元、把 `displayThreshold` 当额度上限，两个都错，金额放大了 100 倍。
Free 账号实测：`totalSpend=100`（$1.00）、`includedSpend=0`、`bonusSpend=100`（$1 赠送）、
`GetPlanInfo.planName="Free"`、**没有 `limit` 字段**（included 额度为 0）。

修正后：

- 金额统一 `/100`，显示 `$1.00 used`；有 `planUsage.limit` 才显示 `$1.00 / $20.00` 形式，
  **没有就不给分母**，不拿 `displayThreshold` 凑数。
- 计划名改用 `GetPlanInfo.planName`（"Free"/"Pro"），副标题变成 `Free · resets in 4d 20h`，
  用户一眼能对上是哪个账号。

顺带看清了 Free 的 50% 是怎么来的（这才是"看着不对"的深层原因）：

| 字段 | 值 | 含义 |
|---|---|---|
| `autoPercentUsed` | 100 | Auto 池**已耗尽** |
| `apiPercentUsed` | 0 | API 池一点没用 |
| `totalPercentUsed` | 50 | 两池加权，所以不是"还剩一半" |

也就是说：Free 用户看到 50%，其实 Auto 模式已经用完了。这一点目前只在文案上体现为
`$1.00 used`，若要更直白（例如把 Auto 池单独列一行或加橙色警示），需要扩展协议字段。

---

## 25. 更名：Cursor Buddy → AgentDeck（2026-12-06）

**为什么改**：这块屏现在同时显示 Cursor、WorkBuddy、DSH 三家的状态（见 §19、§22），
名字里带 Cursor 会让人以为它只能看 Cursor；而且 WorkBuddy 也在读同一块屏，
一个厂商名挂在总入口上，其余几家就成了"寄生"。改名是一次身份切换，不是文案润色。

**新名字**：`AgentDeck`。理由：deck 自带"台面上的一块控制台"的意思，不绑定任何厂商；
纯 ASCII、无空格，AP 热点名、mDNS 主机名、exe 名、Python 模块名都能直接用。

**改了什么**（三层里做了前两层，第三层故意没做）：

| 层 | 项 | 旧 | 新 |
|---|---|---|---|
| 显性 | 显示名 | `Cursor Buddy` | `AgentDeck` |
| 显性 | 窗口标题 / 托盘 / 虚拟屏 / 固件关于页 | 同上 | 同上 |
| 显性 | 日志与数据目录 | `%APPDATA%\CursorBuddy` | `%APPDATA%\AgentDeck` |
| 显性 | 打包产物 | `CursorBuddy.exe` / `CursorBuddy.spec` | `AgentDeck.exe` / `AgentDeck.spec` |
| 文件 | 桥接模块 | `buddy_bridge.py` | `agentdeck_bridge.py` |
| 文件 | 钩子脚本 | `cursor-buddy-hook.cmd` | `agentdeck-hook.cmd` |
| 网络 | AP 热点 | `CursorBuddy-XXXX` | `AgentDeck-XXXX` |
| 网络 | mDNS / hostname | `cursorbuddy` | `agentdeck` |
| 网络 | 设备自报名 | `CursorBuddy-<id>` | `AgentDeck-<id>` |
| 协议 | UDP 发现包 | `CB_FIND_V1` | `AD_FIND_V1` |
| 协议 | 令牌前缀 | `cb_` | `ad_` |
| 协议 | 令牌 HTTP 头 | `X-Buddy-Token` | `X-AgentDeck-Token` |
| 本地 | 单实例互斥体 | `Global\CursorBuddy.App` | `Global\AgentDeck.App` |

**故意没改的**：
- `BUDDY_*` 等 C 宏（`BUDDY_MAX_SESSIONS`、`BUDDY_LABEL_LEN`、`BUDDY_FW_VERSION`、
  `BUDDY_FB_DIV`……约 40 处）。纯一致性收益，改完还得双平台重编验证，
  与"改名让用户不困惑"这个目标无关，留作独立的一次清理。
- CJK 字体符号前缀 `cb_cjk_12/16/20`（`tools/gen_cjk_font.py` 生成、`fonts.c` 引用）。
  改它就得重新生成 1.3MB 字体，收益为零。
- 仓库目录名 `cursor-buddy`。改名会打乱工作区、构建产物和历史路径，
  应当由用户单独做（关掉应用后整体重命名一次）。

**兼容处理**（这类改名最容易漏的地方）：
1. `hooks.json` 里存的是**绝对路径**。`hooks_install.py` 现在用 `MARKS = ("agentdeck-hook", "cursor-buddy-hook")`
   两套标记一起识别，`install()` 会顺带删掉旧的 `cursor-buddy-hook.cmd`——否则重装后会留下
   指向已删除脚本的条目，Cursor 每次事件都执行失败。
2. 固件 `bearer()` 同时接受 `X-AgentDeck-Token` 和 `X-Buddy-Token`，旧配对不会被新桥接直接拆散。
3. `%APPDATA%\CursorBuddy` 整个目录已迁到 `%APPDATA%\AgentDeck`；`devices.json` 里的
   令牌是设备无关的字符串，迁移后无需重新配对。

---

## 26. 模拟设备与体检脚本（2026-12-06）

**为什么重写 `bridge/mock_device.py`**：旧版提供 `POST /api/pair`——设备自己出码、电脑输码。
这个方向在 2026-12-06 已经反过来（§22：电脑出码、设备输码），而**固件从来没有那个端点**。
也就是说，拿旧 mock 验证"配对能通"是假的：真板子刷上去，配对第一步就没有 URL 可打。
这类幻觉比没有 mock 更贵——它把问题推到了硬件上才暴露。

现在的 mock 只实现固件真实存在的四个端点，字段、状态码、错误串逐条对齐：

| 端点 | 行为 |
|---|---|
| `GET /api/hello` | `name`(AgentDeck-<id>)/`fw`/`model`/`paired`/`batt`/`chg`/`ip`/`ap`；`batt==255` 归 0 |
| `POST /api/state` | 令牌错 → 401 `bad_token`；`len<8` → 400 `bad_frame`；`t!="st"` → 400；成功 → `{"ok":true}` |
| `POST /api/revoke` | 固件是 `if (g_has_th && !th_check(...))`——没配对时不需要令牌，重复解除幂等 |
| `POST /api/wifi` | 手工取 `ssid`/`pwd`；空 ssid → 400 `bad_ssid "ssid empty"`；成功 → `{"ok":true,"reboot":true}`（真机随后重启） |

配对方向也照抄固件：mock 是**申请方**，启动后用 `--claim <码> --pc <host:port>` 去
电脑的 `/pair/claim` 换令牌，存的是 `sha256(token)`（对应 NVS 里的 32 字节），重启即失配——
和真板子掉电重连的行为一致。

它还把收到的帧按 480×480 屏的样子打在控制台上（按 `east_asian_width` 算中文占两列、
逐字符截断，不切半个汉字）。两个刻意的取舍：
- **不做 seq 去重**。固件 `proto.cpp` 只把 `q` 存进 `model.seq`，从不拿它丢弃帧；mock 若去重，
  就会出现"真机能显示、mock 却不显示"的分歧。
- **只有画面变了才打印**。桥接每秒推一帧，计时器每秒都在变，所以这只是在控制台尺度上
  抑制重复输出，协议行为一点没动。

**`bridge/device_check.py`**：零依赖的设备体检，刷机前后都能跑。

```
python bridge/device_check.py --host 192.168.5.xxx --port 80 --token ad_xxx
```

11 项检查：hello 的 8 个字段、名字前缀、`paired` 是布尔、`batt` 落在 0..101、未知端点 404、
坏令牌 401、5 字节短帧 400、非 `st` 帧 400、合法帧 200、同帧重发仍 200。
**它绝不调用 `/api/revoke` 和 `/api/wifi`**——在真机上这两条一个会解除配对、一个会重启设备，
体检脚本不该有副作用。

**顺带修掉的推送线程隐患**（`device.py` 的 `DeviceLink._run`）：原来 `except Exception: continue`
是静默的，而 `_push` 的 401 分支里 `store.update()` 若因写盘冲突抛错，会连着把线程一起带走——
表现是屏幕永久停在最后一帧、日志里一个字都没有。现在循环体整体兜底、`store.update()` 走
`_mark()` 吞掉写盘异常，组帧失败限流打日志（每分钟一条）。


## 27. 配额页版式（照 AgentMeter 重做）

参考 `https://github.com/prabhavalabs/agentmeter` 的仪表盘观感，480×480 上重排配额页。
**同一套数字要在两处实现**：`firmware/src/ui.cpp`（真机）与 `bridge/virtual_screen.html`
（网页镜像）。两边坐标都按 480 原生写，没有缩放，改一边就要改另一边。

### 版面（y 轴自上而下）

| 元素 | 位置 | 说明 |
|---|---|---|
| 品牌 `AgentDeck` | (34, 26) 20 号 | 深浅两档灰，不用彩色 |
| 状态胶囊 | 66×22 r11 @ (446−66, 25) | `LIVE` / `STALE` / `OFFLINE`，见下 |
| 分隔线 | y=62，宽 412 | 1px `0x1A1A1A` |
| 分区标题 | y=74，10 号 | 左 `QUOTA`（`C_MUTED`），右 `LAST 10 MIN`（`0x3F444B`） |
| 走势线区 | y 96..186 | 三条 `lv_line`，无坐标轴、无网格，只有 1px 基线 @186 |
| 三行指标 | y = 202 + i·74 | 见下 |
| 页脚圆点 | y=448/451，间距 13 | 7px，当前页白 90% |

单行（每个配额项）：
- 身份块：**40×40 圆形**（`LV_RADIUS_CIRCLE`）@ (34, y)，**身份色 20% 透明底 + 品牌图元**，
  不认识的名字退回 16 号首字母。图元抄 AgentMeter 的 SF Symbols 语义——
  `hexagon`（Codex）/`asterisk`（Claude）/`sparkle`（Gemini）/`cube.transparent`（Cursor）——
  他们没有 svg/png 资产可拷，是 `ProviderMark.swift` 里用系统符号画的，所以这里用 `lv_line`
  按同样的比例复刻（0.48/0.50/0.52 × 40）：CURSOR = **立方体线框**（六边形 + 三根辐条），
  WORKBUDDY = **六芒星**，DSH = **四角星**。坐标写死在 `ui.cpp` 的 `P_HEX/P_STAR/P_SPARK`
  与网页 `qMark()` 里，两边一字不差；线宽 2、圆头。
- 名称 16 号 @ (86, y+3)，宽 150（`LONG_DOT` 省略）——236 处收尾，给右边 28 号百分比留 10px。
- 百分比 28 号白、右对齐、右边界 446（宽 200，pos `446−200`）。
- 副标题 12 号 `0x7E848D` @ (86, y+27)，宽 360。
- 进度条 360×4 r2 @ (86, y+51)，底 `0x0F0F0F`。

### 三个刻意的决定

1. **身份色只标识"是谁"，危险度只染进度条。** CURSOR `#60A5FA` / WORKBUDDY `#34D399` /
   DSH `#C084FC` / 其它 `#94A3B8`；进度条按 60/85 分档绿/琥珀/红（`quota_col`）。
   否则"是谁"和"多危险"两个信息会互相污染——整个卡片变红时看不出是哪个 provider。
2. **余额型（`pct < 0`）不画进度条、不画走势线。** DSH 是余额没有分母，`¥8.54` 和 `50%`
   不是同一种量；给它一根条只会让人以为余额占某个额度的比例。右侧改成 20 号灰字直接显示金额。
3. **走势线不画坐标轴。** 480 宽塞得下三条线就塞不下刻度；只有一条基线做参照，
   看的是"趋势"不是"读数"，读数在下面的行里。

### 走势数据（10 分钟环）

`bridge/quota.py` 维护一个 40 格的历史环（`HIST_N 40`、`HIST_SEC 15`），`/state` 的
`quota.hist` 每项是 `{cursor, workbuddy, dsh}` 的百分比，`-1` 表示没采到或无分母。
固件侧对称：`model.h` 的 `BUDDY_HIST_N 40` / `BUDDY_HIST_MS 15000`，`proto.cpp` 每收到一帧
且距上次打点 ≥15s 就写一格；格子没满时**从左往右长**，与网页 `k/(Q_HIST−1)` 的映射一致。
`hist_n < 2` 时不画线，显示 `collecting…`。

**三个常量必须同值**：`HIST_N`（python）、`BUDDY_HIST_N`（固件）、`Q_HIST`（网页）。

### 状态胶囊的判据

`age = millis() − last_rx`：`< 5s` → `LIVE` 绿；`< 60s` → `STALE` 琥珀；否则 `OFFLINE` 灰。
判的是"帧到没到"，不是"桥接进程活没活"——屏幕只知道自己收到了什么。
网页镜像用 `/state` 的 `connected` 与 `total` 近似同一条线。

### 顺带修的字体缺字

Montserrat（LVGL 内置）只有 `0x20-0x7E`，GB2312 符号区里也没有 `·`(U+00B7) 和 `¥`(U+00A5)。
LVGL 遇到缺字是**静默跳过**，屏上表现为 `$1.00 used  resets in 4d`（少一个点）、
`8.54`（少货币符号）。已在 `firmware/tools/gen_cjk_font.py` 的符号表补上
`· ¥ — •`（4 个字符，三档字号各 +1.3 KB 左右）并重新生成字模。

### 预览与验收

- `python bridge/agentdeck_bridge.py` → 打开 `http://127.0.0.1:8788/`，canvas 就是 480×480 原尺寸。
- `?demo=1` 造 40 个样本的走势数据看曲线；`?one=1` 强制单会话看任务页大圆环（平时
  WorkBuddy 总有会话，本机很难自然出现单会话）；`?page=1..3` 直接跳页。
- 任务/设备/设置三页只统一了顶栏与分区标题，内容版式未动。

## 28. 详情页：点开一条会话（2026-12-06）

列表帧里每行的 `detail` 只发 40 字符——够看清"在干什么"，看不到完整命令。要原文就得
点开。**难点在方向**：设备是纯 server，除了配对，它从不主动连电脑；而"用户刚点了一下"
这件事只发生在设备上。所以意图只能捎带在电脑推送的回执里，不新增端点、不轮询：

```
电脑 POST /api/state (st 帧) ──▶ 设备画列表
                              用户点第 2 行 → 记住 sid
设备 200 {"ok":true,"want":{"k":"d","sid":"a1b2c3d4"}} ──▶ 电脑
电脑 POST /api/state (dt 帧) ──▶ 设备画详情页（整屏遮罩）
```

- `want` 是**一次性**的：`ui_take_want()` 取走即清；电脑读到就补一帧 `dt`。
  `dt` 本身不重发，用户再点一次列表就会再说一遍。
- `dt` 与 `st` 走同一个端点、同样要令牌、同样算一次 `pushes`。固件 `proto.cpp` 在
  `t == "st"` 判断**之前**处理 `t == "dt"`，因此 `dt` 不动 `seq`、不动会话列表。
- 会话短 id `si` = `sid[:8]`（固件 `BUDDY_SID_LEN 12`）。列表帧带上它，详情帧用它回认。

### 固件（`firmware/src/`）

| 文件 | 改动 |
|---|---|
| `model.h` | `d_sid/d_label/d_action/d_status/d_text[180]/d_model/d_note`、`d_step`、`d_elapsed`、`d_on`、`d_seq`（每收一帧 dt +1，界面靠它判断"又点了一次"） |
| `proto.cpp` | `dt` 分支；`st` 的会话项多解析一个 `si` |
| `ui.cpp` | 详情页建在 `lv_layer_top()`（盖住 tileview，不占滑动序列、不影响配对页）；点行/点整页 → `want_detail(sid)`；点遮罩任意处关闭 |
| `net.cpp` | `h_state` 成功后问 `ui_take_want()`，有就回 `{"ok":true,"want":{...}}` |

版面与列表页同一套边距：`DETAIL` 12 号 @ (34,38) + 右侧状态与时长；1px 线 @ y=62；
会话名 20 号 @ (34,103)；正文 16 号从 y=143 起、行距 24、`LV_LABEL_LONG_WRAP`（170 字符
≈ 7 行，到 311，离页脚 400 还有余量）；页脚 12 号 @ y=408 是 `动作 · step · 模型`；
底部居中 `tap anywhere to close`。状态与时长跟着列表帧走，所以详情页不会越看越旧。

### 电脑端（`bridge/`）

- `agentdeck_bridge.py`：`DETAIL_KEEP = 170`——状态机内部按这个截（原来命令只留 48-56），
  列表帧仍在 `wire()` 里截到 40。`Machine.detail(sid)` 返回一帧 `dt`，找不到返回 `None`。
- `device.py`：`DeviceLink(store, wire_fn, detail_fn)`；`_push` 解析 200 的响应体，见
  `want.k == "d"` 就调 `_send_detail()` 补一帧。补发失败**静默**——用户再点一次即可。
- `mock_device.py`：`--tap N` 或运行时敲 `0-3` 就当"点开了第 N 行"，收到 `dt` 打印
  `DETAIL` 块。`device_check.py` **故意不测 dt**：它会在真机上留下一屏只能用手关掉的详情，
  体检脚本不该这样。

### 网页镜像

`bridge/virtual_screen.html` 的 `/state` 里本来就带着完整 `detail`，所以网页不需要这套往返：
点列表行（或单会话页任意处）直接打开同一版面的详情，点任意处关闭。`?detail=1` 供走查直接打开。

### 正文从哪来

详情页的价值全在"列表装不下的那句话"，所以状态机里各事件的文本保留到 170 字符
（`DETAIL_KEEP`），列表帧才截到 40（`wire()`、网页 `listDetail()` 各自截）。

- Cursor 行：`tool_detail()` 里按工具类型的 `_clip(...)` 全部改成 170，正文就是 shell 命令原文、
  文件路径、prompt 原文。
- WorkBuddy 行：库里**没有消息正文表**（19 张表里只有 sessions/session_usage 这些），
  所以给元数据——`wb_tasks.py` 产 `dx = "context 154k / 300k\n1 unread\n<cwd>"`，
  `Machine.detail()` 里 `dx` 优先于 `d`。
- `dx` 里的换行在固件端由 `LV_LABEL_LONG_WRAP` 处理；网页 `wrapText()` 必须先按 `\n`
  切段再折行（canvas 的 `fillText` 不认换行符），否则三行会挤成两行。

### 调试这页时的两个坑

- `TokenStore.update()` 曾经整对象替换记录：推送线程攥着配对前的旧 `DeviceRecord`，
  401 分支一 `update()` 就把刚换的新令牌覆盖回旧的，于是**配对成功后屏幕永久不动**、
  文件里却是新令牌（`len(stack)` 里 401 打不停）。现在 `update()` 只合并
  `online/last_error/last_seen/seq`，令牌只能由配对流程改。
- Windows 上 `HTTPServer` 默认 `allow_reuse_address=1`，两个 mock 能同时绑 8808 并把请求
  随机瓜分——"一半 401"的假象。mock 已改成 `allow_reuse_address = False`（宁可起不来）。
  排查前先 `netstat -ano | findstr :8808` 确认单实例，孤儿 python 会一起写同一份 `devices.json`。
- `AGENTDECK_LINK_DEBUG=1` 让 `_push` 打印 `[link] <id> -> <code>`，是"屏幕停住"的第一手证据。

## 29. 离线时钟页：电脑不在的时候（2026-12-06）

电脑关机 / 合盖之后，屏幕上原本停在最后一帧：配额是死的、列表是死的，看起来像设备卡住了，
而且静止画面在 AMOLED 上会烧。**超过 2 分钟没收到帧，整屏换成时间 + 日期 + 天气**；
收到任意一帧立刻切回。点一下可以先看回列表（`BUDDY_SNOOZE_MS` 60 秒后自己再出现）——
"我就想看一眼刚才那个任务"是真实需求，不该逼人打开电脑。

```
电脑安静 ──2min──▶ 时钟页（时间/日期/天气）
收到任意 st/dt 帧 ──▶ 立刻退回列表
时钟页上点一下 ──▶ 回列表，60 秒后自己再出现
```

### 为什么设备自己去取数据

时间必须设备自己对 NTP，天气也必须设备自己按坐标去问——**电脑关机了，没人能替它问**。
桥接只负责把"地点"捎过来（每帧的 `wx` 字段），因为地点是用户的配置，不是设备的状态。

**不用 IP 定位**：实测这台机器的出口 IP 在香港，`http://ip-api.com/json/` 返回
`{"city":"Kwai Chung","lat":22.374,"lon":114.1369}`——上海会显示成香港，比不显示还糟；
ip-api 免费版走 https 直接 403。所以固定坐标（默认上海 31.22/121.46），桥接可配。

open-meteo 的纯 HTTP 可用（200、无 key、无重定向），所以设备端不需要 TLS，
`HTTPClient` + `ArduinoJson` 就够，不引入证书包（省 100KB flash）。

### 取数节奏（`net.cpp` 的 `wx_tick()`）

| 时机 | 行为 |
|---|---|
| WiFi 一起来（一次） | `configTime(tz*3600, 0, "ntp.aliyun.com", "ntp1.aliyun.com", "pool.ntp.org")`，时区取自 NVS（`wtz`，默认 8） |
| 每 tick | `getLocalTime(&t, 0)`：对上了就 `time_ok = true`，之后不再问 |
| 电脑安静 ≥ 30s（`WX_QUIET_MS`） | 才允许取天气：成功过 → 30 分钟一次（`WX_EVERY_MS`）；没成功 → 60 秒重试（`WX_RETRY_MS`） |

只在电脑安静时才取，是因为 `HTTPClient::GET()` 是阻塞的（超时 4s）。正常连着电脑的时候
一次都不取，用户滑动列表不会被卡住。

地点只在**真变了**才写 NVS（`net_set_location()` 里比 `fabsf` 与 `strcmp`）：每帧都写会把 flash 写坏。
默认值在 `net_begin()` 里由 `wx_load()` 读：`wlat/wlon/wcity`。

### 版面（480×480，与 `virtual_screen.html` 的 `drawClock()` 同坐标）

| 元素 | 位置 | 字号 / 颜色 |
|---|---|---|
| 品牌 `AgentDeck` | (34, 26) | 20 / `C_TEXT` |
| 胶囊 `NO PC` | 66×22 r11 @ (446-66, 25)，1px `C_ACC` 描边 | 10 / `C_ACC` |
| 分隔线 | 412×1 @ (34, 62) | `0x1A1A1A` |
| 时间 `15:25` | 居中 @ y=96（宽 480） | **48** / `C_TEXT` |
| 日期 `SUN 7 DEC` | 居中 @ y=170 | 16 / `C_DIM` |
| 天气 `27°C  DRIZZLE` | 居中 @ y=232 | 20 混排 / `C_TEXT` |
| 来源 `Shanghai · weather 12m ago` | 居中 @ y=274 | 12 混排 / `C_MUTED` |
| 提示 `no pc for 14m · tap to see the last screen` | 居中 @ y=440 | 12 混排 / `0x4B5563` |

- 时间还没对上（刚开机、没网）显示 `--:--` + `waiting for network time`；没 WiFi 时天气行显示 `no wifi`。
- WMO `weather_code` 映射成词（`CLEAR / PARTLY CLOUDY / OVERCAST / FOG / DRIZZLE / RAIN / SNOW /
  SHOWERS / SNOW SHOWERS / THUNDER`）——字体只有西文，不画图标。
- 时钟页与详情页同在 `lv_layer_top()`（时钟后建，画在上面）；详情开着就不弹时钟。

### 字体

`12°C` 的 `°`（U+00B0）不在 Montserrat（只有 0x20-0x7E）、也不在 GB2312 符号区，
LVGL 会静默跳过 → 屏上变成 `27C`。所以 `firmware/tools/gen_cjk_font.py` 的
`extra` 又加了一个 `°`（`"\u00b7\u00a5\u2014\u2022\u00b0"`），重生成 12/16/20 三档 → 4537 字形。

### 配置

```
python bridge\agentdeck_bridge.py --wx-lat 39.90 --wx-lon 116.40 --wx-city Beijing
```

地点随每帧 `wx: {la, lo, c}` 下发给设备（重复发没有代价，设备只在变化时落盘）。

### 预览

`http://127.0.0.1:8788/?clock=1` 走查版式；`&wx=27.5,51` 强行指定温度与 WMO code
（headless 截图时 `fetch` 常在虚拟时间预算里来不及完成，直接给值更可靠）。

## 30. 番茄钟页：最左边那一页（2026-12-06）

### 为什么计时器在设备上

番茄钟的意义是"接下来 25 分钟专心做一件事"，而这 25 分钟里电脑完全可以不在
（出门、开会、合盖）。所以计时不能问电脑要，也不能跟着 `/api/state` 的帧走：
`ui.cpp` 里一个 `millis()` 差值的状态机就是全部实现，不占协议、不占内存里的会话表。
代价是设备重启会丢——这是可接受的，番茄钟本来就是随手设一次的临时约定。

### 页序变了

```
UI_V_POMO 0 · UI_V_QUOTA 1 · UI_V_TASKS 2 · UI_V_DEVICES 3 · UI_V_SETTINGS 4 · UI_V_COUNT 5
```

最左边 = 主动开始一件事（番茄钟），往右才是"电脑那边在干什么"和额度。
**配对成功后仍落在 QUOTA**（`main.cpp` 两处 `ui_go(paired ? UI_V_QUOTA : UI_V_PAIR)`）：
用户最常问的是"额度还剩多少"，不该强迫他先看番茄钟。
`mk_dots()` 用 `UI_V_COUNT` 算间距，所以点数自动从 4 变 5；`mk_head(p, UI_V_*)` 的胶囊
数组也按枚举索引，页序改了不用动它们。

### 版式（480×480）

| 元素 | 位置 / 尺寸 | 字号 / 色 |
| --- | --- | --- |
| 顶栏 | `mk_head(p, UI_V_POMO)` | 同其它页 |
| 左标题 `POMODORO` | 10 号 @ (34, 74) | `C_MUTED` |
| 右 `CYCLE 3` | 宽 220 右对齐 @ (446-220, 73) | 12 / `0x3F444B` |
| 圆环 | 296×296 @ 顶部居中 y=92（线宽 14，`arc_rounded`） | 底 `C_TRACK` |
| 剩余时间 `17:04` | 环心 (0, -14) | **48** / `C_TEXT` |
| 阶段 `FOCUS` / `BREAK` / `PAUSED` | 环心 (0, 40) | 16 / `C_DIM`（休息时 `C_OK`） |
| 提示 | 宽 412 居中 @ y=404 | 12 混排 / `C_MUTED` |
| 页点 | `mk_dots(p, UI_V_POMO)` | 5 个 |

环画的是**剩余**：`lv_arc_set_angles(arc, 0, 360*left/total)`，从 12 点顺时针，
时间越少环越短。颜色三态：跑着 `C_ACC`（琥珀）、休息 `C_OK`（绿）、暂停 `0x8A6A1F`（暗琥珀）；
未开始时 `deg=0`，只剩一圈 `C_TRACK` 的空环，读起来就是"还没开始"。

### 交互

- **点一下**（整页，`LV_EVENT_CLICKED`）：开始 / 暂停。暂停时把 `pomo_end - millis()` 回算成
  `pomo_left`，所以暂停再继续不会漂。
- **长按**（`LV_EVENT_LONG_PRESSED`）：回 `READY` 25:00。`CYCLE` 计数不清零——它是"今天做了几轮"。
- **到点**：切到下一段（专注→休息 5 分钟，休息→专注 25 分钟），**不自动开跑**。
  人可能不在，自动开始的休息等于没休息。
- 到点那一刻 `ui_go(UI_V_POMO)` 把屏幕滑回这一页 —— 没有喇叭，这就是提醒本身。
- 到点后 60 秒内不许时钟页盖上来（`pomo_busy()` 同时看 `pomo_run` 与 `pomo_hold_to`）：
  番茄钟跑着说明人就在桌前，整屏时钟会把他刚点的那页抢走。

### 网页同步

`bridge/virtual_screen.html` 的 `drawPomo()` 是同一套坐标（环心 (240,240)、半径 141、线宽 14），
本地用 `Date.now()` 跑同样的状态机，只为走查版式——设备上的计时跟网页无关。

```
http://127.0.0.1:8788/?page=0               # 空环，未开始
http://127.0.0.1:8788/?page=0&pomo=run      # 跑着（17:04 → 琥珀环）
http://127.0.0.1:8788/?page=0&pomo=paused   # 暂停
http://127.0.0.1:8788/?page=0&pomo=break    # 休息（绿环、CYCLE 3）
```

截图存 `docs/screens/pomo.png`、`pomo-run.png`、`pomo-break.png`（Chrome headless 940×620
截后 `crop((62,62,542,542))`）。实测：环 x 92..387、y 92..387（直径 296、环心 239.5），
时间墨迹 183..297 居中，提示 170..310，页点首个在 x=214。

## 31. 喝水提醒

电脑在不在都该提醒喝水，所以和番茄钟一样，计时器跑在设备上：`ui.cpp` 的 `water_tick()`。
它不进 wire 协议、不问桥接——一杯水下肚这件事，电脑没有资格替用户记。

### 节奏与状态

| 项 | 值 | 说明 |
| --- | --- | --- |
| 提醒间隔 | 45 分钟（默认） | 设置页 `Water` 一行可改成 30 / 45 / 60 / off |
| 整屏停留 | 40 秒（`WATER_SHOW_MS`） | 没人点就自己退，不追着人喊 |
| 退后再来 | 10 分钟（`WATER_RETRY_MS`） | 连续弹会让人直接无视它 |
| 夜间静默 | 23:00-08:00 | 屏幕会亮，半夜弹等于喊人起床 |
| 杯数 | 存 NVS（命名空间 `water`） | 换天（`tm_yday` 变了）清零 |

三个前置条件缺一不可：已配对（配对页不该被盖住）、`Water` 不是 off、时钟页没开着
（电脑都不在了，人大概也不在）。时间没同步（刚开机没网）时不做夜间静默和换天判断，
宁可照分钟数提醒。

### 版面（480x480，坐标与固件同数）

| 元素 | 位置 / 字号 | 颜色 |
| --- | --- | --- |
| `AgentDeck` | (34,26) 20 号 | `C_TEXT` |
| `DRINK` 胶囊 | 66x22 r11 @ (446-66,25) 1px 描边 | `0x38BDF8` 70% |
| 分隔线 | y=62 宽 412 | `0x1A1A1A` |
| 玻璃杯 | 细线 5 点 @ (203,96) 74x94，两道水面 y=148 / y=166 | `0x38BDF8` |
| `TIME TO DRINK` | 居中 y=232，28 号 | `C_TEXT` |
| `N CUPS TODAY` | 居中 y=286，16 号混排 | `C_DIM` |
| 提示 | 居中 y=440，12 号 | `C_MUTED` |

玻璃杯用 `lv_line` 画轮廓（5 个点闭合）加两道水面，不是图标字体——杯子的形状比任何
现成符号都更像"水"。水面两条线的点坐标是**相对 line 对象**的，写绝对坐标会跑到杯子外面
（第一版就错了：水面落在 y=200/218，比杯底还低）。

### 交互

- 点整屏任意处 = 喝了一杯：杯数 +1 并落盘，40 秒的倒计时取消，下一轮从现在起算。
- 没人点：40 秒后退回原来那页，10 分钟后再弹。
- 设置页 `Water` 一行点一下在 `30 / 45 / 60 / off` 之间循环；改完从新的一轮重新计时。
- 优先级：`pan_water` 是 `lv_layer_top()` 上最后建的一层，盖在详情页和时钟页之上。
  反过来 `clock_wanted()` 里有 `water_open()`，提醒开着时时钟页不抢屏。

### 网页同步

`bridge/virtual_screen.html` 的 `drawWater()` 用同一套坐标（杯子 203..275、y 96..188，
文字 y=232/286/440）；设置页多了 `Water` 一行，点那行也会循环。

```
http://127.0.0.1:8788/?water=1           # 整屏提醒（3 杯）
http://127.0.0.1:8788/?water=1&cups=1    # 顺便看 "1 CUP" 的单数写法
http://127.0.0.1:8788/?page=4            # 设置页的 Water 行
```

截图 `docs/screens/water.png`、`water-one.png`，设置页 `settings.png` 已重生成。
实测：杯子 x 202..275 / y 95..188，水面 y=148 跨 208..269、y=166 跨 210..267，
标题墨迹 140..339、杯数 188..291、提示 148..332，全部居中 239.5。

## 32. 真机第一次刷入：LVGL 堆被撑爆（2026-12-06）

番茄钟 + 喝水提醒一起刷进板子之后，**开机就是重启循环**。串口只有 ROM 日志，然后是：

```
Guru Meditation Error: Core  0 panic'ed (Load access fault). Exception was unhandled.
MEPC    : 0x42009f78  RA : 0x42009264  ...
MCAUSE  : 0x00000005  MTVAL : 0x00000022
```

### 怎么读这段

```
riscv32-esp-elf-addr2line -pfiaC -e firmware/.pio/build/amoled216/firmware.elf \
    0x42009f78 0x42009264
```

```
0x42009f78: lv_obj_mark_layout_as_dirty at lvgl/src/core/lv_obj_pos.c:290
0x42009264: lv_obj_class_init_obj     at lvgl/src/core/lv_obj_class.c:107
```

`lv_obj_pos.c:290` 就是 `obj->layout_inv = 1;` 这一行，而 `MTVAL 0x22` 正好是
`layout_inv` 在 `lv_obj_t` 里的偏移 —— **`obj` 是 NULL**。

也就是说 `lv_mem_alloc()` 早就返回 NULL 了。LVGL 8.4 在 create 路径上并不会因为
`LV_USE_ASSERT_MALLOC` 就拦下来（断言没覆盖到这条），NULL 会一路传到 `lv_obj_class_init_obj`
才炸，所以看上去像是"LVGL 自己崩了"，其实只是**内存不够**。

### 真因与修复

开机时就把八层全屏控件一次性建好：五个滑动页 + 详情页 + 时钟页 + 喝水页（都在
`lv_layer_top()`）。`LV_MEM_SIZE` 当时只有 48KB，装不下。

- `firmware/include/lv_conf.h`：`LV_MEM_SIZE (96U * 1024U)`（48K → 96K）
- `ui_init()` 末尾加一行开机自检：

```
[lvgl] mem used 79508 / 98304  free 18796  biggest 18784  frag 1%
```

**实测占用 79,508 B**，所以 48K 必然失败、96K 留 18.8K 余量。RAM 从 31.8% 涨到 46.8%
（多出来的 48KB 是 .bss 里的静态池，C6 有 327KB，够用）。

余量低于 8KB 就该继续加，或者把新增的整屏层改成**懒建**（第一次真需要时再 build）——
继续加堆只是把问题往后推。

### 刷机本身的两个坑

1. **不要把 `pio run -t upload` 接进 `Select-Object`**。管道会缓冲到进程退出，看起来
   像"卡住五分钟"，实际是自己在擦 flash。改成重定向到文件 + 轮询。
2. **GBK 控制台下 PlatformIO 的进度条会让它自己的输出线程崩掉**：
   `UnicodeEncodeError: 'gbk' codec can't encode character '\u2591'`（`░`）。
   线程死了，上传就停在半路 —— 而那时 app 区已经被擦掉，板子当然起不来。
   必须：

```
set PYTHONIOENCODING=utf-8
set PLATFORMIO_DISABLE_PROGRESSBAR=true
```

刷成功的判据是三行都在：`Wrote … bytes … at 0x00010000`、`Hash of data verified.`、
`Hard resetting via RTS pin...`，随后串口出现 `AgentDeck · AMOLED 2.16 / ready`。

### 顺带确认的事实

- `[E][Preferences] nvs_open failed: NOT_FOUND`、`getString(): ssid NOT_FOUND` 在
  全新板子上是**正常**的：没配对、没配网，键本来就不存在。
- 没配网时设备开热点 `AgentDeck-xxxx`（192.168.4.1）；配对码要在设备屏上输，
  所以流程是：设备配网 → 局域网里扫到电脑 → 输电脑显示的 6 位码。
- 只连 USB 串口时，帧只更新模型，**不切页**：`ui_go()` 的入口判据是
  `net_info()->paired`，所以没配对就一直停在配对页。

## 33. 心跳帧必须是 st（真机第一次跑起来暴露的 bug）

**现象**：固件刷进真机后，桥接日志显示任务在更新、`/state` 里 `connected: true`，但屏幕一直停在开机那一页（未配对时的「找 WiFi / 配对码」页），怎么点都不动。

**根因**：桥接每 5 秒发一次心跳，内容是 `MACHINE.wire()` —— 也就是**完整的 st 帧**，只是把 `t` 从 `st` 换成了 `hb`：

```python
hb = MACHINE.wire()
hb["t"] = "hb"
LINK.send(hb)
```

而 `proto_feed()` 第一件事就是 `if (strcmp(type, "st") != 0) return false;`。于是电脑一空闲，串口/HTTP 里流动的只有被丢弃的 `hb`：

1. `proto_feed` 返回 false → `poll_serial()` 不调 `ui_apply()` → 屏幕不会再画任何一帧；
2. `m->last_rx` 不更新 → 顶栏胶囊 60 秒后掉成 OFFLINE，看起来像电脑关机了，其实一切正常；
3. 串口模式下更糟：`ui_note_serial()` 也在 `proto_feed` 成功分支里，所以「串口连着就当在线」这条自动跳页永远不触发。

**修法**：`hb` 和 `st` 在结构上是同一个东西（同一个 `wire()` 换了个类型标签），固件没有理由区别对待 —— `proto.cpp` 改成两者都接受：

```cpp
if (strcmp(type, "st") != 0 && strcmp(type, "hb") != 0) return false;
```

心跳照旧每 5 秒一次，`last_rx` 跟着跳，胶囊稳定在 LIVE，空闲时屏幕也不再冻结。

**顺带修掉的 mock 与真机分歧**：`device_check.py` 里有一项断言「未知帧类型 → 400 bad_frame」，`mock_device.py` 也是这么实现的。但固件 `h_state()` **根本不校验 `t`** —— 它只判 `body.length() < 8`，然后把整包交给 `proto_feed` 静默忽略，照样回 200。也就是说这一项在 mock 上是绿的、到真机上会红。现在两边都按固件的行为改成「未知类型 → 200 忽略」。

这正是 §26 那条老规矩的又一次应验：**mock 必须镜像固件，而不是镜像我们的想象**。差别在于这次的偏差方向是 mock 比固件更严格，而「更严格」的 mock 会让人误以为协议有约束。

**验证**（COM8，115200，真机）：

```
[ui] serial link up -> quota page
```

只推一帧 `{"t":"hb",...}` 就触发了自动跳页，说明 `hb` 已经走通整条链路。设备同时已经连上 WiFi（`[net] sta up 192.168.5.46`、`[wx] ntp ok 17:10`），但**还没有配对令牌**（NVS 里的 `th` 为空），所以现在走的是 USB 串口这条链路，不经过 `/api/state` 的令牌校验。

---

## 34. 键盘偶尔一次输入两个字符：触摸控制器的"残留帧"（2026-12-06）

### 现象
用户报：「键盘有时候按下去会触发两次」。配网键盘和配对码键盘都有，**随机**出现，
不是某个键的问题。

### 怎么查的（先量再改，别猜）
给 `firmware/src/main.cpp` 的 `touch_cb()` 加了 `TP_TRACE`：每次状态翻转就打一行
串口，带上这次按压的时长（`held`）和按下期间两次"读到坐标"之间最长的空档
（`blank_max`）。烧进去，请用户点 45 下，抓 `firmware/tools/tp_trace.py` 的日志。

关键数据（`blank_max` 单位 ms）：

```
[tp] t=25875 PR x=102 y=195
[tp] t=25898 REL held=23 blank_max=13
[tp] t=25924 PR x=102 y=195     ← 同一坐标，26ms 后又"按下"了一次
[tp] t=25950 REL held=26 blank_max=15
[tp] t=27979 PR x=108 y=274
[tp] t=28042 REL held=63 blank_max=13
[tp] t=28071 PR x=108 y=274     ← 同上
[tp] t=28093 REL held=22 blank_max=12
```

- 真实按压 60~140ms，按下期间的空档 **≤20ms**（控制器约 10ms 一帧，很稳）——
  也就是说"按下中途被判成松手"这个假设**是错的**，`blank_max` 根本没有超过读取周期。
- 但松手之后 **22~27ms 会再来一帧坐落在同一坐标上的"按下"帧**，持续 11~26ms。
  坐标一模一样到像素（102,195 这种），人手做不到 —— 是控制器在抬起帧之后补发的残留数据。
- LVGL 只认识"按下 → 松开"，这一帧残留就变成了**第二次点击**。键盘上一次按键输入两个字符。

### 修法（`firmware/src/main.cpp` 的 `touch_cb`）
`CST92xx` 是"报告制"（读一次队列就空），LVGL 是"电平制"（每次问你现在按没按），
两者之间需要一个**保持窗口**：读到 0 之后不立刻认松手，再等 `TP_HOLD_MS`。

```cpp
#define TP_HOLD_MS      55    // 空档 ≤20ms、残留帧 22~27ms 到，55 两者都覆盖
#define TP_MIN_PRESS_MS 0     // 关：会误杀 22ms 的真实短按
#define TP_RELEASE_GAP  0     // 关：会误杀"快速连按同一个键"（间隔可 < 100ms）
```

55ms 的窗口把残留帧**并进同一次按压**，LVGL 只看到一次按下、一次松开。

**特意没开的那两道闸**：`TP_MIN_PRESS_MS`（最短按压）和 `TP_RELEASE_GAP`（松手后的
不应期）看着更"安全"，实测都会误杀真实输入 —— 读数周期 30ms 时一次真实短按可能只
落到一帧（22ms），而人手连按同一个键的间隔可以短到 100ms 以内。留着常量、默认 0，
真遇到"隔很久才冒出来的幽灵点"再从日志定值。

### 验证
修完打开 `TP_TRACE`，请用户点 36 下抓日志：**36 次按下 / 36 次松手**，
没有任何一次出现"同坐标、紧跟着的第二组按下+松开"。修改前是奇数倍。

代价：松手判定统一晚 55ms。按钮点击、键盘输入都感觉不到；番茄钟 0.7 秒长按
（`POMO_HOLD_MS`）走的是 `LV_EVENT_PRESSING`，坐标在保持窗口里不变，不受影响。

## 35. OTA 与电源键（2026-12-06）

### 为什么是"设备拉"而不是"电脑推"

设备只有一个 `WebServer`，要收 4MB 的请求体就得自己流式读、自己校验长度；
而 `HTTPClient` 拉流 + `Update.write()` 吃流是现成的一对。所以拆成两步：

```
POST /api/ota {"u": url, "v": stamp}   ← 只置标志，立刻返回
net_tick() → ota_run()                 ← 真正下载在这里跑
```

不能在 WebServer 回调里跑 20~40 秒的下载：那会把 `handleClient()` 卡死，
电脑侧所有推送一起超时。

**也不自动刷**：桥接每秒推一帧，电脑那边一重编译，帧里的 `otv` 就变了；
要是"看到新版本就刷"，重编译一次 = 屏幕自己刷一遍，刷到一半断网就是砖。
所以升级必须由用户在设置页点一下（`Update firmware`）。

### 协议（都是可选键，老桥接不发也能跑）

| 键 | 方向 | 含义 |
|---|---|---|
| `ota` | PC → 设备 | `http://<PC 的局域网 IP>:8788/fw.bin` |
| `otv` | PC → 设备 | 构建戳：`{文件大小:x}{mtime:x}`，用来判"是不是这一版" |

设备刷成功后把 `otv` 写进 NVS（`buddy/otv`），下次比对得上就显示 `up to date`。
桥接不在（或旧版没这两个键）→ 设置页显示 `no computer`，别的功能一点不受影响。

### 分区表（`default_16MB.csv`，已确认有 OTA 槽）

```
otadata 0xe000/0x2000      app0 0x10000/0x640000
app1    0x650000/0x640000  spiffs 0xc90000/0x360000
```

固件约 4.2MB，两个 6.5MB 的槽轮流用。`Update.begin(len)` 用 HTTP 的
`Content-Length` 定长开刷，`Update.end(true)` 校验完才切分区，中途断网不会变砖。

### 两个必须做对的细节

- **每块 `delay(1)`**：下载时 loop 被卡住，IDLE 任务喂不到看门狗，20 秒必炸。
- **进度靠手动催**：`ui_ota_progress()` 里自己调一次 `lv_timer_handler()`，
  否则屏幕停在 0% 直到刷完重启（用户会以为死机）。

### 电源键

PWR 那颗键归 AXP2101：接电即开机、长按断电、单击开机，固件插不上手
（微雪文档第 11 条）。能自定义的是旁边那颗 KEY（`PIN_KEY`，C6 是 GPIO10）：

| 动作 | 行为 |
|---|---|
| 短按 | 息屏 / 点亮（背光降到 0） |
| 长按 1.5s | `pmu.shutdown()` 干净关机（插着 USB 时关不掉） |

息屏不是只把亮度调 0：LVGL 还在按脏区推屏。所以休息时把 `lv_timer_handler()`
降到 ~8Hz —— **不能彻底停**：触摸读取挂在 LVGL 的 indev 上，停了就永远点不亮，
只能拔电。触摸按下会先 `activity()` 唤醒、再交给 LVGL，所以"点一下亮屏"不会顺手
点到底下的按钮。

电池供电且 5 分钟没人碰 → 自动息屏（判据是 `pmu.isVbusIn()` 为假，插着 USB 不熄）。

### 验证（这次是真跑过的）

```
[pwr] pmu=1 key=1                       ← PMU 在、KEY 悬空为高，没误触发长按
[ota] manual trigger http://192.168.5.6:8788/fw.bin
[ota] GET 200 len 4201568
[ota] ok -> restart
# 重启后 dump 设置页：Update firmware / up to date（NVS 里的 otv 对上了）
```

真机没法远程点屏幕，所以固件里留了 `#ota` 串口命令（等同点一下设置页那行）。
这是**唯一**能验证 OTA 全链路的办法，别删。

一个时序坑：重启后桥接要 10 秒左右才推成功第一帧，太早发 `#ota` 会得到
`[ota] no url yet` —— 那是没数据，不是 bug。先 `#dump` 看到 `tap to install` 再发。

### 顺带修掉的一个版式 bug

设置页 About 卡的四行文字一直被推下去 16px、最后一行探出卡底：`lv_obj` 默认
带 16px 内边距，而子项的坐标是按"卡左上角"写的。`#dump` 里看得很清楚
（`obj 1482,284 396x112` 下面跟着 `label 1518,318`）。显式
`lv_obj_set_style_pad_all(about, 0, 0)` 之后行距才对上网页预览的 300/322/342/362。

## 36. 顶栏电量、渲染测速（#bench）、喝水长按清零

三件事挤在一次改动里，因为它们都指向同一个问题：**屏幕每帧能画多少东西**。

### 36.1 顶栏电量

原来电量只在设备页的 DS 详情行里出现（`battery 86%` 那种），顶栏只有品牌 + LIVE 胶囊。
加电量时做了两个决定：

**为什么挂在 `lv_layer_top()` 而不是各页的 `mk_head()`。** 六个页面共用一套页头，
但页头是每页各建一份的 —— 要在六页都加电量，得多建 6×(3 个对象) ≈ 18 个对象，
而且刷新时六份都要 `set_text`。挂到 `lv_layer_top()` 上只建一份、在**最上层**，
顺带解决另一个问题：时钟覆盖层（`pan_clock`）和详情覆盖层都是整屏不透明的，
挂在根上的控件会被盖住，`layer_top` 不会。代价是它不属于任何一页，位置写死（见下）。

**坐标与颜色。** 图标 24×13 圆角 3 描边 `0x4B5563`、放在 `BAT_X 288 / BAT_Y 29`，
正极 2×5 在 `312,33`，数字 38 宽右对齐到 `352`，基线 26（`montserrat_14`）。
颜色规则（和网页预览同一份）：

| 状态 | 颜色 |
|---|---|
| 充电中（`isCharging()`） | `#22C55E` 绿，并在电池内画一道黑色闪电 |
| 读不到（`batt == 255`） | `#6B7280` 灰，文字 `--` |
| ≤ 15% | `#EF4444` 红 |
| 其它 | `#9CA3AF` 灰白 |

填充宽 = `(BAT_W - 4) * pct / 100`。`batt_apply()` 用 `bat_pct / bat_chg` 两个缓存挡住
重复 `set_text`（每 400ms 一次，和 `hdr_apply` 同一个节拍）。

闪电是 `lv_line` 折线 `{{6,0},{2,5},{5,5},{2,9}}`，色 `0x050505`（近黑，压在填充色上），
线宽 2。用折线不用字符：Montserrat 里没有 ⚡。

### 36.2 `#bench`：先量再改

"卡不卡"这种问题最容易被"我感觉快了"糊过去，所以固件里留了一条串口命令。
发 `#bench` 后：

1. 先 `lv_obj_invalidate(lv_scr_act())` + `lv_refr_now()` **空刷一次**（第一遍要解码
   字形，算进去会偏大）；
2. 再计时一次整屏刷新 → `full`；
3. 调 `ui_bench_swipe()` 发起一次带动画的翻页（`lv_obj_scroll_to_x(tv, v*480, LV_ANIM_ON)`，
   8.4 没有 `lv_tileview_set_tile()`），一直 `lv_timer_handler()` 到**连续 40ms 没有再推屏**
   为止 → `settle`（画面停稳的真实用时）、帧数、平均/最大单帧耗时。

在 `.testenv/grab_dump_warm.py` 旁边配了 `.testenv/bench.py COM8`：等 `[net] sta up` 之后
12 秒再发命令（太早发，桥接还没推第一帧，顶栏/胶囊还在 OFFLINE，数值会假）。

**实测（同一块板子，三个配置各跑一次 `#bench`）：**

| 配置 | 整屏刷新 | 动画推屏次数 | 单帧均值 | 单帧最大 | 堆余量 |
|---|---|---|---|---|---|
| 40MHz，缓冲 1/10 屏 | 87.2ms（11.5fps） | 58 | 4.31ms | 5.06ms | 148K |
| **80MHz，缓冲 1/10 屏**（现状） | **75.6~77.0ms（13.0~13.2fps）** | 60~68 | **3.2~3.3ms** | 3.8~5.1ms | 148K |
| 80MHz，缓冲 1/6 屏 | 70.8ms（14.1fps） | 42 | 5.42ms | 6.97ms | 87K |

结论：

- 40→80MHz：整屏 −12%，单帧 −24%，白拿。
- 缓冲 1/10→1/6：整屏再 −7%，但**单帧从 3.2ms 涨到 5.4ms、推屏次数从 68 掉到 42**
  —— 一次推的块大了，更新反而更稀；翻页看起来是"一次跳一大格"，比原来顿。
  而且多吃 62KB 堆。所以**回退了**，保持 1/10。
  这条记下来是为了别再试第二遍：**LVGL 8.4 的 flush 是阻塞的**（`flush_cb` 里
  同步等 QSPI 传完才返回），加大缓冲并不会让"画"和"传"重叠，只是把同样的总量
  切成更少的块。**但别指望它能翻倍**：480×480×2B = 460800 字节，80MHz 四线
≈ 40MB/s ≈ **11.5ms**，剩下约 **65ms 全是软件渲染**（160MHz 单核 + 混排中文字形 +
逐像素混合）。所以 QSPI 从 40 提到 80 只动了那 11.5ms 的一半，其余推不动 —— 想再快
得减要画的东西，不是加总线频率。

改这个数在 `firmware/include/pin_config.h` 的 `BUDDY_QSPI_HZ`（两个板子分支各一份），
`main.cpp` 里 `gfx->begin(BUDDY_QSPI_HZ)`。**80MHz 是赌走线**：撑得住是 13fps，
撑不住就是雪花/撕裂。所以做成可调的数、默认留 80，肉眼看到花屏就改回 `40000000`，
不用改别的。

### 36.3 一个白试了的改动：翻页动画时长

曾想把翻页动画从默认的 300ms 缩到 180ms（`lv_obj_set_style_anim_time(tv, 180, 0)`），
量出来完全没变化。真因在 `lv_obj_scroll.c`：

```c
#define SCROLL_ANIM_TIME_MIN    200    /*ms*/
#define SCROLL_ANIM_TIME_MAX    400    /*ms*/
...
uint32_t t = lv_anim_speed_to_time((lv_disp_get_hor_res(d) * 2) >> 2, 0, dx);
if(t < SCROLL_ANIM_TIME_MIN) t = SCROLL_ANIM_TIME_MIN;
if(t > SCROLL_ANIM_TIME_MAX) t = SCROLL_ANIM_TIME_MAX;
```

滚动动画的时长是**按距离算速度再夹到 200~400ms**，跟 `style_anim_time` 无关。
滚一屏 480px 算出来 2000ms，被夹到 400ms —— 也就是每次翻页固定 400ms，改不动
（除非改库，而 `libdeps` 不入库，改了下一个人就复现不出来）。这一改已回退，
代码里没留。

### 36.4 喝水页长按清零

番茄钟那套"PRESSING 自己算长按"（§33）原样搬过来：`WT_HOLD_MS 700` +
`WT_HOLD_SLOP 18`，`PRESSED` 记起点、`PRESSING` 每帧比时长与位移，够久且没走远就
`water_reset_do()`：杯数归零、`water_save()`、重排下次提醒、重绘。

两个细节：

- 长按之后 LVGL 还会补发一个 `CLICKED`（手指确实抬起了），所以 `water_ack_cb` 开头
  有 `if (wt_reset_at && millis() - wt_reset_at < 500) return;` 挡掉，否则"清零"会
  顺手变成"+1 杯"。
- 提示行改成四档，让用户知道这一页现在能干什么：

| 情形 | 文案 |
|---|---|
| 刚清零（1.5 秒内） | `count cleared - starting over` |
| 到点（`wt_open`） | `tap to log a cup` |
| 常态 | `tap to log a cup  ·  hold to reset` |
| 关了提醒 | `give yourself a nudge: 45 min` |

网页预览（`virtual_screen.html`）同步了同一套：`waterReset()`、`resetAt` 的 500ms
冷却、四档文案，以及 `pointerdown` 里 `ui.page === 0` 的 700ms 长按分支。

### 36.5 验证

```
#dump（热抓，COM8）
- label 314,26 38x16 "86%"                              ← 顶栏电量（右对齐到 352）
- label -960,344 480x15 "tap to log a cup  ·  hold to reset"   ← 喝水页（第 0 页在 -960）
[lvgl] mem used 85912 / 98304  free 12392  biggest 12368  frag 1%   ← 加了 5 个对象后的余量
```

`#dump` 会把所有 tile 的对象都打出来（没显示的 tile 是负坐标），所以一次 dump 就能
同时核对六页版面 —— 只要知道页宽 480、页码 n 的页在 `x = -480*(2-n)`。

### 36.6 设置页 OTA 行三态（顺手修的观感问题）

OTA 刷完会自动重启，重启后**第一帧还没到**（WiFi 起来 + 桥接推一次要几秒到十几秒）。
原来的判断是 `if (!m || !m->ota_url[0]) → "no computer"`，于是用户刚点完升级、
盯着那一行看，看到的是 `no computer` —— 像是升级把连接弄坏了。

现在按"有没有新鲜帧"分三档：

| 情形 | 文案 |
|---|---|
| 上电 20 秒内、一帧都没收到 | `waiting for pc`（中性，不冤枉电脑也不瞎猜） |
| 超过 15 秒没有新帧（`m->last_rx` 变旧），或从没收到过 | `no computer` |
| 有新鲜帧但电脑没广告 `ota` | `waiting for pc` |
| `otv` 与 NVS 里记的一致 | `up to date` |
| 其它 | `tap to install` |

顺带修掉一个旧毛病：原来只要收到过一次帧，`m->ota_url` 就一直留着，电脑关了那一行
还念着 `up to date` / `tap to install`。现在用 `last_rx` 判新鲜度，超过 15 秒就退回
`no computer`（和顶栏胶囊 LIVE/STALE/OFFLINE 用的是同一个 `last_rx`）。

**一个容易误会的点**：用 USB 重刷之后，NVS 里的 `otv` 还停在上次 OTA 装的版本戳上，
所以那一行会显示 `tap to install` —— 这不是 bug，它确实不知道"这次刷进去的就是电脑
上那一份"（固件没法算自己分区的哈希，也没必要）。真想要 `up to date`，就在设置页点
一次 OTA，它会重下一遍、写回新的 `otv`。
