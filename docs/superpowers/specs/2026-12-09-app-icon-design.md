# AgentDeck 应用图标 · 设计说明

日期：2026-12-09  
状态：已确认，实现中

## 目标

给 bridge 桌面端（exe / 任务栏 / 托盘）一个可识别图标，替代程序画的蓝圈和 PyInstaller 默认图标。

## 造型（已确认）

- **骨架**：字母 D 的变形——粗左竖 + 右圆弧，外形即符号（透明底，**无**圆角方底板）
- **壳**：实心暖彩渐变 `紫 #7c3aed → 粉 #ec4899 → 橙 #f97316 → 黄 #eab308`
- **芯**：视窗位置实心柠檬黄 `#fef08a`（异色填满，不挖空、不加条纹）
- **小尺寸**：16px 略放大芯，避免糊成一团

## 落地

| 文件 | 用途 |
|---|---|
| `bridge/assets/app_icon.png` | 256×256 主图；tk `iconphoto`、托盘 |
| `bridge/assets/app_icon.ico` | 多尺寸；PyInstaller `icon=`、`iconbitmap` |

挂载：`AgentDeck.spec`、`app.py` 窗口与 `start_tray`。不改虚拟屏里的 Cursor/WB/DSH 小图标。

## 不做

动态变色托盘、字标 AD、设备固件侧图标。
