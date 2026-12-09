# Bridge Admin / Device Display Implementation Plan

> **For agentic workers:** Implement task-by-task. Checkboxes track progress.

**Goal:** 管理进桌面应用（左虚拟屏 + 右连接/自选/页面 Tab）；设备只展示 + 设备能力；页序经 `st.pg`/`st.ph` 下发。

**Architecture:** `%APPDATA%\AgentDeck\pages.json` 为真相；bridge wire 带 `pg`/`ph`；固件重映射滑动序列并 NVS 缓存；`app.py` 改 B2 壳。

**Tech Stack:** Python stdlib + tkinter、现有 bridge/firmware、Edge `--app` 托管虚拟屏。

## Global Constraints

- 不新增电脑端硬依赖；设备仍为 HTTP server、电脑推状态。
- SETTINGS 钉尾不可关；PAIR/WiFi 留设备。
- OTA 仍为用户点一下。
- `ui.cpp` 注意 CRLF；刷机带 `-e amoled216`。

---

### Task 1: `pages.py` + 单测

**Files:** create `bridge/pages.py`, `bridge/test_pages.py`

- [ ] load/save/validate；默认 water…devices + home=quota
- [ ] 空列表拒绝；home 不在 pages 时改 pages[0]
- [ ] unittest 通过后 commit

### Task 2: wire 推送 `pg`/`ph`

**Files:** `bridge/agentdeck_bridge.py`

- [ ] `wire()` / 虚拟屏 state 带上 pages 配置
- [ ] commit

### Task 3: 固件解析并重映射页序

**Files:** `firmware/include/model.h`, `firmware/src/proto.cpp`, `firmware/src/ui.cpp`, NVS in net or ui

- [ ] 解析 `pg`/`ph`；可见序列 = pages + SETTINGS
- [ ] ui_go / dots / 喝水跳转按可见性回退
- [ ] NVS 缓存；build + flash 验证
- [ ] commit

### Task 4: 应用壳 B2 + 三 Tab

**Files:** `bridge/app.py`（大改）

- [ ] 左虚拟屏（Edge --app + 缩放占位）、右 连接/自选/页面
- [ ] 自选迁入 Tab；页面 Tab = P1 勾选/上下移/home
- [ ] commit

### Task 5: virtual_screen 同构页序

**Files:** `bridge/virtual_screen.html`

- [ ] 按 `st.pg`/`ph` 画 dots 与翻页
- [ ] commit

### Task 6: SETTINGS 去掉应用参数主编辑（若仍有）

**Files:** `firmware/src/ui.cpp`, app 侧间隔编辑

- [ ] 设备 SETTINGS 只留设备能力；间隔若需改放应用
- [ ] commit
