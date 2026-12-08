# 视觉规范：清雅素瓷（Porcelain & Slate Ink，2026-12-05）

状态：已落地并通过真实 Retina Chromium 截图走查与 Playwright 浏览器端到端验证。实现载体为 `web/src/porcelain-theme.css`（在 `web/src/main.tsx` 中紧随 `styles.css` 加载）及各组件配套样式。

## 核心原则

- **清爽留白与素瓷层次**：以浅瓷白 `#fafbfd` 为画布底，侧栏微灰雾白 `#f4f6f9`，卡片与弹出层纯白 `#ffffff`，配 `1px` 发丝细边框（`#eaeef4` / `#dce3ee`）与极轻阴影，摒弃沉闷黑底渐变。
- **节制黛蓝强调色**：主色调为雅致黛蓝 `--accent: #2f4a73`（悬停 `#23395b`），配合淡云蓝 `--accent-soft: #eef3fa` 表达选中态、用户气泡与流程锚点；状态语义采用轻浅微光胶囊（绿 `#ecf8f2/#1f6a4c`、蓝 `#eef4fb/#2b4e7e`、琥珀 `#fdf6ea/#8a5a19`、红 `#fdf0f0/#a63636`）。
- **秀气克制的桌面尺度**：桌面主按钮 `34px`、小按钮 `28px`、图标按钮 `32×32px`、顶栏 `54px`（磨砂半透明白）、右侧运行面板 `312px`、正文与输入框 `14px`（`line-height: 1.8`）；移动端保留 `38px` 舒适触控区与无障碍屏幕阅读器文本。
- **等宽数值语义**：`Run ID`、Token 用量、剩余预算、时间戳、代码 Diff 与版本标记保持 `"Cascadia Code", Consolas, monospace` 与 `font-variant-numeric: tabular-nums`。

## 色彩令牌一览

| 令牌 | 色值 | 用途 |
| --- | --- | --- |
| `--bg-canvas` | `#fafbfd` | 全局通透浅瓷白底 |
| `--bg-subtle` | `#f4f6f9` | 侧栏、指标子卡片与流程容器 |
| `--bg-surface` | `#ffffff` | 卡片、输入框、弹框、右侧面板 |
| `--border-hairline` | `#eaeef4` | 分割线与轻量卡片边框 |
| `--border-control` | `#dce3ee` | 按钮、输入框与交互控件边框 |
| `--ink-strong` | `#182230` | 主标题与重点标签（深黛墨，不刺眼） |
| `--ink-body` | `#2b3648` | 正文、对话回答与表格项 |
| `--ink-secondary` | `#667085` | 次级说明、标签、工具副标题 |
| `--ink-muted` | `#98a2b3` | 时间戳、占位提示、眉题 |
| `--accent` | `#2f4a73` | 主按钮、品牌徽标、选中指示 |
