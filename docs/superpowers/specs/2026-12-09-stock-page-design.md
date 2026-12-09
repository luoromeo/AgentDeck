# 股票页替换番茄钟 + 全局去顶栏

日期：2026-12-09  
状态：已定稿（待实现计划）

## 背景

AgentDeck 桌面小屏当前第 1 页是番茄钟（`UI_V_POMO`）。办公室场景更需要扫一眼行情；番茄钟使用率低。DSH 生态已有开源插件 [dsh-stock-watch](https://github.com/Awu12277/dsh-stock-watch)（腾讯财经数据源），可作解析参考，但不引入 DSH 运行时。

## 目标

1. **隐藏/删除番茄钟页**，同列号换成股票页。
2. PC 桥接可配置自选股代码；默认上证指数 + 深证成指。
3. **所有页**去掉顶栏（品牌 AgentDeck、电量、在线胶囊及顶部分隔线），腾出高度。
4. 行情由电脑拉取并推送；设备仍是纯 HTTP server。

## 非目标（首版不做）

- 分时图、K 线、目标价、买卖提醒
- 港股 / 美股 / 加密货币（仅 A 股 `sh`/`sz` 前缀）
- 屏上增删自选
- 与 DSH / `~/.stocking` 配置同步
- 用 USB 推送行情

## 方案选择

采用 **桥接拉行情 → 写入现有 `st` 推送帧 → 设备只渲染**。

| 方案 | 结论 |
|------|------|
| 桥接拉腾讯 + `st` 推送 | **采用**：符合「电脑推、设备收」 |
| 设备自己拉腾讯 | 否：违背架构，且放大 WiFi 假死影响 |
| 复用本机 dsh-stock-watch 进程 | 否：强绑 DSH，路径脆弱 |

数据源与字段解析对齐 dsh-stock-watch：`https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}`（代码形如 `sh000001`）。

## 架构

```
%APPDATA%/AgentDeck/stocks.json
        │
        ▼
bridge/stock_quotes.py     后台轮询腾讯 minute/query
        │
        ▼
agentdeck_bridge 组 st     增加短键 "sk"
        │
 POST /api/state（现有）
        │
        ▼
firmware ui：原 POMO 页 → STOCKS
```

刷新节奏：北京时间 A 股交易时段（09:30–11:30 / 13:00–15:00，含开盘集合竞价可从 09:15 起按交易时段策略）约 10s；其余时间约 60s。失败保留上一帧并置 `stale`。

## 配置

路径：`%APPDATA%\AgentDeck\stocks.json`

```json
{
  "indices": ["sh000001", "sz399001"],
  "watch": []
}
```

- `indices`：固定两格，默认上证 / 深成；允许高级修改。
- `watch`：自选列表，可任意长度；屏上可滚动展示。

PC 入口：AgentDeck 桌面窗口增加「股票」区块——列表、输入添加、删除；保存写 JSON。校验：仅允许 `sh`/`sz` + 6 位数字；非法拒绝写入。

不与 DSH 插件配置互通。

## 推送协议（`st` 帧增量）

```json
"sk": {
  "ix": [
    {"c":"sh000001","n":"上证指数","p":3120.5,"pct":1.23},
    {"c":"sz399001","n":"深证成指","p":10200.1,"pct":-0.45}
  ],
  "w": [
    {"c":"sh600519","n":"贵州茅台","p":1680.0,"pct":0.52}
  ],
  "ts": 1733700000,
  "stale": false
}
```

| 字段 | 含义 |
|------|------|
| `ix` | 两只指数快照 |
| `w` | 自选快照数组 |
| `c` | 代码（腾讯格式） |
| `n` | 简称 |
| `p` | 现价 |
| `pct` | 涨跌幅百分比 |
| `ts` | 拉取成功时的 Unix 秒 |
| `stale` | 当前为缓存、非新鲜拉取 |

单只拉取失败：该行 `p`/`pct` 可缺省，屏上显示 `—`，不影响其它行。

## 屏上版式（480×480）

全局：去掉所有页的 `mk_head` 品牌行、电量、在线胶囊、顶部分隔线；内容上移；底栏 `dots` 保留。

股票页（列号仍为 1，符号名由 `UI_V_POMO` 改为 `UI_V_STOCKS` 或等价）：

```
┌──────────────────────────────┐
│ 上证指数            深证成指  │  ← 原顶栏高度，左右两列，固定不滚
│ 3,XXX.XX +1.23%  11,XXX -0.45%│  ← 中等字号；红涨绿跌
├──────────────────────────────┤
│ 名称/代码      现价     涨跌% │
│ …                            │  ← 自选可上下滑，占剩余高度
│ …                            │
└──────────────────────────────┘
              ● ● ● ● ● ● ●
```

- 指数行占用原顶栏空间；自选是视觉重点。
- 屏上不可编辑自选。
- `stale` 或无数据：灰字提示（如「延时」），不整页空白。
- [`bridge/virtual_screen.html`](bridge/virtual_screen.html) 必须像素级同步。

## 固件与桥接改动范围（概要）

| 区域 | 动作 |
|------|------|
| `firmware/src/ui.h` | `POMO` → `STOCKS`；页名/点数不变（仍 7 页） |
| `firmware/src/ui.cpp` | 删番茄钟状态机与到点 `ui_go`；新建股票页；全局去顶栏 |
| `firmware/src/proto.cpp` / `model.h` | 解析 `sk` |
| `bridge/stock_quotes.py` | 新建：配置读写 + 腾讯拉取 + 缓存 |
| `bridge/agentdeck_bridge.py` | `wire()` 合并 `sk`；启动行情线程 |
| `bridge/app.py` | 窗口「股票」配置 UI |
| `bridge/virtual_screen.html` | 同步版式；去掉顶栏；股票页预览 |
| 文档/截图 | `docs/screens` 更新；`AGENTS.md` 页说明 |

喝水页（`UI_V_WATER`）与其提醒逻辑保留；勿与番茄钟一并删除。

## 错误处理

- 腾讯超时 / 非 JSON：保留上一帧，`stale: true`；不清空自选配置。
- 单个代码失败：该行 `—`，其余正常。
- 非法代码：PC 保存时拒绝。
- 设备离线：桥接仍可缓存行情；重连后随 `st` 下发。

## 验收标准

1. 默认两指数左右并排在原顶栏位；自选可滑，为页面主体。
2. PC 增删代码后，约一轮刷新内屏上出现/消失。
3. 接口失败或断网时有延时/空态提示，不空白装死。
4. 虚拟屏与真机同构；番茄钟入口与到点跳页消失；喝水仍可用。
5. 所有页无品牌/电量/在线顶栏。

## 参考

- [Awu12277/dsh-stock-watch](https://github.com/Awu12277/dsh-stock-watch)（MIT）：腾讯 `minute/query`、代码前缀、涨红跌绿
- 本机安装副本：`%USERPROFILE%\.dsh\profiles\desktop\node_modules\dsh-stock-watch`
- AgentDeck 约束：设备纯 server、改 UI 必同步虚拟屏、中文用 `font_mix_*`
